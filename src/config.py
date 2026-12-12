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
from dataclasses import dataclass, field

from dotenv import load_dotenv
from psycopg2.extensions import make_dsn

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
    # repr=False en los campos con secretos: si alguien hace print(settings)
    # o un traceback muestra el objeto, la key y la contrasena no aparecen.
    openweather_api_key: str = field(repr=False)
    # Cadena de conexion lista para psycopg2.connect(). Puede ser una URL
    # (postgresql://usuario:pass@host/db?sslmode=require) o el formato de
    # palabras clave de libpq (host=... dbname=...).
    database_dsn: str = field(repr=False)


def _build_database_dsn() -> str:
    """Hay dos formas de configurar la base, para dos entornos distintos:

    - DATABASE_URL: una sola variable, que es como la entregan los
      proveedores en la nube (Neon, Supabase, Heroku). Ahi viene incluido
      sslmode=require, obligatorio en esos servicios.
    - POSTGRES_*: variables sueltas, para el contenedor local de Docker
      Compose, que las necesita por separado para crear la base.

    Si DATABASE_URL existe, gana; si no, se arma la conexion con POSTGRES_*.
    """
    url = os.getenv("DATABASE_URL")
    if url:
        return url
    # make_dsn escapa correctamente valores con espacios o comillas (por
    # ejemplo, una contrasena), algo que un f-string no haria.
    return make_dsn(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=_get_required("POSTGRES_DB"),
        user=_get_required("POSTGRES_USER"),
        password=_get_required("POSTGRES_PASSWORD"),
    )


def load_settings() -> Settings:
    """Construye Settings leyendo el entorno. Separada de la instancia
    global de abajo para que sea facil probarla con valores simulados."""
    return Settings(
        openweather_api_key=_get_required("OPENWEATHER_API_KEY"),
        database_dsn=_build_database_dsn(),
    )


settings = load_settings()
