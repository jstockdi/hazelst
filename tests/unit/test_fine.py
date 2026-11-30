"""The finer models (J29): lead days, ratio fit, candidates, backtest, live day 1.

Fixtures are synthetic lead-day-1 summit series in `forecast_hourly` (one fetch
for the global models, one for the finer models, as the backfill stores them)
and resort reports in `observation`.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hazelst import config, db, fine, jobs, ratio, verify
from hazelst.digest import from_payload
from hazelst.models import Forecast, ForecastWindow, MountainForecast, ReportPayload
from hazelst.ratio import ALL_BANDS, BOTH_SIDES, MEAN_MODEL, DayWater, LeadDay
from hazelst.render import page
from hazelst.sources import open_meteo
from tests.drafts import report_config
from tests.pages import recorded_narrative
from tests.support import FIXTURES, load_fixtures, replay_client
from tests.unit import test_derive as td
from tests.unit.test_ratio import add_hours, add_report

CFG = config.load({})
MOUNTAINS = CFG.mountains
DAY0 = date(2026, 1, 5)
HRRR, NBM = "ncep_hrrr_conus", "ncep_nbm_conus"
AIFS = "ecmwf_aifs025_single"


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "h.db")
    db.migrate(c)
    db.sync_mountains(c, MOUNTAINS)
    return c


def test_lead_days_keep_the_mean_and_upslope_on_the_global_models(
    conn: sqlite3.Connection,
) -> None:
    add_hours(conn, DAY0, "loon", snow={"gfs_global": 0.07, "gem_global": 0.14}, temp=10,
              upslope=True)  # fmt: skip
    # The finer models' fetch: twice as much snow, no 850 hPa tag of their own.
    add_hours(conn, DAY0, "loon", snow={HRRR: 0.28, NBM: 0.21}, temp=10)
    (day,) = ratio.lead_days(conn).values()
    assert day.upslope  # the fine fetch casts no vote
    assert day.models[MEAN_MODEL].snow_in == pytest.approx((1.68 + 3.36) / 2)
    assert set(day.raw_models()) == {"gfs_global", "gem_global"}
    assert list(day.fine_models()) == [HRRR, NBM]
    assert day.models[HRRR].snow_in == pytest.approx(6.72)


def fine_day(mountain: str, day: date, water: float, *, hrrr: float, nbm_snow: float) -> LeadDay:
    g = DayWater(round(water * 7, 3), {"<=15": water})
    h = DayWater(round(hrrr * 7, 3), {"<=15": hrrr})
    n = DayWater(nbm_snow, {"<=15": round(nbm_snow / 7, 4)})
    return LeadDay(mountain, day, False, {"gfs_global": g, MEAN_MODEL: g, HRRR: h, NBM: n})


def test_each_fine_model_gets_its_own_ratio_and_candidates() -> None:
    # Resort snow 6 in: global water 0.3 (20:1), HRRR water 0.5 (12:1), NBM 4 in native.
    pairs = [
        (fine_day("loon", DAY0 + timedelta(days=i), 0.3, hrrr=0.5, nbm_snow=4.0), 6.0)
        for i in range(16)
    ]
    r = ratio.Ratios(ratio.fit(pairs, DAY0))
    assert r.ratio("loon", HRRR, "<=15", None) == 12.0
    assert r.ratio("loon", NBM, "<=15", None) == 10.5  # 6 / (4 / 7)
    assert r.ratio("loon", "gfs_global", "<=15", None) == 20.0
    assert ratio.fit_days(r, "loon", HRRR) == 16
    # ECMWF 9 km, HRDPS, AIFS have no fit days: thin, out of the method choice.
    assert ratio.thin_methods(r, "loon") == {"ifs9_ratio", "hrdps_ratio", "aifs_ratio"}
    test = fine_day("loon", DAY0 + timedelta(days=40), 0.1, hrrr=0.2, nbm_snow=1.5)
    values = ratio.fine_values(test, r)
    assert values["hrrr_ratio"] == pytest.approx(2.4)
    assert values["nbm_ratio"] == pytest.approx(1.5 / 7 * 10.5, abs=0.01)
    assert values["fine_ratio"] == pytest.approx((2.4 + 2.25) / 2, abs=0.01)
    assert values["nbm_raw"] == 1.5
    assert "ifs9_ratio" not in values


def test_fine_ratio_uses_every_model_when_all_are_thin() -> None:
    pairs = [(fine_day("loon", DAY0, 0.3, hrrr=0.5, nbm_snow=4.0), 6.0)]
    r = ratio.Ratios(ratio.fit(pairs, DAY0))
    assert ratio.FINE_RATIO in ratio.thin_methods(r, "loon")
    values = ratio.fine_values(fine_day("loon", DAY0, 0.1, hrrr=0.2, nbm_snow=1.5), r)
    assert values["fine_ratio"] == pytest.approx((values["hrrr_ratio"] + values["nbm_ratio"]) / 2)


def two_seasons(conn: sqlite3.Connection) -> None:
    """Loon, 16 snow days a season; HRRR forecasts twice the global snow water."""
    for start, obs in ((date(2025, 1, 5), 2.4), (date(2026, 1, 5), 4.8)):
        for i in range(16):
            d = start + timedelta(days=i)
            add_hours(conn, d, "loon", snow={"gfs_global": 0.07}, temp=10)
            add_hours(conn, d, "loon", snow={HRRR: 0.14, NBM: 0.1}, temp=10)
            add_report(conn, "loon", d, obs)
    conn.commit()


def test_backtest_scores_every_fine_candidate(conn: sqlite3.Connection) -> None:
    two_seasons(conn)
    result = ratio.backtest(
        conn, MOUNTAINS, fit_to=date(2025, 4, 30), test_from=date(2025, 11, 1),
        test_to=date(2026, 4, 30),
    )  # fmt: skip
    cells = {(c.mountain, c.method): c for c in result.cells}
    assert {m for _, m in cells} == set(ratio.BACKTEST_METHODS)
    # Fitted at 2.4 in from HRRR's 0.48 in of water (5:1); 2026 reports 4.8 in.
    hrrr = cells[("loon", "hrrr_ratio")]
    assert (hrrr.n, hrrr.bias_ratio) == (16, 0.5)
    assert cells[("loon", "nbm_raw")].bias_ratio == 0.5  # 2.4 in native vs 4.8
    assert cells[("loon", "raw_mean")].bias_ratio == 0.35  # unchanged by the fine models
    assert result.fine_fit_days[("loon", HRRR)] == 16
    assert result.fine_fit_days[("loon", "ecmwf_ifs")] == 0
    assert "hrrr_ratio" not in result.thin["loon"]
    assert {"ifs9_ratio", "hrdps_ratio", "aifs_ratio"} <= set(result.thin["loon"])
    # ECMWF 9 km, HRDPS, AIFS have no data: the raw mean stands in on every test day.
    assert result.fine_fallback_days["ifs9_ratio"] == 16
    assert result.fine_fallback_days["hrrr_ratio"] == 0


def test_backfill_edition_scores_fine_models_and_keeps_raw_mean_global(
    conn: sqlite3.Connection,
) -> None:
    two_seasons(conn)
    values = ratio.backfill_values(conn, MOUNTAINS, date(2026, 1, 5), date(2026, 1, 5))
    forecasts = verify.backfill_forecasts(conn, date(2026, 1, 5), date(2026, 1, 5), extra=values)
    (f,) = forecasts[date(2026, 1, 5)]
    assert f.methods["raw_mean"] == pytest.approx(1.68)  # GFS only, not the finer models
    assert f.methods[HRRR] == pytest.approx(3.36)
    assert f.methods["hrrr_ratio"] == pytest.approx(2.4)  # 2024-25 fit (5:1), season left out
    assert f.methods["nbm_raw"] == pytest.approx(2.4)
    # GFS's 2.4 (10:1 on 1.68 / 7), HRRR's and NBM's: NBM 2.4 in at 7:1 fitted to 2.4.
    assert f.methods["six_mean"] == pytest.approx(2.4)
    # A day stored or scored without the candidate keeps every other method.
    plain = verify.backfill_forecasts(conn, date(2026, 1, 5), date(2026, 1, 5))
    (g,) = plain[date(2026, 1, 5)]
    assert "six_mean" not in g.methods and g.methods["raw_mean"] == f.methods["raw_mean"]


# --- live day 1 ------------------------------------------------------------------------------

FINE_DAY = FIXTURES / "open_meteo" / "2026-11-27"


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> config.Config:
    monkeypatch.setattr(jobs, "clock", lambda: datetime(2026, 11, 27, 12, 0, tzinfo=UTC))
    c = report_config(monkeypatch, tmp_path / "h.db")
    jobs.run_job(
        c, "ingest-forecast", date(2026, 11, 27), client=replay_client(load_fixtures(FINE_DAY))
    )
    return c


def flat(model: str, value: float) -> list[ratio.RatioRow]:
    return [
        ratio.RatioRow(m, model, b, BOTH_SIDES, value, 30, "2026-11-24")
        for m in (*(x.key for x in MOUNTAINS), ratio.ALL_MOUNTAINS)
        for b in (*ratio.BANDS, ALL_BANDS)
    ]


def test_report_build_stores_fine_candidates_and_applies_the_chosen_day_1(
    built: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 11, 27)
    conn = db.connect(built.settings.db_path)
    rows = [r for m in (MEAN_MODEL, *open_meteo.FINE_MODELS) for r in flat(m, 14.0)]
    with db.transaction(conn):
        ratio.store(conn, rows)
    summary = jobs.run_job(built, "report-build", day, options={"force": True})
    assert len(summary["fine"]["mountains"]) == 8
    run_id = summary["run_id"]
    stored = conn.execute(
        "SELECT mountain, method, snow_in, lo_in, hi_in FROM forecast_window"
        " WHERE run_id = ? AND method NOT IN ('raw_mean', 'resort_ratio')",
        (run_id,),
    ).fetchall()
    methods = {r[1] for r in stored}
    assert methods == set(ratio.FINE_METHODS)
    assert {r[0] for r in stored} == {m.key for m in MOUNTAINS}
    fine_rows = {(r[0], r[1]): r for r in stored}
    for m in MOUNTAINS:  # every candidate's range holds all of the mountain's candidates' spread
        singles = [fine_rows[(m.key, ratio.fine_method(x))] for x in open_meteo.FINE_MODELS]
        for row in singles:
            assert row[3] <= min(r[2] for r in singles)
            assert row[4] >= max(r[2] for r in singles)

    # Pick HRRR x ratio for Killington's day 1.
    real_apply = fine.apply
    monkeypatch.setattr(
        fine, "apply", lambda f, c, chosen: real_apply(f, c, {"killington": "hrrr_ratio"})
    )
    summary = jobs.run_job(built, "report-build", day, options={"force": True})
    payload = ReportPayload.model_validate_json(
        conn.execute("SELECT payload FROM report ORDER BY version DESC LIMIT 1").fetchone()[0]
    )
    by_key = {m.key: m.forecast for m in payload.mountains}
    for f in by_key.values():  # every published value lies inside its own range
        for w in f.windows.values():
            assert w.range[0] <= w.snow_in <= w.range[1]
        for d in f.days:
            assert d.range is not None and d.range[0] <= d.snow_in <= d.range[1]
        assert f.days[0].range == f.windows["1d"].range
    kf = by_key["killington"]
    assert kf.day1_method == "hrrr_ratio"
    assert kf.days[0].snow_in == fine_rows[("killington", "hrrr_ratio")][2]
    assert kf.windows["1d"].snow_in == kf.days[0].snow_in  # chart and table agree
    assert sum(d.snow_in for d in kf.days[:3]) == pytest.approx(kf.windows["3d"].snow_in, abs=0.2)
    assert sum(d.snow_in for d in kf.days) == pytest.approx(kf.windows["5d"].snow_in, abs=0.3)
    assert by_key["loon"].day1_method is None
    html = page.render_report(payload, recorded_narrative())
    assert "day 1: HRRR ratio" in html


def test_apply_shifts_windows_by_the_day_1_difference() -> None:
    rows = [r for m in open_meteo.MODELS for r in td.hourly(m, snowfall_in=0.05)]
    rows += td.hourly(HRRR, snowfall_in=0.1)[:30]  # HRRR ends after 30 h
    rows += td.hourly(NBM, issued=td.AS_OF - timedelta(hours=19), snowfall_in=0.3)  # stale
    forecast = td.run(rows)
    ratios = ratio.Ratios(r for m in (MEAN_MODEL, HRRR, NBM) for r in flat(m, 14.0))
    computed = fine.compute(forecast, rows, ratios, ratio.compute(forecast, rows, ratios))
    k = computed["killington"]
    # 2.4 in / 7 x 14; NBM stale
    assert k.values == {"hrrr_ratio": 4.8, "fine_ratio": 4.8, "six_mean": 3.0}
    applied = fine.apply(forecast, computed, {"killington": "hrrr_ratio"})
    before, after = forecast.mountain("killington"), applied.mountain("killington")
    assert [d.snow_in for d in after.days] == [4.8, 1.2, 1.2, 1.2, 1.2]
    assert after.windows["1d"].snow_in == 4.8
    # The range spans every fresh day-1 value, never HRRR alone.
    assert after.windows["1d"].by_model == {m: 2.4 for m in open_meteo.MODELS} | {HRRR: 4.8}
    assert after.windows["1d"].range == after.days[0].range == (2.4, 4.8)
    assert after.windows["3d"].range == (4.8, 7.2)  # 2.4 + 2 x 1.2 .. 4.8 + 2 x 1.2
    assert after.days[1].range == (1.2, 1.2)
    assert after.windows["3d"].snow_in == pytest.approx(before.windows["3d"].snow_in + 3.6)
    assert after.windows["5d"].snow_in == pytest.approx(sum(d.snow_in for d in after.days))
    assert after.windows["5d"].raw_mean_in == before.windows["5d"].snow_in
    assert after.day1_method == "hrrr_ratio"
    # A global method, or a candidate without a value today, leaves the mountain as it was.
    assert fine.apply(forecast, computed, {"killington": "resort_ratio"}) == forecast
    assert fine.apply(forecast, computed, {"killington": "nbm_raw"}) == forecast


# --- the day-1 range (J38) --------------------------------------------------------------------

# Sugarbush, 2026-11-28 2:40 PM (run 239): every day-1 value stored that edition.
SB_GLOBAL_1D = {"gfs_global": 1.0, "ecmwf_ifs025": 2.0, "gem_global": 0.6}
SB_GLOBAL_3D = {"gfs_global": 1.1, "ecmwf_ifs025": 2.3, "gem_global": 0.6}
SB_FINE = {"ecmwf_ifs": 4.0, HRRR: 5.8, "gem_hrdps_continental": 5.5, NBM: 2.4, AIFS: 0.0}
SB_VALUES = {ratio.fine_method(m): v for m, v in SB_FINE.items()} | {
    "fine_ratio": 3.5,
    "nbm_raw": 1.9,
}


def sugarbush_fine(**fine_by_model: float) -> fine.FineDay:
    by_model = {**SB_FINE, **fine_by_model}
    return fine.FineDay(values=SB_VALUES, by_model=by_model, spread={**SB_GLOBAL_1D, **by_model})


def sugarbush() -> Forecast:
    """The mountain on `resort_ratio`, before the finer day 1 (run 239's stored rows)."""

    def window(
        snow: float, lo: float, hi: float, by_model: dict[str, float], nws: float | None
    ) -> ForecastWindow:
        return ForecastWindow(
            snow_in=snow,
            range=(lo, hi),
            confidence="high",
            by_model=dict(by_model),
            base_snow_in=0.7,
            nws_in=nws,
            nws_ice_in=0.0,
            nws_disagrees=False,
            raw_mean_in=0.7,
        )

    template = td.run(td.three_models(snowfall_in=0.0))
    mf: MountainForecast = template.mountain("killington")
    snow = [1.2, 0.1, 0.0, 0.0, 0.0]
    mf = mf.model_copy(
        update={
            "key": "sugarbush",
            "method": "resort_ratio",
            "windows": {
                "1d": window(1.2, 0.6, 2.0, SB_GLOBAL_1D, 1.4),
                "3d": window(1.3, 0.6, 2.3, SB_GLOBAL_3D, 1.5),
                "5d": window(1.3, 0.6, 2.3, SB_GLOBAL_3D, None),
            },
            "days": [
                d.model_copy(update={"snow_in": s}) for d, s in zip(mf.days, snow, strict=True)
            ],
        }
    )
    return template.model_copy(update={"mountains": [mf]})


def test_a_single_model_day_1_takes_its_range_from_every_day_1_value() -> None:
    # Published as 4.0″, range 4.0-4.0, "high": one model has no spread of its own.
    after = fine.apply(
        sugarbush(), {"sugarbush": sugarbush_fine()}, {"sugarbush": "ifs9_ratio"}
    ).mountain("sugarbush")
    w = after.windows
    assert {k: x.snow_in for k, x in w.items()} == {"1d": 4.0, "3d": 4.1, "5d": 4.1}
    assert (w["1d"].range, w["1d"].confidence) == ((0.0, 5.8), "medium")
    assert (w["3d"].range, w["3d"].confidence) == ((0.1, 5.9), "medium")
    assert w["5d"].range == (0.1, 5.9)
    assert w["1d"].by_model == {**SB_GLOBAL_1D, **SB_FINE}
    assert w["3d"].by_model == SB_GLOBAL_3D
    assert after.days[0].range == (0.0, 5.8)


def test_nbm_raw_range_holds_the_native_value_shown() -> None:
    after = fine.apply(
        sugarbush(), {"sugarbush": sugarbush_fine()}, {"sugarbush": "nbm_raw"}
    ).mountain("sugarbush")
    w = after.windows["1d"]
    assert (w.snow_in, w.range, w.by_model[NBM]) == (1.9, (0.0, 5.8), 1.9)


def test_a_wide_day_1_is_low_confidence() -> None:
    after = fine.apply(
        sugarbush(), {"sugarbush": sugarbush_fine(**{HRRR: 7.3})}, {"sugarbush": "ifs9_ratio"}
    ).mountain("sugarbush")
    assert (after.windows["1d"].range, after.windows["1d"].confidence) == ((0.0, 7.3), "low")


def test_a_3d_range_keeps_each_global_models_later_days() -> None:
    f = sugarbush()
    mf = f.mountain("sugarbush")
    later = {"gfs_global": 1.0, "ecmwf_ifs025": 11.0, "gem_global": 0.6}  # +0, +9, +0 after day 1
    w3 = mf.windows["3d"].model_copy(update={"snow_in": 4.2, "by_model": later})
    mf = mf.model_copy(update={"windows": {**mf.windows, "3d": w3}})
    after = fine.apply(
        f.model_copy(update={"mountains": [mf]}),
        {"sugarbush": sugarbush_fine()},
        {"sugarbush": "ifs9_ratio"},
    ).mountain("sugarbush")
    # Lowest: GEM 0.6 with no later snow. Highest: ECMWF's own 11.0 (HRRR 5.8 + the mean's 3.0).
    assert after.windows["3d"].snow_in == 7.0
    assert after.windows["3d"].range == (0.6, 11.0)
    assert after.windows["3d"].confidence == "low"


def test_a_thin_model_and_a_stale_global_model_stay_out_of_the_range() -> None:
    rows = [
        r
        for i, m in enumerate(open_meteo.MODELS)
        for r in td.hourly(
            m,
            snowfall_in=0.05 * (i + 1),
            issued=td.AS_OF - timedelta(hours=20 if m == "gem_global" else 4),
        )
    ]
    rows += td.hourly(HRRR, snowfall_in=0.3) + td.hourly(NBM, snowfall_in=0.2)
    forecast = td.run(rows)
    assert "gem_global" not in forecast.used_models
    thin = [dataclasses.replace(r, n=3) for r in flat(HRRR, 14.0)]
    ratios = ratio.Ratios([*flat(MEAN_MODEL, 14.0), *flat(NBM, 14.0), *thin])
    computed = fine.compute(forecast, rows, ratios, ratio.compute(forecast, rows, ratios))
    fd = computed["killington"]
    assert fd.by_model[HRRR] == 14.4
    assert fd.spread == {"gfs_global": 2.4, "ecmwf_ifs025": 4.8, NBM: 9.6}
    after = fine.apply(forecast, computed, {"killington": "nbm_ratio"}).mountain("killington")
    assert after.windows["1d"].range == (2.4, 9.6)


def test_the_digest_and_the_day_1_cell_carry_the_range(
    built: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_apply = fine.apply

    def apply_sugarbush(f: Forecast, c: object, chosen: object) -> Forecast:
        done = real_apply(
            sugarbush(), {"sugarbush": sugarbush_fine()}, {"sugarbush": "ifs9_ratio"}
        ).mountain("sugarbush")
        day = f.mountain("sugarbush").days[0].model_copy(
            update={"snow_in": done.days[0].snow_in, "range": done.days[0].range}
        )  # fmt: skip
        mountains = [
            m.model_copy(update={"windows": done.windows, "days": [day, *m.days[1:]],
                                 "day1_method": done.day1_method})
            if m.key == "sugarbush" else m
            for m in f.mountains
        ]  # fmt: skip
        return f.model_copy(update={"mountains": mountains})

    monkeypatch.setattr(fine, "apply", apply_sugarbush)
    jobs.run_job(built, "report-build", date(2026, 11, 27), options={"force": True})
    conn = db.connect(built.settings.db_path)
    payload = ReportPayload.model_validate_json(
        conn.execute("SELECT payload FROM report ORDER BY version DESC LIMIT 1").fetchone()[0]
    )
    mountain = from_payload(payload).mountain("sugarbush")
    assert mountain is not None
    w = mountain.windows["1d"]
    assert (w.lo_in, w.hi_in, w.confidence) == (0.0, 5.8, "medium")
    assert w.by_model[HRRR] == 5.8
    cell = next(r for r in page.snow_timeline(payload).rows if r.key == "sugarbush").days[0]
    assert (cell.text, cell.sub) == ("4″", "0\N{EN DASH}6")


# --- the six-model average (J45) ---------------------------------------------------------------

HRDPS = "gem_hrdps_continental"
IFS9 = "ecmwf_ifs"
# Killington, flat ratios of 14 (2 x Open-Meteo's 7:1): per-hour snowfall -> day-1 inches.
SIX_HOURLY = {
    "gfs_global": 0.025,  # 1.2
    "ecmwf_ifs025": 0.05,  # 2.4
    "gem_global": 0.0125,  # 0.6
    HRRR: 0.1,  # 4.8
    HRDPS: 0.125,  # 6.0
    NBM: 0.0625,  # 3.0
}
SIX_DAY1 = {
    "gfs_global": 1.2, "ecmwf_ifs025": 2.4, "gem_global": 0.6, HRRR: 4.8, HRDPS: 6.0, NBM: 3.0,
}  # fmt: skip
OUTSIDE = {IFS9: 0.2, AIFS: 0.0}  # 9.6 and 0.0: outside the six models' range on both sides


def six_rows(
    *, stale: tuple[str, ...] = (), hours: dict[str, int] | None = None, skip: tuple[str, ...] = ()
) -> list[open_meteo.HourlyRow]:
    rows = []
    for model, value in {**SIX_HOURLY, **OUTSIDE}.items():
        if model in skip:
            continue
        age = 20 if model in stale else 4
        series = td.hourly(model, snowfall_in=value, issued=td.AS_OF - timedelta(hours=age))
        n = (hours or {}).get(model, len(series) if model in open_meteo.MODELS else 30)
        rows += series[:n]
    return rows


def six_ratios(*, thin: tuple[str, ...] = ()) -> ratio.Ratios:
    cells = []
    for model in (MEAN_MODEL, *open_meteo.FINE_MODELS):
        cells += [dataclasses.replace(r, n=3) if model in thin else r for r in flat(model, 14.0)]
    return ratio.Ratios(cells)


def six_run(
    rows: list[open_meteo.HourlyRow], ratios: ratio.Ratios
) -> tuple[MountainForecast, MountainForecast, fine.FineDay]:
    """(Killington on `resort_ratio`, with the six-model day 1, its candidates)."""
    raw = td.run(rows)
    by_ratio = ratio.compute(raw, rows, ratios)
    computed = fine.compute(raw, rows, ratios, by_ratio)
    before = ratio.apply(raw, by_ratio, ["killington"])
    after = fine.apply(before, computed, {"killington": "six_mean"})
    return before.mountain("killington"), after.mountain("killington"), computed["killington"]


def test_six_mean_averages_the_six_models_equally() -> None:
    before, after, fd = six_run(six_rows(), six_ratios())
    assert fd.spread == SIX_DAY1
    assert fd.values["six_mean"] == 3.0  # 18.0 / 6; ECMWF 9 km and AIFS are not in it
    assert before.days[0].snow_in == 1.4
    assert after.day1_method == "six_mean" and after.method == "resort_ratio"
    assert after.days[0].snow_in == after.windows["1d"].snow_in == 3.0
    # Range and confidence from the same six: 9 km (9.6) and AIFS (0.0) do not widen it.
    assert after.windows["1d"].range == after.days[0].range == (0.6, 6.0)
    assert after.windows["1d"].confidence == "medium"
    assert after.windows["1d"].by_model == SIX_DAY1
    # Days 2-5 stay on the global method, and the windows shift by the day-1 difference.
    assert [d.snow_in for d in after.days[1:]] == [d.snow_in for d in before.days[1:]]
    for key in ("1d", "3d", "5d"):
        shift = after.windows[key].snow_in - before.windows[key].snow_in
        assert shift == pytest.approx(1.6)
    assert sum(d.snow_in for d in after.days[:3]) == pytest.approx(
        after.windows["3d"].snow_in, abs=0.15
    )
    # A global model keeps its own later days, a finer model takes the mean's 2 x 1.4.
    assert after.windows["3d"].range == (1.8, 8.8)
    assert after.windows["3d"].confidence == "low"


def test_the_drawers_day_1_holds_the_averaged_values() -> None:
    before, after, _ = six_run(six_rows(), six_ratios())
    day1 = after.days[0].by_model
    assert {m: day1[m] for m in SIX_DAY1} == SIX_DAY1
    assert sum(day1[m] for m in SIX_DAY1) / 6 == pytest.approx(after.days[0].snow_in, abs=0.05)
    # ECMWF 9 km and AIFS keep their rows, in the same terms as the six.
    assert set(day1) == set(before.days[0].by_model)
    assert (day1[IFS9], day1[AIFS]) == (9.6, 0.0)
    # Later days stay as Open-Meteo reports them.
    assert [d.by_model for d in after.days[1:]] == [d.by_model for d in before.days[1:]]
    assert before.days[0].by_model[HRRR] == 2.4


@pytest.mark.parametrize(
    ("rows", "ratios", "out"),
    [
        (six_rows(skip=(HRDPS,)), six_ratios(), HRDPS),
        (six_rows(stale=(HRRR,)), six_ratios(), HRRR),
        (six_rows(hours={NBM: 20}), six_ratios(), NBM),  # does not cover day 1
        (six_rows(), six_ratios(thin=(NBM,)), NBM),
        (six_rows(stale=("gem_global",)), six_ratios(), "gem_global"),  # not in use
    ],
    ids=["missing", "stale", "short", "thin", "stale-global"],
)
def test_a_model_that_is_not_usable_is_left_out_of_the_average_and_the_range(
    rows: list[open_meteo.HourlyRow], ratios: ratio.Ratios, out: str
) -> None:
    _, after, fd = six_run(rows, ratios)
    rest = {m: v for m, v in SIX_DAY1.items() if m != out}
    assert fd.spread == rest
    assert after.days[0].snow_in == round(sum(rest.values()) / 5, 1)
    assert after.windows["1d"].range == (min(rest.values()), max(rest.values()))
    assert after.windows["1d"].by_model == rest
    if out in after.days[0].by_model:  # its drawer row keeps a value in the same terms
        assert after.days[0].by_model[out] == SIX_DAY1[out]


def test_without_a_finer_model_day_1_is_the_global_method() -> None:
    three = (HRRR, HRDPS, NBM)
    for rows, ratios in (
        (six_rows(skip=three), six_ratios()),  # ECMWF 9 km and AIFS only
        (six_rows(stale=three), six_ratios()),
        (six_rows(), six_ratios(thin=three)),
    ):
        before, after, fd = six_run(rows, ratios)
        assert "six_mean" not in fd.values
        assert after == before and after.day1_method is None
    assert "six_mean" in ratio.thin_methods(six_ratios(thin=three), "killington")
    assert "six_mean" not in ratio.thin_methods(six_ratios(thin=(HRRR, NBM)), "killington")
    # No finer model at all: no candidates, and the forecast is unchanged.
    rows = six_rows(skip=(*three, IFS9, AIFS))
    raw = td.run(rows)
    assert fine.compute(raw, rows, six_ratios(), ratio.compute(raw, rows, six_ratios())) == {}


def test_day_1_is_resort_fitted_at_a_raw_mean_mountain() -> None:
    rows = six_rows()
    raw = td.run(rows)  # Pico's global method is the model mean
    computed = fine.compute(raw, rows, six_ratios(), ratio.compute(raw, rows, six_ratios()))
    after = fine.apply(raw, computed, {"killington": "six_mean"}).mountain("killington")
    assert after.method == "raw_mean"
    assert after.days[0].snow_in == 3.0
    assert [d.snow_in for d in after.days[1:]] == [0.7] * 4
    assert after.windows["1d"].range == (0.6, 6.0)


def test_the_archives_six_model_average_holds_only_day_ahead_models() -> None:
    def water(snow: float) -> DayWater:
        return DayWater(snow, {"<=15": snow / 7})

    models = {"gfs_global": 1.0, "gem_global": 3.0, HRRR: 2.0, HRDPS: 4.0, NBM: 5.0}
    short_lead = {IFS9: 40.0, AIFS: 40.0}
    day = LeadDay("loon", DAY0, False, {m: water(v) for m, v in {**models, **short_lead}.items()})
    # No ECMWF 0.25 in the archive: the mean of the five that have it, x 2 for 14:1.
    assert ratio.fine_values(day, six_ratios())["six_mean"] == pytest.approx(6.0)
    thin = ratio.fine_values(day, six_ratios(thin=(NBM,)))
    assert thin["six_mean"] == pytest.approx(5.0)
    none = ratio.fine_values(day, six_ratios(thin=(HRRR, HRDPS, NBM)))
    assert "six_mean" not in none
    globals_only = LeadDay("loon", DAY0, False, {"gfs_global": water(1.0)})
    assert "six_mean" not in ratio.fine_values(globals_only, six_ratios())


def test_six_mean_is_stored_and_verified_and_older_rows_still_score(
    built: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 11, 27)
    conn = db.connect(built.settings.db_path)
    rows = [r for m in (MEAN_MODEL, *open_meteo.FINE_MODELS) for r in flat(m, 14.0)]
    with db.transaction(conn):
        ratio.store(conn, rows)
        conn.executemany(
            "INSERT INTO method_gate (mountain, method, n, chosen, decided_at)"
            " VALUES (?, ?, 0, 1, 'x')",
            [(m.key, name) for m in MOUNTAINS for name in ("resort_ratio", "six_mean")],
        )
    summary = jobs.run_job(built, "report-build", day, options={"force": True})
    assert summary["fine"]["day1"] == {m.key: "six_mean" for m in MOUNTAINS}
    payload = ReportPayload.model_validate_json(
        conn.execute("SELECT payload FROM report ORDER BY version DESC LIMIT 1").fetchone()[0]
    )
    stored = dict(
        conn.execute(
            "SELECT mountain, json_object('v', snow_in, 'lo', lo_in, 'hi', hi_in, 'c', confidence)"
            " FROM forecast_window WHERE run_id = ? AND method = 'six_mean'",
            (summary["run_id"],),
        )
    )
    for m in payload.mountains:
        f, w = m.forecast, m.forecast.windows["1d"]
        assert f.day1_method == "six_mean"
        assert set(w.by_model) == {*open_meteo.MODELS, HRRR, HRDPS, NBM}
        values = [v for v in w.by_model.values() if v is not None]
        assert w.snow_in == f.days[0].snow_in == round(sum(values) / 6, 1)
        assert w.range == f.days[0].range == (min(values), max(values))
        assert {k: f.days[0].by_model[k] for k in w.by_model} == w.by_model
        row = json.loads(stored[m.key])
        assert (row["v"], (row["lo"], row["hi"]), row["c"]) == (w.snow_in, w.range, w.confidence)
    assert "day 1: six-model average" in page.render_report(payload, recorded_narrative())
    scored = {r.method for r in verify.verify_date(conn, MOUNTAINS, day)}
    assert "six_mean" in scored

    # An edition stored before J45: the same rows without the new candidate.
    conn.execute("DELETE FROM forecast_window WHERE method = 'six_mean'")
    before = {r.method for r in verify.verify_date(conn, MOUNTAINS, day)}
    assert before == scored - {"six_mean"}
    old = payload.model_copy(
        update={
            "mountains": [
                m.model_copy(
                    update={"forecast": m.forecast.model_copy(update={"day1_method": "nbm_raw"})}
                )
                for m in payload.mountains
            ]
        }
    )
    reread = ReportPayload.model_validate_json(old.model_dump_json())
    assert "day 1: NBM snowfall" in page.render_report(reread, recorded_narrative())
