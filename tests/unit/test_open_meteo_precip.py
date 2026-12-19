"""The precipitation-type fields (J40): collected beside the forecast, read by nothing."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from hazelst import config, db, derive, fine, jobs, learn, ratio
from hazelst.models import Forecast
from hazelst.sources import base, open_meteo
from hazelst.sources import open_meteo_precip as precip
from tests.support import FIXTURES, load_fixtures, replay_client, replay_transport
from tests.unit.test_fine import flat

FORECAST = FIXTURES / "open_meteo" / "2026-11-27"
PRECIP = FIXTURES / "open_meteo_precip" / "2026-11-28"
DAY = date(2026, 11, 27)
AS_OF = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
COLUMNS = precip.PrecipRow._fields[5:]
# Model -> the columns it fills, as verified live on 2026-11-28 (data-sources.md).
ALWAYS = {"wet_bulb_f", "weather_code"}
FILLED: dict[str, set[str]] = {
    "gfs_global": ALWAYS | {"t925_f"},
    "ecmwf_ifs025": ALWAYS | {"t925_f", "precip_type"},
    "gem_global": ALWAYS | {"t925_f"},
    "ecmwf_ifs": ALWAYS,
    "ncep_hrrr_conus": ALWAYS | {"t850_f", "t925_f", "freezing_level_ft"},
    "gem_hrdps_continental": ALWAYS | {"t850_f", "t925_f"},
    "ncep_nbm_conus": ALWAYS
    | {
        "snow_level_ft",
        "snow_prob_pct",
        "rain_prob_pct",
        "freezing_rain_prob_pct",
        "ice_pellets_prob_pct",
        "snow_water_in",
    },
    "ecmwf_aifs025_single": ALWAYS | {"t850_f", "t925_f"},
}


@pytest.fixture(scope="module")
def recorded() -> list[base.Fetched]:
    return load_fixtures(PRECIP)


def by_label(recorded: list[base.Fetched], label: str) -> base.Fetched:
    return next(f for f in recorded if precip.label(f) == label)


def filled(rows: list[precip.PrecipRow]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for r in rows:
        values = r._asdict()
        out.setdefault(r.model, set()).update(c for c in COLUMNS if values[c] is not None)
    return out


# --- requests -------------------------------------------------------------------------


def test_recorded_requests_match_the_current_ones(recorded: list[base.Fetched]) -> None:
    mountains = config.load_mountains(config.DEFAULT_MOUNTAINS)
    assert len(recorded) == 2 * len(precip.GROUPS)
    for group in precip.GROUPS:
        for elevation in open_meteo.ELEVATIONS:
            f = by_label(recorded, f"precip-{elevation}-{group.name}")
            assert f.params == precip.group_params(mountains, elevation, group)
    assert sorted(m for g in precip.GROUPS for m in g.models) == sorted(open_meteo.KNOWN_MODELS)


def test_budget_records_requests_not_sent() -> None:
    clock = iter([0.0, 0.0, *[100.0] * 10])
    mountains = config.load_mountains(config.DEFAULT_MOUNTAINS)
    out = precip.fetch(
        replay_client(load_fixtures(PRECIP)), mountains, budget_s=60, monotonic=lambda: next(clock)
    )
    assert [f.http_status for f in out] == [200, 0, 0, 0, 0, 0]
    assert all(f.meta["error"] == "not sent: time budget spent" for f in out[1:])


# --- normalize --------------------------------------------------------------------------


@pytest.mark.parametrize("elevation", open_meteo.ELEVATIONS)
def test_each_model_fills_its_own_columns(recorded: list[base.Fetched], elevation: str) -> None:
    got: dict[str, set[str]] = {}
    for group in precip.GROUPS:
        rows = precip.normalize(by_label(recorded, f"precip-{elevation}-{group.name}"), {})
        assert {r.elevation for r in rows} == {elevation}
        assert all(r.lead_h is None for r in rows)
        got.update(filled(rows))
    assert got == FILLED


def test_units_and_lead(recorded: list[base.Fetched]) -> None:
    f = by_label(recorded, "precip-summit-nbm")
    raw = f.json()[0]
    assert raw["hourly_units"]["snowfall_height"] == "ft"
    run = datetime(2026, 11, 28, 21, tzinfo=UTC)
    rows = [r for r in precip.normalize(f, {precip.NBM: run}) if r.mountain == "killington"]
    assert [r.snow_level_ft for r in rows] == [round(v) for v in raw["hourly"]["snowfall_height"]]
    at = next(r for r in rows if r.valid_at == "2026-11-29T00:00:00+00:00")
    assert at.lead_h == 3
    assert all(0 <= (r.snow_prob_pct or 0) <= 100 for r in rows)
    since = "2026-11-28T11:00:00+00:00"
    assert min(r.valid_at for r in precip.normalize(f, {}, since=since)) == since


def test_a_missing_field_is_null(recorded: list[base.Fetched]) -> None:
    f = by_label(recorded, "precip-summit-fine")
    # ECMWF 9 km has no pressure levels or freezing level; AIFS no freezing level.
    data = f.json()
    assert data[0]["hourly_units"]["temperature_850hPa_ecmwf_ifs"] == "undefined"
    for loc in data:  # a variable dropped from the response altogether
        del loc["hourly"]["weather_code_ncep_hrrr_conus"]
    gone = base.Fetched(**{**f.__dict__, "body": json.dumps(data).encode()})
    got = filled(precip.normalize(gone, {}))
    assert got["ecmwf_ifs"] == FILLED["ecmwf_ifs"]
    assert got["ncep_hrrr_conus"] == FILLED["ncep_hrrr_conus"] - {"weather_code"}


def test_normalize_rejects_an_unknown_unit(recorded: list[base.Fetched]) -> None:
    f = by_label(recorded, "precip-summit-nbm")
    data = f.json()
    data[0]["hourly_units"]["snowfall_height"] = "furlong"
    odd = base.Fetched(**{**f.__dict__, "body": json.dumps(data).encode()})
    with pytest.raises(open_meteo.NormalizeError, match="furlong"):
        precip.normalize(odd, {})


# --- ingest ------------------------------------------------------------------------------


def run_ingest(tmp_path: Path, client: httpx.Client) -> tuple[dict[str, Any], sqlite3.Connection]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = config.load({"HAZELST_DB": str(tmp_path / "h.db")})
    summary = jobs.run_job(cfg, "ingest-forecast", DAY, client=client)
    return summary, db.connect(cfg.settings.db_path)


Handler = Callable[[httpx.Request], httpx.Response | None]


def client_with(special: Handler) -> httpx.Client:
    """The recorded forecast and precip responses, with `special` answering first."""
    replay = replay_transport([*load_fixtures(FORECAST), *load_fixtures(PRECIP)])

    def handler(request: httpx.Request) -> httpx.Response:
        return special(request) or replay.handle_request(request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def is_precip(request: httpx.Request) -> bool:
    return "wet_bulb_temperature_2m" in request.url.params.get("hourly", "")


def is_nbm(request: httpx.Request) -> bool:
    return is_precip(request) and request.url.params["models"] == precip.NBM


def hourly(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT mountain, model, elevation, issued_at, valid_at, lead_h, snowfall_in,"
            " precip_in, temp_f, gust_mph, freezing_level_ft, snow_depth_in, t850_f, rh850,"
            " ws850_mph, wd850 FROM forecast_hourly ORDER BY 1, 2, 3, 5"
        )
    ]


def test_ingest_stores_the_fields_after_the_forecast(tmp_path: Path) -> None:
    order: list[bool] = []

    def watch(request: httpx.Request) -> None:
        order.append(is_precip(request))

    summary, conn = run_ingest(tmp_path, client_with(watch))
    assert summary["open_meteo_precip"]["status"] == "ok"
    assert "errors" not in summary["open_meteo_precip"]
    # After every request for an existing field; only the track points (J54) and the
    # outlook's inputs (J55) follow.
    first = order.index(True)
    assert order[first : first + 6] == [True] * 6 and order.count(True) == 6
    assert not any(order[first + 6 :]) and not any(order[:first])
    models = dict(conn.execute("SELECT model, count(*) FROM forecast_precip GROUP BY 1"))
    assert models == summary["open_meteo_precip"]["forecast_precip"]
    assert set(models) == set(open_meteo.KNOWN_MODELS)
    for (lead,) in conn.execute("SELECT count(*) FROM forecast_precip WHERE lead_h IS NULL"):
        assert lead == 0
    statuses = conn.execute(
        "SELECT http_status, count(*) FROM fetch WHERE source = ?", (precip.SOURCE,)
    ).fetchall()
    assert [tuple(r) for r in statuses] == [(200, 6)]


def timeout(request: httpx.Request) -> httpx.Response | None:
    if is_nbm(request):
        raise httpx.ReadTimeout("slow", request=request)
    return None


def undecodable(request: httpx.Request) -> httpx.Response | None:
    if is_nbm(request):
        raise httpx.DecodingError("bad gzip", request=request)
    return None


def bad_request(request: httpx.Request) -> httpx.Response | None:
    return httpx.Response(400, text='{"error":true}') if is_nbm(request) else None


def bad_body(request: httpx.Request) -> httpx.Response | None:
    return httpx.Response(200, text="<html>") if is_nbm(request) else None


@pytest.mark.parametrize(
    ("special", "status", "error"),
    [
        (timeout, 0, "ReadTimeout"),
        (undecodable, 0, "DecodingError"),
        (bad_request, 400, "HTTP 400"),
        (bad_body, 200, "JSONDecodeError"),
    ],
)
def test_one_failed_request_loses_nothing_else_and_is_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    special: Handler,
    status: int,
    error: str,
) -> None:
    monkeypatch.setattr("hazelst.sources.base.time.sleep", lambda s: None)
    _, clean = run_ingest(tmp_path / "clean", client_with(lambda r: None))
    capsys.readouterr()
    summary, conn = run_ingest(tmp_path / "failed", client_with(special))
    assert summary["open_meteo"]["status"] == "ok"
    assert conn.execute("SELECT status FROM run").fetchone()[0] == "ok"
    assert hourly(conn) == hourly(clean) != []
    step = summary["open_meteo_precip"]
    assert step["status"] == "degraded"
    assert len(step["errors"]) == 2 and all(error in e for e in step["errors"])
    assert precip.NBM not in step["forecast_precip"]
    assert len(step["forecast_precip"]) == 7
    # In the log and in the fetch record.
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert next(x for x in logged if x["step"] == "open_meteo_precip")["errors"] == step["errors"]
    bad = conn.execute(
        "SELECT http_status, json_extract(params, '$.meta.error') FROM fetch WHERE source = ?"
        " AND json_extract(params, '$.meta.group') = 'nbm'",
        (precip.SOURCE,),
    ).fetchall()
    assert [r[0] for r in bad] == [status, status]
    assert all(error in r[1] for r in bad)


def test_a_step_that_breaks_never_fails_the_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(precip, "fetch", boom)
    summary, conn = run_ingest(tmp_path, client_with(lambda r: None))
    assert summary["open_meteo_precip"]["status"] == "failed"
    assert summary["open_meteo_precip"]["errors"] == ["RuntimeError: boom"]
    assert conn.execute("SELECT status FROM run").fetchone()[0] == "ok"


def test_its_success_does_not_stand_in_for_the_forecast(tmp_path: Path) -> None:
    """With every forecast source down the job still fails, as before J40."""
    cfg = config.load({"HAZELST_DB": str(tmp_path / "h.db")})
    with pytest.raises(jobs.JobError, match="every source failed"):
        jobs.run_job(cfg, "ingest-forecast", client=replay_client(load_fixtures(PRECIP)))
    conn = db.connect(cfg.settings.db_path)
    assert conn.execute("SELECT count(*) FROM forecast_precip").fetchone()[0] == 0


# --- no forecast change --------------------------------------------------------------------


def without_sky(forecast: Forecast) -> Forecast:
    return forecast.model_copy(
        update={
            "mountains": [
                m.model_copy(update={"days": [d.model_copy(update={"sky": None}) for d in m.days]})
                for m in forecast.mountains
            ]
        }
    )


def test_only_the_sky_reads_the_new_fields(tmp_path: Path) -> None:
    """Report inputs, derived numbers, and learned inputs with and without the fields:
    the weather codes set each day's sky and change nothing else."""
    out = []
    skies = []
    for name, fixtures in (
        ("without", load_fixtures(FORECAST)),
        ("with", [*load_fixtures(FORECAST), *load_fixtures(PRECIP)]),
    ):
        _, conn = run_ingest(tmp_path / name, replay_client(fixtures))
        rows = [r for m in (ratio.MEAN_MODEL, *open_meteo.FINE_MODELS) for r in flat(m, 14.0)]
        with db.transaction(conn):
            ratio.store(conn, rows)
        run_id = derive.latest_ingest_run(conn)
        assert run_id is not None
        inputs = derive.load_inputs(conn, run_id, AS_OF)
        with_sky = derive.derive(config.load({}).mountains, inputs, for_date=DAY, as_of=AS_OF)
        skies.append({d.sky for m in with_sky.mountains for d in m.days})
        raw = without_sky(with_sky)
        ratios = ratio.Ratios.load(conn)
        by_ratio = ratio.compute(raw, inputs.hourly, ratios)
        out.append(
            (
                sorted(inputs.hourly, key=lambda r: tuple(str(v) for v in r)),
                inputs.nws,
                inputs.pressure,
                raw,
                by_ratio,
                fine.compute(raw, inputs.hourly, ratios, by_ratio),
                learn.model_forecasts(conn),
                ratio.lead_days(conn),
                jobs.unavailable_sources(conn, run_id),
            )
        )
        count = conn.execute("SELECT count(*) FROM forecast_precip").fetchone()[0]
        assert (count > 0) == (name == "with")
    assert out[0] == out[1]
    assert skies[0] == {None}
    assert skies[1] - {None}


# --- grid cells ------------------------------------------------------------------------------


def grid_client(*, drift: float = 0.0) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params
        if q["models"] == "gem_global":
            return httpx.Response(400, text="no such model")
        lats = [float(v) for v in q["latitude"].split(",")]
        lons = [float(v) for v in q["longitude"].split(",")]
        elevs = q["elevation"].split(",")
        assert len(lats) == len(lons) == len(elevs) == 16
        nan = elevs[0] == "nan"
        body = [
            {
                "latitude": lat + (drift if nan else 0.01),
                "longitude": lon,
                "elevation": 500.0 if nan else float(e),
            }
            for lat, lon, e in zip(lats, lons, elevs, strict=True)
        ]
        return httpx.Response(200, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_grid_cells_reads_the_elevation_at_the_cell(tmp_path: Path) -> None:
    cfg = config.load({"HAZELST_DB": str(tmp_path / "h.db")})
    results, errors = precip.grid_cells(grid_client(), cfg.mountains, pause=lambda s: None)
    assert set(errors) == {"gem_global"}
    assert len(results) == 7
    conn = db.connect(cfg.settings.db_path)
    db.migrate(conn)
    db.sync_mountains(conn, cfg.mountains)
    for located, read, rows in results:
        assert read.params["latitude"] != located.params["latitude"]
        assert precip.store_grid(conn, base.store_fetch(conn, None, read), rows) == 16
    row = conn.execute(
        "SELECT requested_ft, grid_lat, grid_elev_ft FROM model_grid"
        " WHERE model = 'gfs_global' AND mountain = 'killington' AND elevation = 'summit'"
    ).fetchone()
    m = next(m for m in cfg.mountains if m.key == "killington")
    assert tuple(row) == (m.summit_ft, round(m.lat + 0.01, 5), 1640)


def test_a_cell_that_reads_back_elsewhere_has_no_elevation() -> None:
    mountains = config.load({}).mountains
    results, _ = precip.grid_cells(grid_client(drift=0.05), mountains, pause=lambda s: None)
    assert all(r.grid_elev_ft is None for _, _, rows in results for r in rows)
