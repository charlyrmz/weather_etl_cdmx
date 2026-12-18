# Diseño: análisis de los datos de clima

Fecha: 2026-12-17 · Estado: aprobado (enfoque y diseño aprobados en la conversación)

## Intención

Cerrar el proyecto con una conclusión sobre los datos y no solo con un pipeline que
funciona: mostrar SQL y pandas sobre datos reales, y producir la imagen y las cifras que
irán en el README. El análisis se construye ya, con los datos que hay (completos desde el
2026-12-16), y se vuelve a correr sin cambios cuando haya 7–10 días completos.

## Metas, no metas y anti-metas

- **Metas:**
  1. Cobertura y huecos por época: antes de la migración (cron de GitHub + tarea de
     Windows, 2026-12-12 a 12-15) y después (Cloud Run, desde 2026-12-16 02:17 CDMX).
  2. Temperatura por hora del día y zona (microclima; indicio inicial: de noche Tlalpan
     ~1.2 °C más fría).
  3. Frescura del dato: tiempo entre la medición que reporta la API (`recorded_at`) y la
     carga (`ingested_at`).
  4. Que cualquiera pueda repetir el análisis sin credenciales.
- **No metas:** pronósticos o modelos; dashboards interactivos; reescribir el README (va
  después, con 7–10 días de datos); tocar el ETL o su imagen Docker.
- **Anti-metas:** credenciales con permiso de escritura usadas para leer; cualquier
  secreto en el repo, en el notebook o en sus salidas; conclusiones de microclima
  presentadas sin advertir que OpenWeatherMap interpola con un modelo (no hay una
  estación por zona).

## Restricciones

- Neon solo se lee con un **rol de solo lectura** (`SELECT` sobre `locations`,
  `weather_readings` y `pipeline_runs`). Lo crea Carlos en el SQL Editor de Neon; su
  cadena de conexión va en `.env` como `ANALYSIS_DATABASE_URL` (Claude nunca lee `.env`).
- Todo el análisis en hora de `America/Mexico_City` (las columnas son `TIMESTAMPTZ`).
- Dependencias fijadas con hashes (pip-tools), como el resto del proyecto, en un lock
  propio para no inflar la imagen del ETL ni el entorno de pruebas del pipeline.
- Pruebas y CI desde el inicio (estándar de portafolio). Identificadores en inglés;
  comentarios, notebook y textos en español.

## Enfoques considerados

| Enfoque | Qué implica | Veredicto |
|---|---|---|
| **A. Exportar a CSV + notebook sobre los CSV** | Un script exporta las tablas a `data/` con el rol de lectura; el notebook solo lee CSV | **Elegido:** separa el acceso del análisis y es reproducible sin credenciales |
| B. Notebook conectado directo a Neon | El notebook consulta Neon en cada corrida | Descartado: nadie más puede repetirlo y mezcla credenciales con el análisis |
| C. Solo SQL en el SQL Editor de Neon | Consultas y vistas, gráficas a mano | Descartado: no deja una imagen reproducible ni muestra pandas |

## Diseño

- **Exportación (`analysis/export_data.py`):** lee `ANALYSIS_DATABASE_URL`, exporta
  `data/readings.csv` (lecturas unidas con el nombre de la zona) y `data/runs.csv`
  (`pipeline_runs`) con SQL fijo y parametrizado. Sobrescribe los archivos; git guarda
  las versiones anteriores. Los CSV se suben al repo (datos públicos y pequeños).
- **Lógica (`analysis/metrics.py`):** funciones puras de pandas, probadas con pytest
  sobre DataFrames sintéticos: cobertura por hora (5 zonas esperadas), huecos, época de
  cada hora, promedio por hora del día y zona, y frescura del dato.
- **Notebook (`analysis/weather_analysis.ipynb`):** carga los CSV, llama a `metrics.py`,
  muestra las tres preguntas con tablas y gráficas, y anota los límites de la fuente. Se
  sube con sus salidas para que GitHub muestre las gráficas.
- **Imagen del README:** temperatura promedio por hora del día, una línea por zona,
  exportada a `docs/img/`. *(Decisión de Claude: Carlos no eligió la imagen principal;
  es la que mejor resume el proyecto. La cobertura por época va como segunda imagen si
  aporta.)*
- **Dependencias:** `requirements-analysis.in` → `requirements-analysis.txt` (pandas,
  matplotlib, jupyter/nbconvert, y psycopg2 vía `-r requirements.in`).
- **CI:** un job nuevo que instala `requirements-analysis.txt`, corre las pruebas de
  `metrics.py` y ejecuta el notebook sobre los CSV del repo (verifica que se puede
  repetir).
- **Docker:** `analysis/` y `data/` quedan fuera de la imagen (`.dockerignore`).

## Lo que queda al implementador

- Versiones exactas de pandas, matplotlib y jupyter: las estables más recientes con
  wheels para Python 3.15, verificadas al fijarlas.
- Cómo se nombran y ordenan las celdas del notebook, y el estilo de las gráficas.
- El SQL exacto para crear el rol de solo lectura (se le entrega a Carlos para que lo
  corra; la contraseña la elige él).
