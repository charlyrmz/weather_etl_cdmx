"""
Configuracion centralizada del pipeline.

Lee variables de entorno desde un archivo .env (pensado para desarrollo local)
y las expone como un objeto Settings inmutable. Si falta una variable
obligatoria, el modulo falla de inmediato con un mensaje claro, en lugar de
fallar a medias durante la ejecucion del ETL (esto se llama "fail fast" y
evita que descubras un error de configuracion hasta el paso de carga,
cuando ya gastaste tiempo y llamadas a la API).
"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _get_required(var_name: str) -> str:
    value = os.getenv(var_name)
    if not value:
        raise EnvironmentError(
            f"Falta la variable de entorno '{var_name}'. "
            "Revisa tu archivo .env (puedes basarte en .env.example)."
        )
    return value


@dataclass(frozen=True)
class Settings:
    openweather_api_key: str
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str


def load_settings() -> Settings:
    """Construye Settings leyendo el entorno. Separada de la instancia
    global de abajo para que sea facil probarla con valores simulados."""
    return Settings(
        openweather_api_key=_get_required("OPENWEATHER_API_KEY"),
        postgres_host=os.getenv("POSTGRES_HOST", "localhost"),
        postgres_port=int(os.getenv("POSTGRES_PORT", "5432")),
        postgres_db=_get_required("POSTGRES_DB"),
        postgres_user=_get_required("POSTGRES_USER"),
        postgres_password=_get_required("POSTGRES_PASSWORD"),
    )


settings = load_settings()
