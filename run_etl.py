"""
Orquestador del pipeline: extraccion -> transformacion -> carga.

Uso:
    python run_etl.py            # corrida completa
    python run_etl.py --dry-run  # extrae y transforma, pero no toca la base

Codigos de salida (lo que lee un cron, un scheduler o GitHub Actions para
saber si la corrida salio bien, sin tener que interpretar los logs):

    0  todas las ubicaciones se extrajeron, transformaron y cargaron
    1  fallo total: no hay base, no se extrajo nada, o la carga lanzo un error
    2  fallo parcial: se cargo lo que se pudo, pero falto alguna ubicacion

Por que importa distinguirlos: si el script terminara con 0 aunque la API
haya rechazado la key en las 5 ubicaciones, una corrida programada fallaria
en silencio todos los dias y nadie se enteraria hasta revisar la base.

Ademas, cada corrida (no en --dry-run) deja una fila en pipeline_runs, para
poder medir con SQL cuantas corridas fallaron o se saltaron.
"""

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from src.extract import extract_all
from src.load import RunRecord, ensure_schema, get_connection, load_records, record_run
from src.locations import LOCATIONS
from src.redaction import redact
from src.transform import transform_all

logger = logging.getLogger("run_etl")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_PARTIAL = 2

STATUS_BY_EXIT_CODE = {EXIT_OK: "ok", EXIT_PARTIAL: "partial", EXIT_FAILURE: "failed"}
MAX_ERROR_MESSAGE_LENGTH = 500


def _triggered_by() -> str:
    """Quien lanzo la corrida, para la columna triggered_by de pipeline_runs.

    - ETL_TRIGGER: variable propia del pipeline. El Cloud Run Job la define
      como 'cloud_scheduler' (o 'manual' en una ejecucion a mano).
    - GITHUB_EVENT_NAME: la define GitHub Actions (schedule, workflow_dispatch).
    - Si no hay ninguna, la corrida es local.

    Se usa `or` y no el default de os.getenv para que una variable definida
    pero vacia tambien caiga a la siguiente opcion.
    """
    return os.getenv("ETL_TRIGGER") or os.getenv("GITHUB_EVENT_NAME") or "local"


@dataclass
class RunStats:
    extracted: int = 0
    transformed: int = 0
    inserted: int = 0
    skipped: int = 0
    error_message: str | None = None


def _execute(conn, stats: RunStats, dry_run: bool) -> int:
    """Extrae, transforma y (si no es dry-run) carga. Llena `stats` sobre la
    marcha, para que quede registrado hasta donde llego aunque falle."""
    expected = len(LOCATIONS)

    extraction = extract_all()
    extracted = extraction.extracted
    stats.extracted = len(extracted)
    # Causa de las ubicaciones que fallaron (ya sin la key). Se guarda
    # tambien en corridas parciales: sin esto, con SQL no habria forma de
    # saber que zona fallo ni por que.
    failures = "; ".join(extraction.failures) or None
    if not extracted:
        stats.error_message = f"No se extrajo ninguna ubicacion. {failures or ''}".strip()
        logger.error("No se extrajo ninguna ubicacion. Se aborta sin cargar nada.")
        return EXIT_FAILURE

    records = transform_all(extracted)
    stats.transformed = len(records)
    if not records:
        stats.error_message = "Ningun registro paso la transformacion."
        logger.error("%s Se aborta sin cargar nada.", stats.error_message)
        return EXIT_FAILURE

    if dry_run:
        for record in records:
            logger.info("[dry-run] %s", record)
        logger.info("[dry-run] %d registros listos; no se escribio nada en la base.", len(records))
    else:
        try:
            result = load_records(conn, records)
        except Exception as exc:
            # Se atrapa todo a proposito, solo en este nivel: es el borde del
            # programa, y aqui lo unico que se hace es registrar el error con
            # su traceback y convertirlo en un codigo de salida.
            stats.error_message = redact(f"Carga: {type(exc).__name__}: {exc}")
            logger.error("La carga fallo; la transaccion se revirtio. %s", stats.error_message)
            return EXIT_FAILURE
        stats.inserted, stats.skipped = result.inserted, result.skipped

    logger.info(
        "Resumen: %d/%d extraidas, %d/%d transformadas, %d nuevas, %d duplicadas",
        stats.extracted,
        expected,
        stats.transformed,
        expected,
        stats.inserted,
        stats.skipped,
    )
    if stats.transformed < expected:
        missing = expected - stats.transformed
        discarded = stats.extracted - stats.transformed
        reasons = [failures] if failures else []
        if discarded:
            reasons.append(f"{discarded} descartadas en la transformacion")
        stats.error_message = "; ".join(reasons) or None
        logger.warning("Corrida parcial: faltaron %d ubicaciones.", missing)
        return EXIT_PARTIAL
    return EXIT_OK


def run(dry_run: bool = False) -> int:
    started_at = datetime.now(UTC)

    if dry_run:
        return _execute(None, RunStats(), dry_run=True)

    # La base se prepara ANTES de llamar a la API: si no hay base, no tiene
    # caso gastar llamadas que no se van a poder guardar (fail fast).
    try:
        conn = get_connection()
    except Exception as exc:
        # Solo el tipo de error, a proposito, sin mensaje ni traceback: libpq
        # copia fragmentos de la cadena de conexion en sus mensajes (por
        # ejemplo, la contrasena si tiene un espacio sin codificar), y el log
        # de Actions es publico. GitHub solo enmascara el secret completo.
        logger.error(
            "No se pudo conectar a la base (%s); no se llamo a la API. "
            "Revisa DATABASE_URL o las variables POSTGRES_*.",
            type(exc).__name__,
        )
        return EXIT_FAILURE

    try:
        ensure_schema(conn)
    except Exception as exc:
        logger.error("No se pudo aplicar el esquema: %s", redact(f"{type(exc).__name__}: {exc}"))
        conn.close()
        return EXIT_FAILURE

    stats = RunStats()
    try:
        try:
            exit_code = _execute(conn, stats, dry_run=False)
        except Exception as exc:
            # Cualquier error no previsto (un payload raro, un bug) se
            # convierte en fallo, pero la corrida igual queda en la bitacora:
            # la promesa es una fila por corrida, haya salido bien o no.
            stats.error_message = redact(f"Error inesperado: {type(exc).__name__}: {exc}")
            logger.error(stats.error_message)
            exit_code = EXIT_FAILURE
        run_record = RunRecord(
            started_at=started_at,
            finished_at=datetime.now(UTC),
            status=STATUS_BY_EXIT_CODE[exit_code],
            triggered_by=_triggered_by(),
            locations_expected=len(LOCATIONS),
            extracted=stats.extracted,
            transformed=stats.transformed,
            inserted=stats.inserted,
            skipped=stats.skipped,
            error_message=(stats.error_message or "")[:MAX_ERROR_MESSAGE_LENGTH] or None,
        )
        try:
            record_run(conn, run_record)
        except Exception as exc:
            # No registrar la bitacora no debe ocultar el resultado real de
            # la corrida, pero si convertirla en fallo: sin bitacora no hay
            # forma de monitorear la recoleccion.
            logger.error(
                "No se pudo registrar la corrida en pipeline_runs: %s",
                redact(f"{type(exc).__name__}: {exc}"),
            )
            return EXIT_FAILURE
        return exit_code
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pipeline ETL de clima de la CDMX.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="extrae y transforma, pero no toca la base",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    return run(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
