"""Whether a mountain is open, from the trail counts of its own report.

`decide()` reads the trail counts fetched in the last 72 hours (`READ_WINDOW`):

- the newest is above 0: open;
- every one is 0: closed;
- the newest is 0 but an earlier one is above 0: unknown. A wind-hold day, a
  midweek closure, or one bad response does not close an open mountain, and a
  mountain that shows no open trail is not called open;
- none: unknown.

`load()` takes the counts from the stored resort responses in `fetch`, by fetch
time. `observation` holds one row per report time, so it keeps only the first
count of a page whose snow stamp stands still (Killington's page read "Updated
November 15" while its trails went from 3 to 7). Trails, not lifts: lifts read 0
before opening hours. A `resort_llm` row is the same page read by
`conditions-extract` and counts as a resort reading. With no resort reading, a
SnoCountry report with open trails in the window means open; its other values
prove nothing (a closed resort's count is empty, not 0).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from hazelst.config import Mountain
from hazelst.models import OpenState
from hazelst.sources import base, snocountry
from hazelst.sources.resorts import adapter
from hazelst.sources.resorts import source as resorts

READ_WINDOW = timedelta(hours=72)


@dataclass(frozen=True)
class Reading:
    """One trail count and when it was read."""

    read_at: datetime
    trails_open: int


@dataclass(frozen=True)
class MountainOpen:
    """A mountain's open state and its newest trail count."""

    state: OpenState = "unknown"
    trails_open: int | None = None


def decide(readings: Iterable[Reading], as_of: datetime) -> MountainOpen:
    """The open state at `as_of` from one mountain's readings (in any order)."""
    recent = sorted(
        (r for r in readings if as_of - READ_WINDOW < r.read_at <= as_of),
        key=lambda r: r.read_at,
    )
    if not recent:
        return MountainOpen()
    newest = recent[-1].trails_open
    if newest > 0:
        return MountainOpen("open", newest)
    if any(r.trails_open > 0 for r in recent):
        return MountainOpen("unknown", newest)
    return MountainOpen("closed", newest)


def closed_on(state: OpenState, season_open: date | None, day: date, report_date: date) -> bool:
    """Whether a mountain is known closed on `day`, as the report of `report_date` sees it.

    A `season_open` after the report date decides first: open from that day on, and
    closed before it unless its own report already shows open trails.
    """
    if season_open is not None and season_open > report_date:
        return day < season_open and state != "open"
    return state == "closed"


# --- load --------------------------------------------------------------------------


def _utc(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _resort_readings(
    conn: sqlite3.Connection, mountain: str, since: datetime, as_of: datetime
) -> list[Reading]:
    bounds = [m.astimezone(UTC).isoformat(timespec="seconds") for m in (since, as_of)]
    found: list[Reading] = []
    for row in conn.execute(
        "SELECT id FROM fetch WHERE source = ? AND http_status = 200"
        " AND fetched_at >= ? AND fetched_at <= ?"
        " AND json_extract(params, '$.meta.mountain') = ?",
        (resorts.SOURCE, *bounds, mountain),
    ).fetchall():
        try:
            fetched = base.load_fetch(conn, int(row[0]))
            report = resorts.normalize(fetched)
        except (adapter.AdapterError, LookupError, ValueError):
            continue  # an unreadable response gives no count
        if report.trails_open is not None:
            found.append(Reading(_utc(fetched.fetched_at), report.trails_open))
    return found


def _observed(conn: sqlite3.Connection, mountain: str, source: str) -> list[Reading]:
    return [
        Reading(_utc(str(r[0])), int(r[1]))
        for r in conn.execute(
            "SELECT reported_at, trails_open FROM observation WHERE mountain = ? AND source = ?"
            " AND trails_open IS NOT NULL AND reported_at IS NOT NULL",
            (mountain, source),
        )
    ]


def load(
    conn: sqlite3.Connection, mountains: Sequence[Mountain], as_of: datetime
) -> dict[str, MountainOpen]:
    """Each mountain's open state at `as_of`, from what was fetched by then."""
    out: dict[str, MountainOpen] = {}
    for m in mountains:
        readings = _resort_readings(conn, m.key, as_of - READ_WINDOW, as_of)
        readings += _observed(conn, m.key, resorts.LLM_SOURCE)
        found = decide(readings, as_of)
        if found.trails_open is None:
            copied = decide(_observed(conn, m.key, snocountry.SOURCE), as_of)
            found = copied if copied.state == "open" else found
        out[m.key] = found
    return out
