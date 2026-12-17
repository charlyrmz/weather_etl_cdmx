# Migración del ETL a Cloud Run — Plan de implementación

> **Para agentes:** SUB-SKILL REQUERIDA: usar superpowers:subagent-driven-development o
> superpowers:executing-plans para implementar este plan tarea por tarea. Los pasos usan
> casillas (`- [ ]`) para seguimiento.

**Meta:** el ETL corre cada hora como Cloud Run Job lanzado por Cloud Scheduler, con
secretos en Secret Manager, alertas de fallo y de ausencia, y despliegue reproducible
con scripts del repo.

**Arquitectura:** imagen Docker construida en local y subida a Artifact Registry
(`us-east4`). El job corre como `etl-runner` (solo lee 2 secretos); Scheduler lo lanza
como `etl-scheduler` (solo `run.invoker` sobre el job). Neon sigue siendo la base.

**Stack:** Python 3.15, Docker, bash, gcloud (Cloud Run, Scheduler, Secret Manager,
Artifact Registry, Monitoring, Billing Budgets), GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-16-cloud-run-migration-design.md`

## Restricciones globales

- Región `us-east4`; proyecto `weather-etl-cdmx` (si el ID está ocupado, se le agrega
  un sufijo y se cambia solo en `deploy/config.sh`).
- Job `weather-etl`: 1 tarea, `--cpu=1`, `--memory=512Mi`, `--task-timeout=5m`,
  `--max-retries=1`, `ETL_TRIGGER=cloud_scheduler`.
- Scheduler `weather-etl-horario`: `17 * * * *`, `--time-zone=America/Mexico_City`.
- Cuentas de servicio `etl-runner` y `etl-scheduler`; permisos a nivel de recurso,
  nunca roles de proyecto; sin llaves JSON.
- Secretos `database-url` y `openweather-api-key`; enviados con `printf '%s'` por stdin.
- Ningún secreto, correo personal ni ID de cuenta de facturación dentro del repo: se
  piden en tiempo de ejecución (variables de entorno o prompt).
- Commits en español, **sin** trailer `Co-Authored-By` ni atribución a Claude.
- Rama de trabajo `cloud-run-job`; se integra por PR (el CI corre ahí).
- Cada acción que cree recursos en GCP, instale software o cambie configuración global
  se muestra a Carlos y espera su OK.
- Identificadores en inglés; comentarios, mensajes y docs en español.

## Foco de revisión

1. **Secreto con salto de línea al final** → el script nunca usa `echo` para enviarlo;
   la revisión de `deploy/setup_gcp.sh` busca `printf '%s'` y `--data-file=-`.
2. **Archivos locales dentro de la imagen** (`.env`, `.env.neon`, `local/`) → la Tarea 3
   lista el contenido de `/app` dentro de la imagen y falla si aparece alguno.
3. **`ETL_TRIGGER` vacía** (definida como `""`) → debe caer a `GITHUB_EVENT_NAME` o
   `'local'`, no guardar una cadena vacía (la columna es `NOT NULL` y vacío no informa
   nada). Prueba en la Tarea 1.
4. **Correo personal o ID de facturación commiteados** → los scripts los leen de
   `ALERT_EMAIL` y `BILLING_ACCOUNT_ID` y abortan si faltan; la Tarea 4 lo verifica
   con `grep`.
5. **Construir con cambios sin commitear** → `deploy_job.sh` aborta si
   `git status --porcelain` no está vacío. Verificación en la Tarea 4.

---

### Tarea 1: `triggered_by` desde `ETL_TRIGGER`

**Archivos:**
- Modificar: `run_etl.py` (línea ~162)
- Pruebas: `tests/test_run_etl.py`

**Interfaces:**
- Produce: `_triggered_by() -> str` en `run_etl.py`; prioridad `ETL_TRIGGER` →
  `GITHUB_EVENT_NAME` → `"local"`, ignorando valores vacíos.

- [ ] **Paso 1: Escribir las pruebas que fallan** (agregar
  `monkeypatch.delenv("ETL_TRIGGER", raising=False)` al fixture `db`)

```python
def test_triggered_by_prefers_etl_trigger(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("ETL_TRIGGER", "cloud_scheduler")
    run_etl.run()
    assert db["runs"][0].triggered_by == "cloud_scheduler"


def test_empty_etl_trigger_falls_back(monkeypatch, db):
    monkeypatch.setattr(run_etl, "extract_all", lambda: _extracted())
    monkeypatch.setenv("ETL_TRIGGER", "")
    run_etl.run()
    assert db["runs"][0].triggered_by == "local"
```

- [ ] **Paso 2:** `.venv/Scripts/python -m pytest tests/test_run_etl.py -v` → las 2
  nuevas FALLAN (`schedule`/`''` en lugar de lo esperado); las existentes pasan.
- [ ] **Paso 3:** implementar `_triggered_by()` y usarla en `RunRecord`; actualizar el
  comentario (Cloud Run define `ETL_TRIGGER`; Actions, `GITHUB_EVENT_NAME`).
- [ ] **Paso 4:** `.venv/Scripts/python -m pytest -v` → todo PASA;
  `.venv/Scripts/ruff check . && .venv/Scripts/ruff format --check .` limpio.
- [ ] **Paso 5: Commit**
  `git commit -m "feat: triggered_by lee ETL_TRIGGER antes que GITHUB_EVENT_NAME" -- run_etl.py tests/test_run_etl.py`

### Tarea 2: tiempo límite de conexión a Postgres

**Archivos:**
- Modificar: `src/load.py:97-98`
- Pruebas: `tests/test_load.py` (prueba unitaria, sin base)

**Interfaces:**
- Produce: constante `CONNECT_TIMEOUT_SECONDS = 10` en `src/load.py`;
  `get_connection(cfg)` llama `psycopg2.connect(cfg.database_dsn, connect_timeout=10)`.

- [ ] **Paso 1: Escribir la prueba que falla**

```python
def test_get_connection_sets_connect_timeout(monkeypatch):
    calls = []
    monkeypatch.setattr(load.psycopg2, "connect", lambda dsn, **kw: calls.append((dsn, kw)))
    cfg = Settings(openweather_api_key="k", database_dsn="postgresql://u:p@db.ejemplo.invalid/d")
    load.get_connection(cfg)
    assert calls == [("postgresql://u:p@db.ejemplo.invalid/d", {"connect_timeout": 10})]
```

  (Importar el módulo como `from src import load` si el archivo aún no lo hace; no debe
  usar el fixture `conn`, para que corra sin base.)
- [ ] **Paso 2:** `pytest tests/test_load.py::test_get_connection_sets_connect_timeout -v` → FALLA.
- [ ] **Paso 3:** implementar; comentario de por qué (una conexión colgada consumiría
  el timeout de 5 min del job y la corrida no quedaría en `pipeline_runs`).
- [ ] **Paso 4:** `pytest -v` y ruff → limpio.
- [ ] **Paso 5: Commit**
  `git commit -m "fix: tiempo limite de 10 s al conectar a Postgres" -- src/load.py tests/test_load.py`

### Tarea 3: imagen Docker, Dependabot y CI

**Archivos:**
- Crear: `Dockerfile`, `.dockerignore`
- Modificar: `.github/dependabot.yml`, `.github/workflows/ci.yml`

**Interfaces:**
- Produce: imagen con `ENTRYPOINT ["python", "run_etl.py"]` (sin `CMD`, para que
  `docker run IMAGEN --dry-run` pase el argumento al script), directorio de trabajo
  `/app` y usuario no root.

Decisión del implementador ya tomada: **`python:3.15-slim`**, no 3.12 como decía el
spec, porque `requirements.txt` se compiló con 3.15 (puede omitir dependencias
condicionadas a versiones viejas) y `etl.yml` ya corre en 3.15.

- [ ] **Paso 1:** obtener el digest: `docker pull python:3.15-slim` y
  `docker inspect --format '{{index .RepoDigests 0}}' python:3.15-slim`.
- [ ] **Paso 2: `Dockerfile`** — `FROM python:3.15-slim@sha256:<digest>`; variables
  `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1` (logs inmediatos en Cloud Logging);
  `pip install --no-cache-dir --require-hashes -r requirements.txt` en una capa antes
  de copiar el código (caché de capas); `COPY run_etl.py ./`, `COPY src/ src/`,
  `COPY sql/ sql/`; crear y usar un usuario sin privilegios; `ENTRYPOINT` como arriba.
  Comentarios en español que expliquen cada instrucción (es material de aprendizaje).
- [ ] **Paso 3: `.dockerignore`** — excluir `.env*`, `local/`, `.venv/`, `.git/`,
  `.github/`, `tests/`, `docs/`, `*.log`, cachés (`__pycache__/`, `.pytest_cache/`,
  `.ruff_cache/`). Comentario: sin esto, `.env.neon` entraría a la imagen.
- [ ] **Paso 4: Verificar la imagen**
  - `docker build -t weather-etl:local .` → termina sin error.
  - `docker run --rm --entrypoint sh weather-etl:local -c "ls -A /app; id -u"` →
    lista exactamente `run_etl.py`, `src`, `sql` (más `requirements.txt` si se copió),
    sin `.env*` ni `local`; `id -u` ≠ `0`.
  - Con OK de Carlos (llama a la API real, 5 peticiones):
    `docker run --rm --env-file .env weather-etl:local --dry-run` → código 0 y log con
    5 ubicaciones transformadas.
- [ ] **Paso 5: Dependabot** — agregar `package-ecosystem: docker`, `directory: /`,
  `interval: monthly`.
- [ ] **Paso 6: CI** — nuevo job `docker` en `ci.yml`: checkout (mismo SHA fijado) y
  `docker build -t weather-etl:ci .` (sin push). Al job `lint` agregar
  `shellcheck deploy/*.sh` (shellcheck viene en `ubuntu-latest`; el paso se agrega
  aquí y empieza a revisar en cuanto exista `deploy/` en la Tarea 4).
- [ ] **Paso 7: Commit**
  `git commit -m "build: imagen Docker del ETL, Dependabot para la imagen base y build en CI" -- Dockerfile .dockerignore .github/dependabot.yml .github/workflows/ci.yml`

### Tarea 4: scripts de despliegue

**Archivos:**
- Crear: `deploy/config.sh`, `deploy/setup_gcp.sh`, `deploy/deploy_job.sh`,
  `deploy/schedule_job.sh`, `deploy/monitoring/execution_failed.yaml`,
  `deploy/monitoring/executions_absent.yaml`, `deploy/cleanup_policy.json`

Decisión del implementador ya tomada: **tres scripts, no dos**. El permiso
`run.invoker` y el Scheduler necesitan que el job exista, así que van en
`schedule_job.sh`, que se corre una vez después del primer `deploy_job.sh`.

**Interfaces:**
- `config.sh` (se carga con `source`): `PROJECT_ID`, `REGION=us-east4`,
  `REPOSITORY=weather-etl`, `JOB=weather-etl`, `SCHEDULER_JOB=weather-etl-horario`,
  `RUNNER_SA=etl-runner@${PROJECT_ID}.iam.gserviceaccount.com`,
  `SCHEDULER_SA=etl-scheduler@…`, `IMAGE_BASE=${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/weather-etl`.
- Todos: `set -euo pipefail`; idempotentes (comprobar con `describe` antes de `create`);
  imprimen qué van a hacer antes de cada paso.

- [ ] **Paso 1: `setup_gcp.sh`** (una vez). Requiere `BILLING_ACCOUNT_ID` y
  `ALERT_EMAIL` en el entorno; aborta si faltan. Pasos:
  1. Habilitar APIs: `run`, `cloudscheduler`, `secretmanager`, `artifactregistry`,
     `monitoring`, `billingbudgets`.
  2. Repositorio Docker en `us-east4` + `gcloud artifacts repositories
     set-cleanup-policies … --policy=deploy/cleanup_policy.json --no-dry-run`
     (Keep `mostRecentVersions.keepCount: 5` + Delete `tagState: any`).
  3. Cuentas de servicio `etl-runner` y `etl-scheduler`.
  4. Secretos `database-url` y `openweather-api-key`: si no tienen versión, pedir el
     valor con `read -rs` y enviarlo con `printf '%s' "$valor" | gcloud secrets
     versions add NOMBRE --data-file=-`; `unset` después. Luego
     `gcloud secrets add-iam-policy-binding NOMBRE --member=serviceAccount:$RUNNER_SA
     --role=roles/secretmanager.secretAccessor`. Si el secreto ya tiene versión, no
     la toca; el encabezado del script documenta cómo rotar (agregar versión y
     destruir la anterior, para no pasar de 6 versiones activas gratuitas).
  5. Canal de correo: `gcloud beta monitoring channels create --type=email
     --channel-labels=email_address=$ALERT_EMAIL` (solo beta; reusar si ya existe uno
     con ese correo).
  6. Presupuesto: `gcloud billing budgets create --billing-account=$BILLING_ACCOUNT_ID
     --display-name=weather-etl-cdmx --budget-amount=1USD
     --filter-projects=projects/$PROJECT_ID` con `--threshold-rule=percent=0.5`,
     `0.9` y `1.0`.
- [ ] **Paso 2: `deploy_job.sh`** (cada versión):
  1. Abortar si `git status --porcelain` no está vacío.
  2. `TAG=$(git rev-parse --short HEAD)`; `docker build -t "$IMAGE_BASE:$TAG" .`;
     `docker push`.
  3. `gcloud run jobs deploy "$JOB" --image="$IMAGE_BASE:$TAG" --region=$REGION
     --service-account=$RUNNER_SA
     --set-secrets=DATABASE_URL=database-url:latest,OPENWEATHER_API_KEY=openweather-api-key:latest
     --set-env-vars=ETL_TRIGGER=cloud_scheduler --tasks=1 --max-retries=1
     --task-timeout=5m --cpu=1 --memory=512Mi`.
  4. Al final, imprimir el comando para una corrida manual:
     `gcloud run jobs execute weather-etl --region=us-east4 --update-env-vars=ETL_TRIGGER=manual --wait`.
- [ ] **Paso 3: `schedule_job.sh`** (una vez, tras el primer despliegue):
  1. `gcloud run jobs add-iam-policy-binding "$JOB" --region=$REGION
     --member=serviceAccount:$SCHEDULER_SA --role=roles/run.invoker`.
  2. Crear o actualizar el Scheduler (ubicación `us-east4`): `--schedule="17 * * * *"
     --time-zone=America/Mexico_City
     --uri=https://run.googleapis.com/v2/projects/$PROJECT_ID/locations/$REGION/jobs/$JOB:run
     --http-method=POST --oauth-service-account-email=$SCHEDULER_SA`.
  3. Crear las dos políticas (`gcloud monitoring policies create
     --policy-from-file=…`), sustituyendo el ID del canal (por ejemplo con `sed` a un
     archivo temporal; el YAML del repo lleva un marcador `NOTIFICATION_CHANNEL`).
- [ ] **Paso 4: políticas de alerta**
  - `execution_failed.yaml`: métrica `run.googleapis.com/job/completed_execution_count`,
    recurso `cloud_run_job`, filtro `metric.label.result = "failed"`, umbral > 0.
  - `executions_absent.yaml`: misma métrica sin filtro de resultado, condición de
    ausencia (`conditionAbsent`) de `7200s`.
  - Pendiente de verificar en la Tarea 5: el valor exacto de la etiqueta `result`
    (la documentación consultada no lo lista); se confirma en el Explorador de
    métricas tras la primera ejecución y se corrige el YAML si hace falta.
- [ ] **Paso 5: verificar**
  - `bash -n deploy/*.sh` → sin errores de sintaxis.
  - `grep -rnE '@[a-z0-9-]+\.(com|mx)|[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}' deploy/`
    → solo `iam.gserviceaccount.com`; ningún correo ni ID de facturación.
  - Con un cambio de prueba sin commitear, `bash deploy/deploy_job.sh` aborta antes de
    llamar a Docker o a gcloud (después, descartar el cambio).
- [ ] **Paso 6: Commit**
  `git commit -m "feat: scripts de despliegue en GCP (Cloud Run Job, Scheduler y alertas)" -- deploy/`

### Tarea 5: despliegue real en GCP (con Carlos, paso a paso)

Sin archivos nuevos salvo correcciones. **Antes de cada paso se muestra qué cambia y
se espera el OK.**

- [ ] **Paso 1:** instalar Google Cloud CLI (instalador oficial para Windows o
  `winget install Google.CloudSDK`) y el componente beta (`gcloud components install
  beta`). Verificar: `gcloud version`.
- [ ] **Paso 2 (Carlos):** `gcloud auth login`; crear la cuenta de facturación en la
  consola y convertirla a cuenta de pago; crear el proyecto y vincularlo
  (`gcloud projects create`, `gcloud billing projects link`).
- [ ] **Paso 3:** `gcloud auth configure-docker us-east4-docker.pkg.dev` (modifica
  `~/.docker/config.json`; mostrar el diff antes).
- [ ] **Paso 4:** `BILLING_ACCOUNT_ID=… ALERT_EMAIL=… bash deploy/setup_gcp.sh`. Carlos
  teclea los secretos cuando los pida el script.
- [ ] **Paso 5:** `bash deploy/deploy_job.sh` y luego la ejecución manual con
  `ETL_TRIGGER=manual --wait` → la ejecución termina en *succeeded*.
- [ ] **Paso 6:** revisar los logs de la ejecución
  (`gcloud logging read 'resource.type="cloud_run_job"' --limit=50`): 5 ubicaciones y
  ningún `appid=`, contraseña ni URL de conexión.
- [ ] **Paso 7:** confirmar el valor de la etiqueta `result` en el Explorador de
  métricas, corregir los YAML si hace falta (commit), y correr
  `bash deploy/schedule_job.sh`.
- [ ] **Paso 8:** forzar una corrida del Scheduler (`gcloud scheduler jobs run
  weather-etl-horario --location=us-east4`) → aparece una fila `cloud_scheduler` en
  `pipeline_runs` (Carlos lo consulta en el SQL Editor de Neon).

### Tarea 6: verificación de 24 h, limpieza y PR

**Archivos:**
- Crear: `sql/checks/cobertura_por_hora.sql`
- Modificar: `README.md` (solo "Próximos pasos")
- Borrar: `.github/workflows/cron_prueba.yml`

- [ ] **Paso 1: consulta de cobertura** — horas (truncadas, `America/Mexico_City`) de
  las últimas 24 h con el número de zonas distintas en `weather_readings`, más las
  corridas por `triggered_by` y `status` en `pipeline_runs`. Pasa si las 24 horas
  tienen 5 zonas. Carlos la corre en el SQL Editor de Neon pasadas 24 h del paso 8.
- [ ] **Paso 2 (con OK de Carlos en cada uno):** `git rm .github/workflows/cron_prueba.yml`;
  `Unregister-ScheduledTask -TaskName 'ETL clima CDMX (temporal)' -Confirm:$false`;
  borrar `local/` y `.env.neon`, y quitar sus líneas de `.git/info/exclude`.
- [ ] **Paso 3:** README, "Próximos pasos": CI/CD con Workload Identity Federation
  (GitHub Actions construye y despliega sin llaves JSON), con los roles acotados del
  desplegador (`run.developer`, `artifactregistry.writer`, `iam.serviceAccountUser`
  sobre `etl-runner`).
- [ ] **Paso 4: Commit**, push de la rama y PR a `main`, con el CI en verde.
