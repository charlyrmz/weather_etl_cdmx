# Diseño: ejecución horaria del ETL en Cloud Run (GCP)

Fecha: 2026-12-16 · Estado: borrador para aprobación

## Intención

Que el ETL corra **cada hora sin depender de la laptop ni del cron de GitHub**, para
juntar datos completos (24 h × 5 zonas) y después analizar el clima por hora del día y
zona. El cron de GitHub disparó ~7 de ~96 corridas en 4 días (ver diagnóstico en la
memoria del proyecto), y la tarea de Windows solo cubre las horas en que la laptop está
prendida (27 % de horas con dato).

## Metas, no metas y anti-metas

- **Metas:** una corrida por hora en la nube; secretos fuera del código y de la imagen;
  mínimo privilegio en IAM; aviso por correo si una ejecución falla; costo esperado
  0 USD con alerta de presupuesto; aviso también si una hora no corre nada;
  despliegue reproducible con scripts del repo.
- **No metas (esta fase):** CI/CD con Workload Identity Federation (va a "Próximos
  pasos" del README); migrar datos o cambiar de Neon; reescribir el README completo
  (se hará con 7–10 días de datos y el análisis).
- **Anti-metas:** un secreto dentro de la imagen, en un bucket, en logs o en el
  historial de la terminal; cuentas de servicio con rol Editor/Owner; que el ETL deje
  de correr sin que nadie se entere (el mismo problema que con GitHub).

## Restricciones y hechos verificados

- Facturación: cuenta nueva convertida **a pago desde el inicio** (sin el corte de los
  90 días de la prueba; el crédito no usado se conserva). La alta la hace Carlos.
- Capa gratuita (páginas oficiales de precios, 2026-12-16): Cloud Run Jobs 240,000
  vCPU-s y 450,000 GiB-s/mes por cuenta de facturación (uso estimado: 720 × 60 s ≈
  43,200 vCPU-s); Scheduler 3 tareas/mes por cuenta; Secret Manager 6 versiones activas
  y 10,000 accesos/mes; Artifact Registry 0.5 GB.
- Alertas de Monitoring: sin cobro hoy; Google empezará a cobrar **no antes del
  2027-09-01** (0.35 USD/mes por métrica referida en una política), con aviso a 90 y
  30 días. Cabe en el presupuesto, pero hay que tenerlo en cuenta.
- Neon está en AWS us-east-1 (Virginia). `.env.neon` y `local/` solo están en
  `.git/info/exclude`, no en `.gitignore`.
- Docker Desktop local construye `linux/amd64` (la arquitectura de Cloud Run).

## Enfoques considerados (construcción de la imagen)

| Enfoque | A favor | En contra |
|---|---|---|
| **A. Docker local + `docker push`** (elegido) | Se aprende Docker; se prueba la imagen antes de subirla; igual al flujo de la Fase 2 (Actions hace build/push) | Configura el helper de credenciales de Docker; sube ~60–80 MB por versión |
| B. Cloud Build (`gcloud builds submit`) | No depende de Docker local; 2,500 min gratis | Otro servicio, bucket y cuenta de servicio (por defecto con Editor); sin `.gcloudignore` subiría `.env.neon` a un bucket |
| C. `gcloud run jobs deploy --source .` | Un solo comando | Usa Cloud Build por dentro (mismo riesgo) y esconde Docker |

Carlos eligió **A**.

## Piezas de GCP y por qué cada una

- **Proyecto dedicado `weather-etl-cdmx`:** frontera de costos, permisos y borrado;
  no se mezcla con Citi Bike.
- **Cloud Run Job (no Service):** un *Service* es un servidor que espera peticiones
  HTTP y debe responder en un puerto; un *Job* es un contenedor que corre una tarea y
  termina, y su éxito o fallo lo da el código de salida. `run_etl.py` es lo segundo y
  ya devuelve 0/1/2.
- **Cloud Scheduler:** el "cron" administrado; cada hora hace una llamada autenticada a
  la API de Cloud Run para lanzar el job.
- **Artifact Registry:** guarda la imagen en la misma región; el job la descarga al
  arrancar.
- **Secret Manager:** guarda `DATABASE_URL` y `OPENWEATHER_API_KEY` cifrados, con
  versiones y registro de quién los lee; Cloud Run los inyecta como variables de entorno
  al ejecutar, así que nunca están en la imagen ni en el repo.
- **IAM y cuentas de servicio:** cada programa tiene su identidad con solo los permisos
  que necesita. Si no se indica, Cloud Run usa la cuenta por defecto de Compute, que
  suele tener Editor sobre todo el proyecto.
- **Cloud Monitoring:** alerta por correo cuando una ejecución falla.
- **Presupuesto (Billing):** alerta de 1 USD/mes al 50/90/100 %. Solo avisa; no corta
  el gasto.

## Diseño

**Región:** `us-east4` (Virginia, junto a Neon; Tier 1 de precios).

**Identidades (mínimo privilegio):**

| Cuenta de servicio | Para qué | Permisos (a nivel de recurso, no de proyecto) |
|---|---|---|
| `etl-runner` | Identidad con la que corre el job | `roles/secretmanager.secretAccessor` en cada uno de los 2 secretos |
| `etl-scheduler` | Identidad con la que Scheduler lanza el job | `roles/run.invoker` sobre el job |

Ninguna tiene llaves JSON: GCP les da credenciales de corta duración.

**Secretos:** `database-url` y `openweather-api-key`. Carlos captura los valores él
mismo; el script los lee de forma oculta (sin eco) y los manda por stdin
(`--data-file=-`), de modo que no quedan en el historial, en archivos ni en el contexto
de Claude. Se envían con `printf '%s'`, nunca con `echo`: un salto de línea al final
rompería la URL o la key, y el log solo mostraría el tipo de error. El job usa la
versión `latest`, así que rotar un secreto no requiere redesplegar; al rotar, se
destruye la versión anterior (cada versión activa cuenta contra las 6 gratuitas).

Nota (decisión previa, se mantiene): `run_etl.py` aplica el esquema en cada corrida
(`ensure_schema`), así que `DATABASE_URL` es del rol dueño de la base; quien pueda leer
ese secreto tiene acceso de dueño a Neon. Por eso solo `etl-runner` lo lee.

**Imagen:**
- `Dockerfile` sobre `python:3.12-slim` **fijada por digest** (Dependabot la mantiene
  al día, como ya hace con las actions); `pip install --require-hashes -r
  requirements.txt`; copia solo `run_etl.py`, `src/` y `sql/`; corre como usuario sin
  privilegios; `CMD ["python", "run_etl.py"]`.
- `.dockerignore` con lista de exclusión amplia: `.env*`, `local/`, `.venv/`, `.git/`,
  `tests/`, cachés.
- Etiqueta = SHA corto del commit (nunca solo `latest`), para saber qué código corre.
- Política de limpieza en Artifact Registry: una regla *Keep* (5 versiones más
  recientes) **más** una regla *Delete* (lo demás); una regla Keep sola no borra nada.
  Se aplica con `--no-dry-run` (por defecto queda en simulación).
- Dependabot: agregar el ecosistema `docker` (hoy solo tiene `github-actions` y `pip`),
  si no el digest fijado se queda viejo.

**Job `weather-etl`:** 1 tarea, 1 vCPU, 512 MiB, timeout 5 min, `max-retries` 1,
secretos como variables de entorno, `ETL_TRIGGER=cloud_scheduler`.

**Corridas parciales (decisión de Carlos):** se conserva el código de salida 2. Cloud
Run lo trata como fallo y reintenta una vez, lo que suele recuperar la zona que faltó
por un error pasajero. La alerta de fallo solo llega si el reintento también falla.
Cada intento deja su propia fila en `pipeline_runs`.

**Scheduler `weather-etl-horario`:** `17 * * * *`, zona `America/Mexico_City`, POST a
`…/jobs/weather-etl:run` con token OAuth de `etl-scheduler`.

**Código (primero la prueba en cada cambio):**
- `triggered_by` = `ETL_TRIGGER` → `GITHUB_EVENT_NAME` → `'local'`. Una ejecución
  manual en la nube usará `ETL_TRIGGER=manual` como override.
- `connect_timeout=10` en la conexión a Postgres (`src/load.py:98` no tiene). Sin él,
  una conexión colgada puede esperar minutos, el job muere por el timeout de 5 min y
  `pipeline_runs` no registra la corrida. Peor caso de extracción hoy: 5 × (3 × 10 s +
  6 s de espera) = 180 s, dentro del timeout.
- No subir el nivel de log a DEBUG: urllib3 imprimiría URLs con `appid`.

**Alertas (canal de correo), dos políticas:**
- *Fallo:* ejecuciones del job que terminan en fallo, medidas por *ejecución* y no por
  intento, para que un intento que el reintento resuelve no mande correo.
- *Ausencia (decisión de Carlos):* 2 horas sin ninguna ejecución completada. Cubre el
  caso en que Scheduler no lanza nada (permiso roto, job pausado, facturación
  desactivada), que la alerta de fallo no ve.
- Costo: hoy 0. Desde que Google cobre las alertas (no antes del 2027-09-01), unos
  0.70 USD/mes; para entonces subir el presupuesto a 2 USD/mes.

**Scripts del repo (bash, carpeta `deploy/`):**
- `setup_gcp.sh` — una sola vez e idempotente: habilitar APIs, repositorio y política
  de limpieza, cuentas de servicio, secretos y sus permisos, canal de alertas y
  presupuesto.
- `schedule_job.sh` — Scheduler y políticas de alerta (se separó de `setup_gcp.sh`
  durante la implementación porque necesita que el job ya exista).
- `deploy_job.sh` — cada versión: build, push, crear o actualizar el job. La prueba
  local con `--dry-run` se hace a mano antes (ver abajo); el script no la corre.
- Variables (proyecto, región) arriba de cada script; ningún secreto en ellos.
- `deploy_job.sh` se niega a construir si el árbol de git no está limpio (si no, la
  etiqueta SHA no corresponde al código de la imagen).
- La prueba local usa `docker run --rm --env-file .env <imagen> --dry-run`: los valores
  no pasan por la línea de comandos ni por el historial, y `--rm` borra el contenedor
  (y con él lo que mostraría `docker inspect`).
- Quién despliega: Carlos con su cuenta (Owner del proyecto) en la Fase 1. Los roles
  acotados de un desplegador (`run.developer`, `artifactregistry.writer`,
  `iam.serviceAccountUser` sobre `etl-runner`) se documentan para la cuenta de la Fase 2.

**CI:** agregar un paso que construya la imagen (sin subirla) para detectar un
`Dockerfile` roto en cada PR.

## Verificación y cierre

1. Prueba local: `docker run` de la imagen con `--dry-run`.
2. Ejecución manual en la nube y revisión de logs (sin secretos visibles).
3. 24 h de corridas, medidas por **datos**, no por filas de `pipeline_runs` (durante la
   transición pueden coincidir Scheduler, `etl.yml` y la tarea de Windows en el minuto
   17, y un reintento agrega otra fila): cada hora con 5/5 zonas, y corridas filtradas
   por `triggered_by = 'cloud_scheduler'` (consulta SQL para el SQL Editor de Neon).
   Carlos revisa además el consumo de cómputo en la consola de Neon: 720 despertares al
   mes gastan horas de cómputo del plan gratuito (sin verificar cuánto).
4. Solo entonces, y con OK explícito de Carlos en cada paso: borrar
   `.github/workflows/cron_prueba.yml`, quitar la tarea de Windows "ETL clima CDMX
   (temporal)" y borrar `local/` y `.env.neon`. El `schedule` de `etl.yml` se queda
   como complemento.
5. README: Workload Identity Federation en "Próximos pasos".

## Lo que queda al implementador

Nombres exactos de métricas y flags de gcloud (verificar en la documentación vigente);
contenido exacto del `.dockerignore`; forma de pedir los secretos en el script;
instalación de gcloud (con OK de Carlos antes de instalar o configurar).
