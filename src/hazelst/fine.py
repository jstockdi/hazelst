"""The day-1 candidates in the live forecast (J29, J45; decisions rows 30 and 41).

forecast-method.md, "Snow amount" (finer models). Each ingest collects five
finer models (`open_meteo.FINE_MODELS`), scored for day 1 only, because HRRR
and HRDPS end 18-48 h after their run:

- **Candidates.** `<short>_ratio`: one finer model's day-1 summit snow water
  by temperature band times its own resolved `snow_ratio` (with the
  `nw_upslope` split, as `resort_ratio`); `fine_ratio`: the mean of those over
  the models with at least 15 fit days at the mountain; `nbm_raw`: NBM's
  native snowfall as is; `six_mean`, the six-model average: the mean of each
  used global model's `resort_ratio` value and the ratio value of each of HRRR,
  HRDPS, and NBM with at least 15 fit days there (`ratio.fine_values` and
  `ratio.six_members`, the same rules the backtest scores).
- **Inputs.** A model counts when its run is at most 18 h old at `as_of` and
  it covers at least 23 hours of day 1 (6 AM -> 6 AM).
- **Stored.** `report-build` writes each candidate's 1d `forecast_window` row,
  so `forecast-verify` scores it beside `raw_mean` every day.
- **Shown.** Day 1 is `six_mean` at every mountain (`method.DAY1_METHOD`): day 1
  takes its value and each window shifts by the same difference, so the days
  still sum to the windows; days 2-5 stay on the mountain's global method. With
  none of HRRR, HRDPS, and NBM usable at a mountain there is no `six_mean`, and
  day 1 is the global method's too.
- **Range** (J45). The 1d range is the min-max of the values `six_mean` averages.
  The 3d and 5d ranges are the min-max of those models' window totals: a global
  model's day-1 value plus its own later days, a finer model's plus the mean's.
  Confidence follows from the range. Any other candidate's stored row adds its
  own value to that spread.
- **Drawer.** Day 1's `by_model` holds each model's ratio value, so the six are
  the values averaged; later days stay as Open-Meteo reports them.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from hazelst import learn, ratio
from hazelst.derive import STALE_AFTER_H, confidence, nws_disagrees
from hazelst.models import Forecast, ForecastWindow, MountainForecast, WindowKey
from hazelst.sources import open_meteo
from hazelst.sources.open_meteo import HourlyRow

WINDOW: WindowKey = "1d"


@dataclass(frozen=True)
class FineDay:
    """One mountain's day-1 candidates."""

    values: dict[str, float]  # method -> day-1 snow
    by_model: dict[str, float]  # finer model -> its ratio value
    # Every day-1 value the 1d range spans, the ones `six_mean` averages: global model ->
    # its `resort_ratio` value, HRRR / HRDPS / NBM with enough fit days -> its ratio value.
    spread: dict[str, float]
    # Every model's ratio value for the drawer, stale and thin models' included.
    drawer: dict[str, float] = field(default_factory=dict)


def fresh_models(hourly: Iterable[HourlyRow], as_of: datetime) -> set[str]:
    """Finer models whose newest run is at most 18 h old at `as_of`."""
    newest: dict[str, datetime] = {}
    for row in hourly:
        if not open_meteo.is_fine(row.model) or row.issued_at is None:
            continue
        at = datetime.fromisoformat(row.issued_at)
        if row.model not in newest or at > newest[row.model]:
            newest[row.model] = at
    limit = timedelta(hours=STALE_AFTER_H)
    return {m for m, at in newest.items() if as_of - at <= limit}


def compute_mountain(
    mf: MountainForecast,
    rows: Iterable[HourlyRow],
    ratios: ratio.Ratios,
    *,
    anchor: datetime,
    models: set[str],
    global_day1: Mapping[str, float],
    all_global_day1: Mapping[str, float],
) -> FineDay | None:
    """Day-1 candidates from one ingest's summit rows; None when no finer model covers day 1.

    `models` are the fresh finer models; `global_day1` is each used global model's day-1
    value (`_global_day1`), `all_global_day1` each global model's, stale ones included.
    """
    start = anchor.astimezone(UTC)
    end = start + timedelta(hours=24)
    hours: dict[str, list[tuple[float, float | None]]] = defaultdict(list)
    for row in rows:
        if not open_meteo.is_fine(row.model) or row.elevation != "summit":
            continue
        if row.snowfall_in is None:
            continue
        if start <= datetime.fromisoformat(row.valid_at) < end:
            hours[row.model].append((row.snowfall_in, row.temp_f))
    covered = {
        m: ratio._day_water(values) for m, values in hours.items() if len(values) >= learn.MIN_HOURS
    }
    waters = {m: dw for m, dw in covered.items() if m in models}
    if not waters:
        return None
    day = mf.days[0]
    ld = ratio.LeadDay(
        mountain=mf.key, day=day.date, upslope="nw_upslope" in day.tags, models=waters
    )
    values = ratio.fine_values(ld, ratios)
    if not values:
        return None
    by_model = {
        m: round(values[ratio.fine_method(m)], 1)
        for m in open_meteo.FINE_MODELS
        if ratio.fine_method(m) in values
    }
    six = ratio.six_members(global_day1, by_model, ratio.thin_models(ratios, mf.key))
    if six:
        values[ratio.SIX_MEAN] = sum(six.values()) / len(six)
    drawer = {
        m: v
        for m, dw in covered.items()
        if (v := ratios.day_snow(ld, dw, m, split=True)) is not None
    }
    return FineDay(
        values={k: round(v, 1) for k, v in values.items()},
        by_model=by_model,
        spread=six or dict(global_day1),
        drawer={**all_global_day1, **{m: round(v, 1) for m, v in drawer.items()}},
    )


def _global_day1(
    mf: MountainForecast, used: Iterable[str], ratio_forecast: ratio.RatioForecast | None
) -> dict[str, float]:
    """Each used global model's day-1 snow: its `resort_ratio` value (its raw value
    before any ratio has been fitted)."""
    by_model = (
        ratio_forecast.windows[WINDOW].by_model if ratio_forecast else mf.windows[WINDOW].by_model
    )
    return {m: v for m in used if (v := by_model.get(m)) is not None}


def compute(
    forecast: Forecast,
    hourly: Iterable[HourlyRow],
    ratios: ratio.Ratios,
    ratio_forecasts: Mapping[str, ratio.RatioForecast],
) -> dict[str, FineDay]:
    """Mountain -> day-1 candidates from the rows derive read (empty without finer models).

    Call with the raw (derive) forecast and `ratio.compute`'s result for it.
    """
    rows = list(hourly)
    models = fresh_models(rows, forecast.as_of)
    if not models:
        return {}
    by_mountain: dict[str, list[HourlyRow]] = defaultdict(list)
    for row in rows:
        by_mountain[row.mountain].append(row)
    out: dict[str, FineDay] = {}
    for mf in forecast.mountains:
        found = compute_mountain(
            mf,
            by_mountain[mf.key],
            ratios,
            anchor=forecast.anchor,
            models=models,
            global_day1=_global_day1(mf, forecast.used_models, ratio_forecasts.get(mf.key)),
            all_global_day1=_global_day1(mf, open_meteo.MODELS, ratio_forecasts.get(mf.key)),
        )
        if found is not None:
            out[mf.key] = found
    return out


def _range(method: str, fd: FineDay) -> tuple[float, float]:
    """The 1d range: the values `six_mean` averages, and the method's own."""
    values = [*fd.spread.values(), fd.values[method]]
    return min(values), max(values)


def _window_range(
    method: str, fd: FineDay, mf: MountainForecast, window: WindowKey
) -> tuple[float, float]:
    """A 3d or 5d range: the models' window totals from their day-1 values.

    `mf` is the mountain before the finer day 1 is applied. A global model keeps its
    own later days; a finer model, which covers day 1 only, takes the mean's.
    """
    day1, w = mf.windows[WINDOW], mf.windows[window]
    later = w.snow_in - mf.days[0].snow_in
    totals = [fd.values[method] + later]
    for model, value in fd.spread.items():
        total, first = w.by_model.get(model), day1.by_model.get(model)
        own = later if total is None or first is None else total - first
        totals.append(value + own)
    return round(max(min(totals), 0.0), 1), round(max(max(totals), 0.0), 1)


def _by_model(method: str, fd: FineDay) -> dict[str, float | None]:
    if method == ratio.SIX_MEAN:
        return dict(fd.spread)
    if method == ratio.FINE_RATIO:
        return dict(fd.by_model)
    if method == ratio.NBM_RAW:
        return {ratio.NBM_MODEL: fd.values[method]}
    model = next(m for m in open_meteo.FINE_MODELS if ratio.fine_method(m) == method)
    return {model: fd.values[method]}


def _day1_models(method: str, fd: FineDay) -> dict[str, float | None]:
    """The 1d window's models: the range's values, with the method's own model as shown."""
    if method == ratio.FINE_RATIO:
        return dict(fd.spread)
    return {**fd.spread, **_by_model(method, fd)}


def store_rows(
    conn: sqlite3.Connection, run_id: int, forecast: Forecast, computed: Mapping[str, FineDay]
) -> int:
    """A 1d `forecast_window` row per candidate; NWS and base values copy `raw_mean`'s.

    Call with the raw (derive) forecast, so the copied values are the model mean's.
    """
    params = []
    for mf in forecast.mountains:
        fd = computed.get(mf.key)
        if fd is None:
            continue
        raw = mf.windows[WINDOW]
        for method in fd.values:
            lo, hi = _range(method, fd)
            params.append(
                (
                    run_id,
                    mf.key,
                    WINDOW,
                    method,
                    fd.values[method],
                    lo,
                    hi,
                    confidence(lo, hi),
                    json.dumps(_by_model(method, fd)),
                    raw.base_snow_in,
                    raw.nws_in,
                    raw.nws_ice_in,
                )
            )
    conn.executemany(
        "INSERT OR REPLACE INTO forecast_window (run_id, mountain, window, method, snow_in,"
        " lo_in, hi_in, confidence, by_model, base_snow_in, nws_in, nws_ice_in)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params,
    )
    return len(params)


def apply(
    forecast: Forecast, computed: Mapping[str, FineDay], chosen: Mapping[str, str]
) -> Forecast:
    """The forecast with each mountain's chosen day-1 candidate.

    `chosen` maps a mountain to its day-1 method; a mountain whose method is
    not a day-1 candidate, or has no value today, is unchanged. Day 1
    takes the candidate's value, every window shifts by the same difference
    (floored at 0), each window's range and confidence come from the spread
    of the six models' day-1 values (`_range`, `_window_range`), and day 1's
    `by_model` (the drawer) holds each model's ratio value.
    """
    mountains = []
    for mf in forecast.mountains:
        method = chosen.get(mf.key)
        fd = computed.get(mf.key)
        if method not in ratio.FINE_METHODS or fd is None or method not in fd.values:
            mountains.append(mf)
            continue
        value = fd.values[method]
        delta = value - mf.days[0].snow_in
        windows: dict[WindowKey, ForecastWindow] = {}
        for key, w in mf.windows.items():
            snow = round(max(w.snow_in + delta, 0.0), 1)
            if key == WINDOW:
                lo, hi = _range(method, fd)
                by_model = _day1_models(method, fd)
            else:
                lo, hi = _window_range(method, fd, mf, key)
                by_model = w.by_model
            windows[key] = w.model_copy(
                update={
                    "snow_in": snow,
                    "range": (lo, hi),
                    "confidence": confidence(lo, hi),
                    "by_model": by_model,
                    "nws_disagrees": nws_disagrees(snow, w.nws_in),
                    "raw_mean_in": w.raw_mean_in if w.raw_mean_in is not None else w.snow_in,
                }
            )
        shown = mf.days[0].by_model
        day1 = {
            "snow_in": value,
            "range": windows[WINDOW].range,
            "by_model": {
                **shown,
                **{m: v for m, v in fd.drawer.items() if m in shown},
                **{m: v for m, v in windows[WINDOW].by_model.items() if v is not None},
            },
        }
        days = [mf.days[0].model_copy(update=day1), *mf.days[1:]]
        mountains.append(
            mf.model_copy(update={"windows": windows, "days": days, "day1_method": method})
        )
    return forecast.model_copy(update={"mountains": mountains})
