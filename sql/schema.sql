-- Esquema para el pipeline de clima de la Ciudad de Mexico y zona metropolitana.
-- Diseno simple tipo "dimension + hechos": locations es la dimension,
-- weather_readings es la tabla de hechos que crece con cada ejecucion del ETL.
-- Las fechas usan TIMESTAMPTZ: Postgres guarda el instante exacto en UTC y
-- nunca depende de la zona horaria de la sesion que inserta o consulta.

CREATE TABLE IF NOT EXISTS locations (
    location_id     SERIAL PRIMARY KEY,
    name            VARCHAR(100) NOT NULL,
    municipio       VARCHAR(100) NOT NULL,
    latitude        NUMERIC(8, 5) NOT NULL,
    longitude       NUMERIC(8, 5) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (name, municipio)
);

CREATE TABLE IF NOT EXISTS weather_readings (
    reading_id          SERIAL PRIMARY KEY,
    location_id         INTEGER NOT NULL REFERENCES locations(location_id),
    recorded_at         TIMESTAMPTZ NOT NULL,      -- momento de la medicion que reporta la API
    temperature_c       NUMERIC(5, 2),
    feels_like_c        NUMERIC(5, 2),
    humidity_pct        SMALLINT,
    pressure_hpa        SMALLINT,
    wind_speed_ms       NUMERIC(5, 2),
    weather_main        VARCHAR(50),
    weather_description VARCHAR(120),
    ingested_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (location_id, recorded_at)
);

-- No hace falta un indice extra sobre (location_id, recorded_at): el UNIQUE
-- de arriba ya crea uno identico, que tambien sirve para las consultas.
-- Una version anterior de este esquema lo creaba; se borra si existe,
-- porque solo duplicaba el trabajo en cada INSERT.
DROP INDEX IF EXISTS idx_weather_readings_location_time;

-- Bitacora de ejecuciones: una fila por corrida del pipeline, haya salido
-- bien o no. Sirve para monitorear la recoleccion programada (cuantas
-- corridas fallaron, cuantas horas se saltaron) con SQL, sin leer logs.
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id              SERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL,
    finished_at         TIMESTAMPTZ NOT NULL,
    status              VARCHAR(10) NOT NULL CHECK (status IN ('ok', 'partial', 'failed')),
    triggered_by        VARCHAR(30) NOT NULL,  -- schedule, workflow_dispatch, local...
    locations_expected  SMALLINT NOT NULL,
    extracted           SMALLINT NOT NULL,
    transformed         SMALLINT NOT NULL,
    inserted            SMALLINT NOT NULL,
    skipped             SMALLINT NOT NULL,
    error_message       TEXT
);
