"""
Pruebas para src/extract.py.

Se usa requests_mock para simular respuestas de la API sin hacer llamadas
de red reales. Asi las pruebas corren rapido, no dependen de tu API key
real ni de tu conexion a internet, y son deterministas.
"""

import pytest
import requests

import src.extract as extract_module
from src.config import settings
from src.extract import BASE_URL, fetch_current_weather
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

    result = extract_module.extract_all()

    # La primera ubicacion falla (401) y se registra el error, pero no
    # detiene la extraccion de la segunda.
    assert len(result.extracted) == 1
    assert result.extracted[0]["location"] == SAMPLE_LOCATION
    assert result.extracted[0]["raw_payload"]["main"]["temp"] == 22.5
    # Y la falla se devuelve con su causa, para guardarla en la bitacora.
    assert len(result.failures) == 1
    assert result.failures[0].startswith("Centro Historico:")
    assert "401" in result.failures[0]


# La key real de esta sesion de pruebas (la de conftest.py o la de tu
# terminal, si ya tienes OPENWEATHER_API_KEY definida). Buscar esta y no una
# cadena fija evita que la prueba pase sin probar nada.
API_KEY = settings.openweather_api_key


def test_network_error_never_leaks_api_key(requests_mock, caplog):
    # requests incluye la URL completa en sus mensajes de error, y la URL
    # lleva ?appid=<key>. Este es el formato real del mensaje que produce
    # una conexion rechazada.
    leaky_message = (
        "HTTPSConnectionPool(host='api.openweathermap.org', port=443): Max retries "
        f"exceeded with url: /data/2.5/weather?lat=19.4326&lon=-99.1332&appid={API_KEY}"
    )
    requests_mock.get(BASE_URL, exc=requests.exceptions.ConnectionError(leaky_message))

    with pytest.raises(RuntimeError) as exc_info:
        fetch_current_weather(SAMPLE_LOCATION)

    assert API_KEY not in caplog.text
    assert API_KEY not in str(exc_info.value)
    assert "appid=***" in str(exc_info.value)


def test_server_error_body_never_leaks_api_key(requests_mock):
    # Algunos proveedores repiten la URL de la peticion en el cuerpo del 5xx.
    requests_mock.get(BASE_URL, status_code=502, text=f"Bad gateway for ?appid={API_KEY}")

    with pytest.raises(RuntimeError) as exc_info:
        fetch_current_weather(SAMPLE_LOCATION)

    assert API_KEY not in str(exc_info.value)
    assert "502" in str(exc_info.value)


def test_non_json_200_is_retried_and_then_fails_cleanly(requests_mock):
    # Un proxy o CDN intermedio puede responder 200 con una pagina HTML.
    requests_mock.get(BASE_URL, status_code=200, text="<html>Mantenimiento</html>")

    with pytest.raises(RuntimeError, match="no es un objeto JSON"):
        fetch_current_weather(SAMPLE_LOCATION)

    assert requests_mock.call_count == 3


def test_exhausted_429_reports_the_rate_limit(requests_mock):
    requests_mock.get(BASE_URL, status_code=429)

    with pytest.raises(RuntimeError, match="429"):
        fetch_current_weather(SAMPLE_LOCATION)


def test_no_sleep_after_the_last_attempt(requests_mock, monkeypatch):
    sleeps = []
    monkeypatch.setattr(extract_module.time, "sleep", sleeps.append)
    requests_mock.get(BASE_URL, status_code=500)

    with pytest.raises(RuntimeError):
        fetch_current_weather(SAMPLE_LOCATION)

    # 3 intentos, 2 esperas (2 s y 4 s): despues del ultimo ya no se espera.
    assert sleeps == [2, 4]
