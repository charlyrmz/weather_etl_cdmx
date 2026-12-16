"""
Prueba unitaria de get_connection (sin base de datos).

Va aparte de test_load.py porque ese archivo es de integracion contra un
PostgreSQL real; aqui solo importa con que argumentos se llama a psycopg2.
"""

from src import load
from src.config import Settings


def test_get_connection_sets_connect_timeout(monkeypatch):
    # Sin tiempo limite, una conexion colgada podria consumir los 5 minutos
    # del Cloud Run Job y la corrida no quedaria registrada en pipeline_runs.
    calls = []
    monkeypatch.setattr(load.psycopg2, "connect", lambda dsn, **kw: calls.append((dsn, kw)))
    cfg = Settings(openweather_api_key="k", database_dsn="postgresql://u:p@db.ejemplo.invalid/d")

    load.get_connection(cfg)

    assert calls == [("postgresql://u:p@db.ejemplo.invalid/d", {"connect_timeout": 10})]
