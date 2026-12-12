"""
Extraccion de datos crudos de clima desde la API de OpenWeatherMap.

Se usa el endpoint clasico "current weather" (/data/2.5/weather), que en el
plan gratuito permite hasta 60 llamadas por minuto, mas que suficiente para
5 ubicaciones. Esta etapa NO transforma nada: solo trae el JSON crudo tal
cual lo entrega la API. Eso permite probar transform.py con datos de
ejemplo sin depender de la API real cada vez.
"""

import logging
import re
import time
from typing import Any

import requests

from src.config import settings
from src.locations import LOCATIONS, Location

logger = logging.getLogger(__name__)

BASE_URL = "https://api.openweathermap.org/data/2.5/weather"
REQUEST_TIMEOUT_SECONDS = 10
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2

# requests incluye la URL completa (con ?appid=<key>) en sus mensajes de
# error. Todo texto de error que vaya a un log o a una excepcion pasa
# primero por _redact, para que la key nunca quede escrita en ningun lado.
_API_KEY_PATTERN = re.compile(r"(appid=)[^&\s'\"]+")


def _redact(text: str) -> str:
    return _API_KEY_PATTERN.sub(r"\1***", text)


def fetch_current_weather(location: Location) -> dict[str, Any]:
    """Llama a la API para una ubicacion.

    Reintenta ante errores transitorios (timeouts, 429, 5xx). Falla de
    inmediato ante errores de configuracion (401, 404), porque reintentar
    no los va a arreglar y solo desperdicia llamadas.
    """
    params = {
        "lat": location.latitude,
        "lon": location.longitude,
        "appid": settings.openweather_api_key,
        # Sin "units": la API regresa Kelvin por defecto. La conversion a
        # Celsius se hace a proposito en transform.py, no aqui, para
        # practicar esa transformacion en vez de dejarsela a la API.
    }

    last_error: str | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(BASE_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
        except requests.exceptions.RequestException as exc:
            last_error = _redact(f"{type(exc).__name__}: {exc}")
            logger.warning(
                "Intento %s/%s fallo para %s: %s", attempt, MAX_RETRIES, location.name, last_error
            )
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
            continue

        if response.status_code == 200:
            return response.json()

        if response.status_code == 401:
            raise RuntimeError(
                "OpenWeatherMap respondio 401 (API key invalida o todavia no activa). "
                "Si acabas de crear la key, espera unos minutos antes de reintentar."
            )

        if response.status_code == 404:
            raise RuntimeError(
                f"OpenWeatherMap no encontro datos para {location.name} "
                f"({location.latitude}, {location.longitude})."
            )

        if response.status_code == 429:
            logger.warning(
                "Limite de tasa alcanzado (429) en intento %s/%s para %s",
                attempt,
                MAX_RETRIES,
                location.name,
            )
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
            continue

        # Otros codigos, casi siempre 5xx del lado del proveedor: reintentar
        last_error = _redact(f"OpenWeatherMap respondio {response.status_code}: {response.text}")
        time.sleep(RETRY_BACKOFF_SECONDS * attempt)

    # "from None" a proposito: encadenar la excepcion original de requests
    # haria que un traceback imprimiera su mensaje completo, con la key.
    raise RuntimeError(
        f"No se pudo obtener clima para {location.name} tras {MAX_RETRIES} intentos. "
        f"Ultimo error: {last_error}"
    ) from None


def extract_all() -> list[dict[str, Any]]:
    """Extrae el clima actual de todas las ubicaciones configuradas.

    Devuelve una lista de diccionarios `{"location": Location, "raw_payload": dict}`.
    Se guarda la ubicacion junto con su payload (en vez de solo el payload)
    para que transform.py no tenga que adivinar a que ubicacion pertenece
    cada respuesta comparando coordenadas flotantes.

    Si una ubicacion falla, se registra el error y se sigue con las demas:
    una ubicacion caida no debe tirar todo el pipeline.
    """
    extracted: list[dict[str, Any]] = []
    for location in LOCATIONS:
        try:
            payload = fetch_current_weather(location)
            extracted.append({"location": location, "raw_payload": payload})
            logger.info("Extraido clima de %s", location.name)
        except RuntimeError as exc:
            logger.error("No se pudo extraer clima de %s: %s", location.name, exc)
    return extracted


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    results = extract_all()
    print(f"Se extrajeron {len(results)} de {len(LOCATIONS)} ubicaciones.")
