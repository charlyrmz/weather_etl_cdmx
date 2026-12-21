#!/usr/bin/env bash
# deploy_job.sh - construye, prueba y despliega la imagen del ETL en el Cloud Run Job.
#
# QUE HACE: construye la imagen y la prueba con --dry-run, la sube a Artifact Registry con
#   el hash corto del commit como tag, espera la ventana segura, crea o actualiza el job y
#   lo ejecuta una vez. Si algo falla desde que empezo a actualizar, restaura el job tal
#   como estaba (imagen y configuracion).
# CUANDO: lo corre GitHub Actions en cada push a main (job `deploy` de ci.yml). Tambien se
#   puede correr a mano; es el mismo camino.
# REQUISITOS:
#   - setup_gcp.sh ya corrido (repositorio, cuentas de servicio y secretos).
#   - Docker corriendo y autenticado contra el registro:
#       gcloud auth configure-docker us-east4-docker.pkg.dev
#   - OPENWEATHER_API_KEY en el entorno, o un archivo .env en la raiz (lo lee Docker).
#   - Arbol de git LIMPIO (todo commiteado). Uso: bash deploy/deploy_job.sh
#
# Por que exigir arbol limpio: el tag de la imagen es el hash del commit. Si hubiera
# cambios sin commitear, la imagen no corresponderia a ese hash y no se podria saber
# que codigo esta corriendo en produccion.

set -euo pipefail

# shellcheck source=config.sh
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
# shellcheck source=deploy_window.sh
source "$(dirname "${BASH_SOURCE[0]}")/deploy_window.sh"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

JOB_FLAGS=(--project="$PROJECT_ID" --region="$REGION")

# Lo que cambia el job: el contenido de la imagen y su configuracion (los flags de abajo).
DEPLOY_INPUTS=(Dockerfile .dockerignore requirements.txt run_etl.py src sql
  deploy/deploy_job.sh deploy/config.sh)

# gcloud puede esperar 30 min o mas si Cloud Run esta lento, y la version nueva quedaria
# activa sin verificar en el minuto 17. Con un limite, el paso falla y se restaura. Los
# limites suman menos de los 12 min que hay entre el cierre de la ventana y el 17.
with_limit() {
  local seconds="$1"
  shift
  timeout --kill-after=10 "$seconds" "$@"
}

tmp_dir="$(mktemp -d)"
restore_needed=false

# Corre al terminar el script, tambien con Ctrl+C. (Si se cancela desde GitHub, Actions mata
# el proceso en segundos y puede no alcanzar: no canceles un despliegue en curso.) Se restaura la
# definicion completa y no solo la imagen: si lo que fallo fue un cambio de memoria o de
# secretos, regresar la imagen no lo arreglaria.
on_exit() {
  local status=$?
  if [ "$restore_needed" = true ]; then
    echo "ERROR: el despliegue fallo; se restaura la version anterior ($deployed_image)" >&2
    if with_limit 60 gcloud run jobs replace "$tmp_dir/previous_job.yaml" "${JOB_FLAGS[@]}"; then
      echo "Version anterior restaurada. La recoleccion sigue con ella." >&2
    elif with_limit 60 gcloud run jobs update "$JOB" --image="$deployed_image" "${JOB_FLAGS[@]}"; then
      echo "ATENCION: solo se restauro la imagen. Si este commit cambio la configuracion del" >&2
      echo "job (memoria, secretos, cuenta), sigue activa la nueva: revisala antes del minuto 17." >&2
    else
      echo "URGENTE: no se pudo restaurar. Antes del minuto 17 corre:" >&2
      echo "  gcloud run jobs update $JOB --image=$deployed_image ${JOB_FLAGS[*]}" >&2
    fi
    if [ "$status" -eq 0 ]; then status=1; fi
  fi
  rm -rf "$tmp_dir"
  exit "$status"
}
trap on_exit EXIT

echo "== 1/6 Verificando que el arbol de git este limpio"
if [ -n "$(git status --porcelain)" ]; then
  echo "ERROR: hay cambios sin commitear; commitea o descarta antes de desplegar." >&2
  git status --short >&2
  exit 1
fi

TAG="$(git rev-parse --short HEAD)"
IMAGE="$IMAGE_BASE:$TAG"

echo "== 2/6 Comparando con la version desplegada"
# Solo "Cannot find job" significa que el job no existe. Cualquier otro error (permisos,
# red) detiene el despliegue: sin saber que esta corriendo, no se podria restaurar.
if ! deployed_image="$(gcloud run jobs describe "$JOB" "${JOB_FLAGS[@]}" \
  --format='value(spec.template.spec.template.spec.containers[0].image)' 2>"$tmp_dir/describe.err")"; then
  if ! grep -q "Cannot find job" "$tmp_dir/describe.err"; then
    cat "$tmp_dir/describe.err" >&2
    exit 1
  fi
  deployed_image=""
fi
echo "   desplegada: ${deployed_image:-ninguna}"

# El tag dice de que commit salio la imagen. Si ese commit no esta en el historial, no se
# puede comparar y se despliega.
deployed_commit="${deployed_image##*:}"
if [ -n "$deployed_image" ] && git cat-file -e "$deployed_commit^{commit}" 2>/dev/null; then
  if git diff --quiet "$deployed_commit" HEAD -- "${DEPLOY_INPUTS[@]}"; then
    echo "Nada que desplegar: ni la imagen ni la configuracion del job cambiaron."
    exit 0
  fi
  if git merge-base --is-ancestor HEAD "$deployed_commit"; then
    echo "Nada que desplegar: la version activa es mas nueva que $TAG."
    exit 0
  fi
fi

echo "== 3/6 Construyendo y probando la imagen $IMAGE"
# --platform: Cloud Run corre en linux/amd64; fijarlo evita una imagen ARM si algun
# dia se construye en una Mac con chip Apple.
# --provenance=false: con atestacion, cada push guarda 3 versiones en el registro y la
# politica de limpieza (conservar 5) solo dejaria unos 2 despliegues para volver atras.
docker build --platform=linux/amd64 --provenance=false -t "$IMAGE" .

# La prueba llama a la API real con esta misma imagen, pero no toca la base: DATABASE_URL
# es de mentira y solo existe porque config.py la exige. `-e NOMBRE` sin valor toma la
# llave del entorno, asi no aparece en la lista de procesos.
if [ -n "${OPENWEATHER_API_KEY:-}" ]; then
  key_source=(-e OPENWEATHER_API_KEY)
else
  key_source=(--env-file .env)
fi
docker run --rm "${key_source[@]}" -e DATABASE_URL=postgresql://prueba@localhost/prueba \
  "$IMAGE" --dry-run

echo "== 4/6 Subiendo la imagen"
docker push "$IMAGE"

echo "== 5/6 Desplegando el job '$JOB' en $REGION"
wait_for_window
if [ -n "$deployed_image" ]; then
  # Se quita el namespace (el numero del proyecto): con el, `jobs replace` consulta los
  # datos del proyecto, y etl-deployer no tiene permisos a ese nivel. Sin el, usa --project.
  gcloud run jobs describe "$JOB" "${JOB_FLAGS[@]}" --format=export \
    | sed '/^  namespace:/d' >"$tmp_dir/previous_job.yaml"
  restore_needed=true
fi
# --set-secrets inyecta los secretos como variables de entorno en tiempo de ejecucion;
# nunca viajan en la imagen. ETL_TRIGGER queda en cloud_scheduler como valor por defecto
# (una corrida manual lo sobreescribe con --update-env-vars).
with_limit 120 gcloud run jobs deploy "$JOB" "${JOB_FLAGS[@]}" \
  --image="$IMAGE" \
  --service-account="$RUNNER_SA" \
  --set-secrets=DATABASE_URL=database-url:latest,OPENWEATHER_API_KEY=openweather-api-key:latest \
  --set-env-vars=ETL_TRIGGER=cloud_scheduler \
  --tasks=1 \
  --max-retries=1 \
  --task-timeout=5m \
  --cpu=1 \
  --memory=512Mi

echo "== 6/6 Verificando con una corrida real"
# Prueba lo que --dry-run no puede: los secretos, la cuenta de servicio y la base. Repetir
# lecturas no duplica filas (UNIQUE en weather_readings), y ETL_TRIGGER=deploy distingue
# esta corrida en pipeline_runs. El limite de 2 min por intento vale solo
# para esta ejecucion.
with_limit 300 gcloud run jobs execute "$JOB" "${JOB_FLAGS[@]}" \
  --update-env-vars=ETL_TRIGGER=deploy --task-timeout=2m --wait
restore_needed=false

echo
echo "Listo: '$JOB' corre $IMAGE."
if [ -n "$deployed_image" ]; then
  echo "Para volver a la version anterior:"
  echo "  gcloud run jobs update $JOB --image=$deployed_image ${JOB_FLAGS[*]}"
else
  echo "Es el primer despliegue. Sigue: bash deploy/schedule_job.sh"
fi
