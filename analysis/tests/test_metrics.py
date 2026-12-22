"""Pruebas de las metricas del analisis, con DataFrames sinteticos."""

import pandas as pd

from analysis import metrics

TLALPAN = "Tlalpan Centro"
CENTRO = "Centro Historico"


def _ts_utc(text: str) -> pd.Timestamp:
    return pd.Timestamp(text, tz="UTC").tz_convert(metrics.TZ)


def _local(text: str) -> pd.Timestamp:
    return pd.Timestamp(text, tz=metrics.TZ)


def _readings(rows: list[tuple]) -> pd.DataFrame:
    """Arma lecturas como las que devuelve load_readings.

    Cada renglon es (zona, "AAAA-MM-DD HH:MM" en UTC) o
    (zona, hora UTC, temperatura).
    """
    records = []
    for row in rows:
        zone, when = row[0], row[1]
        temperature = row[2] if len(row) > 2 else 20.0
        recorded = _ts_utc(when)
        records.append(
            {
                "location_name": zone,
                "recorded_at": recorded,
                "ingested_at": recorded + pd.Timedelta(minutes=10),
                "temperature_c": temperature,
            }
        )
    return pd.DataFrame(records)


def test_load_readings_converts_utc_to_cdmx(tmp_path):
    csv = tmp_path / "readings.csv"
    csv.write_text(
        "location_name,recorded_at_utc,ingested_at_utc,temperature_c\n"
        f"{TLALPAN},2026-12-16 06:30:00,2026-12-16 06:47:00,12.5\n",
        encoding="utf-8",
    )

    readings = metrics.load_readings(csv)

    assert readings.loc[0, "recorded_at"].hour == 0
    assert str(readings["recorded_at"].dt.tz) == metrics.TZ
    assert readings.loc[0, "ingested_at"].minute == 47


def test_hourly_coverage_counts_each_zone_once():
    # 16:05 y 16:40 UTC caen en la misma hora local (10:00 CDMX).
    readings = _readings([(TLALPAN, "2026-12-16 16:05"), (TLALPAN, "2026-12-16 16:40")])

    coverage = metrics.hourly_coverage(
        readings, _local("2026-12-16 10:00"), _local("2026-12-16 11:00")
    )

    assert coverage["zones"].tolist() == [1]


def test_hourly_coverage_includes_empty_hours():
    readings = _readings(
        [(TLALPAN, "2026-12-16 16:17"), (CENTRO, "2026-12-16 16:17"), (TLALPAN, "2026-12-16 18:17")]
    )

    coverage = metrics.hourly_coverage(
        readings, _local("2026-12-16 10:00"), _local("2026-12-16 13:00")
    )

    assert coverage["zones"].tolist() == [2, 0, 1]
    assert coverage.index[1] == _local("2026-12-16 11:00")


def test_hourly_coverage_assigns_epoch():
    readings = _readings([(TLALPAN, "2026-12-16 07:17"), (TLALPAN, "2026-12-16 08:17")])

    coverage = metrics.hourly_coverage(
        readings, _local("2026-12-16 01:00"), _local("2026-12-16 03:00")
    )

    assert coverage["epoch"].tolist() == ["antes", "despues"]


def test_hourly_coverage_marks_complete_hours():
    zones = ["A", "B", "C", "D", "E"]
    readings = _readings([(zone, "2026-12-16 16:17") for zone in zones])

    coverage = metrics.hourly_coverage(
        readings, _local("2026-12-16 10:00"), _local("2026-12-16 12:00")
    )

    assert coverage["complete"].tolist() == [True, False]


def _coverage(zones_by_hour: dict[str, int]) -> pd.DataFrame:
    index = pd.DatetimeIndex([_local(hour) for hour in zones_by_hour])
    zones = list(zones_by_hour.values())
    return pd.DataFrame(
        {
            "zones": zones,
            "complete": [z == metrics.EXPECTED_ZONES for z in zones],
            "epoch": ["despues" if hour >= metrics.CLOUD_START else "antes" for hour in index],
        },
        index=index,
    )


def test_coverage_by_epoch_percentages():
    coverage = _coverage(
        {
            "2026-12-17 10:00": 5,
            "2026-12-17 11:00": 5,
            "2026-12-17 12:00": 5,
            "2026-12-17 13:00": 0,
        }
    )

    summary = metrics.coverage_by_epoch(coverage)

    row = summary.loc["despues"]
    assert row["hours"] == 4
    assert row["complete_hours"] == 3
    assert row["empty_hours"] == 1
    assert row["pct_complete"] == 75.0


def test_gaps_groups_consecutive_incomplete_hours():
    coverage = _coverage(
        {
            "2026-12-17 10:00": 5,
            "2026-12-17 11:00": 3,
            "2026-12-17 12:00": 0,
            "2026-12-17 13:00": 5,
            "2026-12-17 14:00": 4,
        }
    )

    result = metrics.gaps(coverage)

    assert result["start"].tolist() == [_local("2026-12-17 11:00"), _local("2026-12-17 14:00")]
    assert result["end"].tolist() == [_local("2026-12-17 12:00"), _local("2026-12-17 14:00")]
    assert result["hours"].tolist() == [2, 1]


ZONES = [TLALPAN, CENTRO, "Ecatepec Centro", "Iztapalapa Centro", "Naucalpan Centro"]


def _all_zones(when: str, temperature: float) -> list[tuple]:
    """Una hora completa: la misma temperatura en las 5 zonas."""
    return [(zone, when, temperature) for zone in ZONES]


def test_temperature_by_hour_averages_hours_not_readings():
    # 03:00 CDMX = 09:00 UTC. Dia 1: dos lecturas (10 y 12 -> 11); dia 2: una (20).
    readings = _readings(
        _all_zones("2026-12-17 09:05", 10.0)
        + _all_zones("2026-12-17 09:40", 12.0)
        + _all_zones("2026-12-18 09:17", 20.0)
    )

    result = metrics.temperature_by_hour(readings)

    assert result.loc[3, TLALPAN] == 15.5


def test_temperature_by_hour_ignores_nulls():
    readings = _readings(
        [(TLALPAN, "2026-12-17 09:05", float("nan"))] + _all_zones("2026-12-17 09:17", 18.0)
    )

    result = metrics.temperature_by_hour(readings)

    assert result.loc[3, TLALPAN] == 18.0


def test_temperature_by_hour_excludes_before_since():
    # 2026-12-16 07:17 UTC = 01:17 CDMX, antes de CLOUD_START.
    readings = _readings(_all_zones("2026-12-16 07:17", 5.0) + _all_zones("2026-12-17 07:17", 9.0))

    result = metrics.temperature_by_hour(readings)

    assert result.loc[1, TLALPAN] == 9.0


def test_temperature_by_hour_drops_hours_missing_a_zone():
    # El dia 2 es frio y falta Tlalpan: si contara, Tlalpan saldria 5 °C mas
    # calida que las demas solo porque no estuvo ese dia.
    readings = _readings(
        _all_zones("2026-12-17 09:17", 20.0)
        + [row for row in _all_zones("2026-12-18 09:17", 10.0) if row[0] != TLALPAN]
    )

    result = metrics.temperature_by_hour(readings)

    assert result.loc[3].tolist() == [20.0] * 5


def test_temperature_by_hour_treats_null_temperature_as_missing_zone():
    # Hay lectura de las 5 zonas, pero la de Tlalpan no trae temperatura.
    cold_day = _all_zones("2026-12-18 09:17", 10.0)
    cold_day[0] = (TLALPAN, "2026-12-18 09:17", float("nan"))
    readings = _readings(_all_zones("2026-12-17 09:17", 20.0) + cold_day)

    result = metrics.temperature_by_hour(readings)

    assert result.loc[3].tolist() == [20.0] * 5


def test_days_by_hour_counts_only_averaged_days():
    # 03:00 tiene dos dias completos y uno sin Tlalpan; 04:00, solo uno completo.
    readings = _readings(
        _all_zones("2026-12-17 09:05", 20.0)
        + _all_zones("2026-12-17 09:40", 20.0)
        + _all_zones("2026-12-18 09:17", 20.0)
        + _all_zones("2026-12-19 09:17", 20.0)[1:]
        + _all_zones("2026-12-17 10:17", 20.0)
    )

    result = metrics.days_by_hour(readings)

    assert result.to_dict() == {3: 2, 4: 1}


def test_freshness_minutes():
    readings = pd.DataFrame(
        {
            "recorded_at": [_local("2026-12-17 10:05")],
            "ingested_at": [_local("2026-12-17 10:17")],
        }
    )

    assert metrics.freshness_minutes(readings).tolist() == [12.0]


def test_runs_by_trigger_counts_per_epoch():
    runs = pd.DataFrame(
        {
            "started_at": [
                _local("2026-12-17 10:17"),
                _local("2026-12-17 11:17"),
                _local("2026-12-15 10:17"),
            ],
            "triggered_by": ["cloud_scheduler", "cloud_scheduler", "schedule"],
            "status": ["ok", "ok", "ok"],
        }
    )

    result = metrics.runs_by_trigger(runs)

    assert result.loc[("despues", "cloud_scheduler", "ok")] == 2
    assert result.loc[("antes", "schedule", "ok")] == 1


def _runs(rows: list[tuple[str, str, str]]) -> pd.DataFrame:
    """Corridas como las de load_runs: (hora local, triggered_by, status)."""
    return pd.DataFrame(
        {
            "started_at": [_local(when) for when, _, _ in rows],
            "triggered_by": [trigger for _, trigger, _ in rows],
            "status": [status for _, _, status in rows],
        }
    )


def test_scheduled_hours_ignores_deploy_runs():
    # A las 11 Cloud Scheduler no corrio; un despliegue si, y dejo lecturas.
    runs = _runs(
        [
            ("2026-12-21 10:17", "cloud_scheduler", "ok"),
            ("2026-12-21 11:40", "deploy", "ok"),
            ("2026-12-21 12:17", "cloud_scheduler", "ok"),
        ]
    )

    result = metrics.scheduled_hours(runs, _local("2026-12-21 10:00"), _local("2026-12-21 13:00"))

    assert result.tolist() == [True, False, True]
    assert result.index[1] == _local("2026-12-21 11:00")


def test_scheduled_hours_requires_an_ok_run():
    # 10:00 fallo y no se recupero; 11:00 fallo pero el reintento salio bien.
    runs = _runs(
        [
            ("2026-12-21 10:17", "cloud_scheduler", "partial"),
            ("2026-12-21 11:17", "cloud_scheduler", "failed"),
            ("2026-12-21 11:18", "cloud_scheduler", "ok"),
        ]
    )

    result = metrics.scheduled_hours(runs, _local("2026-12-21 10:00"), _local("2026-12-21 12:00"))

    assert result.tolist() == [False, True]


def test_scheduled_until_sees_scheduler_outage_at_the_end():
    # Cloud Scheduler se cayo tras las 10:17; el despliegue de las 13:40 prueba que
    # las 11:00 y 12:00 ya pasaron. La hora de la ultima corrida puede estar en curso.
    runs = _runs(
        [("2026-12-21 10:17", "cloud_scheduler", "ok"), ("2026-12-21 13:40", "deploy", "ok")]
    )

    assert metrics.scheduled_until(runs) == _local("2026-12-21 13:00")


def test_scheduled_until_includes_last_hour_if_scheduler_already_ran():
    runs = _runs(
        [("2026-12-21 10:17", "cloud_scheduler", "failed"), ("2026-12-21 10:40", "deploy", "ok")]
    )

    assert metrics.scheduled_until(runs) == _local("2026-12-21 11:00")
