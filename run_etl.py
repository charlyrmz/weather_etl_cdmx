"""
Orquestador del pipeline: extraccion -> transformacion -> carga.

Uso:
    python run_etl.py            # corrida completa
    python run_etl.py --dry-run  # extrae y transforma, pero no escribe en la base

Codigos de salida (lo que lee un cron, un scheduler o GitHub Actions para
saber si la corrida salio bien, sin tener que interpretar los logs):

    0  todas las ubicaciones se extrajeron, transformaron y cargaron
    1  fallo total: no se extrajo nada, o la carga lanzo un error
    2  fallo parcial: se cargo lo que se pudo, pero falto alguna ubicacion

Por que importa distinguirlos: si el script terminara con 0 aunque la API
haya rechazado la key en las 5 ubicaciones, una corrida programada fallaria
en silencio todos los dias y nadie se enteraria hasta revisar la base.
"""

import argparse
import logging
import sys
import time
from typing import Optional

from src.extract import extract_all
from src.load import load
from src.locations import LOCATIONS
from src.transform import transform_all

logger = logging.getLogger("run_etl")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_PARTIAL = 2


def run(dry_run: bool = False) -> int:
    started = time.perf_counter()
    expected = len(LOCATIONS)

    extracted = extract_all()
    if not extracted:
        logger.error("No se extrajo ninguna ubicacion. Se aborta sin tocar la base.")
        return EXIT_FAILURE

    records = transform_all(extracted)
    if not records:
        logger.error("Ningun registro paso la transformacion. Se aborta sin tocar la base.")
        return EXIT_FAILURE

    if dry_run:
        for record in records:
            logger.info("[dry-run] %s", record)
        logger.info("[dry-run] %d registros listos; no se escribio nada en la base.", len(records))
    else:
        try:
            result = load(records)
        except Exception:
            # Se atrapa todo a proposito, solo en este nivel: es el borde del
            # programa, y aqui lo unico que se hace es registrar el error con
            # su traceback y convertirlo en un codigo de salida.
            logger.exception("La carga fallo; la transaccion se revirtio.")
            return EXIT_FAILURE
        logger.info("Lecturas nuevas: %d, duplicadas omitidas: %d", result.inserted, result.skipped)

    elapsed = time.perf_counter() - started
    logger.info(
        "Resumen: %d/%d extraidas, %d/%d transformadas, %.1f s",
        len(extracted), expected, len(records), expected, elapsed,
    )

    if len(records) < expected:
        logger.warning("Corrida parcial: faltaron %d ubicaciones.", expected - len(records))
        return EXIT_PARTIAL
    return EXIT_OK


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Pipeline ETL de clima de la CDMX.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="extrae y transforma, pero no escribe en la base",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return run(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
