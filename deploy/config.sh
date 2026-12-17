#!/usr/bin/env bash
# Configuracion compartida de los scripts de despliegue. Se carga con `source`
# (no se ejecuta directamente). Si el ID de proyecto esta ocupado en GCP, se le agrega
# un sufijo aqui y solo aqui: el resto de los scripts lo toma de este archivo.
#
# Nada secreto vive aqui: ni correos ni IDs de facturacion (esos vienen del entorno).

PROJECT_ID="weather-etl-cdmx"
REGION="us-east4"
REPOSITORY="weather-etl"
JOB="weather-etl"
SCHEDULER_JOB="weather-etl-horario"

# Dos cuentas de servicio distintas (minimo privilegio): quien corre el ETL solo lee
# sus 2 secretos; quien dispara el job solo puede invocarlo. Asi, si una se compromete,
# el dano queda acotado. Tampoco usamos la cuenta por defecto de Compute Engine porque
# trae el rol Editor sobre todo el proyecto.
RUNNER_SA="etl-runner@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_SA="etl-scheduler@${PROJECT_ID}.iam.gserviceaccount.com"

IMAGE_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/weather-etl"

# Nombre del canal de correo en Cloud Monitoring (se usa para crearlo y para
# encontrarlo despues sin necesitar el correo).
ALERT_CHANNEL_NAME="weather-etl-cdmx-alertas"

# Estas variables las usan los scripts que hacen `source` de este archivo.
export PROJECT_ID REGION REPOSITORY JOB SCHEDULER_JOB RUNNER_SA SCHEDULER_SA IMAGE_BASE ALERT_CHANNEL_NAME
