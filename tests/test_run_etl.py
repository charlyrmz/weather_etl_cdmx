"""
Pruebas del orquestador. La extraccion y todo lo que toca la base se
reemplazan por versiones falsas (sin red ni base de datos), pero la
transformacion es la real: asi se prueba que las piezas encajan, no solo
que el orquestador llama funciones en orden.

Lo que mas importa aqui son los codigos de salida y la bitacora
(pipeline_runs), porque son el contrato con quien programe el pipeline.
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


class FakeConnection:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def db(monkeypatch):
    """Sustituye todo lo que toca la base y guarda lo que se le pidio."""
    state = {"conn": FakeConnection(), "loads": [], "runs": [], "schema_applied": 0}

    def _ensure_schema(_conn):
        state["schema_applied"] += 1

    def _load_records(_conn, records):
        state["loads"].append(records)
        return LoadResult(inserted=len(records), skipped=0)

    monkeypatch.setattr(run_etl, "get_connection", lambda: state["conn"])
    monkeypatch.setattr(run_etl, "ensure_schema", _ensure_schema)
    monkeypatch.setattr(run_etl, "load_records", _load_records)
    monkeypatch.setattr(run_etl, "record_run", lambda _conn, run: state["runs"].append(run))
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    return state


def test_full_run_returns_ok_and_records_the_run(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())

    assert run_etl.run() == run_etl.EXIT_OK

    assert db["schema_applied"] == 1
    assert len(db["loads"][0]) == len(LOCATIONS)
    (run,) = db["runs"]
    assert run.status == "ok"
    assert run.triggered_by == "local"
    assert (run.extracted, run.transformed, run.inserted) == (5, 5, 5)
    assert run.error_message is None
    assert db["conn"].closed


def test_triggered_by_comes_from_github_actions(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")

    run_etl.run()

    assert db["runs"][0].triggered_by == "schedule"


def test_nothing_extracted_fails_and_is_recorded(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: [])

    assert run_etl.run() == run_etl.EXIT_FAILURE

    assert db["loads"] == []
    (run,) = db["runs"]
    assert run.status == "failed"
    assert "ninguna ubicacion" in run.error_message


def test_missing_location_is_partial_but_still_loads(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted(LOCATIONS[:3]))

    assert run_etl.run() == run_etl.EXIT_PARTIAL

    assert len(db["loads"][0]) == 3
    assert db["runs"][0].status == "partial"


def test_record_discarded_by_transform_counts_as_partial(monkeypatch, db):
    extracted = _extracted()
    extracted[0]["raw_payload"].pop("dt")  # transform lo descarta por no tener timestamp
    monkeypatch.setattr(run_etl, "extract_all", lambda: extracted)

    assert run_etl.run() == run_etl.EXIT_PARTIAL

    run = db["runs"][0]
    assert (run.extracted, run.transformed) == (5, 4)


def test_all_records_discarded_fails_without_loading(monkeypatch, db):
    monkeypatch.setattr(
        run_etl, "extract_all", lambda: _extracted(payload_fn=lambda: {"main": {}})
    )

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert db["loads"] == []
    assert db["runs"][0].status == "failed"


def test_load_error_fails_and_is_still_recorded(monkeypatch, db):
    def _broken_load(_conn, _records):
        raise RuntimeError("la base se cayo")

    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setattr(run_etl, "load_records", _broken_load)

    assert run_etl.run() == run_etl.EXIT_FAILURE

    (run,) = db["runs"]
    assert run.status == "failed"
    assert "la base se cayo" in run.error_message


def test_unreachable_db_fails_before_calling_the_api(monkeypatch, db):
    def _no_db():
        raise OSError("connection refused")

    calls = []
    monkeypatch.setattr(run_etl, "get_connection", _no_db)
    monkeypatch.setattr(run_etl, "extract_all", lambda: calls.append(1) or _extracted())

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert calls == []


def test_failing_to_record_the_run_is_a_failure(monkeypatch, db):
    def _broken_record(_conn, _run):
        raise RuntimeError("pipeline_runs no existe")

    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setattr(run_etl, "record_run", _broken_record)

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert db["conn"].closed


def test_dry_run_never_touches_the_db(monkeypatch, db):
    def _no_db():
        raise AssertionError("dry-run no debe conectarse a la base")

    monkeypatch.setattr(run_etl, "get_connection", _no_db)
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())

    assert run_etl.main(["--dry-run"]) == run_etl.EXIT_OK
    assert db["loads"] == []
    assert db["runs"] == []
