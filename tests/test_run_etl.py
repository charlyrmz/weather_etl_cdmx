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
from src.extract import ExtractionResult
from src.load import LoadResult
from src.locations import LOCATIONS


def _payload(dt: int = 1700000000) -> dict:
    return {
        "weather": [{"main": "Clear", "description": "clear sky"}],
        "main": {"temp": 296.15, "feels_like": 295.15, "humidity": 35, "pressure": 1013},
        "wind": {"speed": 2.1},
        "dt": dt,
    }


def _extracted(locations=LOCATIONS, payload_fn=_payload, failures=None):
    return ExtractionResult(
        extracted=[{"location": loc, "raw_payload": payload_fn()} for loc in locations],
        failures=failures or [],
    )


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
    monkeypatch.delenv("ETL_TRIGGER", raising=False)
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


def test_triggered_by_prefers_etl_trigger(monkeypatch, db):
    # En Cloud Run no existe GITHUB_EVENT_NAME, pero si ambas estan
    # definidas, ETL_TRIGGER (la variable propia del pipeline) gana.
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("ETL_TRIGGER", "cloud_scheduler")

    run_etl.run()

    assert db["runs"][0].triggered_by == "cloud_scheduler"


def test_empty_etl_trigger_falls_back(monkeypatch, db):
    # Una variable definida pero vacia no informa nada: se ignora.
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setenv("ETL_TRIGGER", "")

    run_etl.run()

    assert db["runs"][0].triggered_by == "local"


def test_nothing_extracted_fails_and_is_recorded(monkeypatch, db):
    monkeypatch.setattr(
        run_etl, "extract_all", lambda: _extracted([], failures=["Centro Historico: 401"])
    )

    assert run_etl.run() == run_etl.EXIT_FAILURE

    assert db["loads"] == []
    (run,) = db["runs"]
    assert run.status == "failed"
    assert "ninguna ubicacion" in run.error_message
    assert "Centro Historico: 401" in run.error_message


def test_missing_location_is_partial_but_still_loads(monkeypatch, db):
    monkeypatch.setattr(
        run_etl,
        "extract_all",
        lambda: _extracted(LOCATIONS[:3], failures=["Ecatepec Centro: 500", "Naucalpan: 500"]),
    )

    assert run_etl.run() == run_etl.EXIT_PARTIAL

    assert len(db["loads"][0]) == 3
    run = db["runs"][0]
    assert run.status == "partial"
    # La causa queda en la bitacora, no solo en el log.
    assert "Ecatepec Centro: 500" in run.error_message


def test_record_discarded_by_transform_counts_as_partial(monkeypatch, db):
    extracted = _extracted()
    extracted.extracted[0]["raw_payload"].pop("dt")  # transform lo descarta por no tener timestamp
    monkeypatch.setattr(run_etl, "extract_all", lambda: extracted)

    assert run_etl.run() == run_etl.EXIT_PARTIAL

    run = db["runs"][0]
    assert (run.extracted, run.transformed) == (5, 4)
    assert "1 descartadas" in run.error_message


def test_all_records_discarded_fails_without_loading(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted(payload_fn=lambda: {"main": {}}))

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


def test_unexpected_error_is_still_recorded(monkeypatch, db):
    def _boom():
        raise TypeError("dt llego como texto")

    monkeypatch.setattr(run_etl, "extract_all", _boom)

    assert run_etl.run() == run_etl.EXIT_FAILURE

    (run,) = db["runs"]
    assert run.status == "failed"
    assert "TypeError" in run.error_message
    assert db["conn"].closed


def test_schema_error_closes_the_connection(monkeypatch, db):
    def _broken_schema(_conn):
        raise RuntimeError("permiso denegado")

    monkeypatch.setattr(run_etl, "ensure_schema", _broken_schema)
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert db["conn"].closed


def test_connection_error_never_logs_its_message(monkeypatch, db, caplog):
    # Mensaje real de libpq ante un DSN con un espacio sin codificar: copia
    # la contrasena tal cual. Ese mensaje no debe llegar al log.
    def _bad_dsn():
        raise ValueError('invalid dsn: unexpected spaces found in "SECRET PW"')

    monkeypatch.setattr(run_etl, "get_connection", _bad_dsn)

    assert run_etl.run() == run_etl.EXIT_FAILURE
    assert "SECRET PW" not in caplog.text
    assert "ValueError" in caplog.text


def test_load_error_message_is_redacted(monkeypatch, db, caplog):
    def _leaky_load(_conn, _records):
        raise RuntimeError("fallo con postgresql://u:supersecreta@host/db")

    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setattr(run_etl, "load_records", _leaky_load)

    run_etl.run()

    assert "supersecreta" not in caplog.text
    assert "supersecreta" not in db["runs"][0].error_message
