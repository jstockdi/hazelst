"""The "Looking ahead" charts and daily maps (report-page.md, "Looking ahead"). Pure.

Everything is computed here as drawing coordinates; `templates/outlook.html` draws it.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from hazelst.models import FlowDay, Outlook, OutlookDay, ReportPayload
from hazelst.outlook import INDEX_STRONG, VERMONT

# --- the day maps ----------------------------------------------------------------------

MAP_W, MAP_H = 170, 104
MARK_INSET = 9  # a low or high this close to the map's edge is left out
MAX_RUN = 10  # degrees between a ring's points
MARK_CLEAR = 17  # one this close to Vermont's dot is moved this far from it


class _Projection:
    """d3's `geoConicConformal` for `templates/maps/base-mini.svg`: the `mini` projection
    of scripts/pattern_maps/build.mjs."""

    def __init__(self) -> None:
        south, north = math.radians(33), math.radians(60)
        self.n = math.log(math.cos(south) / math.cos(north)) / math.log(
            self._tan(north) / self._tan(south)
        )
        self.f = math.cos(south) * self._tan(south) ** self.n / self.n
        self.center = self._raw(47, 0)

    @staticmethod
    def _tan(lat: float) -> float:
        return math.tan((math.pi / 2 + lat) / 2)

    def _raw(self, lat_deg: float, lon_from_center_deg: float) -> tuple[float, float]:
        r = self.f / self._tan(math.radians(lat_deg)) ** self.n
        turn = self.n * math.radians(lon_from_center_deg)
        return r * math.sin(turn), self.f - r * math.cos(turn)

    def __call__(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = self._raw(lat, lon + 100)
        return (
            round(MAP_W / 2 + 140 * (x - self.center[0]), 1),
            round(MAP_H / 2 - 140 * (y - self.center[1]), 1),
        )


project = _Projection()

FLOWS = ("North", "Northeast", "East", "Southeast", "South", "Southwest", "West", "Northwest")


def flow_name(wind_from: int) -> str:
    """8-point direction the flow comes from: 250 -> "West"."""
    return FLOWS[round((wind_from % 360) / 45) % 8]


@dataclass(frozen=True)
class DayMap:
    mild: str  # the SVG path of the jet's mild side; its outline is the jet
    marks: list[tuple[str, float, float]]  # ("L" | "H", x, y)
    flow: str
    wind_from: int


def _marks(day: FlowDay) -> list[tuple[str, float, float]]:
    home = project(*VERMONT)
    out: list[tuple[str, float, float]] = []
    for m in day.marks:
        x, y = project(m.lat, m.lon)
        if not (MARK_INSET <= x <= MAP_W - MARK_INSET and MARK_INSET <= y <= MAP_H - MARK_INSET):
            continue
        away = math.dist((x, y), home)
        if away < MARK_CLEAR:
            dx, dy = ((x - home[0]) / away, (y - home[1]) / away) if away else (0.0, -1.0)
            x, y = round(home[0] + dx * MARK_CLEAR, 1), round(home[1] + dy * MARK_CLEAR, 1)
        out.append((m.kind, x, y))
    return out


def _curved(ring: Sequence[tuple[float, float]]) -> Iterator[tuple[float, float]]:
    """The ring with points added on its long straight runs: a parallel is an arc on the map."""
    for (lon, lat), (lon2, lat2) in zip(ring, [*ring[1:], *ring[:1]], strict=True):
        parts = math.ceil(max(abs(lon2 - lon), abs(lat2 - lat)) / MAX_RUN) or 1
        for k in range(parts):
            yield lon + (lon2 - lon) * k / parts, lat + (lat2 - lat) * k / parts


def day_map(day: FlowDay) -> DayMap:
    rings = (
        " ".join(f"{x} {y}" for x, y in (project(lat, lon) for lon, lat in _curved(ring)))
        for ring in day.mild
    )
    return DayMap(
        mild="".join(f"M{ring}Z" for ring in rings),
        marks=_marks(day),
        flow=flow_name(day.wind_from),
        wind_from=day.wind_from,
    )


# --- the charts --------------------------------------------------------------------------

CHART_W = 360
MARGIN = 6
BAR_W = 22
SCALE = 150  # px for a chance of 100%
SHOWN = 0.05  # a day tile names a kind from this chance, at most two of them


def percent(share: float) -> int:
    return math.floor(share * 100 + 0.5)


@dataclass(frozen=True)
class Column:
    x: float
    weekday: str
    day: int
    big: float  # bar heights, px
    light: float
    rain: float
    ice: float
    snow_pct: int  # 0: not printed
    wet_pct: int


@dataclass(frozen=True)
class Chances:
    columns: list[Column]
    axis: float  # y of the day names
    height: float


def _x(index: int, count: int) -> float:
    step = (CHART_W - 2 * MARGIN) / count
    return round(MARGIN + (index + 0.5) * step, 1)


def chances(days: Sequence[OutlookDay]) -> Chances:
    """Snow bars above the day names, rain and ice below them, on one fixed scale."""
    columns = [
        Column(
            x=_x(i, len(days)),
            weekday=f"{d.date:%a}",
            day=d.date.day,
            big=round(d.share * SCALE, 1),
            light=round((d.light or 0) * SCALE, 1),
            rain=round((d.rain or 0) * SCALE, 1),
            ice=round((d.ice or 0) * SCALE, 1),
            snow_pct=percent(d.share + (d.light or 0)),
            wet_pct=percent((d.rain or 0) + (d.ice or 0)),
        )
        for i, d in enumerate(days)
    ]
    axis = 50 + max(c.big + c.light for c in columns)
    return Chances(columns, axis, axis + 38 + max(c.rain + c.ice for c in columns))


@dataclass(frozen=True)
class Highs:
    band: str  # SVG path of the 10th to 90th percentile
    line: str
    points: list[tuple[float, float, int, str]]  # x, y, °F, weekday
    freezing: float | None  # y of 32 °F


def highs(days: Sequence[OutlookDay]) -> Highs | None:
    """The mean summit high per day; None without two days of them."""
    known = [(i, d, d.high) for i, d in enumerate(days) if d.high is not None]
    if len(known) < 2:
        return None
    low = min(h[0] for _, _, h in known) - 3
    top = max(32, *(h[2] for _, _, h in known)) + 5

    def y(temp: int) -> float:
        return round(8 + (top - temp) / (top - low) * 84, 1)

    xs = [_x(i, len(days)) for i, _, _ in known]
    over = [f"{x} {y(h[2])}" for x, (_, _, h) in zip(xs, known, strict=True)]
    under = [f"{x} {y(h[0])}" for x, (_, _, h) in zip(xs, known, strict=True)]
    return Highs(
        band="M" + "L".join(over + under[::-1]) + "Z",
        line="M" + "L".join(f"{x} {y(h[1])}" for x, (_, _, h) in zip(xs, known, strict=True)),
        points=[(x, y(h[1]), h[1], f"{d.date:%a}") for x, (_, d, h) in zip(xs, known, strict=True)],
        freezing=y(32) if low < 32 else None,
    )


# --- the pattern gauges --------------------------------------------------------------------


@dataclass(frozen=True)
class Gauge:
    name: str
    value: str  # "+0.7"
    x: float  # the marker on a 200 px track from -2 to +2
    says: str


GAUGE_WORDS = {
    "pna": (
        "Negative: storms pass west",
        "Neutral: no push either way",
        "Positive: clippers favored",
    ),
    "nao": (
        "Negative: coastal storms favored",
        "Neutral: no help for coastal storms",
        "Positive: storms race past",
    ),
}


def gauges(outlook: Outlook) -> list[Gauge]:
    out = []
    for key, (negative, neutral, positive) in GAUGE_WORDS.items():
        value = outlook.indices.get(key)
        if value is None:
            continue
        says = (
            positive if value >= INDEX_STRONG else negative if value <= -INDEX_STRONG else neutral
        )
        shown = f"{value:+.1f}".replace("-", "−")  # noqa: RUF001
        if shown[1:] == "0.0":
            shown = "0.0"
        x = round(100 + max(-2.0, min(2.0, value)) * 46, 1)
        out.append(Gauge(key.upper(), shown, x, says))
    return out


# --- the section -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Tile:
    label: str  # "Mon 4"
    kinds: list[tuple[str, int]]  # ("snow" | "rain" | "ice", %), likeliest first; empty: dry
    map: DayMap


@dataclass(frozen=True)
class OutlookView:
    gauges: list[Gauge] = field(default_factory=list)
    chances: Chances | None = None
    highs: Highs | None = None
    tiles: list[Tile] = field(default_factory=list)


def _kinds(day: OutlookDay | None) -> list[tuple[str, int]]:
    if day is None:
        return []
    shares = {"snow": day.share + (day.light or 0), "rain": day.rain or 0, "ice": day.ice or 0}
    ranked = sorted(shares.items(), key=lambda kind: -kind[1])
    return [(kind, percent(share)) for kind, share in ranked if share >= SHOWN][:2]


def view(payload: ReportPayload) -> OutlookView | None:
    """What the section draws; None for a payload without the ensemble's rain and ice
    (stored before they were kept), whose page shows the sentences only."""
    outlook = payload.outlook
    if outlook is None or not outlook.days or any(d.light is None for d in outlook.days):
        return None
    by_date = {d.date: d for d in outlook.days}
    return OutlookView(
        gauges=gauges(outlook),
        chances=chances(outlook.days),
        highs=highs(outlook.days),
        tiles=[
            Tile(f"{f.date:%a} {f.date.day}", _kinds(by_date[f.date]), day_map(f))
            for f in payload.flow
            if f.date in by_date
        ],
    )
