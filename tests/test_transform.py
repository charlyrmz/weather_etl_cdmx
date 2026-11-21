"""
Pruebas para src/transform.py. Los valores de Kelvin y los resultados
esperados en Celsius se calcularon aparte (no usando la misma funcion que
se prueba), para que la prueba detecte de verdad un error en la formula
de conversion, no solo confirme que la funcion concuerda con si misma.
"""

from datetime import datetime, timezone

from src.locations import Location
from src.transform import WeatherRecord, transform_all, transform_one

LOCATION = Location(
    name="Centro Historico",
    municipio="Cuauhtemoc, CDMX",
    latitude=19.43260,
    longitude=-99.13320,
)

FULL_PAYLOAD = {
    "weather": [{"main": "Clear", "description": "clear sky"}],
    "main": {"temp": 296.15, "feels_like": 295.15, "humidity": 35, "pressure": 1013},
    "wind": {"speed": 2.1},
    "dt": 1700000000,
}


def test_transform_one_converts_kelvin_to_celsius():
    record = transform_one(LOCATION, FULL_PAYLOAD)

    assert record is not None
    assert record.temperature_c == 23.0
    assert record.feels_like_c == 22.0


def test_transform_one_parses_timestamp_as_utc():
    record = transform_one(LOCATION, FULL_PAYLOAD)

    assert record.recorded_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc)


def test_transform_one_keeps_location_and_normalizes_description():
    record = transform_one(LOCATION, FULL_PAYLOAD)

    assert record.location_name == "Centro Historico"
    assert record.municipio == "Cuauhtemoc, CDMX"
    assert record.weather_main == "Clear"
    assert record.weather_description == "Clear sky"


def test_transform_one_returns_none_when_temperature_missing():
    broken_payload = {"dt": 1700000000, "main": {}}

    record = transform_one(LOCATION, broken_payload)

    assert record is None


def test_transform_one_returns_none_when_timestamp_missing():
    broken_payload = {"main": {"temp": 296.15}}

    record = transform_one(LOCATION, broken_payload)

    assert record is None


def test_transform_one_allows_missing_optional_fields():
    minimal_payload = {"main": {"temp": 296.15}, "dt": 1700000000}

    record = transform_one(LOCATION, minimal_payload)

    assert record is not None
    assert record.feels_like_c is None
    assert record.humidity_pct is None
    assert record.pressure_hpa is None
    assert record.wind_speed_ms is None
    assert record.weather_main is None
    assert record.weather_description is None


def test_transform_all_skips_unconvertible_records():
    extracted = [
        {"location": LOCATION, "raw_payload": FULL_PAYLOAD},
        {"location": LOCATION, "raw_payload": {"main": {}, "dt": None}},
    ]

    records = transform_all(extracted)

    assert len(records) == 1
    assert isinstance(records[0], WeatherRecord)
