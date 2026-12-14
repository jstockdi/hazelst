"""Storms: runs of wet report days, each with its type and a model track check (J54).

forecast-method.md, "Storm types". A storm is a run of consecutive report days on
which any mountain is wet. Its type is what the forecasters call it: the storm type
the NWS discussions name most in sentences about its days (`discussions.dated_mentions`);
a track (how the low moves) before a process; `miller_b` when a transfer is named
beside a track. Without a named type, a storm with `nw_upslope` at any mountain is
`upslope`. The type never decides snow vs rain.

The model track is a check, not the type: GFS sea-level pressure at fixed points
(`sources.open_meteo_track.POINTS`) says where the low passes. Each point's dip is
its lowest pressure in the storm's hours below the straight line between its
pressure 12 hours before and 12 hours after them; the low passes nearest the
deepest dip. A broad, deep low dips every point about alike; then the group with the
lower pressure in the storm's hours, by `CLEAR_HPA`, has the track.

One run of wet days can hold two lows: a St. Lawrence low with rain, then a coastal low
behind it. `lows` lists them in order when the discussions name different tracks on
later days.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from hazelst.models import MountainForecast, Storm, StormLow, StormType, TrackType
from hazelst.sources.discussions import PROCESSES, TRACKS, Mention

WET_PRECIP_IN = 0.10  # a mountain-day with this much liquid, or
WET_SNOW_IN = 1.0  # this much snow, makes the report day wet
EDGE = timedelta(hours=12)  # the dip's baseline: this long before and after the storm
SHALLOW_HPA = -5.0  # no point dips further: no organized low
TRANSFER_HPA = -6.0  # inland and coastal both dip this far,
TRANSFER_LAG = timedelta(hours=6)  # the coast this much later: a Miller B transfer
CLEAR_HPA = 3.0  # one group dips this much deeper than the other: its track

COASTAL_POINTS = ("benchmark", "gulf_of_maine")
INLAND_POINTS = ("albany", "massena", "montreal")
RUNNER_POINT = "albany"

# Tracks that agree: a clipper is a St. Lawrence-track low, and a Miller B ends as a
# coastal low.
SAME_TRACK = ({"clipper", "st_lawrence"}, {"coastal", "miller_b"})


def wet_days(mountains: Sequence[MountainForecast]) -> list[bool]:
    """Per report day: any mountain wet."""
    count = max((len(m.days) for m in mountains), default=0)
    return [
        any(
            i < len(m.days)
            and (m.days[i].precip_in >= WET_PRECIP_IN or m.days[i].snow_in >= WET_SNOW_IN)
            for m in mountains
        )
        for i in range(count)
    ]


def spans(wet: Sequence[bool]) -> list[tuple[int, int]]:
    """Runs of wet days as (first, last) indexes, inclusive."""
    out: list[tuple[int, int]] = []
    start: int | None = None
    for i, w in enumerate([*wet, False]):
        if w and start is None:
            start = i
        elif not w and start is not None:
            out.append((start, i - 1))
            start = None
    return out


def named_type(counts: Mapping[str, int]) -> StormType | None:
    """The storm type these counts name: `miller_b` when a transfer is named beside another
    track, else the most-named track, else the most-named process; ties go to table order."""
    if counts.get("miller_b") and any(counts.get(t) for t in TRACKS if t != "miller_b"):
        return "miller_b"
    for group in (TRACKS, PROCESSES):
        named = [(counts.get(t, 0), -i, t) for i, t in enumerate(group) if counts.get(t)]
        if named:
            return max(named)[2]  # type: ignore[return-value]
    return None


def storm_counts(mentions: Iterable[Mention], days: set[int], only_storm: bool) -> Counter[str]:
    """Mentions in sentences about these days; with no such mention and one storm only,
    the mentions no day or section dates."""
    mentions = list(mentions)
    dated = Counter(m.storm_type for m in mentions if m.days & days)
    if dated or not only_storm:
        return dated
    return Counter(m.storm_type for m in mentions if not m.days)


def find_lows(
    mentions: Iterable[Mention], first: int, last: int
) -> list[tuple[StormType, int, int]]:
    """The storm's lows in order, as (track, first day, last day): each track the
    discussions name that starts on a later day than the one before it. Empty unless
    there are two or more: tracks named for the same first day are one low."""
    days: dict[str, set[int]] = {}
    counts: Counter[str] = Counter()
    for m in mentions:
        if m.storm_type in TRACKS and (inside := m.days & set(range(first, last + 1))):
            days.setdefault(m.storm_type, set()).update(inside)
            counts[m.storm_type] += 1
    order = sorted(days, key=lambda t: (min(days[t]), -counts[t], TRACKS.index(t)))
    lows: list[tuple[StormType, int, int]] = []
    for t in order:
        if not lows or min(days[t]) > lows[-1][1]:
            lows.append((t, min(days[t]), max(days[t])))  # type: ignore[arg-type]
    return lows if len(lows) > 1 else []


# --- model track ---------------------------------------------------------------------


@dataclass(frozen=True)
class Dip:
    point: str
    hpa: float  # below the baseline, negative
    at: datetime


def _at(series: Sequence[tuple[datetime, float]], when: datetime) -> float | None:
    """The value at the hour nearest `when`, within 3 hours."""
    best = min(series, key=lambda r: abs(r[0] - when), default=None)
    if best is None or abs(best[0] - when) > timedelta(hours=3):
        return None
    return best[1]


def dip(
    point: str, series: Sequence[tuple[datetime, float]], a: datetime, b: datetime
) -> Dip | None:
    """The point's deepest pressure in [a, b) below the line from a - EDGE to b + EDGE."""
    before, after = _at(series, a - EDGE), _at(series, b + EDGE)
    inside = [(t, p) for t, p in series if a <= t < b]
    if before is None or after is None or not inside:
        return None
    span = (b + EDGE - (a - EDGE)).total_seconds()

    def below(t: datetime, p: float) -> float:
        frac = (t - (a - EDGE)).total_seconds() / span
        return p - (before + (after - before) * frac)

    t, p = min(inside, key=lambda r: below(*r))
    return Dip(point, round(below(t, p), 1), t)


def lowest(
    point: str, series: Sequence[tuple[datetime, float]], a: datetime, b: datetime
) -> Dip | None:
    """The point's lowest pressure in [a, b), in hPa (not below a baseline)."""
    inside = [(t, p) for t, p in series if a <= t < b]
    if not inside:
        return None
    t, p = min(inside, key=lambda r: r[1])
    return Dip(point, p, t)


def _deeper(coast: Sequence[Dip], inland: Sequence[Dip]) -> TrackType | None:
    """The group whose lowest value is `CLEAR_HPA` below the other's; None if neither."""
    c = min(coast, key=lambda d: d.hpa)
    i = min(inland, key=lambda d: d.hpa)
    if c.hpa <= i.hpa - CLEAR_HPA:
        return "coastal"
    if i.hpa <= c.hpa - CLEAR_HPA:
        return "inland_runner" if i.point == RUNNER_POINT else "st_lawrence"
    return None


def model_track(
    pressure: Mapping[str, Sequence[tuple[datetime, float]]], a: datetime, b: datetime
) -> TrackType | None:
    """Where the low passes during [a, b), from the points' dips; None without data."""
    dips = {p: d for p, s in pressure.items() if (d := dip(p, s, a, b)) is not None}
    coast = [dips[p] for p in COASTAL_POINTS if p in dips]
    inland = [dips[p] for p in INLAND_POINTS if p in dips]
    if not coast or not inland:
        return None
    c = min(coast, key=lambda d: d.hpa)
    i = min(inland, key=lambda d: d.hpa)
    if min(c.hpa, i.hpa) > SHALLOW_HPA:
        return "none"
    if c.hpa <= TRANSFER_HPA and i.hpa <= TRANSFER_HPA and c.at - i.at >= TRANSFER_LAG:
        return "miller_b"
    if track := _deeper(coast, inland):
        return track
    lows = {p: d for p, s in pressure.items() if (d := lowest(p, s, a, b)) is not None}
    return (
        _deeper(
            [lows[p] for p in COASTAL_POINTS if p in lows],
            [lows[p] for p in INLAND_POINTS if p in lows],
        )
        or "none"
    )


def disagrees(storm_types: Iterable[StormType], track: TrackType | None) -> bool:
    """The forecasters and the model each name a track, and none of the forecasters'
    (one per low) agrees with the model's (`SAME_TRACK`)."""
    named = {t for t in storm_types if t in TRACKS}
    if track is None or track == "none" or not named:
        return False
    agreeing = {track}.union(*(group for group in SAME_TRACK if track in group))
    return not named & agreeing


# --- storms ------------------------------------------------------------------------


def find_storms(
    mountains: Sequence[MountainForecast],
    mentions: Iterable[Mention],
    *,
    anchor: datetime,
    pressure: Mapping[str, Sequence[tuple[datetime, float]]] | None = None,
) -> list[Storm]:
    """The report's storms, from its mountains' days, the discussions' dated mentions, and
    the track points' pressure (`anchor`: 6 AM on the report day)."""
    mentions = list(mentions)
    runs = spans(wet_days(mountains))
    dates: list[date] = [d.date for d in mountains[0].days] if mountains else []
    storms: list[Storm] = []
    for first, last in runs:
        days = set(range(first, last + 1))
        counts = storm_counts(mentions, days, only_storm=len(runs) == 1)
        storm_type = named_type(counts)
        source: Literal["discussion", "tag"] | None = "discussion" if storm_type else None
        if storm_type is None and any(
            "nw_upslope" in m.days[i].tags for m in mountains for i in days if i < len(m.days)
        ):
            storm_type, source = "upslope", "tag"
        storm_type = storm_type or "none"
        # A Miller B already names both of its lows.
        lows = [] if storm_type == "miller_b" else find_lows(mentions, first, last)
        track = (
            model_track(
                pressure,
                anchor + timedelta(days=first),
                anchor + timedelta(days=last + 1),
            )
            if pressure
            else None
        )
        storms.append(
            Storm(
                start=dates[first],
                end=dates[last],
                storm_type=storm_type,
                source=source,
                track_model=track,
                track_disagrees=disagrees([storm_type, *(t for t, _, _ in lows)], track),
                lows=[StormLow(storm_type=t, start=dates[a], end=dates[b]) for t, a, b in lows],
            )
        )
    return storms
