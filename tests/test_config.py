"""
Pruebas de src/config.py: como se arma la conexion a la base segun las
variables de entorno disponibles.
"""

import pytest

from src.config import load_settings

POSTGRES_VARS = [
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
]


@pytest.fixture
def clean_db_env(monkeypatch):
    """Quita toda variable de base de datos, para que cada prueba ponga solo
    las que necesita (el .env real o conftest.py podrian haber puesto otras)."""
    for var in POSTGRES_VARS + ["DATABASE_URL"]:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_database_url_wins_over_postgres_vars(clean_db_env):
    url = "postgresql://u:p@ep-ejemplo.neon.tech/weather?sslmode=require"
    clean_db_env.setenv("DATABASE_URL", url)
    clean_db_env.setenv("POSTGRES_DB", "otra_base")

    assert load_settings().database_dsn == url


def test_postgres_vars_build_a_keyword_dsn(clean_db_env):
    clean_db_env.setenv("POSTGRES_PORT", "5433")
    clean_db_env.setenv("POSTGRES_DB", "weather_cdmx")
    clean_db_env.setenv("POSTGRES_USER", "weather_user")
    clean_db_env.setenv("POSTGRES_PASSWORD", "con espacio y 'comilla'")

    dsn = load_settings().database_dsn

    assert "port=5433" in dsn
    assert "dbname=weather_cdmx" in dsn
    assert "host=localhost" in dsn
    # make_dsn debe escapar la contrasena para que libpq la lea completa.
    assert r"password='con espacio y \'comilla\''" in dsn


def test_missing_database_config_fails_fast(clean_db_env):
    with pytest.raises(EnvironmentError, match="POSTGRES_DB"):
        load_settings()


def test_secrets_are_hidden_from_repr(clean_db_env):
    clean_db_env.setenv("DATABASE_URL", "postgresql://u:supersecreta@host/db")

    loaded = load_settings()
    text = repr(loaded)

    assert "supersecreta" not in text
    assert loaded.openweather_api_key not in text
