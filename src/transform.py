"""
Transformacion de los payloads crudos de OpenWeatherMap a registros listos
para cargar en PostgreSQL.

Nota de diseno: a proposito NO se le pide a la API que convierta unidades
(extract.py ya no usa el parametro `units`). La API entrega la temperatura
en Kelvin por defecto, y aqui se convierte a Celsius a mano. Es mas codigo
del que haria falta en un proyecto real (la API ya hace la conversion si
se lo pides), pero el ejercicio original pide practicar justo esta
transformacion, asi que se hace explicita en vez de dejarsela a la API.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from src.locations import Location

logger = logging.getLogger(__name__)

KELVIN_TO_CELSIUS_OFFSET = 273.15


@dataclass(frozen=True)
class WeatherRecord:
    location_name: str
    municipio: str
    recorded_at: datetime
    temperature_c: Optional[float]
    feels_like_c: Optional[float]
    humidity_pct: Optional[int]
    pressure_hpa: Optional[int]
    wind_speed_ms: Optional[float]
    weather_main: Optional[str]
    weather_description: Optional[str]


def _kelvin_to_celsius(kelvin: float) -> float:
    return round(kelvin - KELVIN_TO_CELSIUS_OFFSET, 2)


def _safe_get(payload: dict, *keys: str, default: Any = None) -> Any:
    """Recorre un dict anidado paso a paso; regresa default si falta
    cualquier nivel. Evita encadenar .get().get().get(), que truena con
    un AttributeError si algun nivel intermedio no existe."""
    current: Any = payload
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def transform_one(location: Location, raw_payload: dict[str, Any]) -> Optional[WeatherRecord]:
    """Convierte un payload crudo en un WeatherRecord limpio.

    Regresa None (en vez de lanzar una excepcion) si falta el dato minimo
    indispensable: temperatura o marca de tiempo. Sin esos dos, el
    registro no aporta nada util. En cambio, si falta algo opcional como
    la humedad, el registro se guarda con ese campo en NULL, no se
    descarta todo el dato por un campo secundario.
    """
    raw_temp_k = _safe_get(raw_payload, "main", "temp")
    raw_dt = raw_payload.get("dt")

    if raw_temp_k is None or raw_dt is None:
        logger.warning(
            "Payload de %s sin temperatura o timestamp, se descarta: %s",
            location.name, raw_payload,
        )
        return None

    raw_feels_like_k = _safe_get(raw_payload, "main", "feels_like")
    weather_list = raw_payload.get("weather") or []
    first_weather = weather_list[0] if weather_list else {}
    weather_description = first_weather.get("description")

    return WeatherRecord(
        location_name=location.name,
        municipio=location.municipio,
        recorded_at=datetime.fromtimestamp(raw_dt, tz=timezone.utc),
        temperature_c=_kelvin_to_celsius(raw_temp_k),
        feels_like_c=_kelvin_to_celsius(raw_feels_like_k) if raw_feels_like_k is not None else None,
        humidity_pct=_safe_get(raw_payload, "main", "humidity"),
        pressure_hpa=_safe_get(raw_payload, "main", "pressure"),
        wind_speed_ms=_safe_get(raw_payload, "wind", "speed"),
        weather_main=first_weather.get("main"),
        weather_description=weather_description.capitalize() if weather_description else None,
    )


def transform_all(extracted: list[dict[str, Any]]) -> list[WeatherRecord]:
    """Aplica transform_one a cada elemento extraido y descarta en
    silencio (con su log de advertencia) los que no se pudieron
    transformar, en vez de tirar todo el lote por un dato incompleto."""
    records: list[WeatherRecord] = []
    for item in extracted:
        record = transform_one(item["location"], item["raw_payload"])
        if record is not None:
            records.append(record)
    return records


if __name__ == "__main__":
    from src.extract import extract_all

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    clean_records = transform_all(extract_all())
    for r in clean_records:
        print(r)
