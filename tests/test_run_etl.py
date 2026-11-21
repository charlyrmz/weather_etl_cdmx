"""
Pruebas del orquestador. La extraccion y la carga se reemplazan por
versiones falsas (no hay red ni base de datos), pero la transformacion es
la real: asi se prueba que las tres piezas encajan, no solo que el
orquestador llama funciones en orden.

Lo que mas importa aqui son los codigos de salida, porque son el contrato
con quien programe el pipeline (cron, GitHub Actions, etc.).
"""

import pytest

import run_etl
from src.load import LoadResult
from src.locations import LOCATIONS


def _payload(dt: int = 1700000000) -> dict:
    return {
        "weather": [{"main": "Clear", "description": "clear sky"}],
        "main": {"temp": 296.15, "feels_like": 295.15, "humidity": 35, "pressure": 1013},
        "wind": {"speed": 2.1},
        "dt": dt,
    }


def _extracted(locations=LOCATIONS, payload_fn=_payload):
    return [{"location": loc, "raw_payload": payload_fn()} for loc in locations]


@pytest.fixture
def fake_load(monkeypatch):
    """Sustituye load() y guarda con que registros se llamo."""
    calls = []

    def _load(records):
        calls.append(records)
        return LoadResult(inserted=len(records), skipped=0)

    monkeypatch.setattr(run_etl, "load", _load)
    return calls


def test_full_run_returns_ok_and_loads_every_location(monkeypatch, fake_load):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())

    assert run_etl.run() == run_etl.EXIT_OK
    assert len(fake_load) == 1
    assert len(fake_load[0]) == len(LOCATIONS)


def test_nothing_extracted_fails_without_touching_db(monkeypatch, fake_load):
    monkeypatch.setattr(run_etl, "extract_all", lambda: [])

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert fake_load == []


def test_missing_location_is_partial_but_still_loads(monkeypatch, fake_load):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted(LOCATIONS[:3]))

    assert run_etl.run() == run_etl.EXIT_PARTIAL
    assert len(fake_load[0]) == 3


def test_record_discarded_by_transform_counts_as_partial(monkeypatch, fake_load):
    extracted = _extracted()
    extracted[0]["raw_payload"].pop("dt")  # transform lo descarta por no tener timestamp
    monkeypatch.setattr(run_etl, "extract_all", lambda: extracted)

    assert run_etl.run() == run_etl.EXIT_PARTIAL
    assert len(fake_load[0]) == len(LOCATIONS) - 1


def test_all_records_discarded_fails_without_touching_db(monkeypatch, fake_load):
    monkeypatch.setattr(
        run_etl, "extract_all", lambda: _extracted(payload_fn=lambda: {"main": {}})
    )

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert fake_load == []


def test_load_error_returns_failure(monkeypatch):
    def _broken_load(_records):
        raise RuntimeError("la base se cayo")

    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setattr(run_etl, "load", _broken_load)

    assert run_etl.run() == run_etl.EXIT_FAILURE


def test_dry_run_never_calls_load(monkeypatch, fake_load):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())

    assert run_etl.main(["--dry-run"]) == run_etl.EXIT_OK
    assert fake_load == []
