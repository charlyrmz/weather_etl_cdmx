#!/usr/bin/env bash
# deploy_job.sh - construye la imagen, la sube y crea/actualiza el Cloud Run Job.
#
# QUE HACE: build local de Docker, push a Artifact Registry con el hash corto del commit
#   como tag, y `gcloud run jobs deploy` (crea el job si no existe; si existe, lo
#   actualiza, por eso es idempotente).
# CUANDO: cada vez que cambie el codigo del ETL.
# REQUISITOS:
#   - setup_gcp.sh ya corrido (repositorio, cuentas de servicio y secretos).
#   - Docker corriendo y autenticado contra el registro:
#       gcloud auth configure-docker us-east4-docker.pkg.dev
#   - Arbol de git LIMPIO (todo commiteado). Uso: bash deploy/deploy_job.sh
#
# Por que exigir arbol limpio: el tag de la imagen es el hash del commit. Si hubiera
# cambios sin commitear, la imagen no corresponderia a ese hash y no se podria saber
# que codigo esta corriendo en produccion.

set -euo pipefail

# shellcheck source=config.sh
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

echo "== 1/3 Verificando que el arbol de git este limpio"
if [ -n "$(git status --porcelain)" ]; then
  echo "ERROR: hay cambios sin commitear; commitea o descarta antes de desplegar." >&2
  git status --short >&2
  exit 1
fi

TAG="$(git rev-parse --short HEAD)"
IMAGE="$IMAGE_BASE:$TAG"

echo "== 2/3 Construyendo y subiendo la imagen $IMAGE"
# --platform: Cloud Run corre en linux/amd64; fijarlo evita una imagen ARM si algun
# dia se construye en una Mac con chip Apple.
docker build --platform=linux/amd64 -t "$IMAGE" .
docker push "$IMAGE"

echo "== 3/3 Desplegando el job '$JOB' en $REGION"
# --set-secrets inyecta los secretos como variables de entorno en tiempo de ejecucion;
# nunca viajan en la imagen. ETL_TRIGGER queda en cloud_scheduler como valor por defecto
# (una corrida manual lo sobreescribe con --update-env-vars).
gcloud run jobs deploy "$JOB" \
  --project="$PROJECT_ID" \
  --image="$IMAGE" \
  --region="$REGION" \
  --service-account="$RUNNER_SA" \
  --set-secrets=DATABASE_URL=database-url:latest,OPENWEATHER_API_KEY=openweather-api-key:latest \
  --set-env-vars=ETL_TRIGGER=cloud_scheduler \
  --tasks=1 \
  --max-retries=1 \
  --task-timeout=5m \
  --cpu=1 \
  --memory=512Mi

echo
echo "Listo. Corrida manual de prueba (espera a que termine):"
echo "  gcloud run jobs execute $JOB --region=$REGION --update-env-vars=ETL_TRIGGER=manual --wait"
echo "Si es el primer despliegue, luego: bash deploy/schedule_job.sh"
