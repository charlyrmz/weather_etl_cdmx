"""Metricas del analisis: funciones puras de pandas sobre los CSV exportados.

Todo se calcula en hora de la Ciudad de Mexico. La hora de una lectura se toma
de recorded_at (el momento de la medicion que reporta la API) truncado a la
hora, igual que sql/checks/cobertura_por_hora.sql.
"""

from pathlib import Path

import pandas as pd

TZ = "America/Mexico_City"
EXPECTED_ZONES = 5
# Primera corrida de Cloud Scheduler: 2026-12-16 02:17 CDMX. Las horas desde
# las 02:00 de ese dia son la epoca "despues"; las anteriores dependian del cron
# de GitHub y de la tarea de Windows.
CLOUD_START = pd.Timestamp("2026-12-16 02:00", tz=TZ)


def _utc_to_local(column: pd.Series) -> pd.Series:
    """Los CSV traen las fechas en UTC y sin zona; se convierten a CDMX."""
    return pd.to_datetime(column, utc=True).dt.tz_convert(TZ)


def load_readings(path: Path) -> pd.DataFrame:
    """Lee data/readings.csv con recorded_at e ingested_at en hora de CDMX."""
    readings = pd.read_csv(path)
    readings["recorded_at"] = _utc_to_local(readings.pop("recorded_at_utc"))
    readings["ingested_at"] = _utc_to_local(readings.pop("ingested_at_utc"))
    return readings


def load_runs(path: Path) -> pd.DataFrame:
    """Lee data/runs.csv con started_at y finished_at en hora de CDMX."""
    runs = pd.read_csv(path)
    runs["started_at"] = _utc_to_local(runs.pop("started_at_utc"))
    runs["finished_at"] = _utc_to_local(runs.pop("finished_at_utc"))
    return runs


def _epoch(hours: pd.Series | pd.DatetimeIndex) -> list[str]:
    return ["despues" if hour >= CLOUD_START else "antes" for hour in hours]


def hourly_coverage(readings: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Zonas con dato en cada hora de [start, end), incluidas las horas vacias.

    Una zona cuenta una sola vez por hora aunque tenga dos lecturas (pasa cuando
    el cron de GitHub dispara en la misma hora que Cloud Scheduler).
    """
    hours = pd.date_range(start, end, freq="h", inclusive="left")
    zones = (
        readings.assign(hour=readings["recorded_at"].dt.floor("h"))
        .groupby("hour")["location_name"]
        .nunique()
        .reindex(hours, fill_value=0)
        .astype(int)
    )
    return pd.DataFrame(
        {"zones": zones, "complete": zones == EXPECTED_ZONES, "epoch": _epoch(hours)},
        index=hours,
    )


def coverage_by_epoch(coverage: pd.DataFrame) -> pd.DataFrame:
    """Horas totales, completas y vacias por epoca, y el % de horas completas."""
    summary = coverage.groupby("epoch").agg(
        hours=("zones", "size"),
        complete_hours=("complete", "sum"),
        empty_hours=("zones", lambda zones: int((zones == 0).sum())),
    )
    summary["pct_complete"] = (100 * summary["complete_hours"] / summary["hours"]).round(1)
    return summary


def gaps(coverage: pd.DataFrame) -> pd.DataFrame:
    """Rachas de horas incompletas consecutivas: inicio, ultima hora y duracion."""
    incomplete = ~coverage["complete"]
    # Cada vez que cambia de completa a incompleta (o al reves) empieza un bloque.
    block = (incomplete != incomplete.shift()).cumsum()
    hours = coverage.index.to_series()
    streaks = (
        hours[incomplete]
        .groupby(block[incomplete])
        .agg(start="min", end="max", hours="size")
        .reset_index(drop=True)
    )
    return streaks


def _complete_zone_hours(readings: pd.DataFrame, since: pd.Timestamp) -> pd.DataFrame:
    """Temperatura de cada zona en cada hora, solo de horas con las 5 zonas.

    Una temperatura nula cuenta como zona faltante: no aporta al promedio.
    """
    valid = readings[(readings["recorded_at"] >= since) & readings["temperature_c"].notna()]
    per_hour = (
        valid.assign(hour_bucket=valid["recorded_at"].dt.floor("h"))
        .groupby(["location_name", "hour_bucket"])["temperature_c"]
        .mean()
        .reset_index()
    )
    zones = per_hour.groupby("hour_bucket")["location_name"].transform("size")
    complete = per_hour[zones == EXPECTED_ZONES]
    return complete.assign(hour=complete["hour_bucket"].dt.hour)


def temperature_by_hour(readings: pd.DataFrame, since: pd.Timestamp = CLOUD_START) -> pd.DataFrame:
    """Temperatura promedio por hora del dia (0-23), una columna por zona.

    Solo usa lecturas desde `since` (por defecto, la epoca completa de Cloud
    Run). Primero promedia cada zona dentro de cada hora y despues entre dias:
    asi una hora con dos lecturas no pesa el doble que una con una.

    Descarta las horas a las que les falta alguna zona, para comparar las 5
    sobre los mismos dias: si a una le faltara justo un dia frio, saldria mas
    calida sin serlo. No iguala los dias ENTRE horas (el primer y el ultimo dia
    son parciales); days_by_hour dice cuantos promedia cada una.
    """
    return _complete_zone_hours(readings, since).pivot_table(
        index="hour", columns="location_name", values="temperature_c", aggfunc="mean"
    )


def days_by_hour(readings: pd.DataFrame, since: pd.Timestamp = CLOUD_START) -> pd.Series:
    """Dias que promedia temperature_by_hour en cada hora del dia."""
    return _complete_zone_hours(readings, since).groupby("hour")["hour_bucket"].nunique()


def freshness_minutes(readings: pd.DataFrame) -> pd.Series:
    """Minutos entre la medicion que reporta la API y su carga en la base.

    Mide la latencia del pipeline, no la antiguedad de una medicion fisica: el
    `dt` de OpenWeatherMap (recorded_at) es casi siempre la hora de la peticion.
    Los valores de varios minutos son respuestas con un `dt` ya atrasado.
    """
    return (readings["ingested_at"] - readings["recorded_at"]).dt.total_seconds() / 60


def scheduled_hours(runs: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.Series:
    """Horas de [start, end) con al menos una corrida de Cloud Scheduler en 'ok'.

    hourly_coverage mide DATOS, sin importar quien los trajo: una verificacion de
    despliegue (triggered_by = 'deploy') o una corrida local puede completar una
    hora en la que la corrida programada fallo. Por eso aqui solo cuenta
    'cloud_scheduler', en vez de excluir los demas origenes. Una hora falla si
    Cloud Scheduler no disparo o si su corrida no termino en 'ok' (p. ej. la API).
    """
    hours = pd.date_range(start, end, freq="h", inclusive="left")
    ok = runs[(runs["triggered_by"] == "cloud_scheduler") & (runs["status"] == "ok")]
    return pd.Series(hours.isin(ok["started_at"].dt.floor("h")), index=hours)


def scheduled_until(runs: pd.DataFrame) -> pd.Timestamp:
    """Fin (excluido) del periodo a evaluar con scheduled_hours.

    Llega hasta la ultima corrida de CUALQUIER origen: si terminara en la ultima
    programada, una caida de Cloud Scheduler al final no se contaria. La hora de
    esa ultima corrida solo entra si ya tuvo corrida programada, porque puede
    estar en curso. Limite: si al final no corrio nada, los CSV no lo muestran.
    """
    last_hour = runs["started_at"].max().floor("h")
    scheduled = runs.loc[runs["triggered_by"] == "cloud_scheduler", "started_at"]
    if (scheduled >= last_hour).any():
        return last_hour + pd.Timedelta(hours=1)
    return last_hour


def runs_by_trigger(runs: pd.DataFrame) -> pd.Series:
    """Corridas por epoca, origen (triggered_by) y estado."""
    return (
        runs.assign(epoch=_epoch(runs["started_at"]))
        .groupby(["epoch", "triggered_by", "status"])
        .size()
    )
