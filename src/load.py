"""
Carga de registros limpios en PostgreSQL.

Dos pasos, dentro de una sola transaccion:

1. Asegurar que las ubicaciones existen en `locations` y obtener su
   `location_id` (la tabla de hechos guarda el id, no el nombre).
2. Insertar las lecturas en `weather_readings` con
   `ON CONFLICT DO NOTHING`, apoyandose en el UNIQUE(location_id,
   recorded_at) del esquema. Si el pipeline corre dos veces y la API
   todavia reporta la misma medicion, la segunda corrida no duplica filas.

Si algo falla a la mitad, la transaccion completa se revierte: nunca queda
una carga a medias en la base.
"""

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import psycopg2
from psycopg2.extensions import connection as PgConnection
from psycopg2.extras import execute_values

from src.config import Settings, settings
from src.locations import LOCATIONS, Location
from src.transform import WeatherRecord

logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"

CONNECT_TIMEOUT_SECONDS = 10

LocationKey = tuple[str, str]  # (name, municipio), la llave natural de locations

# DO UPDATE en vez de DO NOTHING a proposito: con DO NOTHING, RETURNING no
# regresa las filas que ya existian, y nos quedariamos sin su location_id.
# Actualizar las coordenadas con los valores nuevos hace que RETURNING
# siempre regrese una fila por ubicacion (y de paso corrige coordenadas si
# cambian en locations.py).
UPSERT_LOCATIONS_SQL = """
    INSERT INTO locations (name, municipio, latitude, longitude)
    VALUES %s
    ON CONFLICT (name, municipio) DO UPDATE
        SET latitude = EXCLUDED.latitude,
            longitude = EXCLUDED.longitude
    RETURNING location_id, name, municipio
"""

# Aqui si DO NOTHING: una lectura repetida no aporta nada nuevo. RETURNING
# solo regresa las filas que de verdad se insertaron, lo que permite contar
# cuantas eran nuevas y cuantas ya existian.
INSERT_READINGS_SQL = """
    INSERT INTO weather_readings (
        location_id, recorded_at, temperature_c, feels_like_c, humidity_pct,
        pressure_hpa, wind_speed_ms, weather_main, weather_description
    )
    VALUES %s
    ON CONFLICT (location_id, recorded_at) DO NOTHING
    RETURNING reading_id
"""


INSERT_RUN_SQL = """
    INSERT INTO pipeline_runs (
        started_at, finished_at, status, triggered_by, locations_expected,
        extracted, transformed, inserted, skipped, error_message
    )
    VALUES (%(started_at)s, %(finished_at)s, %(status)s, %(triggered_by)s,
            %(locations_expected)s, %(extracted)s, %(transformed)s,
            %(inserted)s, %(skipped)s, %(error_message)s)
"""


@dataclass(frozen=True)
class RunRecord:
    """Una fila de pipeline_runs: el resumen de una corrida."""

    started_at: datetime
    finished_at: datetime
    status: str  # ok, partial o failed
    triggered_by: str
    locations_expected: int
    extracted: int
    transformed: int
    inserted: int
    skipped: int
    error_message: str | None = None


@dataclass(frozen=True)
class LoadResult:
    inserted: int
    skipped: int  # lecturas que ya estaban en la base (duplicados)


def get_connection(cfg: Settings = settings) -> PgConnection:
    # Sin connect_timeout, libpq espera lo que tarde el sistema operativo en
    # rendirse (minutos) si el host no responde. En Cloud Run eso consumiria
    # el timeout de 5 min del job: el proceso moriria sin escribir el error
    # claro de run_etl.py y el reintento llegaria 5 min tarde. Con el limite
    # falla en segundos y con un log legible. 10 s alcanza para que Neon
    # despierte. (No cubre una consulta colgada ya conectado.)
    return psycopg2.connect(cfg.database_dsn, connect_timeout=CONNECT_TIMEOUT_SECONDS)


def ensure_schema(conn: PgConnection) -> None:
    """Aplica sql/schema.sql. Es seguro correrlo en cada ejecucion porque
    todo el script usa IF NOT EXISTS: si las tablas ya existen, no hace nada.

    En local, Docker crea el esquema la primera vez que arranca el
    contenedor; en la nube no hay nada equivalente, asi que el pipeline se
    encarga de crearlo. Si el esquema algun dia necesita cambios sobre
    tablas con datos (renombrar o cambiar columnas), esto ya no alcanza y
    tocaria usar migraciones versionadas (por ejemplo, con Alembic).
    """
    with conn, conn.cursor() as cur:
        cur.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


def record_run(conn: PgConnection, run: RunRecord) -> None:
    """Guarda el resumen de la corrida en su propia transaccion, separada de
    la carga: asi queda registrada incluso si la carga fallo y se revirtio."""
    with conn, conn.cursor() as cur:
        cur.execute(INSERT_RUN_SQL, asdict(run))


def upsert_locations(conn: PgConnection, locations: list[Location]) -> dict[LocationKey, int]:
    """Inserta o actualiza las ubicaciones y regresa {(name, municipio): location_id}."""
    rows = [(loc.name, loc.municipio, loc.latitude, loc.longitude) for loc in locations]
    with conn.cursor() as cur:
        returned = execute_values(cur, UPSERT_LOCATIONS_SQL, rows, fetch=True)
    return {(name, municipio): location_id for location_id, name, municipio in returned}


def insert_readings(
    conn: PgConnection,
    records: list[WeatherRecord],
    location_ids: dict[LocationKey, int],
) -> int:
    """Inserta las lecturas y regresa cuantas eran nuevas."""
    if not records:
        return 0

    rows = []
    for r in records:
        key = (r.location_name, r.municipio)
        if key not in location_ids:
            # No deberia pasar: todas las lecturas vienen de LOCATIONS. Si
            # pasa, es un bug en el codigo, no un dato malo, asi que se falla
            # en voz alta en lugar de descartar la lectura en silencio.
            raise ValueError(f"Ubicacion desconocida en la carga: {key}")
        rows.append(
            (
                location_ids[key],
                r.recorded_at,
                r.temperature_c,
                r.feels_like_c,
                r.humidity_pct,
                r.pressure_hpa,
                r.wind_speed_ms,
                r.weather_main,
                r.weather_description,
            )
        )

    with conn.cursor() as cur:
        inserted = execute_values(cur, INSERT_READINGS_SQL, rows, fetch=True)
    return len(inserted)


def load_records(
    conn: PgConnection,
    records: list[WeatherRecord],
    locations: list[Location] = LOCATIONS,
) -> LoadResult:
    """Carga ubicaciones y lecturas en una sola transaccion.

    `with conn:` en psycopg2 hace COMMIT si el bloque termina bien y
    ROLLBACK si lanza una excepcion. Ojo: NO cierra la conexion, eso le
    toca a quien la abrio.
    """
    with conn:
        location_ids = upsert_locations(conn, locations)
        inserted = insert_readings(conn, records, location_ids)

    result = LoadResult(inserted=inserted, skipped=len(records) - inserted)
    logger.info(
        "Carga completa: %d lecturas nuevas, %d duplicadas omitidas",
        result.inserted,
        result.skipped,
    )
    return result
