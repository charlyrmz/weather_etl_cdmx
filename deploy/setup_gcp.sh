#!/usr/bin/env bash
# setup_gcp.sh - prepara el proyecto de GCP para el ETL (infraestructura de base).
#
# QUE HACE: habilita APIs, crea el repositorio Docker (con limpieza automatica), las dos
#   cuentas de servicio, los dos secretos (pidiendo su valor por teclado), el canal de
#   correo de alertas y el presupuesto de 1 USD con avisos al 50/90/100 %.
# CUANDO: UNA vez, al inicio. Es idempotente: si se repite, salta lo que ya existe.
# REQUISITOS:
#   - gcloud (con el componente beta) autenticado: `gcloud auth login`.
#   - El proyecto ya existe y tiene una cuenta de facturacion vinculada.
#   - Variables de entorno (no se guardan en el repo a proposito):
#       BILLING_ACCOUNT_ID  ID de la cuenta de facturacion (formato XXXXXX-XXXXXX-XXXXXX)
#       ALERT_EMAIL         correo que recibira las alertas
#       BUDGET_AMOUNT       opcional, por defecto 1USD. Debe ir en la moneda de la cuenta de
#                           facturacion (si la cuenta factura en pesos, p. ej. 20MXN).
#   Uso: BILLING_ACCOUNT_ID=... ALERT_EMAIL=... bash deploy/setup_gcp.sh
#
# COMO ROTAR UN SECRETO (database-url u openweather-api-key):
#   1. Agregar la version nueva (sin echo: echo agrega un salto de linea al final y el
#      valor quedaria corrupto; printf '%s' no):
#        read -rs VALOR; printf '%s' "$VALOR" | gcloud secrets versions add NOMBRE --data-file=-; unset VALOR
#   2. Destruir la version anterior, para no pasar de las 6 versiones activas gratuitas
#      y para que el valor viejo (ya comprometido) deje de existir:
#        gcloud secrets versions destroy NUMERO_ANTERIOR --secret=NOMBRE
#   El job usa `:latest`, asi que toma la version nueva en la siguiente ejecucion.
#   3. Solo para openweather-api-key: actualizar tambien OPENWEATHER_API_KEY en GitHub,
#      en el environment `produccion` (no como secreto del repositorio). La usa la prueba
#      previa al despliegue, y con el valor viejo el despliegue se detendria antes de
#      tocar el job. database-url no tiene copia en GitHub.

set -euo pipefail

# shellcheck source=config.sh
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -z "${BILLING_ACCOUNT_ID:-}" ] || [ -z "${ALERT_EMAIL:-}" ]; then
  echo "ERROR: faltan variables de entorno BILLING_ACCOUNT_ID y/o ALERT_EMAIL." >&2
  echo "Uso: BILLING_ACCOUNT_ID=... ALERT_EMAIL=... bash deploy/setup_gcp.sh" >&2
  exit 1
fi

# Devuelve 0 si el comando se ejecuta bien (el recurso existe); oculta su salida.
existe() { "$@" >/dev/null 2>&1; }

echo "== 1/6 Habilitando APIs necesarias (run, scheduler, secretos, registro, monitoreo, presupuestos)"
gcloud services enable \
  iam.googleapis.com \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  monitoring.googleapis.com \
  billingbudgets.googleapis.com \
  --project="$PROJECT_ID"

echo "== 2/6 Repositorio Docker '$REPOSITORY' en $REGION"
if existe gcloud artifacts repositories describe "$REPOSITORY" --location="$REGION" --project="$PROJECT_ID"; then
  echo "   ya existe, se omite la creacion"
else
  gcloud artifacts repositories create "$REPOSITORY" \
    --repository-format=docker --location="$REGION" --project="$PROJECT_ID" \
    --description="Imagenes del ETL del clima"
fi
echo "   aplicando politica de limpieza (conservar 5 imagenes, borrar el resto: evita pagar almacenamiento)"
gcloud artifacts repositories set-cleanup-policies "$REPOSITORY" \
  --project="$PROJECT_ID" --location="$REGION" \
  --policy="$DEPLOY_DIR/cleanup_policy.json" --no-dry-run

echo "== 3/6 Cuentas de servicio (una para correr el job, otra para dispararlo)"
for sa_name in etl-runner etl-scheduler; do
  sa_email="${sa_name}@${PROJECT_ID}.iam.gserviceaccount.com"
  if existe gcloud iam service-accounts describe "$sa_email" --project="$PROJECT_ID"; then
    echo "   $sa_name ya existe, se omite"
  else
    gcloud iam service-accounts create "$sa_name" --project="$PROJECT_ID" \
      --display-name="$sa_name"
  fi
done

# Crea el secreto si falta, le carga valor solo si no tiene ninguna version, y da acceso
# de lectura a etl-runner SOLO sobre este secreto. Se enlaza por secreto y no con un rol
# de proyecto: con el rol a nivel proyecto, etl-runner podria leer cualquier secreto
# futuro; asi solo lee estos dos.
ensure_secret() {
  local name="$1" prompt="$2" value existing
  if ! existe gcloud secrets describe "$name" --project="$PROJECT_ID"; then
    echo "   creando secreto $name"
    gcloud secrets create "$name" --replication-policy=automatic --project="$PROJECT_ID"
  fi
  existing="$(gcloud secrets versions list "$name" --project="$PROJECT_ID" --filter='state=ENABLED' --limit=1 --format='value(name)')"
  if [ -z "$existing" ]; then
    # -r: no interpreta barras; -s: no muestra lo que se teclea.
    read -rs -p "$prompt" value
    echo
    if [ -z "$value" ]; then
      echo "ERROR: valor vacio para $name, se aborta." >&2
      exit 1
    fi
    # printf '%s' (no echo) para no agregar salto de linea; --data-file=- lee de stdin,
    # asi el valor nunca aparece en la lista de procesos (argv).
    printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- --project="$PROJECT_ID"
    unset value
  else
    echo "   $name ya tiene version, no se toca (para rotar, ver el encabezado)"
  fi
  # Este binding es idempotente: repetirlo no cambia nada.
  gcloud secrets add-iam-policy-binding "$name" --project="$PROJECT_ID" \
    --member="serviceAccount:$RUNNER_SA" --role=roles/secretmanager.secretAccessor \
    >/dev/null
}

echo "== 4/6 Secretos (se piden por teclado, no se muestran) y permiso de lectura para $RUNNER_SA"
ensure_secret database-url "   Pega DATABASE_URL (Neon) y Enter: "
ensure_secret openweather-api-key "   Pega OPENWEATHER_API_KEY y Enter: "

echo "== 5/6 Canal de correo para alertas (nombre: $ALERT_CHANNEL_NAME)"
channel="$(gcloud beta monitoring channels list --project="$PROJECT_ID" \
  --filter="type=\"email\" AND displayName=\"$ALERT_CHANNEL_NAME\"" --format='value(name)')"
if [ -n "$channel" ]; then
  echo "   ya existe ($channel), se omite"
else
  # El comando de creacion de canales solo existe en 'beta'.
  gcloud beta monitoring channels create --project="$PROJECT_ID" --type=email \
    --display-name="$ALERT_CHANNEL_NAME" --channel-labels="email_address=$ALERT_EMAIL"
fi

BUDGET_AMOUNT="${BUDGET_AMOUNT:-1USD}"
echo "== 6/6 Presupuesto de $BUDGET_AMOUNT con avisos al 50, 90 y 100 % (solo avisa, no corta el gasto)"
budget="$(gcloud billing budgets list --billing-account="$BILLING_ACCOUNT_ID" \
  --filter="displayName=weather-etl-cdmx" --format='value(name)')"
if [ -n "$budget" ]; then
  echo "   ya existe ($budget), se omite"
else
  gcloud billing budgets create --billing-account="$BILLING_ACCOUNT_ID" \
    --display-name=weather-etl-cdmx --budget-amount="$BUDGET_AMOUNT" \
    --filter-projects="projects/$PROJECT_ID" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
fi

echo "Listo. Siguiente paso: bash deploy/deploy_job.sh"
