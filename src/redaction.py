"""
Limpieza de secretos en textos de error antes de escribirlos en un log o
en la base.

El repositorio es publico y los logs de GitHub Actions tambien. GitHub
enmascara el valor de un secret solo cuando aparece completo y exacto; un
pedazo (por ejemplo, la contrasena dentro de un mensaje de error de libpq)
se veria tal cual. Por eso todo texto de error pasa por aqui.

Ojo: esto es una red de seguridad, no una garantia. Hay mensajes que
copian fragmentos arbitrarios de la cadena de conexion (por ejemplo, un
DSN mal escrito); para esos casos el orquestador ni siquiera registra el
mensaje, solo el tipo de error.
"""

import re

from src.config import settings

_PATTERNS = [
    # Query string de OpenWeatherMap: ?appid=<key>
    (re.compile(r"(appid=)[^&\s'\"]+"), r"\1***"),
    # Credenciales dentro de una URL: postgresql://usuario:contrasena@host
    (re.compile(r"(://)[^\s/@]+@"), r"\1***@"),
    # Formato de palabras clave de libpq: password=... o password='...'
    (re.compile(r"(password\s*=\s*)('(?:[^'\\]|\\.)*'|\S+)", re.IGNORECASE), r"\1***"),
]


def redact(text: str) -> str:
    # Primero los valores exactos de los secretos configurados, luego los
    # patrones, que cubren variantes (por ejemplo, la key de otra corrida).
    for secret in (settings.openweather_api_key, settings.database_dsn):
        if secret:
            text = text.replace(secret, "***")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
