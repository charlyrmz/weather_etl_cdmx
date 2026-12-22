"""Exporta las tablas de Neon a data/*.csv para el analisis.

Es la unica pieza del analisis que toca la base, y lo hace con un rol de SOLO
LECTURA (ANALYSIS_DATABASE_URL en .env). A proposito no usa DATABASE_URL:
esa es la credencial del ETL, que puede escribir, y leer con ella violaria el
minimo privilegio. Ademas la sesion se abre en modo solo lectura, como segunda
barrera por si el rol tuviera mas permisos de los debidos.

Uso: python -m analysis.export_data
"""

import csv
import os
from collections.abc import Mapping
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# Las fechas salen en UTC y sin zona (AT TIME ZONE 'UTC'): asi el CSV no depende
# de la zona horaria de la sesion y load_readings las convierte a CDMX.
READINGS_SQL = (
    "SELECT l.name AS location_name, "
    "r.recorded_at AT TIME ZONE 'UTC' AS recorded_at_utc, "
    "r.ingested_at AT TIME ZONE 'UTC' AS ingested_at_utc, "
    "r.temperature_c, r.feels_like_c, r.humidity_pct, r.pressure_hpa, "
    "r.wind_speed_ms, r.weather_main, r.weather_description "
    "FROM weather_readings r JOIN locations l USING (location_id) "
    "ORDER BY r.recorded_at, l.name"
)

# Sin error_message: puede traer fragmentos de errores de conexion y el
# analisis no lo necesita.
RUNS_SQL = (
    "SELECT run_id, "
    "started_at AT TIME ZONE 'UTC' AS started_at_utc, "
    "finished_at AT TIME ZONE 'UTC' AS finished_at_utc, "
    "status, triggered_by, locations_expected, extracted, transformed, "
    "inserted, skipped "
    "FROM pipeline_runs ORDER BY started_at"
)

EXPORTS = {"readings.csv": READINGS_SQL, "runs.csv": RUNS_SQL}


# Causas comunes de un fallo de conexion, reconocidas por un fragmento fijo del
# mensaje de libpq. Se muestra la pista, nunca el mensaje: puede traer partes de
# la cadena de conexion.
_CONNECTION_HINTS = (
    ("password authentication failed", "el usuario o la contrasena no coinciden con el rol"),
    ("could not translate host name", "el host no existe: revisa el host o el @ de la URL"),
    ("does not exist", "el rol o la base no existe (revisa sus nombres en Neon)"),
    ("timeout expired", "no hubo respuesta del servidor en 10 s (red o host)"),
)


def connection_hint(exc: Exception) -> str:
    """Pista sobre la causa de un error de conexion, sin copiar su mensaje."""
    message = str(exc)
    for fragment, hint in _CONNECTION_HINTS:
        if fragment in message:
            return hint
    return "causa no reconocida; revisa el formato de la URL"


def get_database_url(env: Mapping[str, str]) -> str:
    """Cadena de conexion del rol de solo lectura; nunca se muestra su valor."""
    url = env.get("ANALYSIS_DATABASE_URL")
    if not url:
        raise SystemExit(
            "Falta la variable ANALYSIS_DATABASE_URL (rol de solo lectura de Neon) en .env."
        )
    return url


def _count_rows(path: Path) -> int:
    with path.open(newline="", encoding="utf-8") as file:
        return sum(1 for _ in csv.reader(file)) - 1  # sin el encabezado


def export_tables(conn, out_dir: Path) -> dict[str, int]:
    """Escribe readings.csv y runs.csv en out_dir; devuelve renglones por archivo.

    Los dos COPY van en una sola transaccion REPEATABLE READ: ambos ven la misma
    foto de la base. Con READ COMMITTED, una corrida que termine entre los dos
    saldria en runs.csv sin sus lecturas en readings.csv.

    Cada archivo se escribe en un temporal, y los definitivos se reemplazan solo
    cuando los dos COPY terminaron: si algo falla antes, quedan los anteriores.
    El temporal va en la misma carpeta porque el reemplazo solo es atomico
    dentro del mismo disco. Es atomico por archivo, no para el par: si el segundo
    reemplazo falla (en Windows, con runs.csv abierto en Excel), sale el error y
    hay que repetir la exportacion.
    """
    conn.set_session(isolation_level="REPEATABLE READ", readonly=True, autocommit=False)
    temporaries = {filename: out_dir / f"{filename}.tmp" for filename in EXPORTS}
    counts = {}
    try:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
            for filename, sql in EXPORTS.items():
                with temporaries[filename].open("w", newline="", encoding="utf-8") as file:
                    cur.copy_expert(f"COPY ({sql}) TO STDOUT WITH CSV HEADER", file)
                counts[filename] = _count_rows(temporaries[filename])
        for filename, temporary in temporaries.items():
            temporary.replace(out_dir / filename)
    finally:
        for temporary in temporaries.values():
            temporary.unlink(missing_ok=True)
    return counts


def main() -> None:
    load_dotenv()
    url = get_database_url(os.environ)
    DATA_DIR.mkdir(exist_ok=True)
    try:
        conn = psycopg2.connect(url, connect_timeout=10)
    except psycopg2.Error as exc:
        # Solo el tipo de error, como en run_etl.py: libpq copia fragmentos de
        # la cadena de conexion en sus mensajes (con una URL mal armada, hasta
        # un pedazo de la contrasena). `from None` evita imprimir el original.
        raise SystemExit(
            f"No se pudo conectar a Neon ({type(exc).__name__}): {connection_hint(exc)}.\n"
            "Formato de ANALYSIS_DATABASE_URL: "
            "postgresql://usuario:contrasena@host/base?sslmode=require"
        ) from None
    try:
        counts = export_tables(conn, DATA_DIR)
    finally:
        conn.close()
    for filename, rows in counts.items():
        print(f"{filename}: {rows} renglones")


if __name__ == "__main__":
    main()
