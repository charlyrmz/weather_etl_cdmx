# Imagen del ETL del clima para Cloud Run Jobs.
#
# Imagen base fijada por digest (no solo por etiqueta): la etiqueta
# "3.15-slim" se mueve cada vez que sale un parche, y el digest garantiza que
# hoy y en seis meses se construya exactamente la misma base. Dependabot
# propone el digest nuevo por PR. "slim" pesa mucho menos que la imagen
# completa y trae lo necesario para correr Python.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d

# No escribir archivos .pyc: en un contenedor efimero no sirven de nada.
# No usar buffer en stdout/stderr: asi cada linea de log llega de inmediato a
# Cloud Logging, incluso si el proceso termina con error.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Todo lo siguiente ocurre en /app (se crea si no existe).
WORKDIR /app

# Primero solo requirements.txt, y se instalan las dependencias en su propia
# capa. Docker cachea capas: mientras este archivo no cambie, un cambio en el
# codigo no reinstala todo. --require-hashes exige que cada paquete coincida
# con el hash fijado (proteccion contra paquetes alterados) y --no-cache-dir
# evita guardar la cache de pip dentro de la imagen.
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

# Despues el codigo, que es lo que mas cambia. Se copia solo lo necesario
# (nada de tests, docs ni .env); .dockerignore es la segunda barrera.
COPY run_etl.py ./
COPY src/ src/
COPY sql/ sql/

# Usuario sin privilegios: si alguien lograra ejecutar codigo dentro del
# contenedor, no seria root. Cloud Run no lo exige, pero es buena practica.
RUN useradd --system --no-create-home --uid 10001 etl
USER etl

# ENTRYPOINT sin CMD: lo que se escriba despues del nombre de la imagen
# (por ejemplo --dry-run) se pasa como argumento a run_etl.py.
ENTRYPOINT ["python", "run_etl.py"]
