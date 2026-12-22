"""Pruebas de la exportacion, con una conexion falsa (sin base de datos)."""

import pytest

from analysis import export_data


class _FakeCursor:
    def __init__(self, log: list):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql):
        self.log.append(("execute", sql))

    def copy_expert(self, sql, file):
        self.log.append(("copy", sql))
        file.write("col_a,col_b\n1,2\n3,4\n")


class _FakeConnection:
    def __init__(self):
        self.log: list = []

    def set_session(self, **kwargs):
        self.log.append(("set_session", kwargs))

    def cursor(self):
        return _FakeCursor(self.log)


def test_get_database_url_requires_analysis_variable():
    env = {"DATABASE_URL": "postgresql://secreto@x/db"}

    with pytest.raises(SystemExit) as excinfo:
        export_data.get_database_url(env)

    message = str(excinfo.value)
    assert "ANALYSIS_DATABASE_URL" in message
    assert "secreto" not in message


def test_get_database_url_rejects_empty_value():
    with pytest.raises(SystemExit):
        export_data.get_database_url({"ANALYSIS_DATABASE_URL": ""})


def test_get_database_url_returns_value():
    env = {"ANALYSIS_DATABASE_URL": "postgresql://lectura@x/db"}

    assert export_data.get_database_url(env) == "postgresql://lectura@x/db"


def test_export_tables_uses_readonly_session_and_utc(tmp_path):
    conn = _FakeConnection()

    export_data.export_tables(conn, tmp_path)

    kind, options = conn.log[0]
    assert kind == "set_session"
    assert options["readonly"] is True
    first_copy = next(i for i, entry in enumerate(conn.log) if entry[0] == "copy")
    executes = [
        i for i, entry in enumerate(conn.log) if entry == ("execute", "SET TIME ZONE 'UTC'")
    ]
    assert executes and executes[0] < first_copy


def test_export_tables_reads_both_tables_from_one_snapshot(tmp_path):
    # Con READ COMMITTED (o autocommit) cada COPY ve una foto distinta: una
    # corrida que termine entre los dos saldria en runs.csv sin sus lecturas.
    conn = _FakeConnection()

    export_data.export_tables(conn, tmp_path)

    sessions = [options for kind, options in conn.log if kind == "set_session"]
    assert sessions == [
        {"isolation_level": "REPEATABLE READ", "readonly": True, "autocommit": False}
    ]


class _FailingConnection(_FakeConnection):
    """Se corta a la mitad del segundo COPY, como una caida de red."""

    def cursor(self):
        return _FailingCursor(self.log)


class _FailingCursor(_FakeCursor):
    def copy_expert(self, sql, file):
        super().copy_expert(sql, file)
        if sum(1 for kind, _ in self.log if kind == "copy") == 2:
            raise export_data.psycopg2.OperationalError("conexion cortada")


def test_export_tables_keeps_previous_files_if_a_copy_fails(tmp_path):
    for name in export_data.EXPORTS:
        (tmp_path / name).write_text("anterior", encoding="utf-8")

    with pytest.raises(export_data.psycopg2.OperationalError):
        export_data.export_tables(_FailingConnection(), tmp_path)

    # Ninguno cambia (ni el que si termino) y no quedan temporales.
    contents = {path.name: path.read_text(encoding="utf-8") for path in tmp_path.iterdir()}
    assert contents == {"readings.csv": "anterior", "runs.csv": "anterior"}


def test_export_tables_leaves_no_temporary_files(tmp_path):
    (tmp_path / "readings.csv").write_text("anterior", encoding="utf-8")

    export_data.export_tables(_FakeConnection(), tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["readings.csv", "runs.csv"]
    assert (tmp_path / "readings.csv").read_text(encoding="utf-8") == "col_a,col_b\n1,2\n3,4\n"


def test_export_tables_writes_both_files(tmp_path):
    counts = export_data.export_tables(_FakeConnection(), tmp_path)

    assert (tmp_path / "readings.csv").exists()
    assert (tmp_path / "runs.csv").exists()
    assert counts == {"readings.csv": 2, "runs.csv": 2}


def test_export_tables_wraps_queries_in_copy(tmp_path):
    conn = _FakeConnection()

    export_data.export_tables(conn, tmp_path)

    copies = [sql for kind, sql in conn.log if kind == "copy"]
    assert copies == [
        f"COPY ({export_data.READINGS_SQL}) TO STDOUT WITH CSV HEADER",
        f"COPY ({export_data.RUNS_SQL}) TO STDOUT WITH CSV HEADER",
    ]


def test_readings_sql_exports_utc_columns():
    assert "recorded_at AT TIME ZONE 'UTC' AS recorded_at_utc" in export_data.READINGS_SQL
    assert "ingested_at AT TIME ZONE 'UTC' AS ingested_at_utc" in export_data.READINGS_SQL


def test_runs_sql_excludes_error_message():
    assert "error_message" not in export_data.RUNS_SQL


def test_main_hides_connection_error_details(monkeypatch, capsys):
    # libpq copia fragmentos de la cadena de conexion en sus mensajes de error
    # (por ejemplo, un pedazo de la contrasena si la URL esta mal armada).
    def fake_connect(*args, **kwargs):
        raise export_data.psycopg2.OperationalError(
            'could not translate host name "secreto" to address'
        )

    monkeypatch.setenv("ANALYSIS_DATABASE_URL", "postgresql://lectura:secreto@x/db")
    monkeypatch.setattr(export_data, "load_dotenv", lambda: None)
    monkeypatch.setattr(export_data.psycopg2, "connect", fake_connect)

    with pytest.raises(SystemExit) as excinfo:
        export_data.main()

    message = str(excinfo.value)
    assert "OperationalError" in message
    assert "secreto" not in message
    assert "secreto" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("libpq_message", "expected_hint"),
    [
        ('FATAL:  password authentication failed for user "lectura"', "contrasena"),
        ('could not translate host name "secreto" to address', "host"),
        ('FATAL:  role "secreto" does not exist', "no existe"),
        ('FATAL:  database "secreto" does not exist', "no existe"),
        ("timeout expired", "respuesta"),
    ],
)
def test_connection_hint_names_cause_without_details(libpq_message, expected_hint):
    hint = export_data.connection_hint(export_data.psycopg2.OperationalError(libpq_message))

    assert expected_hint in hint
    assert "secreto" not in hint
    assert "lectura" not in hint


def test_connection_hint_unknown_error_is_generic():
    hint = export_data.connection_hint(export_data.psycopg2.OperationalError("algo raro: secreto"))

    assert "secreto" not in hint
    assert hint
