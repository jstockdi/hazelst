"""One unit for archived GFS and HRRR snowfall (J41, decisions row 38)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hazelst import config, db
from hazelst.sources import base, historical_forecast, open_meteo, previous_runs, snow_unit

SERVED = 0.07
TODAY = 0.1
SCALED = ("gfs_global", "gfs_seamless", "ncep_hrrr_conus")
OTHERS = ("gem_global", "gem_hrdps_continental", "ncep_nbm_conus")


def store_v8(conn: Any, fetch_id: int, rows: list[open_meteo.HourlyRow]) -> None:
    """Rows as a database before J53 stores them: no `wd10` column (migration 0012)."""
    conn.executemany(
        "INSERT INTO forecast_hourly (fetch_id, mountain, model, elevation, issued_at,"
        " valid_at, lead_h, snowfall_in, precip_in, temp_f, gust_mph, freezing_level_ft,"
        " snow_depth_in, t850_f, rh850, ws850_mph, wd850)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(fetch_id, *r[:-1]) for r in rows],
    )


def hours(start: date, end: date) -> list[str]:
    days = (end - start).days + 1
    at = datetime(start.year, start.month, start.day)
    return [(at + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24 * days)]


def previous_fetch(models: tuple[str, ...], lead: int, start: date, end: date) -> base.Fetched:
    """Every hour `SERVED` inches of snowfall, 0.01 in of precipitation, 10 F."""
    mountains = config.load({}).mountains[:1]
    times = hours(start, end)
    hourly: dict[str, list[Any]] = {"time": times}
    units: dict[str, str] = {}
    for model in models:
        for var, unit, value in (
            ("snowfall", "inch", SERVED),
            ("precipitation", "inch", 0.01),
            ("temperature_2m", "°F", 10.0),
        ):
            name = f"{var}_previous_day{lead}_{model}"
            hourly[name] = [value] * len(times)
            units[name] = unit
    query = {
        k: str(v) for k, v in previous_runs.params(mountains, lead, start, end, models).items()
    }
    return base.Fetched(
        previous_runs.SOURCE,
        previous_runs.URL,
        query,
        200,
        "2026-11-28T00:00:00+00:00",
        0,
        json.dumps([{"utc_offset_seconds": 0, "hourly": hourly, "hourly_units": units}]).encode(),
        {"mountains": [m.key for m in mountains], "elevation": "summit", "lead_day": lead},
    )


def historical_fetch(model: str, start: date, end: date) -> base.Fetched:
    mountains = config.load({}).mountains[:1]
    times = hours(start, end)
    hourly: dict[str, list[Any]] = {
        "time": times,
        "snowfall": [SERVED] * len(times),
        "precipitation": [0.01] * len(times),
    }
    units = {"snowfall": "inch", "precipitation": "inch"}
    return base.Fetched(
        historical_forecast.SOURCE,
        historical_forecast.URL,
        {"models": model},
        200,
        "2026-11-28T00:00:00+00:00",
        0,
        json.dumps([{"utc_offset_seconds": 0, "hourly": hourly, "hourly_units": units}]).encode(),
        {"mountains": [m.key for m in mountains], "elevation": "summit", "model": model},
    )


# --- the correction ---------------------------------------------------------------------


def test_to_current_unit_divides_only_before_the_first_hour() -> None:
    first = datetime(2026, 3, 29, 18, tzinfo=UTC)
    before = first - timedelta(hours=1)
    assert snow_unit.to_current_unit(SERVED, before, first) == TODAY
    assert snow_unit.to_current_unit(SERVED, first, first) == SERVED
    assert snow_unit.to_current_unit(SERVED, before, None) == SERVED
    assert snow_unit.to_current_unit(None, before, first) is None
    assert snow_unit.to_current_unit(0.0, before, first) == 0.0


@pytest.mark.parametrize("model", SCALED)
@pytest.mark.parametrize("lead", previous_runs.LEAD_DAYS)
def test_previous_runs_boundary_moves_one_day_per_lead(model: str, lead: int) -> None:
    last = date(2026, 3, 28) + timedelta(days=lead)
    rows = previous_runs.normalize(
        previous_fetch((model,), lead, last - timedelta(days=1), last + timedelta(days=1))
    )
    boundary = datetime(2026, 3, 28, 18, tzinfo=UTC) + timedelta(days=lead)
    for row in rows:
        new = datetime.fromisoformat(row.valid_at) >= boundary
        assert row.snowfall_in == (SERVED if new else TODAY), row.valid_at
        assert (row.precip_in, row.temp_f) == (0.01, 10.0)
    assert {r.snowfall_in for r in rows} == {SERVED, TODAY}


@pytest.mark.parametrize("model", OTHERS)
def test_other_models_keep_the_served_snowfall(model: str) -> None:
    rows = previous_runs.normalize(previous_fetch((model,), 1, date(2026, 1, 1), date(2026, 1, 1)))
    assert {r.snowfall_in for r in rows} == {SERVED}


def test_every_requested_model_is_classified() -> None:
    requested = {m for models, _ in previous_runs.requests() for m in models}
    assert requested == {*OTHERS, "gfs_global", "ncep_hrrr_conus"}
    assert set(SCALED) == snow_unit.PREVIOUS_RUNS_MODELS
    # Neither model the Historical Forecast backfill requests was ever scaled.
    assert {snow_unit.historical_first_hour(m) for m in historical_forecast.MODELS} == {None}


def test_historical_forecast_hrrr_boundary() -> None:
    rows = historical_forecast.normalize(
        historical_fetch("ncep_hrrr_conus", date(2026, 3, 28), date(2026, 3, 28))
    )
    assert [r.snowfall_in for r in rows] == [TODAY] * 17 + [SERVED] * 7
    rows = historical_forecast.normalize(
        historical_fetch("ecmwf_ifs", date(2026, 3, 28), date(2026, 3, 28))
    )
    assert {r.snowfall_in for r in rows} == {SERVED}


# --- migration 0009, and no double correction --------------------------------------------


def stored_as_served(
    tmp_path: Path, fetches: list[base.Fetched], monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[int]]:
    """A database at version 8 holding the fetches' rows as the API served them."""
    conn = db.connect(tmp_path / "h.db")
    db.migrate(conn, [m for m in db.load_migrations() if m.version <= 8])
    db.sync_mountains(conn, config.load({}).mountains)
    run_id = db.start_run(conn, "season-backfill", None)
    ids = []
    with monkeypatch.context() as patch:
        patch.setattr(snow_unit, "to_current_unit", lambda value, *_: value)
        for fetched in fetches:
            source = (
                previous_runs if fetched.source == previous_runs.SOURCE else historical_forecast
            )
            with db.transaction(conn):
                fetch_id = base.store_fetch(conn, run_id, fetched)
                store_v8(conn, fetch_id, source.normalize(fetched))
            ids.append(fetch_id)
    return conn, ids


def snowfall(conn: Any, fetch_id: int) -> dict[tuple[str, str], float]:
    return {
        (model, valid_at): value
        for model, valid_at, value in conn.execute(
            "SELECT model, valid_at, snowfall_in FROM forecast_hourly WHERE fetch_id = ?",
            (fetch_id,),
        )
    }


def test_migration_matches_the_normalizer_and_runs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start, end = date(2026, 3, 27), date(2026, 4, 4)
    fetches = [
        *(previous_fetch((*SCALED, *OTHERS), n, start, end) for n in previous_runs.LEAD_DAYS),
        historical_fetch("ncep_hrrr_conus", start, end),
        historical_fetch("ecmwf_ifs", start, end),
    ]
    conn, ids = stored_as_served(tmp_path, fetches, monkeypatch)
    assert {v for i in ids for v in snowfall(conn, i).values()} == {SERVED}
    untouched = conn.execute("SELECT sum(precip_in), sum(temp_f) FROM forecast_hourly").fetchone()

    assert 9 in db.migrate(conn)
    for fetched, fetch_id in zip(fetches, ids, strict=True):
        source = previous_runs if fetched.source == previous_runs.SOURCE else historical_forecast
        expected = {(r.model, r.valid_at): r.snowfall_in for r in source.normalize(fetched)}
        assert snowfall(conn, fetch_id) == expected
    after = conn.execute("SELECT sum(precip_in), sum(temp_f) FROM forecast_hourly").fetchone()
    assert tuple(after) == tuple(untouched)

    before = [snowfall(conn, i) for i in ids]
    assert db.migrate(conn) == []
    assert [snowfall(conn, i) for i in ids] == before


def test_migration_leaves_live_rows_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, _ = stored_as_served(tmp_path, [], monkeypatch)
    run_id = db.start_run(conn, "ingest-forecast", None)
    key = config.load({}).mountains[0].key
    live = base.Fetched(
        open_meteo.SOURCE, open_meteo.FORECAST_URL, {}, 200, "2026-03-01T00:00:00+00:00", 0, b"[]"
    )
    values: dict[str, float | None] = dict.fromkeys(previous_runs.COLUMNS)
    values["snowfall_in"] = SERVED
    row = open_meteo.HourlyRow(
        mountain=key,
        model="gfs_global",
        elevation="summit",
        issued_at="2026-03-01T00:00:00+00:00",
        valid_at="2026-03-01T00:00:00+00:00",
        lead_h=0,
        **values,
    )
    with db.transaction(conn):
        fetch_id = base.store_fetch(conn, run_id, live)
        store_v8(conn, fetch_id, [row])
    db.migrate(conn)
    assert set(snowfall(conn, fetch_id).values()) == {SERVED}


def test_a_backfill_after_the_migration_stores_todays_unit_once(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "h.db")
    db.migrate(conn)
    db.sync_mountains(conn, config.load({}).mountains)
    run_id = db.start_run(conn, "season-backfill", None)
    day = date(2026, 1, 1)
    key = config.load({}).mountains[0].key
    for _ in range(2):  # a re-run of the same dates
        fetched = previous_fetch(("gfs_global",), 1, day, day)
        with db.transaction(conn):
            fetch_id = base.store_fetch(conn, run_id, fetched)
            previous_runs.drop_superseded(
                conn,
                fetch_id,
                models=("gfs_global",),
                lead_day=1,
                mountains=[key],
                start=day,
                end=day,
            )
            store_v8(conn, fetch_id, previous_runs.normalize(fetched))
        db.migrate(conn)
    rows = conn.execute("SELECT count(*), min(snowfall_in), max(snowfall_in) FROM forecast_hourly")
    assert tuple(rows.fetchone()) == (24, TODAY, TODAY)
