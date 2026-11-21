"""
Configuracion compartida para pytest.

Dos cosas importantes pasan aqui:

1. Variables de entorno dummy: src/config.py valida variables obligatorias
   al importarse (fail fast). Eso es bueno para produccion, pero significa
   que cualquier prueba que importe algo de src/ fallaria sin un .env real.
   Por eso se definen valores de prueba ANTES de que pytest importe los
   modulos de test (conftest.py siempre se carga primero).

2. time.sleep "apagado": extract.py espera entre reintentos con
   time.sleep(). En produccion eso es correcto, pero en pruebas solo
   hace que la suite tarde segundos de mas sin ganar nada. Se reemplaza
   por una funcion que no hace nada.
"""

import os
import time

import pytest

os.environ.setdefault("OPENWEATHER_API_KEY", "test-key")
os.environ.setdefault("POSTGRES_DB", "test_db")
os.environ.setdefault("POSTGRES_USER", "test_user")
os.environ.setdefault("POSTGRES_PASSWORD", "test_password")


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
