# Análisis de los datos de clima: plan de implementación

> **Para agentes:** sub-skill requerida: superpowers:subagent-driven-development o
> superpowers:executing-plans, tarea por tarea. Los pasos usan casillas (`- [ ]`).

**Meta:** exportar los datos de Neon a CSV con un rol de solo lectura y analizarlos en un
notebook reproducible (cobertura por época, temperatura por hora y zona, frescura del dato).

**Arquitectura:** `analysis/export_data.py` (única pieza con acceso a la base) escribe
`data/*.csv`; `analysis/metrics.py` tiene funciones puras de pandas probadas con pytest;
`analysis/weather_analysis.ipynb` solo carga los CSV, llama a `metrics` y grafica. Un job
de CI nuevo corre las pruebas y ejecuta el notebook sobre los CSV del repo.

**Stack:** Python 3.15, pandas 3.1.2, matplotlib 3.11.2, nbconvert 7.18.0, ipykernel
7.4.0, psycopg2 (ya fijado), pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-analisis-datos-design.md`

## Restricciones globales

- Zona horaria del análisis: `America/Mexico_City`. Zonas esperadas por hora: 5.
- Inicio de la época Cloud Run: la hora local `2026-12-16 02:00` (primera corrida
  `cloud_scheduler` a las 02:17). Antes = `"antes"`, desde ahí = `"despues"`.
- La hora de una lectura se toma de `recorded_at` truncado a la hora local (igual que
  `sql/checks/cobertura_por_hora.sql`).
- Acceso a Neon solo con `ANALYSIS_DATABASE_URL` (rol de solo lectura); nunca caer en
  `DATABASE_URL`, nunca imprimir la URL. Claude nunca lee `.env`.
- Dependencias del análisis en `requirements-analysis.in` → `requirements-analysis.txt`
  con `pip-compile -q --allow-unsafe --generate-hashes --strip-extras
  requirements-analysis.in`, generado en Windows (conserva `colorama`).
- Identificadores en inglés; comentarios, docstrings, notebook y commits en español; sin
  Co-Authored-By. `ruff check .` y `ruff format --check .` deben pasar (incluye el
  notebook).
- `analysis/` y `data/` fuera de la imagen Docker. El README no se toca en este plan.

## Enfoque de revisión

1. **Dos lecturas de la misma zona en la misma hora** (el `schedule` de `etl.yml` sigue
   disparando a veces): la cobertura cuenta la zona una vez y el promedio por hora del
   día no le da doble peso a esa hora. → pruebas en la Tarea 1 y la Tarea 2.
2. **Horas sin ninguna lectura:** deben aparecer en la cobertura con 0 zonas, o los
   huecos serían invisibles. → Tarea 1.
3. **Conversión UTC → CDMX:** una lectura a las 06:30 UTC pertenece a la hora 00:00
   local. → Tarea 1.
4. **Temperaturas nulas** (las columnas admiten NULL): se ignoran en los promedios sin
   romper nada. → Tarea 2.
5. **Sin `ANALYSIS_DATABASE_URL`:** la exportación falla con un mensaje claro, no usa
   `DATABASE_URL` aunque exista y no imprime ninguna URL. → Tarea 3.

---

### Tarea 1: dependencias, carga y cobertura (con su job de CI)

**Archivos:**
- Crear: `requirements-analysis.in`, `requirements-analysis.txt`, `analysis/__init__.py`,
  `analysis/metrics.py`, `analysis/tests/__init__.py`, `analysis/tests/test_metrics.py`
- Modificar: `.github/workflows/ci.yml` (job `analysis`)

**Interfaces:**
- Produce, en `analysis/metrics.py`:
  - `TZ = "America/Mexico_City"`, `EXPECTED_ZONES = 5`,
    `CLOUD_START = pd.Timestamp("2026-12-16 02:00", tz=TZ)`
  - `load_readings(path: Path) -> pd.DataFrame`: lee el CSV de lecturas; columnas
    `recorded_at` e `ingested_at` tz-aware en `TZ` (a partir de `recorded_at_utc` e
    `ingested_at_utc`, que vienen sin zona y en UTC); el resto tal cual.
  - `load_runs(path: Path) -> pd.DataFrame`: igual con `started_at`/`finished_at`.
  - `hourly_coverage(readings, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame`:
    índice = cada hora local en `[start, end)`; columnas `zones` (int, zonas distintas),
    `complete` (bool, `zones == EXPECTED_ZONES`), `epoch` (`"antes"`/`"despues"`).
  - `coverage_by_epoch(coverage) -> pd.DataFrame`: índice `epoch`; columnas `hours`,
    `complete_hours`, `empty_hours`, `pct_complete` (0–100, un decimal).
  - `gaps(coverage) -> pd.DataFrame`: un renglón por racha de horas incompletas
    consecutivas; columnas `start`, `end` (última hora incompleta), `hours`.

- [ ] **Paso 1: dependencias.** `requirements-analysis.in` con `-c requirements-dev.txt`,
  `-r requirements-dev.in`, `pandas==3.1.2`, `matplotlib==3.11.2`, `nbconvert==7.18.0`,
  `ipykernel==7.4.0` y un encabezado que explique para qué es y cómo se compila. Compilar
  con el comando de las restricciones; `.venv/Scripts/pip-sync requirements-analysis.txt`.
  Esperado: `python -c "import pandas, matplotlib"` funciona y `colorama` sigue en el lock.

- [ ] **Paso 2: pruebas que fallan** en `analysis/tests/test_metrics.py`, con DataFrames
  sintéticos construidos en la prueba (helper `_readings(rows)` que acepta
  `(zona, "AAAA-MM-DD HH:MM" en UTC)` y arma columnas como las de `load_readings`):
  - `test_load_readings_converts_utc_to_cdmx`: CSV temporal con
    `recorded_at_utc = 2026-12-16 06:30:00` → `recorded_at.hour == 0` y `tz` es `TZ`.
  - `test_hourly_coverage_counts_each_zone_once`: dos lecturas de "Tlalpan Centro" en
    la misma hora local → `zones == 1` en esa hora.
  - `test_hourly_coverage_includes_empty_hours`: lecturas a las 10:00 y 12:00 locales,
    rango 10:00–13:00 → 3 renglones, `zones` = `[n, 0, m]`.
  - `test_hourly_coverage_assigns_epoch`: horas 01:00 y 02:00 locales del 2026-12-16 →
    `["antes", "despues"]`.
  - `test_coverage_by_epoch_percentages`: 4 horas "despues", 3 completas, 1 vacía →
    `hours=4`, `complete_hours=3`, `empty_hours=1`, `pct_complete=75.0`.
  - `test_gaps_groups_consecutive_incomplete_hours`: completas 10, 13; incompletas 11, 12,
    14 → dos rachas: (11:00, 12:00, 2) y (14:00, 14:00, 1).

- [ ] **Paso 3:** `.venv/Scripts/python -m pytest analysis/tests -q` → FALLA (no existe
  `analysis.metrics`).

- [ ] **Paso 4: implementar** las funciones de la interfaz en `analysis/metrics.py`
  (cobertura: `recorded_at.dt.floor("h")`, `nunique` por hora y `reindex` sobre
  `pd.date_range(start, end, freq="h", inclusive="left")` con `fill_value=0`).

- [ ] **Paso 5:** pytest de `analysis/tests` → PASA; `pytest -q` (suite del ETL) sigue en
  43 pasan / 11 omitidas; ruff limpio.

- [ ] **Paso 6: job de CI `analysis`** en `ci.yml`: mismas actions fijadas por SHA que
  `lint`, Python 3.15, caché de pip, `pip install --require-hashes -r
  requirements-analysis.txt`, `pytest analysis/tests -q`. Comentario en español de para
  qué es.

- [ ] **Paso 7: commit** `feat: dependencias del análisis y métricas de cobertura`.

### Tarea 2: temperatura por hora, frescura y corridas

**Archivos:** modificar `analysis/metrics.py`, `analysis/tests/test_metrics.py`

**Interfaces:**
- Consume: `TZ`, `CLOUD_START`, la forma de `load_readings`/`load_runs` (Tarea 1).
- Produce:
  - `temperature_by_hour(readings, since: pd.Timestamp = CLOUD_START) -> pd.DataFrame`:
    índice `hour` 0–23, una columna por zona, °C promedio. Primero promedia por
    (zona, hora local truncada) y después por hora del día, para que dos lecturas en una
    misma hora no pesen doble.
  - `freshness_minutes(readings) -> pd.Series`: `(ingested_at - recorded_at)` en minutos
    (float).
  - `runs_by_trigger(runs) -> pd.DataFrame`: conteo por `epoch` (según `started_at`),
    `triggered_by` y `status`.

- [ ] **Paso 1: pruebas que fallan:**
  - `test_temperature_by_hour_averages_hours_not_readings`: día 1 a las 03:00 locales,
    Tlalpan con dos lecturas (10 °C y 12 °C); día 2 a las 03:00, una de 20 °C →
    `result.loc[3, "Tlalpan Centro"] == 15.5` (no 14.0).
  - `test_temperature_by_hour_ignores_nulls`: una lectura con `temperature_c` NaN y otra
    de 18 °C en la misma hora → `18.0`.
  - `test_temperature_by_hour_excludes_before_since`: una lectura antes de `CLOUD_START`
    no entra al promedio.
  - `test_freshness_minutes`: medida 10:05, cargada 10:17 → `12.0`.
  - `test_runs_by_trigger_counts_per_epoch`: dos `cloud_scheduler` "ok" después y un
    `schedule` "ok" antes → conteos 2 y 1 en sus épocas.
- [ ] **Paso 2:** pytest de `analysis/tests` → FALLAN las nuevas.
- [ ] **Paso 3:** implementar las tres funciones.
- [ ] **Paso 4:** pytest de `analysis/tests` → PASAN; ruff limpio.
- [ ] **Paso 5: commit** `feat: temperatura por hora, frescura del dato y corridas por origen`.

### Tarea 3: exportación con rol de solo lectura

**Archivos:**
- Crear: `analysis/export_data.py`, `analysis/tests/test_export_data.py`
- Modificar: `.dockerignore` (agregar `analysis/` y `data/`)

**Interfaces:**
- Produce:
  - `READINGS_SQL`, `RUNS_SQL` (constantes; SQL fijo, sin parámetros de usuario).
  - `get_database_url(env: Mapping[str, str]) -> str`: devuelve
    `env["ANALYSIS_DATABASE_URL"]`; si falta o está vacía, `SystemExit` con un mensaje
    que nombra la variable y no muestra ningún valor.
  - `export_tables(conn, out_dir: Path) -> dict[str, int]`: `conn.set_session(
    readonly=True)`, `SET TIME ZONE 'UTC'`, y `cursor.copy_expert("COPY (<sql>) TO STDOUT
    WITH CSV HEADER", archivo)` a `out_dir/"readings.csv"` y `out_dir/"runs.csv"`;
    devuelve renglones escritos por archivo (sin contar el encabezado).
  - `main() -> None`: `load_dotenv()`, URL de `get_database_url(os.environ)`,
    `psycopg2.connect(url, connect_timeout=10)`, exporta a `data/` (la crea), imprime
    solo los conteos.
- SQL (columnas que espera `load_readings`/`load_runs`):
  - Lecturas: `l.name AS location_name`, `r.recorded_at AT TIME ZONE 'UTC' AS
    recorded_at_utc`, `r.ingested_at AT TIME ZONE 'UTC' AS ingested_at_utc`,
    `temperature_c`, `feels_like_c`, `humidity_pct`, `pressure_hpa`, `wind_speed_ms`,
    `weather_main`, `weather_description`; `JOIN locations USING (location_id)`;
    `ORDER BY r.recorded_at, l.name`.
  - Corridas: `run_id`, `started_at`/`finished_at` como `*_utc` igual que arriba,
    `status`, `triggered_by`, `locations_expected`, `extracted`, `transformed`,
    `inserted`, `skipped`; **sin `error_message`** (puede traer fragmentos de errores de
    conexión; no hace falta para el análisis); `ORDER BY started_at`.

- [ ] **Paso 1: pruebas que fallan** (conexión falsa: un objeto que registra
  `set_session`, `execute` y escribe un CSV fijo en `copy_expert`):
  - `test_get_database_url_requires_analysis_variable`: `{"DATABASE_URL": "postgresql://
    secreto@x/db"}` → `SystemExit`; el mensaje contiene `ANALYSIS_DATABASE_URL` y no
    contiene `secreto`.
  - `test_get_database_url_returns_value`.
  - `test_export_tables_uses_readonly_session_and_utc`: `set_session` llamado con
    `readonly=True` y `SET TIME ZONE 'UTC'` ejecutado antes de cualquier `COPY`.
  - `test_export_tables_writes_both_files`: `readings.csv` y `runs.csv` existen en
    `tmp_path` y los conteos excluyen el encabezado.
  - `test_runs_sql_excludes_error_message`.
- [ ] **Paso 2:** pytest → FALLAN.
- [ ] **Paso 3:** implementar; `.dockerignore` con `analysis/` y `data/`.
- [ ] **Paso 4:** pytest de `analysis/tests` → PASAN; ruff limpio.
- [ ] **Paso 5: commit** `feat: exportación de Neon a CSV con un rol de solo lectura`.

### Tarea 4 (manual, Carlos): crear el rol, exportar y subir los CSV

- [ ] **Paso 1:** Claude le entrega a Carlos el SQL para el SQL Editor de Neon (base
  `neondb` o la que use el proyecto; Claude la confirma con él):
  `CREATE ROLE analisis_lectura WITH LOGIN PASSWORD '<la elige Carlos>';`
  `ALTER ROLE analisis_lectura SET default_transaction_read_only = on;`
  `GRANT CONNECT ON DATABASE <base> TO analisis_lectura;`
  `GRANT USAGE ON SCHEMA public TO analisis_lectura;`
  `GRANT SELECT ON locations, weather_readings, pipeline_runs TO analisis_lectura;`
- [ ] **Paso 2:** Carlos agrega `ANALYSIS_DATABASE_URL=postgresql://analisis_lectura:...
  ?sslmode=require` a su `.env` (Claude no lo lee) y corre
  `.venv\Scripts\python -m analysis.export_data`. Esperado: dos conteos, lecturas ≈ 5 ×
  horas con dato.
- [ ] **Paso 3 (Claude):** verificar el rol sin credenciales: un `INSERT` debe fallar
  (Carlos lo prueba en el SQL Editor conectado como `analisis_lectura`, o se omite si el
  editor no permite cambiar de rol). Revisar que los CSV no tengan columnas inesperadas.
- [ ] **Paso 4: commit** `data: primera exportación de lecturas y corridas`.

### Tarea 5: notebook e imagen del README

**Archivos:**
- Crear: `analysis/weather_analysis.ipynb`, `docs/img/temperatura_por_hora.png`
- Modificar: `.github/workflows/ci.yml` (paso que ejecuta el notebook)

**Interfaces:** consume todas las funciones de `analysis.metrics` (Tareas 1 y 2).

- [ ] **Paso 1: notebook**, en español, con este orden: (1) qué datos son y de dónde
  vienen, con la advertencia de que OpenWeatherMap interpola con un modelo; (2) cobertura
  por época (`coverage_by_epoch`, `gaps`, `runs_by_trigger`); (3) temperatura por hora del
  día y zona (tabla y gráfica de líneas, una por zona, solo desde `CLOUD_START`);
  (4) frescura del dato (`freshness_minutes().describe()`); (5) conclusiones con cifras y
  límites. La primera celda localiza la raíz del repo (`Path.cwd()` si tiene `data/`, si
  no su padre) y la agrega a `sys.path`, para que funcione igual desde Jupyter y desde
  nbconvert (que ejecuta en `analysis/`). La gráfica de la sección 3 se guarda en
  `docs/img/temperatura_por_hora.png` (rutas relativas a la raíz, dpi 150).
- [ ] **Paso 2:** ejecutar de principio a fin:
  `.venv/Scripts/jupyter nbconvert --to notebook --execute --inplace
  analysis/weather_analysis.ipynb`. Esperado: sin errores, salidas guardadas, imagen
  creada. `ruff check .` y `ruff format --check .` limpios.
- [ ] **Paso 3: CI:** en el job `analysis`, después de las pruebas: `jupyter nbconvert
  --to notebook --execute analysis/weather_analysis.ipynb --output-dir "$RUNNER_TEMP"`
  (falla si una celda falla; no modifica el repo).
- [ ] **Paso 4: commit** `feat: notebook de análisis e imagen de temperatura por hora`.
