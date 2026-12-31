"""The "Looking ahead" outlook for days 5-14 (J55; forecast-method.md, "Outlook").

Read at report time from the newest stored inputs (`sources/outlook.py`): CPC's
8-14 day temperature and precipitation categories, the GEFS mean of the AO, NAO,
and PNA over days 8-14 and the storm type that pattern favors, and per day the
shares of ensemble members with 3″ or more at any mountain, with a lighter snow, with
rain, and with ice. Pattern only: the writer gets no amounts, and the check rejects any.
`flow` gives the page each day's map: the ensemble-mean jet, lows, and highs.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast

from hazelst import contour
from hazelst.models import FlowDay, FlowMark, Outlook, OutlookDay, StormType
from hazelst.sources import outlook as sources

FIRST_DAY = 4  # day 5: the first day after the page's grid (offset from the report day)
LAST_DAY = 13  # day 14
WEEK2 = (7, 13)  # days 8-14, the teleconnections' window
SIGNAL_SHARE = 0.3  # a storm day: this share of members has 3″+ at any mountain
INDEX_STRONG = 0.5  # an index this far from zero sets the pattern
MAX_AGE = timedelta(days=2)  # older inputs are left out
BATCH = timedelta(hours=1)  # fetches this close to the newest are one collection

JET_M = 5460  # the 500 hPa height that marks the jet: cold air north of it, mild south
LOW_HPA, HIGH_HPA = 1006, 1026  # a map's lows are at most this deep, its highs at least
MARK_LATS = (25, 70)  # and between these
VERMONT = (44.0, -72.7)
BEYOND = 15  # degrees

Category = Literal["above", "near", "below", "ec"]


def favors(indices: dict[str, float]) -> StormType | None:
    """The storm type a week-2 pattern favors.

    Negative NAO (blocking over Greenland) slows and steers lows up the coast; a
    negative PNA (trough West, ridge East) sends lows west of the mountains; a
    positive PNA (ridge West, trough East) brings northwest flow and clippers.
    """
    nao, pna = indices.get("nao"), indices.get("pna")
    if nao is not None and nao <= -INDEX_STRONG:
        return "coastal"
    if pna is not None and pna <= -INDEX_STRONG:
        return "st_lawrence"
    if pna is not None and pna >= INDEX_STRONG:
        return "clipper"
    return None


def _newest(conn: sqlite3.Connection, source: str, as_of: datetime) -> list[int]:
    """The fetch ids of the newest successful collection of `source` by `as_of`."""
    as_of = as_of.astimezone(UTC)
    row = conn.execute(
        "SELECT max(fetched_at) FROM fetch WHERE source = ? AND http_status = 200"
        " AND fetched_at <= ?",
        (source, as_of.isoformat(timespec="seconds")),
    ).fetchone()
    if row is None or row[0] is None:
        return []
    newest = datetime.fromisoformat(row[0])
    if as_of - newest > MAX_AGE:
        return []
    ids = conn.execute(
        "SELECT id FROM fetch WHERE source = ? AND http_status = 200"
        " AND fetched_at BETWEEN ? AND ?",
        (source, (newest - BATCH).isoformat(timespec="seconds"), row[0]),
    ).fetchall()
    return [i[0] for i in ids]


def _in(ids: list[int]) -> str:
    return ",".join("?" for _ in ids)


def _cpc(
    conn: sqlite3.Connection, ids: list[int], variable: str
) -> tuple[Category | None, float | None, date | None, date | None]:
    if not ids:
        return None, None, None, None
    rows = conn.execute(
        f"SELECT category, prob, valid_from, valid_to FROM cpc_outlook"
        f" WHERE fetch_id IN ({_in(ids)}) AND variable = ?",
        (*ids, variable),
    ).fetchall()
    if not rows:
        return None, None, None, None
    counts = Counter(r[0] for r in rows)
    order = ("above", "below", "near", "ec")  # ties: a lean before none
    category = max(counts, key=lambda c: (counts[c], -order.index(c)))
    probs = [r[1] for r in rows if r[0] == category and r[1] is not None]
    prob = round(sum(probs) / len(probs)) if probs else None
    return (
        cast(Category, category),
        prob,
        date.fromisoformat(rows[0][2]),
        date.fromisoformat(rows[0][3]),
    )


def _indices(conn: sqlite3.Connection, ids: list[int], lo: date, hi: date) -> dict[str, float]:
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT idx, avg(mean) FROM teleconnection WHERE fetch_id IN ({_in(ids)})"
        " AND valid_date BETWEEN ? AND ? GROUP BY idx ORDER BY idx",
        (*ids, lo.isoformat(), hi.isoformat()),
    ).fetchall()
    return {r[0]: round(r[1], 2) for r in rows}


def _percentiles(values: list[int]) -> tuple[int, int, int] | None:
    """The 10th, 50th, and 90th percentile (nearest rank)."""
    if not values:
        return None
    ordered = sorted(values)
    low, mid, high = (ordered[round(q * (len(ordered) - 1))] for q in (0.1, 0.5, 0.9))
    return low, mid, high


def _days(conn: sqlite3.Connection, ids: list[int], lo: date, hi: date) -> list[OutlookDay]:
    if not ids:
        return []
    rows = conn.execute(
        "SELECT valid_date, members, members_3in, members_light, members_rain, members_ice,"
        f" highs FROM ensemble_snow WHERE fetch_id IN ({_in(ids)})"
        " AND valid_date BETWEEN ? AND ? AND members > 0 ORDER BY valid_date, model",
        (*ids, lo.isoformat(), hi.isoformat()),
    ).fetchall()
    by_day: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_day.setdefault(row["valid_date"], []).append(row)

    def share(models: list[sqlite3.Row], column: str) -> float | None:
        """Each model counts once, whatever its member count."""
        if any(m[column] is None for m in models):
            return None
        mean: float = sum(m[column] / m["members"] for m in models) / len(models)
        return round(mean, 2)

    return [
        OutlookDay(
            date=date.fromisoformat(day),
            share=share(models, "members_3in") or 0.0,
            light=share(models, "members_light"),
            rain=share(models, "members_rain"),
            ice=share(models, "members_ice"),
            high=_percentiles([h for m in models for h in json.loads(m["highs"] or "[]")]),
        )
        for day, models in by_day.items()
    ]


# --- the flow ------------------------------------------------------------------------


def _at(field: list[list[int]], lat: float, lon: float) -> float:
    lats, lons = sources.FLOW_LATS, sources.FLOW_LONS
    return contour.sample(
        field, (lon - lons[0]) / (lons[1] - lons[0]), (lat - lats[0]) / (lats[1] - lats[0])
    )


def wind_from(heights: list[list[int]]) -> int:
    """The direction the 500 hPa wind over Vermont blows from: along the height lines,
    low heights on its left (geostrophic)."""
    lat, lon = VERMONT
    east = (_at(heights, lat, lon + 4) - _at(heights, lat, lon - 4)) / math.cos(math.radians(lat))
    north = _at(heights, lat + 4, lon) - _at(heights, lat - 4, lon)
    return round(math.degrees(math.atan2(north, -east))) % 360


def marks(pressures: list[list[int]]) -> list[FlowMark]:
    """The grid points lower (or higher) than every neighbor, deep (or strong) enough."""
    out: list[FlowMark] = []
    lats, lons = sources.FLOW_LATS, sources.FLOW_LONS
    for j in range(1, len(lats) - 1):
        if not MARK_LATS[0] <= lats[j] <= MARK_LATS[1]:
            continue
        for i in range(1, len(lons) - 1):
            here = pressures[j][i]
            around = [
                pressures[j + dj][i + di]
                for dj in (-1, 0, 1)
                for di in (-1, 0, 1)
                if (dj, di) != (0, 0)
            ]
            if here <= LOW_HPA and here < min(around):
                out.append(FlowMark(kind="L", lat=lats[j], lon=lons[i]))
            elif here >= HIGH_HPA and here > max(around):
                out.append(FlowMark(kind="H", lat=lats[j], lon=lons[i]))
    return out


def _placed(x: float, y: float) -> tuple[float, float]:
    """(lon, lat) of a contour point; one on the grid's west, east, or south edge moves
    `BEYOND` out, so the edge never shows on a map."""
    lats, lons = sources.FLOW_LATS, sources.FLOW_LONS
    lon = round(lons[0] + x * (lons[1] - lons[0]), 1)
    lat = round(lats[0] + y * (lats[1] - lats[0]), 1)
    if lon <= lons[0]:
        lon -= BEYOND
    elif lon >= lons[-1]:
        lon += BEYOND
    return lon, lat - BEYOND if lat <= lats[0] else lat


def flow(conn: sqlite3.Connection, for_date: date, as_of: datetime) -> list[FlowDay]:
    """The outlook days' maps from the newest flow by `as_of`; empty with none."""
    ids = _newest(conn, sources.FLOW_SOURCE, as_of)
    if not ids:
        return []
    start, end = for_date + timedelta(days=FIRST_DAY), for_date + timedelta(days=LAST_DAY)
    rows = conn.execute(
        f"SELECT valid_date, heights, pressures FROM flow_day WHERE fetch_id IN ({_in(ids)})"
        " AND valid_date BETWEEN ? AND ? ORDER BY valid_date",
        (*ids, start.isoformat(), end.isoformat()),
    ).fetchall()
    lons = sources.FLOW_LONS
    out = []
    for day, heights_json, pressures_json in rows:
        heights = json.loads(heights_json)
        rings = contour.rings(heights, JET_M, steps=(lons[1] - lons[0]) // 2)
        out.append(
            FlowDay(
                date=date.fromisoformat(day),
                mild=[[_placed(x, y) for x, y in ring] for ring in rings],
                marks=marks(json.loads(pressures_json)),
                wind_from=wind_from(heights),
            )
        )
    return out


def load(conn: sqlite3.Connection, for_date: date, as_of: datetime) -> Outlook | None:
    """The outlook for `for_date`'s report from the newest inputs by `as_of`; None with none."""
    start, end = for_date + timedelta(days=FIRST_DAY), for_date + timedelta(days=LAST_DAY)
    cpc_ids = _newest(conn, sources.CPC_SOURCE, as_of)
    temp, temp_prob, cpc_from, cpc_to = _cpc(conn, cpc_ids, "temp")
    precip, precip_prob, _, _ = _cpc(conn, cpc_ids, "precip")
    indices = _indices(
        conn,
        _newest(conn, sources.INDEX_SOURCE, as_of),
        for_date + timedelta(days=WEEK2[0]),
        for_date + timedelta(days=WEEK2[1]),
    )
    days = _days(conn, _newest(conn, sources.ENSEMBLE_SOURCE, as_of), start, end)
    if temp is None and precip is None and not indices and not days:
        return None
    return Outlook(
        start=start,
        end=end,
        temp=temp,
        temp_prob=temp_prob,
        precip=precip,
        precip_prob=precip_prob,
        cpc_from=cpc_from,
        cpc_to=cpc_to,
        indices=indices,
        favors=favors(indices),
        days=days,
        storm_days=[d.date for d in days if d.share >= SIGNAL_SHARE],
    )
