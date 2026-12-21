#!/usr/bin/env bash
# setup_wif.sh - permite que GitHub Actions despliegue el job sin llaves JSON.
#
# QUE HACE: configura Workload Identity Federation (WIF). GitHub firma un token OIDC que
#   dice que repositorio, rama y evento lo pidio; GCP revisa la firma y las condiciones
#   de abajo y, si se cumplen, presta por un rato la identidad de etl-deployer. No hay
#   ninguna llave guardada que se pueda filtrar o que haya que rotar.
# CUANDO: una vez, DESPUES del primer deploy_job.sh (los permisos se dan sobre el job).
#   Es idempotente: si se repite, crea lo que falte y reaplica condiciones y permisos.
# REQUISITOS: gcloud autenticado con una cuenta Owner del proyecto.
#   Uso: bash deploy/setup_wif.sh

set -euo pipefail

# shellcheck source=config.sh
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

existe() { "$@" >/dev/null 2>&1; }

# Una cuenta recien creada tarda unos segundos en ser visible para IAM: el primer permiso
# puede fallar con "does not exist". Se reintenta en vez de pedir que se corra otra vez.
con_reintentos() {
  local intento
  for intento in 1 2 3 4 5; do
    if "$@" >/dev/null; then return 0; fi
    echo "   intento $intento de 5 fallo; se espera 5 s" >&2
    sleep 5
  done
  echo "ERROR: no se pudo completar: $*" >&2
  return 1
}

# Un pool o proveedor borrado sigue existiendo 30 dias en estado DELETED y su nombre queda
# ocupado. Recuperarlo es decision de una persona, asi que solo se avisa como hacerlo.
abortar_si_borrado() {
  local state="$1" undelete="$2"
  if [ "$state" = "DELETED" ]; then
    echo "ERROR: el recurso esta borrado. Para recuperarlo: $undelete" >&2
    exit 1
  fi
}

POOL_FLAGS=(--project="$PROJECT_ID" --location=global)
PROVIDER_FLAGS=("${POOL_FLAGS[@]}" --workload-identity-pool="$WIF_POOL")

echo "== 1/5 Habilitando las APIs que cambian el token de GitHub por credenciales"
# sts: revisa el token OIDC y lo cambia por uno federado.
# iamcredentials: con el token federado, entrega credenciales de etl-deployer.
gcloud services enable sts.googleapis.com iamcredentials.googleapis.com --project="$PROJECT_ID"

echo "== 2/5 Pool de identidades '$WIF_POOL'"
if existe gcloud iam workload-identity-pools describe "$WIF_POOL" "${POOL_FLAGS[@]}"; then
  state="$(gcloud iam workload-identity-pools describe "$WIF_POOL" "${POOL_FLAGS[@]}" --format='value(state)')"
  abortar_si_borrado "$state" \
    "gcloud iam workload-identity-pools undelete $WIF_POOL ${POOL_FLAGS[*]}"
  echo "   ya existe, se omite"
else
  gcloud iam workload-identity-pools create "$WIF_POOL" "${POOL_FLAGS[@]}" \
    --display-name="GitHub Actions" \
    --description="Identidades de los workflows de GitHub"
fi

echo "== 3/5 Proveedor OIDC '$WIF_PROVIDER' (solo este repositorio, main y push)"
# GitHub firma los tokens de TODOS sus repositorios con el mismo emisor: sin condicion,
# cualquier repositorio del mundo pasaria este filtro. Las tres partes:
#   repository_id  solo este repositorio.
#   ref            solo la rama main (en un PR es refs/pull/N/merge).
#   event_name     solo push. workflow_run y pull_request_target tambien corren con la
#                  referencia de main aunque los provoque un PR ajeno.
CONDITION="assertion.repository_id == '$GITHUB_REPOSITORY_ID' && assertion.ref == 'refs/heads/main' && assertion.event_name == 'push'"
OIDC_FLAGS=(
  --issuer-uri="https://token.actions.githubusercontent.com"
  --attribute-mapping="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id"
  --attribute-condition="$CONDITION"
)
if existe gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER" "${PROVIDER_FLAGS[@]}"; then
  state="$(gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER" "${PROVIDER_FLAGS[@]}" --format='value(state)')"
  abortar_si_borrado "$state" \
    "gcloud iam workload-identity-pools providers undelete $WIF_PROVIDER ${PROVIDER_FLAGS[*]}"
  echo "   ya existe, se reaplican las condiciones"
  gcloud iam workload-identity-pools providers update-oidc "$WIF_PROVIDER" "${PROVIDER_FLAGS[@]}" "${OIDC_FLAGS[@]}"
else
  gcloud iam workload-identity-pools providers create-oidc "$WIF_PROVIDER" "${PROVIDER_FLAGS[@]}" \
    "${OIDC_FLAGS[@]}"
fi

echo "== 4/5 Cuenta desplegadora $DEPLOYER_SA"
if existe gcloud iam service-accounts describe "$DEPLOYER_SA" --project="$PROJECT_ID"; then
  echo "   ya existe, se omite"
else
  gcloud iam service-accounts create "${DEPLOYER_SA%%@*}" --project="$PROJECT_ID" \
    --display-name="${DEPLOYER_SA%%@*}"
fi

echo "== 5/5 Permisos (cada uno sobre un solo recurso, ninguno sobre el proyecto)"
# Repetir un permiso que ya existe no cambia nada.
echo "   GitHub puede usar $DEPLOYER_SA"
project_number="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
pool_name="projects/$project_number/locations/global/workloadIdentityPools/$WIF_POOL"
con_reintentos gcloud iam service-accounts add-iam-policy-binding "$DEPLOYER_SA" \
  --project="$PROJECT_ID" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/$pool_name/attribute.repository_id/$GITHUB_REPOSITORY_ID"

echo "   run.developer sobre el job '$JOB': actualizarlo y ejecutarlo"
con_reintentos gcloud run jobs add-iam-policy-binding "$JOB" \
  --project="$PROJECT_ID" --region="$REGION" \
  --member="serviceAccount:$DEPLOYER_SA" --role=roles/run.developer

echo "   artifactregistry.writer sobre el repositorio '$REPOSITORY': subir la imagen"
con_reintentos gcloud artifacts repositories add-iam-policy-binding "$REPOSITORY" \
  --project="$PROJECT_ID" --location="$REGION" \
  --member="serviceAccount:$DEPLOYER_SA" --role=roles/artifactregistry.writer

echo "   iam.serviceAccountUser sobre $RUNNER_SA: que el job corra con esa cuenta"
con_reintentos gcloud iam service-accounts add-iam-policy-binding "$RUNNER_SA" \
  --project="$PROJECT_ID" --role=roles/iam.serviceAccountUser \
  --member="serviceAccount:$DEPLOYER_SA"

echo
echo "Listo. En .github/workflows/ci.yml, workload_identity_provider debe ser:"
echo "  $pool_name/providers/$WIF_PROVIDER"
echo "Los permisos nuevos pueden tardar unos 5 minutos en aplicarse."
