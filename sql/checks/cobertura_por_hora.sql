-- Cobertura de las ultimas 24 horas completas (hora de la CDMX).
--
-- Para que sirve: verificar que la recoleccion en Cloud Run deja datos de las
-- 5 zonas en cada hora, antes de retirar la tarea de Windows. Se mide por
-- DATOS (weather_readings) y no por filas de pipeline_runs, porque en una misma
-- hora pueden correr Cloud Scheduler, el cron de GitHub y la tarea de Windows,
-- y un reintento de Cloud Run agrega otra fila.
--
-- Se corre en el SQL Editor de Neon. La verificacion pasa si las 24 filas
-- tienen zonas_con_dato = 5 y corridas_cloud >= 1.
--
-- Nota: la hora se toma de recorded_at (momento de la medicion que reporta la
-- API). Si la API devolviera una medicion de la hora anterior, esa hora
-- mostraria un dato de mas y la siguiente uno de menos; se revisaria a mano.

WITH horas AS (
    SELECT generate_series(
        date_trunc('hour', now() AT TIME ZONE 'America/Mexico_City') - INTERVAL '24 hours',
        date_trunc('hour', now() AT TIME ZONE 'America/Mexico_City') - INTERVAL '1 hour',
        INTERVAL '1 hour'
    ) AS hora
),
lecturas AS (
    SELECT
        date_trunc('hour', recorded_at AT TIME ZONE 'America/Mexico_City') AS hora,
        COUNT(DISTINCT location_id) AS zonas_con_dato
    FROM weather_readings
    WHERE recorded_at >= now() - INTERVAL '26 hours'
    GROUP BY 1
),
corridas AS (
    SELECT
        date_trunc('hour', started_at AT TIME ZONE 'America/Mexico_City') AS hora,
        COUNT(*) FILTER (WHERE triggered_by = 'cloud_scheduler') AS corridas_cloud,
        COUNT(*) FILTER (WHERE triggered_by = 'cloud_scheduler' AND status <> 'ok')
            AS corridas_cloud_no_ok,
        string_agg(DISTINCT triggered_by, ', ' ORDER BY triggered_by) AS origenes
    FROM pipeline_runs
    WHERE started_at >= now() - INTERVAL '26 hours'
    GROUP BY 1
)
SELECT
    h.hora AS hora_cdmx,
    COALESCE(l.zonas_con_dato, 0) AS zonas_con_dato,
    COALESCE(c.corridas_cloud, 0) AS corridas_cloud,
    COALESCE(c.corridas_cloud_no_ok, 0) AS corridas_cloud_no_ok,
    c.origenes
FROM horas h
LEFT JOIN lecturas l USING (hora)
LEFT JOIN corridas c USING (hora)
ORDER BY h.hora;
