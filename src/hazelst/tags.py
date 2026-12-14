"""Pattern tags and precip type (forecast-method.md, "Pattern tags" and "Precip type").

Pure functions over one mountain-day of hourly values. Thresholds are
starting points; `config_change` rows tune them later.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hazelst import storms
from hazelst.models import Elevation, PrecipType, StormType

WET_IN_PER_H = 0.01  # an hour is "during precip" at >= 0.01" liquid
WARM_F = 33.0  # 2 m temperature above this while wet -> mixing / rain
FREEZING_F = 32.0
SHOWN_SNOW_IN = 0.5  # the page fills a cell from this much
UPSLOPE_DIR = (270.0, 340.0)  # 850 hPa wind direction, degrees
UPSLOPE_MIN_MPH = 23.0  # 20 kt
UPSLOPE_MIN_RH = 75.0
UPSLOPE_MAX_T850_F = 17.6  # -8 C
UPSLOPE_MIN_HOURS = 6
NWS_ICE_MIN_IN = 0.01

TAG_ORDER = (
    "nw_upslope",
    "mixing_base",
    "freezing_rain",
    "rain_summit",
    "wind_hold_likely",
    "wind_hold_watch",
)


@dataclass(frozen=True)
class Hour:
    """Hourly values for one mountain (model mean unless noted)."""

    precip_in: float | None = None
    temp_f: float | None = None  # summit 2 m
    base_temp_f: float | None = None  # base 2 m
    t850_f: float | None = None
    rh850: float | None = None
    ws850_mph: float | None = None
    wd850: float | None = None  # GFS only: directions do not average
    gust_mph: float | None = None


def _or(value: float | None, default: float) -> float:
    return default if value is None else value


def is_upslope(hours: Sequence[Hour]) -> bool:
    """`nw_upslope`: 850 hPa wind 270-340 deg, >= 20 kt, RH >= 75%, T <= -8 C, for >= 6 h."""
    upslope = sum(
        1
        for h in hours
        if h.wd850 is not None
        and UPSLOPE_DIR[0] <= h.wd850 <= UPSLOPE_DIR[1]
        and _or(h.ws850_mph, 0) >= UPSLOPE_MIN_MPH
        and _or(h.rh850, 0) >= UPSLOPE_MIN_RH
        and _or(h.t850_f, 99) <= UPSLOPE_MAX_T850_F
    )
    return upslope >= UPSLOPE_MIN_HOURS


def day_tags(
    hours: Sequence[Hour],
    *,
    wind_watch_mph: float,
    wind_likely_mph: float,
    nws_ice_in: float | None = None,
) -> list[str]:
    """Tags for one 6 AM -> 6 AM day, in `TAG_ORDER`."""
    tags: set[str] = set()
    wet = [h for h in hours if _or(h.precip_in, 0) >= WET_IN_PER_H]
    if is_upslope(hours):
        tags.add("nw_upslope")
    if any(_or(h.base_temp_f, 0) > WARM_F for h in wet):
        tags.add("mixing_base")
    if any(
        _or(h.t850_f, 0) > FREEZING_F
        and min(_or(h.temp_f, 99), _or(h.base_temp_f, 99)) <= FREEZING_F
        for h in wet
    ) or (nws_ice_in is not None and nws_ice_in >= NWS_ICE_MIN_IN):
        tags.add("freezing_rain")
    if any(_or(h.temp_f, 0) > WARM_F for h in wet):
        tags.add("rain_summit")
    gusts = [h.gust_mph for h in hours if h.gust_mph is not None]
    if gusts:
        peak = max(gusts)
        if peak >= wind_likely_mph:
            tags.add("wind_hold_likely")
        elif peak >= wind_watch_mph:
            tags.add("wind_hold_watch")
    return [t for t in TAG_ORDER if t in tags]


ELEVATIONS: tuple[Elevation, ...] = ("summit", "base")


def wet_type(snow_in: float, precip_in: float, *, rain: bool, freezing: bool) -> PrecipType:
    """Rules 2-5 of the precip type, for a day or an hour that is not dry; the first wins."""
    if snow_in >= 5 * precip_in:  # half or more of the liquid fell as ~10:1 snow
        return "snow"
    if rain:
        return "rain"
    if freezing:
        return "ice"
    return "mix"


def precip_type(snow_in: float, precip_in: float, *, rain: bool, freezing: bool) -> PrecipType:
    """Precip type for one day at one elevation; the first rule that matches wins.

    `rain`: a wet hour above 33 F at that elevation. `freezing`: a wet hour at
    or below 32 F there under a warm layer (850 hPa above 32 F), or NWS ice.
    """
    if precip_in < 0.05 and snow_in < 0.2:
        return "dry"
    return wet_type(snow_in, precip_in, rain=rain, freezing=freezing)


def shown_type(kind: PrecipType, snow_in: float) -> PrecipType:
    """The summit type beside the snow amount the report shows. The methods (ratio.py,
    fine.py) change a day's amount after it is typed; a rain or ice day that shows snow
    has both, so it is `mix`. `freezing_rain_at` still says where ice falls."""
    if kind in ("rain", "ice") and round(snow_in, 1) >= SHOWN_SNOW_IN:
        return "mix"
    return kind


@dataclass(frozen=True)
class DayPrecip:
    """Precip type at the summit and at the base, and where freezing rain falls.

    One source of truth for a mountain-day: `freezing_rain_at` lists an
    elevation only when its day is not `dry`, so it never contradicts the types.
    """

    precip_type: PrecipType  # summit
    base_precip_type: PrecipType
    freezing_rain_at: tuple[Elevation, ...]


def _temp(h: Hour, elevation: Elevation) -> float | None:
    return h.temp_f if elevation == "summit" else h.base_temp_f


def hour_flags(h: Hour, elevation: Elevation) -> tuple[bool, bool]:
    """(rain, freezing) for one wet hour at an elevation: above 33 F there; at or below
    32 F there under a warm layer (850 hPa above 32 F)."""
    rain = _or(_temp(h, elevation), 0) > WARM_F
    freezing = _or(h.t850_f, 0) > FREEZING_F and _or(_temp(h, elevation), 99) <= FREEZING_F
    return rain, freezing


def day_precip(
    hours: Sequence[Hour],
    *,
    snow_in: float,
    base_snow_in: float,
    precip_in: float,
    nws_ice_in: float | None = None,
) -> DayPrecip:
    """Per-elevation precip type for one 6 AM -> 6 AM day.

    Wet hours are the summit series' (the liquid is the same at both points);
    each elevation is classified by its own 2 m temperature and snow.
    """
    wet = [h for h in hours if _or(h.precip_in, 0) >= WET_IN_PER_H]
    nws_ice = nws_ice_in is not None and nws_ice_in >= NWS_ICE_MIN_IN
    snow = {"summit": snow_in, "base": base_snow_in}
    types: dict[Elevation, PrecipType] = {}
    freezing_at: list[Elevation] = []
    for elevation in ELEVATIONS:
        flags = [hour_flags(h, elevation) for h in wet]
        rain = any(r for r, _ in flags)
        freezing = nws_ice or any(f for _, f in flags)
        kind = precip_type(snow[elevation], precip_in, rain=rain, freezing=freezing)
        types[elevation] = kind
        if freezing and kind != "dry":
            freezing_at.append(elevation)
    return DayPrecip(types["summit"], types["base"], tuple(freezing_at))


# An hour's snow or ice counts from the amount that shows as .01" (hour-by-hour sheet, J53).
HOUR_TRACE_IN = 0.005


def hour_precip(h: Hour, *, snow_in: float, ice_in: float | None = None) -> PrecipType:
    """Precip type for one summit hour: the day's rules 2-5 (`wet_type`) on the hour's
    own snow, liquid, and flags. The hour is dry when its liquid is under 0.01" and
    neither its snow nor its NWS ice (`ice_in`) reaches `HOUR_TRACE_IN`. NWS ice in the
    hour counts as freezing, as NWS ice in the day does for the day, and as liquid when
    the model has less."""
    liquid = _or(h.precip_in, 0)
    ice = _or(ice_in, 0)
    if liquid < WET_IN_PER_H and snow_in < HOUR_TRACE_IN and ice < HOUR_TRACE_IN:
        return "dry"
    rain, freezing = hour_flags(h, "summit")
    return wet_type(snow_in, max(liquid, ice), rain=rain, freezing=freezing or ice >= HOUR_TRACE_IN)


def storm_type(counts: Mapping[str, int]) -> StormType:
    """The storm type a discussion names most (`storms.named_type`), or `none`.

    Type only: it never decides snow vs rain (forecast-method.md).
    """
    return storms.named_type(counts) or "none"
