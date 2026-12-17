#!/usr/bin/env bash
# schedule_job.sh - programa el job cada hora y crea las alertas.
#
# QUE HACE: da a etl-scheduler permiso run.invoker sobre el job, crea (o actualiza) el
#   Cloud Scheduler que lo dispara al minuto 17 de cada hora, y crea (o actualiza) las
#   dos politicas de alerta de deploy/monitoring/.
# CUANDO: una vez, DESPUES del primer deploy_job.sh (el permiso y el Scheduler necesitan
#   que el job ya exista). Se puede repetir sin problema, p. ej. tras corregir un YAML.
# REQUISITOS: setup_gcp.sh y deploy_job.sh ya corridos (el canal de correo debe existir).
#   Uso: bash deploy/schedule_job.sh

set -euo pipefail

# shellcheck source=config.sh
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

existe() { "$@" >/dev/null 2>&1; }

echo "== 1/3 Permiso run.invoker de $SCHEDULER_SA solo sobre el job '$JOB'"
# A nivel de job y no de proyecto: el scheduler solo puede lanzar ESTE job.
gcloud run jobs add-iam-policy-binding "$JOB" \
  --project="$PROJECT_ID" --region="$REGION" \
  --member="serviceAccount:$SCHEDULER_SA" --role=roles/run.invoker >/dev/null

echo "== 2/3 Cloud Scheduler '$SCHEDULER_JOB' (17 * * * *, America/Mexico_City)"
# Se llama a la API REST de Cloud Run (run.googleapis.com), que es una API de Google:
# por eso se autentica con token OAuth (--oauth-service-account-email). El token OIDC
# es para llamar a servicios propios (Cloud Run services, Cloud Functions), no a APIs
# de Google. Scheduler genera el token suplantando a etl-scheduler.
SCHEDULER_FLAGS=(
  --project="$PROJECT_ID"
  --location="$REGION"
  --schedule="17 * * * *"
  --time-zone="America/Mexico_City"
  --uri="https://run.googleapis.com/v2/projects/$PROJECT_ID/locations/$REGION/jobs/$JOB:run"
  --http-method=POST
  --oauth-service-account-email="$SCHEDULER_SA"
)
if existe gcloud scheduler jobs describe "$SCHEDULER_JOB" --location="$REGION" --project="$PROJECT_ID"; then
  echo "   ya existe, se actualiza"
  gcloud scheduler jobs update http "$SCHEDULER_JOB" "${SCHEDULER_FLAGS[@]}"
else
  gcloud scheduler jobs create http "$SCHEDULER_JOB" "${SCHEDULER_FLAGS[@]}"
fi

echo "== 3/3 Politicas de alerta (canal: $ALERT_CHANNEL_NAME)"
channel="$(gcloud beta monitoring channels list --project="$PROJECT_ID" \
  --filter="type=\"email\" AND displayName=\"$ALERT_CHANNEL_NAME\"" --format='value(name)')"
if [ -z "$channel" ]; then
  echo "ERROR: no existe el canal de correo '$ALERT_CHANNEL_NAME'; corre setup_gcp.sh primero." >&2
  exit 1
fi
# Con dos canales del mismo nombre, $channel tendria dos lineas y sed romperia el YAML.
if [ "$(printf '%s\n' "$channel" | wc -l)" -gt 1 ]; then
  echo "ERROR: hay mas de un canal '$ALERT_CHANNEL_NAME'; borra los duplicados." >&2
  exit 1
fi

tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

for yaml in execution_failed executions_absent; do
  src="$DEPLOY_DIR/monitoring/$yaml.yaml"
  rendered="$tmp_dir/$yaml.yaml"
  # Sustituye el marcador por el nombre completo del canal (projects/.../notificationChannels/ID).
  sed "s|NOTIFICATION_CHANNEL|$channel|g" "$src" > "$rendered"
  display_name="$(sed -n 's/^displayName: "\(.*\)"$/\1/p' "$src" | head -n 1)"
  policy="$(gcloud monitoring policies list --project="$PROJECT_ID" \
    --filter="displayName=\"$display_name\"" --format='value(name)')"
  if [ "$(printf '%s\n' "$policy" | wc -l)" -gt 1 ]; then
    echo "ERROR: hay mas de una politica '$display_name'; borra los duplicados." >&2
    exit 1
  fi
  if [ -n "$policy" ]; then
    echo "   '$display_name' ya existe, se actualiza"
    gcloud monitoring policies update "$policy" --project="$PROJECT_ID" --policy-from-file="$rendered"
  else
    echo "   creando '$display_name'"
    gcloud monitoring policies create --project="$PROJECT_ID" --policy-from-file="$rendered"
  fi
done

echo "Listo. Prueba el Scheduler con: gcloud scheduler jobs run $SCHEDULER_JOB --location=$REGION"
