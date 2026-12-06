"""The hour-by-hour sheet (J53): the next 48 summit hours per mountain. Pure.

Built at report time from the same ingest as the day cells (forecast-method.md,
"Hour by hour"):

- Hours start at the first whole hour after the edition is issued.
- Temperature, gust, wind direction, liquid, and 850 hPa temperature are NBM's
  (`ncep_nbm_conus`), GFS's (`gfs_global`) in an hour where NBM has no value. One
  model per hour and value; directions are never averaged.
- Each hour's precip type is the day cells' rules applied to the model's own hour
  (`tags.hour_precip`).
- Snow adds up to each grid day cell's amount as shown: the amount is spread over
  the day's 24 hours by NBM's hourly snowfall in its snow hours (in all its hours
  when none is a snow hour), by the mean hourly snowfall of the models behind the
  cell when NBM has no snow that day, else evenly. An hour that holds snow shows
  it. Past the last day cell a snow hour takes NBM's snowfall as is.
- Ice is the NWS `iceAccumulation` grid prorated into the hour (the liquid where
  NWS has none); rain is the liquid.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hazelst import tags
from hazelst.derive import prorated_sum
from hazelst.models import Forecast, HourForecast, HourPrecip, MountainForecast, PrecipType
from hazelst.ratio import SIX_FINE, SIX_MEAN
from hazelst.render.page import TIMELINE_DAYS, shown_snow
from hazelst.sources.nws import GridRow
from hazelst.sources.open_meteo import HourlyRow

HOURS = 48
NBM = "ncep_nbm_conus"
GFS = "gfs_global"
ICE_LAYER = "iceAccumulation"

_Table = Mapping[tuple[str, datetime], HourlyRow]


def first_hour(issued: datetime) -> datetime:
    """The first whole hour at or after `issued`, in UTC."""
    at = issued.astimezone(UTC)
    floor = at.replace(minute=0, second=0, microsecond=0)
    return floor if floor == at else floor + timedelta(hours=1)


def _value(table: _Table, model: str, at: datetime, column: str) -> float | None:
    row = table.get((model, at))
    value: float | None = None if row is None else getattr(row, column)
    return value


def pick(table: _Table, at: datetime, column: str) -> float | None:
    """NBM's value for the hour, else GFS's, else None."""
    for model in (NBM, GFS):
        value = _value(table, model, at, column)
        if value is not None:
            return value
    return None


def spread(total_in: float, weights: Sequence[float]) -> list[float]:
    """`total_in` split by `weights` into hundredths that sum to it exactly
    (largest remainder; ties go to the earlier hour)."""
    units = round(total_in * 100)
    weight = sum(weights)
    if units <= 0 or weight <= 0:
        return [0.0] * len(weights)
    raw = [units * w / weight for w in weights]
    whole = [math.floor(r) for r in raw]
    left = units - sum(whole)
    for i in sorted(range(len(raw)), key=lambda i: whole[i] - raw[i])[:left]:
        whole[i] += 1
    return [w / 100 for w in whole]


def cell_models(m: MountainForecast, index: int, used: Sequence[str]) -> list[str]:
    """The models behind a day cell: the global models in use, and on day 1 the finer
    models `six_mean` averages where it sets day 1."""
    if index == 0 and m.day1_method == SIX_MEAN:
        return [*used, *(x for x in SIX_FINE if x not in used)]
    return list(used)


@dataclass(frozen=True)
class ModelHour:
    """One summit hour as the model has it: its own precip type and amounts."""

    kind: PrecipType  # `tags.hour_precip` on the model's own snow, liquid, and temperatures
    snow_in: float  # NBM's snowfall, GFS's where NBM has none
    liquid_in: float
    ice_in: float | None  # NWS ice prorated into the hour; None where the grid ends
    temp_f: float | None


def model_hour(table: _Table, ice_rows: Sequence[GridRow], at: datetime) -> ModelHour:
    """The hour ending at `at` (Open-Meteo sums precipitation over the hour before)."""
    liquid = pick(table, at, "precip_in") or 0.0
    snow = pick(table, at, "snowfall_in") or 0.0
    temp = pick(table, at, "temp_f")
    ice: float | None = None
    if ice_rows:
        total, covered = prorated_sum(ice_rows, at - timedelta(hours=1), at)
        ice = total if covered else None
    kind = tags.hour_precip(
        tags.Hour(precip_in=liquid, temp_f=temp, t850_f=pick(table, at, "t850_f")),
        snow_in=snow,
        ice_in=ice,
    )
    return ModelHour(kind=kind, snow_in=snow, liquid_in=liquid, ice_in=ice, temp_f=temp)


def day_shape(
    table: _Table, hours: Sequence[datetime], kinds: Sequence[PrecipType], models: Sequence[str]
) -> list[float]:
    """Weights for one day's hours: NBM's snowfall in the hours whose type is snow; else
    NBM's snowfall; else the mean snowfall of `models` (the models behind the cell);
    else even."""
    nbm = [_value(table, NBM, h, "snowfall_in") or 0.0 for h in hours]
    in_snow = [v if kind == "snow" else 0.0 for v, kind in zip(nbm, kinds, strict=True)]
    mean = []
    for h in hours:
        present = [v for m in models if (v := _value(table, m, h, "snowfall_in")) is not None]
        mean.append(sum(present) / len(present) if present else 0.0)
    for weights in (in_snow, nbm, mean):
        if sum(weights) > 0:
            return weights
    return [1.0] * len(hours)


def snow_by_hour(
    m: MountainForecast,
    table: _Table,
    hour: Callable[[datetime], ModelHour],
    *,
    anchor: datetime,
    used: Sequence[str],
) -> dict[datetime, float]:
    """Each grid day cell's amount as shown, spread over its 24 hours (`day_shape`), so
    the hours add up to the cell."""
    start = anchor.astimezone(UTC)
    out: dict[datetime, float] = {}
    for index, day in enumerate(m.days[:TIMELINE_DAYS]):
        hours = [start + timedelta(hours=24 * index + i) for i in range(24)]
        kinds = [hour(h).kind for h in hours]
        shape = day_shape(table, hours, kinds, cell_models(m, index, used))
        out.update(zip(hours, spread(shown_snow(day.snow_in), shape), strict=True))
    return out


def shown_precip(h: ModelHour, snow_in: float) -> tuple[HourPrecip, float]:
    """The precip word and amount the sheet shows for an hour.

    Snow the hour holds always shows. Otherwise ice is NWS's accretion (the liquid
    where NWS has none), rain and mix show the liquid as rain, and a snow or dry hour
    shows as dry. An amount that rounds to 0.00 shows as dry."""
    word: HourPrecip
    if snow_in >= tags.HOUR_TRACE_IN:
        word, amount = "snow", snow_in
    elif h.kind == "ice":
        nws = h.ice_in is not None and h.ice_in >= tags.HOUR_TRACE_IN
        word, amount = "ice", h.ice_in if nws and h.ice_in is not None else h.liquid_in
    elif h.kind in ("rain", "mix"):
        word, amount = "rain", h.liquid_in
    else:
        return "dry", 0.0
    if amount < tags.HOUR_TRACE_IN:
        return "dry", 0.0
    return word, round(amount, 2)


def _round(value: float | None) -> int | None:
    return None if value is None else round(value)


def mountain_hours(
    m: MountainForecast,
    rows: Iterable[HourlyRow],
    ice_rows: Sequence[GridRow],
    *,
    anchor: datetime,
    used: Sequence[str],
    start: datetime,
) -> list[HourForecast]:
    """`HOURS` summit hours from `start` for one mountain; empty without NBM or GFS rows."""
    table = {
        (r.model, datetime.fromisoformat(r.valid_at)): r for r in rows if r.elevation == "summit"
    }
    if not any(model in (NBM, GFS) for model, _ in table):
        return []
    known: dict[datetime, ModelHour] = {}

    def hour(at: datetime) -> ModelHour:
        if at not in known:
            known[at] = model_hour(table, ice_rows, at)
        return known[at]

    snow = snow_by_hour(m, table, hour, anchor=anchor, used=used)
    out = []
    for i in range(HOURS):
        at = start + timedelta(hours=i)
        h = hour(at)
        # Past the last day cell the hour keeps NBM's own snow.
        hour_snow = snow.get(at, h.snow_in if h.kind == "snow" else 0.0)
        word, amount = shown_precip(h, hour_snow)
        out.append(
            HourForecast(
                at=at,
                temp_f=_round(h.temp_f),
                gust_mph=_round(pick(table, at, "gust_mph")),
                wind_from=_round(pick(table, at, "wd10")),
                precip=word,
                amount_in=amount,
            )
        )
    return out


def build(
    forecast: Forecast,
    rows: Iterable[HourlyRow],
    nws: Iterable[GridRow],
    *,
    issued: datetime,
) -> dict[str, list[HourForecast]]:
    """Mountain key -> its 48 hours, from the forecast the page shows and its ingest rows."""
    by_mountain: dict[str, list[HourlyRow]] = defaultdict(list)
    for row in rows:
        if row.model in (NBM, GFS) or row.model in forecast.used_models or row.model in SIX_FINE:
            by_mountain[row.mountain].append(row)
    ice: dict[str, list[GridRow]] = defaultdict(list)
    for grid_row in nws:
        if grid_row.layer == ICE_LAYER:
            ice[grid_row.mountain].append(grid_row)
    start = first_hour(issued)
    out: dict[str, list[HourForecast]] = {}
    for m in forecast.mountains:
        hours = mountain_hours(
            m,
            by_mountain[m.key],
            sorted(ice[m.key], key=lambda r: r.valid_start),
            anchor=forecast.anchor,
            used=forecast.used_models,
            start=start,
        )
        if hours:
            out[m.key] = hours
    return out
