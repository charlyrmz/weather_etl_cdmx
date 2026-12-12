"""
Pruebas para src/extract.py.

Se usa requests_mock para simular respuestas de la API sin hacer llamadas
de red reales. Asi las pruebas corren rapido, no dependen de tu API key
real ni de tu conexion a internet, y son deterministas.
"""

import pytest
import requests

import src.extract as extract_module
from src.extract import BASE_URL, extract_all, fetch_current_weather
from src.locations import Location

SAMPLE_LOCATION = Location(
    name="Centro Historico",
    municipio="Cuauhtemoc, CDMX",
    latitude=19.43260,
    longitude=-99.13320,
)

SAMPLE_PAYLOAD = {
    "coord": {"lon": -99.133, "lat": 19.4326},
    "weather": [{"main": "Clear", "description": "cielo despejado"}],
    "main": {"temp": 22.5, "feels_like": 21.8, "humidity": 35, "pressure": 1013},
    "wind": {"speed": 2.1},
    "dt": 1719500000,
}


def test_fetch_current_weather_success(requests_mock):
    requests_mock.get(BASE_URL, json=SAMPLE_PAYLOAD, status_code=200)

    result = fetch_current_weather(SAMPLE_LOCATION)

    assert result["main"]["temp"] == 22.5


def test_fetch_current_weather_401_no_retry(requests_mock):
    requests_mock.get(BASE_URL, status_code=401)

    with pytest.raises(RuntimeError, match="401"):
        fetch_current_weather(SAMPLE_LOCATION)

    # 401 es un error de configuracion (key invalida): no debe reintentar.
    assert requests_mock.call_count == 1


def test_fetch_current_weather_retries_on_429(requests_mock):
    requests_mock.get(
        BASE_URL,
        [
            {"status_code": 429},
            {"status_code": 429},
            {"json": SAMPLE_PAYLOAD, "status_code": 200},
        ],
    )

    result = fetch_current_weather(SAMPLE_LOCATION)

    assert result["main"]["temp"] == 22.5
    assert requests_mock.call_count == 3


def test_fetch_current_weather_gives_up_after_max_retries(requests_mock):
    requests_mock.get(BASE_URL, status_code=500)

    with pytest.raises(RuntimeError, match="3 intentos"):
        fetch_current_weather(SAMPLE_LOCATION)

    assert requests_mock.call_count == 3


def test_extract_all_continues_after_one_failure(requests_mock, monkeypatch):
    monkeypatch.setattr(extract_module, "LOCATIONS", [SAMPLE_LOCATION, SAMPLE_LOCATION])

    requests_mock.get(
        BASE_URL,
        [
            {"status_code": 401},
            {"json": SAMPLE_PAYLOAD, "status_code": 200},
        ],
    )

    results = extract_module.extract_all()

    # La primera ubicacion falla (401) y se registra el error, pero no
    # detiene la extraccion de la segunda.
    assert len(results) == 1
    assert results[0]["location"] == SAMPLE_LOCATION
    assert results[0]["raw_payload"]["main"]["temp"] == 22.5


def test_network_error_never_leaks_api_key(requests_mock, caplog):
    # requests incluye la URL completa en sus mensajes de error, y la URL
    # lleva ?appid=<key>. Este es el mensaje real que produce una conexion
    # rechazada (copiado de una prueba manual, con una key falsa).
    leaky_message = (
        "HTTPSConnectionPool(host='api.openweathermap.org', port=443): Max retries "
        "exceeded with url: /data/2.5/weather?lat=19.4326&lon=-99.1332&appid=test-key"
    )
    requests_mock.get(BASE_URL, exc=requests.exceptions.ConnectionError(leaky_message))

    with pytest.raises(RuntimeError) as exc_info:
        fetch_current_weather(SAMPLE_LOCATION)

    error = exc_info.value
    assert "test-key" not in caplog.text
    assert "test-key" not in str(error)
    # La excepcion original (que si trae la key) no debe quedar encadenada:
    # un traceback la imprimiria completa.
    assert error.__cause__ is None
    assert error.__suppress_context__
