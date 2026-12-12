"""
Pruebas de integracion para src/load.py contra un PostgreSQL real.

Por que no simular la base (mocks) como en extract y transform: lo que hay
que probar aqui es justo el SQL (ON CONFLICT, RETURNING, transacciones,
tipos de columna). Un mock de psycopg2 solo confirmaria que se llamo a
cursor.execute con cierto texto, no que ese texto haga lo correcto.

Aislamiento: cada prueba crea un esquema temporal (test_<uuid>), corre
ahi sql/schema.sql y lo borra al terminar. Nunca toca las tablas reales.

Si no hay un PostgreSQL disponible en local, las pruebas se marcan como "skipped"
en vez de fallar, para que la suite unitaria siga corriendo sin Docker. En CI
(TEST_DATABASE_URL definida) una base inaccesible si es un error.
"""

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg2
import pytest
from dotenv import dotenv_values

from src.load import RunRecord, ensure_schema, load_records, record_run, upsert_locations
from src.locations import Location
from src.transform import WeatherRecord

pytestmark = pytest.mark.integration

SCHEMA_SQL = (Path(__file__).parent.parent / "sql" / "schema.sql").read_text(encoding="utf-8")

CENTRO = Location("Centro Historico", "Cuauhtemoc, CDMX", 19.43260, -99.13320)
TLALPAN = Location("Tlalpan Centro", "Tlalpan, CDMX", 19.26470, -99.16560)
LOCATIONS = [CENTRO, TLALPAN]

RECORDED_AT = datetime(2026, 11, 21, 22, 33, 52, tzinfo=UTC)


def _record(location: Location, **overrides) -> WeatherRecord:
    values = dict(
        location_name=location.name,
        municipio=location.municipio,
        recorded_at=RECORDED_AT,
        temperature_c=22.72,
        feels_like_c=21.8,
        humidity_pct=29,
        pressure_hpa=1011,
        wind_speed_ms=1.54,
        weather_main="Clouds",
        weather_description="Scattered clouds",
    )
    values.update(overrides)
    return WeatherRecord(**values)


def _connect():
    """En CI se usa TEST_DATABASE_URL; en local, las credenciales del .env.
    No se usa src.config.settings porque conftest.py lo llena con valores
    falsos a proposito."""
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return psycopg2.connect(url)
    env = dotenv_values(Path(__file__).parent.parent / ".env")
    return psycopg2.connect(
        host=env.get("POSTGRES_HOST", "localhost"),
        port=env.get("POSTGRES_PORT", "5432"),
        dbname=env.get("POSTGRES_DB"),
        user=env.get("POSTGRES_USER"),
        password=env.get("POSTGRES_PASSWORD"),
        connect_timeout=3,
    )


@pytest.fixture(scope="module")
def db_unavailable_reason():
    """Revisa una sola vez si hay base disponible, para no esperar el
    timeout de conexion en cada prueba cuando no la hay."""
    try:
        _connect().close()
        return None
    except psycopg2.OperationalError as exc:
        return str(exc)


@pytest.fixture
def conn(db_unavailable_reason):
    if db_unavailable_reason:
        if os.environ.get("TEST_DATABASE_URL"):
            # En CI la base DEBE existir: omitir aqui dejaria el CI en verde
            # sin haber probado la carga.
            pytest.fail(f"TEST_DATABASE_URL definida pero inaccesible: {db_unavailable_reason}")
        pytest.skip(f"PostgreSQL no disponible: {db_unavailable_reason}")
    connection = _connect()

    schema = f"test_{uuid.uuid4().hex[:12]}"
    with connection, connection.cursor() as cur:
        cur.execute(f"CREATE SCHEMA {schema}")
        cur.execute(f"SET search_path TO {schema}")
        cur.execute(SCHEMA_SQL)

    yield connection

    connection.rollback()
    with connection, connection.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")
    connection.close()


def _count(conn, table: str) -> int:
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        return cur.fetchone()[0]


def test_load_inserts_locations_and_readings(conn):
    result = load_records(conn, [_record(CENTRO), _record(TLALPAN)], LOCATIONS)

    assert (result.inserted, result.skipped) == (2, 0)
    assert _count(conn, "locations") == 2
    assert _count(conn, "weather_readings") == 2


def test_load_is_idempotent(conn):
    records = [_record(CENTRO), _record(TLALPAN)]

    load_records(conn, records, LOCATIONS)
    second = load_records(conn, records, LOCATIONS)

    assert (second.inserted, second.skipped) == (0, 2)
    assert _count(conn, "weather_readings") == 2


def test_new_measurement_for_same_location_is_inserted(conn):
    load_records(conn, [_record(CENTRO)], LOCATIONS)
    later = datetime(2026, 11, 21, 23, 33, 52, tzinfo=UTC)

    result = load_records(conn, [_record(CENTRO, recorded_at=later)], LOCATIONS)

    assert result.inserted == 1
    assert _count(conn, "weather_readings") == 2


def test_upsert_locations_returns_same_ids_on_rerun(conn):
    first = upsert_locations(conn, LOCATIONS)
    second = upsert_locations(conn, LOCATIONS)

    assert first == second
    assert set(first) == {(CENTRO.name, CENTRO.municipio), (TLALPAN.name, TLALPAN.municipio)}


def test_recorded_at_keeps_the_exact_utc_instant(conn):
    load_records(conn, [_record(CENTRO)], LOCATIONS)

    with conn.cursor() as cur:
        # Cambiar la zona horaria de la sesion no debe cambiar el instante
        # guardado: esa es la garantia de TIMESTAMPTZ.
        cur.execute("SET TIME ZONE 'America/Mexico_City'")
        cur.execute("SELECT recorded_at FROM weather_readings")
        stored = cur.fetchone()[0]

    assert stored == RECORDED_AT


def test_optional_fields_are_stored_as_null(conn):
    record = _record(CENTRO, humidity_pct=None, wind_speed_ms=None, weather_description=None)

    load_records(conn, [record], LOCATIONS)

    with conn.cursor() as cur:
        cur.execute("SELECT humidity_pct, wind_speed_ms, weather_description FROM weather_readings")
        assert cur.fetchone() == (None, None, None)


def test_failed_load_rolls_back_everything(conn):
    unknown = Location("Ciudad Inventada", "Ninguno", 0.0, 0.0)

    with pytest.raises(ValueError, match="Ubicacion desconocida"):
        load_records(conn, [_record(CENTRO), _record(unknown)], LOCATIONS)

    # Las ubicaciones se insertaron antes del error, pero en la misma
    # transaccion, asi que el ROLLBACK tambien las deshace.
    assert _count(conn, "locations") == 0
    assert _count(conn, "weather_readings") == 0


def test_load_with_no_records_only_registers_locations(conn):
    result = load_records(conn, [], LOCATIONS)

    assert (result.inserted, result.skipped) == (0, 0)
    assert _count(conn, "locations") == 2


def test_ensure_schema_is_idempotent(conn):
    # El fixture ya aplico el esquema una vez; aplicarlo de nuevo (como hace
    # cada corrida) no debe fallar ni borrar datos.
    load_records(conn, [_record(CENTRO)], LOCATIONS)

    ensure_schema(conn)
    ensure_schema(conn)

    assert _count(conn, "weather_readings") == 1


def test_record_run_is_saved_even_after_a_failed_load(conn):
    unknown = Location("Ciudad Inventada", "Ninguno", 0.0, 0.0)
    with pytest.raises(ValueError):
        load_records(conn, [_record(unknown)], LOCATIONS)

    record_run(
        conn,
        RunRecord(
            started_at=RECORDED_AT,
            finished_at=RECORDED_AT,
            status="failed",
            triggered_by="local",
            locations_expected=5,
            extracted=1,
            transformed=1,
            inserted=0,
            skipped=0,
            error_message="Carga: ValueError",
        ),
    )

    with conn.cursor() as cur:
        cur.execute("SELECT status, error_message FROM pipeline_runs")
        assert cur.fetchall() == [("failed", "Carga: ValueError")]


def test_pipeline_runs_rejects_unknown_status(conn):
    bad = RunRecord(RECORDED_AT, RECORDED_AT, "kinda-ok", "local", 5, 5, 5, 5, 0)

    with pytest.raises(psycopg2.errors.CheckViolation):
        record_run(conn, bad)
