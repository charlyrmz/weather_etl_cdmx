# Pipeline ETL: clima de la CDMX y su zona metropolitana

Pipeline de extracción, transformación y carga (ETL) que cada hora consulta
el clima de cinco zonas de la Ciudad de México y su zona metropolitana en la
API de OpenWeatherMap, lo limpia con Python y lo guarda en PostgreSQL (Neon).
Corre en Google Cloud como un Cloud Run Job lanzado por Cloud Scheduler,
tiene alertas por correo para corridas fallidas y para cuando deja de correr,
y los cambios que llegan a `main` se despliegan solos, sin llaves de Google
Cloud guardadas en GitHub.

Es parte de mi portafolio de ingeniería de datos. El objetivo no es solo que
el código funcione, sino operar un pipeline real y documentar el porqué de
cada decisión, con evidencia de sus propios datos.

**Stack:** Python · PostgreSQL (Neon) · psycopg2 · Docker · Cloud Run Jobs · Cloud Scheduler · Secret Manager · Cloud Monitoring · Workload Identity Federation · pandas · matplotlib · pytest · GitHub Actions

<p align="center">
  <img src="docs/img/temperatura_por_hora.png" alt="Temperatura promedio por hora del día en cinco zonas de la CDMX y su zona metropolitana. Las cinco curvas suben de unos 11 a 13 °C a las 06:00 hasta unos 22 a 23 °C a las 15:00. Ecatepec Centro, destacada en azul, es la más fría de 00:00 a 06:00." width="700">
</p>

<p align="center"><em>Promedio de 8 a 9 días por hora, del 16 al 24 de diciembre de 2026: Ecatepec es la zona más fría de madrugada. La gráfica sale de <code>analysis/weather_analysis.ipynb</code>.</em></p>

## Arquitectura

```mermaid
flowchart LR
    S["Cloud Scheduler<br/>minuto 17 de cada hora"] --> J["Cloud Run Job<br/>run_etl.py"]
    A["API de<br/>OpenWeatherMap"] --> J
    K["Secret Manager"] --> J
    J --> N[("PostgreSQL<br/>en Neon")]
    J -. "ejecuciones" .-> M["Cloud Monitoring<br/>alertas por correo"]
    G["GitHub Actions<br/>push a main"] -- "imagen" --> R["Artifact Registry"]
    G -- "actualiza y verifica" --> J
    R --> J
    N -- "rol de solo lectura" --> C["CSV y notebook<br/>de análisis"]
```

Dentro del job, cada etapa vive en su propio módulo. Así la extracción y la
transformación se prueban sin una base de datos ni llamadas reales a la API.

```
run_etl.py             # orquesta las etapas, registra la corrida y devuelve el código de salida
src/
├── config.py          # lee las variables de entorno y falla de inmediato si falta una
├── locations.py       # las cinco zonas y sus coordenadas
├── extract.py         # llama a la API, con reintentos para errores pasajeros
├── transform.py       # valida, convierte unidades y arma los registros
├── load.py            # aplica el esquema, carga en una transacción y guarda la bitácora
└── redaction.py       # quita secretos de los mensajes de error
sql/
├── schema.sql         # las tres tablas
└── checks/            # consulta de cobertura de las últimas 24 horas
deploy/
├── config.sh          # nombres de proyecto, región y cuentas de servicio
├── setup_gcp.sh       # una vez: APIs, registro, cuentas, secretos, canal de alertas y presupuesto
├── setup_wif.sh       # una vez: identidad de GitHub Actions y sus permisos
├── deploy_job.sh      # prueba, despliega, verifica y restaura si algo falla
├── deploy_window.sh   # evita desplegar cerca del minuto 17
├── schedule_job.sh    # programa la corrida horaria y las alertas
├── cleanup_policy.json  # conserva las 5 imágenes más recientes
└── monitoring/        # las dos políticas de alerta
analysis/
├── export_data.py     # exporta la base a data/*.csv con un rol de solo lectura
├── metrics.py         # cobertura, temperatura por hora y latencia, con pandas
└── weather_analysis.ipynb  # el análisis, sobre los CSV del repositorio
data/                  # lecturas y corridas exportadas a CSV
tests/                 # pruebas del ETL, de los scripts de despliegue y de los workflows
.github/workflows/
└── ci.yml             # pruebas y despliegue
```

## Fuente de datos

Los datos vienen del endpoint
[Current weather](https://openweathermap.org/current) de OpenWeatherMap
(`/data/2.5/weather`), que responde un JSON por coordenada. Cada corrida
hace una llamada por zona:

| Zona | Municipio o alcaldía | Ubicación en la zona metropolitana |
|---|---|---|
| Centro Histórico | Cuauhtémoc, CDMX | Centro |
| Tlalpan Centro | Tlalpan, CDMX | Sur |
| Iztapalapa Centro | Iztapalapa, CDMX | Oriente |
| Ecatepec Centro | Ecatepec de Morelos, Edo. Méx. | Norte |
| Naucalpan Centro | Naucalpan de Juárez, Edo. Méx. | Poniente |

**Límite de la fuente:** el clima actual de OpenWeatherMap sale de un modelo;
no hay una estación meteorológica por zona. Una diferencia de alrededor de
1 °C entre zonas puede venir del modelo y no de un microclima real.

### Esquema

`locations` guarda las zonas y `weather_readings`, una fila por zona y
medición:

| Columna de `weather_readings` | Tipo | Origen en la API |
|---|---|---|
| `reading_id` | serial | llave primaria (la genera la base) |
| `location_id` | integer | llave foránea a `locations` |
| `recorded_at` | timestamptz | `dt`: hora de la medición según la API |
| `temperature_c`, `feels_like_c` | numeric(5,2) | `main.temp` y `main.feels_like`, de Kelvin a Celsius |
| `humidity_pct` | smallint | `main.humidity` |
| `pressure_hpa` | smallint | `main.pressure` |
| `wind_speed_ms` | numeric(5,2) | `wind.speed` |
| `weather_main`, `weather_description` | varchar | `weather[0].main` y `weather[0].description` |
| `ingested_at` | timestamptz | hora de la carga (la pone la base) |

`pipeline_runs` es la bitácora: una fila por intento de corrida, con inicio,
fin, estado (`ok`, `partial` o `failed`), quién la lanzó, cuántos registros
pasó cada etapa y el error, si lo hubo.

## Decisiones de diseño

### Del cron de GitHub a Cloud Run

La primera versión programada corría con el `schedule` de GitHub Actions, que
casi no disparaba. Entre su creación y la primera corrida de Cloud Scheduler (del 11
al 16 de diciembre de 2026, hora de la CDMX) corrió **6 veces de unas 101
esperadas**. Para descartar un error en el workflow publiqué otro mínimo, que
solo hacía un `echo` cada 5 minutos: corrió 8 veces en cuatro días y medio,
cuando tocaban cerca de 1,300. El problema no estaba en el código del ETL.

Mientras tanto, una tarea programada de Windows cubría las horas en que mi
laptop estaba prendida. Aun sumando las dos, menos de un tercio de las horas quedó completo:

| Horas | Antes (GitHub y Windows) | Con Cloud Run |
|---|---|---|
| Total del periodo | 102 | 201 |
| Completas (dato de las 5 zonas) | 29 (28.4 %) | 200 (99.5 %) |
| Incompletas (dato de algunas zonas) | 1 | 0 |
| Sin ningún dato | 72 | 1 |

El corte es el 16 de diciembre a las 02:00, y la medición llega al 24 de
diciembre a las 10:00. Las 200 horas completas tienen además su propia corrida
correcta de Cloud Scheduler: ninguna se completó gracias a otro origen. La
única hora vacía fue una caída de la API (ver "Alertar también el silencio").

Elegí un Cloud Run **Job** y no un *Service* porque el ETL es una tarea que
empieza y termina, no un servidor que espera peticiones, y su código de
salida ya dice si salió bien.

El workflow de GitHub (`etl.yml`) siguió unos días como complemento, hasta que
los datos mostraron que sobraba: del 16 al 22 de diciembre, Cloud Run tuvo al
menos una ejecución exitosa en las 143 horas medidas, y las 25 corridas
programadas de GitHub no cubrieron ninguna que faltara. Lo retiré, y con él la
conexión a la base que estaba guardada en GitHub. En las horas en que corrieron
los dos suele haber una segunda lectura, con otra hora de medición; el análisis
promedia primero dentro de cada hora para que no pese doble.

### Alertar también el silencio

Una alerta de fallo no sirve si el pipeline ni siquiera arranca, que es
justo lo que pasaba con GitHub. Por eso hay dos, ambas por correo:

- **Ejecución fallida:** cuenta ejecuciones, no intentos. Cloud Run reintenta
  una vez, y si el reintento lo resuelve no llega ningún correo.
- **Ausencia:** dos horas sin ninguna ejecución terminada.

La primera versión de la alerta de ausencia dio dos falsos positivos con el
job funcionando bien. La métrica de Cloud Run tiene una serie por cada
resultado (`succeeded`, `failed`) y la ausencia se evalúa **por serie**: tras
el fallo que provoqué para probar la otra alerta, bastaron dos horas sin
fallos para que `failed` contara como ausente. Se corrigió sumando las series
antes de evaluar:

```yaml
perSeriesAligner: ALIGN_DELTA
crossSeriesReducer: REDUCE_SUM
groupByFields:
  - resource.labels.job_name
```

La alerta de fallo se comprobó primero con un fallo provocado y después con
uno real. El 24 de diciembre a las 04:17, OpenWeatherMap dejó de responder
bien en las cinco zonas: tiempos de espera agotados, errores 502 y conexiones
cortadas. La caída cubrió los dos intentos del job, unos cinco minutos, y el
correo llegó a las 04:31. La corrida de las 05:17 ya salió bien. Esa hora se
queda vacía: la API solo da el clima actual, y rellenarla sería inventar el
dato.

La alerta de ausencia todavía no se ha probado con una ausencia real (ver
"Próximos pasos").

### Desplegar sin llaves de Google Cloud

Una llave JSON guardada como secreto en GitHub sirve hasta que alguien la
revoca, y quien la copie puede desplegar. En su lugar uso Workload Identity
Federation: GitHub firma un token que dice qué repositorio, rama y evento lo
pidió, y GCP lo cambia por credenciales temporales. El proveedor exige las
tres condiciones:

| Condición | Valor | Por qué |
|---|---|---|
| `repository_id` | el ID de este repositorio | el nombre de un repositorio borrado lo puede registrar otra persona; el ID no se reutiliza |
| `ref` | `refs/heads/main` | un pull request no puede desplegar |
| `event_name` | `push` | `workflow_run` y `pull_request_target` también corren con la referencia de `main`, aunque los provoque un pull request ajeno |

Hay tres cuentas de servicio, y cada una recibe permisos sobre recursos
específicos, nunca sobre el proyecto:

| Cuenta | Para qué | Permisos |
|---|---|---|
| `etl-runner` | correr el job | leer sus dos secretos |
| `etl-scheduler` | lanzar el job | `run.invoker` sobre el job |
| `etl-deployer` | desplegar | `run.developer` sobre el job, `artifactregistry.writer` sobre el repositorio de imágenes, `iam.serviceAccountUser` sobre `etl-runner` |

GitHub suplanta a `etl-deployer`, en vez de recibir los roles directamente,
porque
[Cloud Run no admite ese acceso directo](https://docs.cloud.google.com/iam/docs/federated-identity-supported-services).

**Límites conocidos:** quien puede cambiar la imagen que corre como
`etl-runner` puede leer sus secretos; por eso `main` está protegida y todo
entra por pull request con el CI en verde. En GitHub solo queda la API key, en
un *environment* limitado a `main`: un workflow de otra rama no puede leerla.
La conexión a la base vive solo en Secret Manager. El límite que queda es que
`main` no exige aprobaciones: hoy soy el único colaborador; si se suma alguien,
habría que pedir al menos una.

### Un despliegue no debe costar una hora de datos

El clima actual que no se guarda a su hora no se vuelve a pedir después, así
que `deploy_job.sh` protege la corrida del minuto 17:

1. **Compara:** si no cambió nada de la imagen ni de la configuración del job
   (por ejemplo, solo este README), termina sin desplegar.
2. **Prueba antes:** corre la imagen nueva con `--dry-run`, que llama a la API
   real y no toca la base.
3. **Espera la ventana segura:** solo actualiza entre los minutos 20 y 04.
   Actualizar, verificar y restaurar tienen un límite de tiempo, y juntos
   caben en los 12 minutos entre el cierre de la ventana y el minuto 17.
4. **Verifica después:** ejecuta el job una vez, con sus secretos y la base
   reales. Esa corrida queda en la bitácora como `deploy`, para no confundirla
   con una horaria.
5. **Restaura si algo falla:** intenta volver a la definición anterior
   completa (imagen, memoria, secretos). Si no puede, restaura al menos la
   imagen, y si tampoco, da el comando para hacerlo a mano.

La restauración está cubierta por pruebas que simulan `gcloud` y `docker`,
pero no se ha probado en GCP. Tampoco revierte la base: un cambio de
esquema debe ser compatible con la versión anterior.

### Carga idempotente y en una sola transacción

Los reintentos y las corridas manuales son inevitables, así que la misma
medición no debe guardarse dos veces. Lo garantiza la base, no el código, con
`UNIQUE (location_id, recorded_at)`. Pasó con datos reales: dos corridas con
cuatro minutos de diferencia, y en la segunda la API devolvió la misma
medición para cuatro zonas.

| Corrida (UTC) | Extraídas | Nuevas | Duplicadas omitidas |
|---|---|---|---|
| 2026-12-15 05:13 | 5 | 5 | 0 |
| 2026-12-15 05:17 | 5 | 1 | 4 |

El alcance es ese: una medición, no una hora. La API casi siempre devuelve
una hora de medición nueva, y entonces la segunda corrida sí agrega lecturas.
No las descarto porque son mediciones distintas; se agrupan en el análisis.

Las dos tablas resuelven el conflicto de forma distinta a propósito:

```sql
-- Zonas: DO UPDATE, porque con DO NOTHING el RETURNING omite las filas que
-- ya existían, y hace falta el location_id de todas.
ON CONFLICT (name, municipio) DO UPDATE SET latitude = EXCLUDED.latitude, ...
RETURNING location_id, name, municipio

-- Lecturas: DO NOTHING. RETURNING solo trae las nuevas, y así se cuentan.
ON CONFLICT (location_id, recorded_at) DO NOTHING
RETURNING reading_id
```

Zonas y lecturas van en una sola transacción: si algo falla a la mitad, se
revierte todo. La bitácora va en otra, para que una carga fallida también
quede registrada.

### Fallos visibles, con los secretos fuera de los logs

Si una zona falla, las demás se cargan. El resultado se comunica con el
código de salida, que es lo que lee Cloud Run:

| Código | Significado | `status` en la bitácora |
|---|---|---|
| 0 | las cinco zonas se procesaron | `ok` |
| 1 | fallo: no hay base, no se extrajo nada, o falló la carga o la bitácora | `failed`, si se pudo registrar |
| 2 | corrida parcial: faltó alguna zona | `partial` |

Una corrida parcial cuenta como fallo a propósito: Cloud Run la reintenta una
vez, y con eso puede recuperar la zona que faltó por un error pasajero. Si no
hay conexión con la base o no se puede aplicar el esquema, el programa
termina antes de llamar a la API: ese caso no deja fila en la bitácora, pero
sí un código 1.

Los mensajes de error son un riesgo aparte. `requests` incluye la URL
completa, con la llave de la API, y el controlador de PostgreSQL puede copiar
partes de la cadena de conexión. Como los logs de GitHub Actions de un
repositorio público también son públicos, `redaction.py` limpia esos textos
antes de registrarlos. Es una red de seguridad, no una garantía; por eso, de
un error de conexión el log solo muestra el tipo, nunca el mensaje.

### Otras decisiones

| Decisión | Por qué |
|---|---|
| SQL directo con `psycopg2`, no un ORM | Control fino de los `ON CONFLICT` y del `RETURNING`; el ORM ya lo practiqué con Django |
| `TIMESTAMPTZ` en todas las fechas | Guarda el instante exacto; el resultado no depende de la zona horaria de la sesión |
| Zonas en su propia tabla | El nombre y las coordenadas no se repiten en cada lectura |
| Descartar una lectura sin temperatura u hora; aceptar `NULL` en lo demás | Sin esos dos datos la lectura no sirve; que falte la humedad no la invalida |
| Convertir de Kelvin a Celsius en `transform.py` | La API puede hacerlo con `units=metric`; lo hago a mano para practicar la transformación |
| Pruebas de carga con PostgreSQL real, no simulado | Lo que se prueba es el SQL: conflictos, transacciones y tipos. Usan un esquema temporal que se borra al final |
| Dependencias con versión y hash, actions por SHA e imagen base por *digest* | Una versión alterada o movida no entra sin aviso; Dependabot propone las actualizaciones por pull request |
| Analizar CSV exportados, no la base | Cualquiera puede repetir el análisis sin credenciales; la exportación usa un rol de solo lectura |

## Resultados del análisis

Son 1,344 lecturas y 273 corridas, del 11 al 24 de diciembre de 2026. El
análisis completo está en
[`analysis/weather_analysis.ipynb`](analysis/weather_analysis.ipynb).

**Cobertura: ¿sirvió mover la ejecución a Cloud Run?** Sí: las horas completas
pasaron de 28.4 % a 99.5 %. En 201 horas solo se perdió una, por una caída de
la API.

**Temperatura: ¿cómo cambia por hora del día en cada zona?** Con los datos
desde el 16 de diciembre, entre 8 y 9 días por cada hora:

- Ecatepec es la zona más fría en cada hora de 00:00 a 06:00, en promedio
  1.0 °C por debajo de las otras cuatro. Es un patrón constante en estos
  datos, pero no prueba un microclima: 1 °C es el margen que puede venir del
  modelo de la API.
- No hay una zona "más cálida": Naucalpan y el Centro Histórico difieren en
  0.04 °C.
- Las zonas se parecen mucho: al comparar sus promedios por hora, la mayor
  diferencia es de 1.8 °C, a las 05:00.

Con solo 1 o 2 días por hora, la ventaja de Ecatepec parecía de 1.8 °C. Al
juntar más días bajó a 1.0 °C, y por eso esperé antes de publicar la cifra.

**Latencia: ¿cuánto tarda en guardarse un dato?** El 84 % de las lecturas se
guarda en un minuto o menos desde la hora que reporta la API, y la mediana es
de 0 minutos. El máximo, 14.5 minutos, no es lentitud del ETL, cuya corrida
exitosa más larga duró 11.7 segundos: son respuestas en las que la API entregó
una medición ya atrasada.

**Límites:** son 8 a 9 días de diciembre, en temporada seca, así que no dicen
nada de las lluvias ni del resto del año.

## Cómo correrlo

### 1. Instalación

Requiere Python 3.12 o superior, Docker y una
[API key gratuita de OpenWeatherMap](https://openweathermap.org/api).

```bash
git clone https://github.com/charlyrmz/weather_etl_cdmx.git
cd weather_etl_cdmx
python -m venv .venv
source .venv/bin/activate        # en Windows (PowerShell): .venv\Scripts\Activate.ps1
pip install --require-hashes -r requirements-dev.txt
```

### 2. Configuración

Copia `.env.example` a `.env` y llena la API key y las credenciales de la
base local. Si ya usas el puerto 5432, pon `POSTGRES_PORT=5433`. El archivo
`.env` está en `.gitignore`: no se sube al repositorio.

```bash
cp .env.example .env
docker compose up -d
```

Para usar una base en la nube, define `DATABASE_URL` (con
`sslmode=require`): tiene prioridad sobre las variables `POSTGRES_*`.

### 3. Correr el pipeline

```bash
python run_etl.py --dry-run   # extrae y transforma, sin tocar la base
python run_etl.py             # corrida completa
```

### 4. Correr las pruebas

```bash
pytest
```

Las pruebas de carga usan la base del paso 2 y se omiten si no hay ninguna
disponible.

### 5. Repetir el análisis

El notebook solo lee los CSV de `data/`, así que no necesita credenciales.
Sus dependencias van aparte, para no agrandar la imagen del ETL. Ese archivo
está probado en Windows y Linux; en macOS le falta una dependencia
(`appnope`):

```bash
pip install --require-hashes -r requirements-analysis.txt
pytest analysis/tests
jupyter nbconvert --to notebook --execute --inplace analysis/weather_analysis.ipynb
```

Para exportar datos nuevos, `python -m analysis.export_data` lee la base con
`ANALYSIS_DATABASE_URL`, que se agrega a `.env`: la conexión de un rol creado
aparte, que solo necesita `SELECT` sobre las tres tablas.

### 6. Desplegar en Google Cloud

Los scripts son de bash (en Windows, Git Bash). Antes de empezar hacen falta:

- un proyecto de Google Cloud con facturación vinculada, y `gcloud` con el
  componente `beta`, autenticado con una cuenta Owner;
- Docker corriendo y la API key en `.env`;
- en GitHub, un *environment* `produccion` con el secreto
  `OPENWEATHER_API_KEY`, que usa el despliegue. Se limita a `main` con
  *Selected branches*; *Protected branches only* no reconoce los rulesets.
  Hay que crearlo antes del primer push: si no existe, GitHub lo crea sin
  límite de rama;
- los valores propios en `deploy/config.sh`, incluido el ID del repositorio
  de GitHub, con el cambio en un commit: `deploy_job.sh` exige el árbol de git
  limpio.

La primera vez se corren en este orden:

```bash
BILLING_ACCOUNT_ID=... ALERT_EMAIL=... bash deploy/setup_gcp.sh
gcloud auth configure-docker us-east4-docker.pkg.dev
bash deploy/deploy_job.sh
bash deploy/schedule_job.sh
bash deploy/setup_wif.sh
```

`setup_gcp.sh` pide los dos secretos por teclado, sin mostrarlos, y crea un
presupuesto que avisa del gasto, pero no lo corta. `setup_wif.sh` imprime al
final el proveedor de identidad que va en el job `deploy` de
`.github/workflows/ci.yml`, junto con la cuenta desplegadora. Desde ahí, cada
push a `main` que cambie la imagen o la configuración del job se despliega
solo.

Para volver a una versión anterior se apunta el job a su imagen, cuya
etiqueta es el hash corto del commit:

```bash
gcloud run jobs update weather-etl --region=us-east4 --project=weather-etl-cdmx \
  --image=us-east4-docker.pkg.dev/weather-etl-cdmx/weather-etl/weather-etl:HASH
```

Eso solo cambia la imagen, no la memoria ni los secretos, y el registro
conserva las 5 más recientes. Luego hay que revertir el commit en `main`; si
no, el siguiente despliegue volvería a subir el error.

## Integración y despliegue continuos

[`ci.yml`](.github/workflows/ci.yml) corre en cada pull request y en cada
push a `main`:

| Job | Qué comprueba |
|---|---|
| `lint` | `ruff` (errores y formato) y `shellcheck` en los scripts de despliegue |
| `docker` | la imagen se construye y arranca |
| `tests` | las pruebas del ETL en Python 3.12 y 3.15, con PostgreSQL 16 real |
| `analysis` | las pruebas de las métricas y el notebook completo, de principio a fin |
| `deploy` | solo en `main` y si todo lo anterior pasó: despliega a Cloud Run |

El token de GitHub solo puede leer el código; `deploy` es el único job que
además puede pedir la identidad para GCP.

## Próximos pasos

- Probar la alerta de ausencia con una ausencia real, pausando Cloud
  Scheduler unas dos horas y media.
- Migraciones versionadas con Alembic: hoy el esquema se aplica con
  `IF NOT EXISTS`, que no alcanza para cambiar tablas que ya tienen datos.
- Separar el rol que crea las tablas del que carga los datos: hoy el ETL usa
  una sola credencial para ambas cosas.
- Agregar el pronóstico a 5 días y compararlo con lo que después se registró.
- Exponer los datos con una API en Django REST Framework.

## Cómo se construyó

Desarrollé este proyecto en colaboración con
[Claude](https://www.anthropic.com/claude) (Anthropic), usándolo como
compañero de *pair programming*. Yo definí el alcance, cuestioné las
propuestas, revisé los cambios y tomé las decisiones finales. Claude aportó
propuestas de arquitectura, implementación, revisión de código y
explicaciones de los conceptos detrás de cada etapa.

Varias de las decisiones más importantes salieron de operar el pipeline y
revisar sus datos:

- **Un cron que no corre no avisa:** los workflows programados terminaban en
  verde, pero casi nunca arrancaban. Solo se vio al contar las corridas, y de
  ahí salieron la migración a Cloud Run y la alerta de ausencia.
- **Una alerta también se equivoca:** los falsos positivos de la alerta de
  ausencia obligaron a entender cómo evalúa Cloud Monitoring cada serie.
- **Idempotente no significa una fila por hora:** al contrastar este README
  con los datos apareció que dos corridas en la misma hora casi siempre
  guardan dos lecturas, porque la API cambia la hora de medición.
- **Medir los datos no basta para medir el pipeline:** una corrida manual
  puede completar una hora en la que falló la programada. El análisis cuenta
  por separado las horas con una corrida correcta de Cloud Scheduler.
- **Un lock depende de dónde se genera:** el del análisis, creado en Windows,
  omitía dos paquetes que Linux sí necesita. Una revisión lo detectó antes de
  que rompiera el CI, y ahora se fijan a mano.
- **Revisión independiente:** agentes revisores separados examinaron las
  ramas de la migración y del análisis. Entre otras cosas, señalaron que las alertas
  debían filtrarse por job y que faltaba probar en el CI que la imagen
  arrancara.

Los diseños y planes de cada etapa están en
[`docs/superpowers/`](docs/superpowers/).
