"""Pruebas de src/redaction.py: que ningun formato conocido de secreto pase."""

from src.config import settings
from src.redaction import redact


def test_redacts_the_configured_api_key_anywhere():
    text = f"algo fallo con la key {settings.openweather_api_key} en medio"

    assert settings.openweather_api_key not in redact(text)


def test_redacts_appid_query_parameter():
    assert redact("/weather?lat=1&appid=abc123&lon=2") == "/weather?lat=1&appid=***&lon=2"


def test_redacts_credentials_inside_urls():
    text = "no conecta a postgresql://weather:supersecreta@db.ejemplo.invalid/db?sslmode=require"

    result = redact(text)

    assert "supersecreta" not in result
    assert "weather:" not in result
    assert "postgresql://***@db.ejemplo.invalid/db" in result


def test_redacts_libpq_keyword_passwords():
    assert "s3creta" not in redact("host=localhost password=s3creta dbname=x")
    assert "con espacio" not in redact("host=localhost password='con espacio' dbname=x")


def test_leaves_normal_text_alone():
    text = "OpenWeatherMap respondio 500: Internal Server Error"

    assert redact(text) == text
