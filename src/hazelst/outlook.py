"""The "Looking ahead" outlook for days 5-14 (J55; forecast-method.md, "Outlook").

Read at report time from the newest stored inputs (`sources/outlook.py`): CPC's
8-14 day temperature and precipitation categories, the GEFS mean of the AO, NAO,
and PNA over days 8-14 and the storm type that pattern favors, and per day the
share of ensemble members with 3″ or more at any mountain. Pattern only: the
writer gets no amounts, and the check rejects any.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast

from hazelst.models import Outlook, OutlookDay, StormType
from hazelst.sources import outlook as sources

FIRST_DAY = 4  # day 5: the first day after the page's grid (offset from the report day)
LAST_DAY = 13  # day 14
WEEK2 = (7, 13)  # days 8-14, the teleconnections' window
SIGNAL_SHARE = 0.3  # a storm day: this share of members has 3″+ at any mountain
INDEX_STRONG = 0.5  # an index this far from zero sets the pattern
MAX_AGE = timedelta(days=2)  # older inputs are left out
BATCH = timedelta(hours=1)  # fetches this close to the newest are one collection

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


def _days(conn: sqlite3.Connection, ids: list[int], lo: date, hi: date) -> list[OutlookDay]:
    if not ids:
        return []
    rows = conn.execute(
        f"SELECT valid_date, model, members, members_3in FROM ensemble_snow"
        f" WHERE fetch_id IN ({_in(ids)}) AND valid_date BETWEEN ? AND ?"
        " ORDER BY valid_date, model",
        (*ids, lo.isoformat(), hi.isoformat()),
    ).fetchall()
    shares: dict[str, list[float]] = {}
    for day, _model, members, hits in rows:
        if members:
            shares.setdefault(day, []).append(hits / members)
    # Each model counts once, whatever its member count.
    return [
        OutlookDay(date=date.fromisoformat(d), share=round(sum(v) / len(v), 2))
        for d, v in shares.items()
    ]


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
