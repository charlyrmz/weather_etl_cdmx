"""
Ubicaciones de la Ciudad de Mexico y zona metropolitana que el pipeline
monitorea.

Las coordenadas se eligieron buscando variedad de altitud y orientacion
geografica (centro, sur, oriente, norte y poniente). Eso permite que el
analisis posterior compare microclimas dentro de la misma zona
metropolitana en lugar de solo guardar numeros sueltos.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Location:
    name: str
    municipio: str
    latitude: float
    longitude: float


LOCATIONS: list[Location] = [
    Location(
        name="Centro Historico",
        municipio="Cuauhtemoc, CDMX",
        latitude=19.43260,
        longitude=-99.13320,
    ),
    Location(
        name="Tlalpan Centro",
        municipio="Tlalpan, CDMX",
        latitude=19.26470,
        longitude=-99.16560,
    ),
    Location(
        name="Iztapalapa Centro",
        municipio="Iztapalapa, CDMX",
        latitude=19.35900,
        longitude=-99.09040,
    ),
    Location(
        name="Ecatepec Centro",
        municipio="Ecatepec de Morelos, Edo. Mex.",
        latitude=19.60190,
        longitude=-99.06080,
    ),
    Location(
        name="Naucalpan Centro",
        municipio="Naucalpan de Juarez, Edo. Mex.",
        latitude=19.47730,
        longitude=-99.23910,
    ),
]
