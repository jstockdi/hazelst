"""Open state per mountain: the rule, and the trail counts read from stored responses."""

from __future__ import annotations

import contextlib
import gzip
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hazelst import config, db
from hazelst.open_state import MountainOpen, Reading, closed_on, decide, load
from hazelst.render.payload import is_open
from hazelst.sources import base
from hazelst.sources.resorts import source as resorts
from tests.support import FIXTURES

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
MOUNTAINS = config.load_mountains(config.DEFAULT_MOUNTAINS)
KILLINGTON = next(m for m in MOUNTAINS if m.key == "killington")
PAGE = gzip.decompress((FIXTURES / "resorts" / "killington" / "report.html.gz").read_bytes())
LOON = gzip.decompress((FIXTURES / "resorts" / "loon" / "reportpal.json.gz").read_bytes())


def readings(*pairs: tuple[float, int]) -> list[Reading]:
    """(hours before NOW, trails open)."""
    return [Reading(NOW - timedelta(hours=h), n) for h, n in pairs]


# --- the rule ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pairs", "expected"),
    [
        ([(1, 7)], MountainOpen("open", 7)),
        ([(40, 0), (20, 0), (1, 0)], MountainOpen("closed", 0)),
        ([], MountainOpen("unknown", None)),
        # Opening day: the newest count opens the mountain at once.
        ([(40, 0), (20, 0), (1, 3)], MountainOpen("open", 3)),
        # One bad response, a wind-hold day, a midweek closure: not closed, not called open.
        ([(20, 60), (1, 0)], MountainOpen("unknown", 0)),
        ([(64, 60), (40, 0), (20, 0), (1, 0)], MountainOpen("unknown", 0)),
        ([(64, 60), (40, 0), (1, 61)], MountainOpen("open", 61)),
        # Nothing open for 72 hours: closed.
        ([(73, 60), (40, 0), (1, 0)], MountainOpen("closed", 0)),
        # Old counts say nothing about today, and later ones were not known yet.
        ([(80, 0)], MountainOpen("unknown", None)),
        ([(1, 0), (-2, 5)], MountainOpen("closed", 0)),
    ],
)
def test_decide(pairs: list[tuple[float, int]], expected: MountainOpen) -> None:
    assert decide(readings(*pairs), NOW) == expected
    assert decide(reversed(readings(*pairs)), NOW) == expected


def test_closed_on_a_day() -> None:
    today, opening = date(2026, 11, 28), date(2026, 12, 1)
    assert closed_on("closed", None, today, today)
    assert not closed_on("open", None, today, today)
    assert not closed_on("unknown", None, today, today)
    # A later opening date decides from that day on, and before it unless trails are open.
    assert not closed_on("closed", opening, opening, today)
    assert closed_on("closed", opening, today, today)
    assert closed_on("unknown", opening, today, today)
    assert not closed_on("open", opening, today, today)
    # An opening date already passed does not outweigh the report.
    assert closed_on("closed", date(2026, 11, 20), today, today)


def test_payload_is_open() -> None:
    today = date(2026, 11, 28)
    assert is_open(KILLINGTON, MountainOpen("open", 7), today)
    assert is_open(KILLINGTON, MountainOpen(), today)
    assert not is_open(KILLINGTON, MountainOpen("closed", 0), today)


# --- load ---------------------------------------------------------------------------


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = db.connect(tmp_path / "h.db")
    db.migrate(c)
    yield c
    c.close()


def store(
    conn: sqlite3.Connection,
    body: bytes,
    fetched_at: datetime,
    key: str = "killington",
    preset: str = "dor_html",
    status: int = 200,
) -> int:
    fetched = base.Fetched(
        source=resorts.SOURCE,
        url="https://example.test/",
        params={},
        http_status=status,
        fetched_at=fetched_at.isoformat(timespec="seconds"),
        ms=1,
        body=body,
        meta={"mountain": key, "preset": preset, "params": {}},
    )
    with db.transaction(conn):
        fetch_id = base.store_fetch(conn, None, fetched)
        if status == 200:
            with contextlib.suppress(ValueError):  # a blocked page stores no observation
                resorts.store(conn, fetch_id, resorts.normalize(fetched))
    return fetch_id


def killington_page(trails: int) -> bytes:
    page = PAGE.replace(b"3/155", f"{trails}/155".encode())
    assert trails == 3 or page != PAGE
    return page


def test_newest_fetch_wins_over_a_standing_snow_stamp(conn: sqlite3.Connection) -> None:
    """Killington's page kept its Nov 15 snow stamp while its trails went from 3 to 7."""
    store(conn, killington_page(3), NOW - timedelta(hours=45))
    store(conn, killington_page(7), NOW - timedelta(hours=1))
    stored = conn.execute("SELECT trails_open FROM observation").fetchall()
    assert [r[0] for r in stored] == [3]  # one row per report time: the later count is dropped
    assert load(conn, MOUNTAINS, NOW)["killington"] == MountainOpen("open", 7)
    # As of an earlier edition, the later fetch had not happened.
    earlier = NOW - timedelta(hours=2)
    assert load(conn, MOUNTAINS, earlier)["killington"] == MountainOpen("open", 3)
    assert conn.execute("SELECT count(*) FROM observation").fetchone()[0] == 1


def test_unreadable_and_failed_fetches_give_no_count(conn: sqlite3.Connection) -> None:
    store(conn, killington_page(3), NOW - timedelta(hours=30))
    store(conn, b"<html>blocked</html>", NOW - timedelta(hours=20))
    store(conn, killington_page(7), NOW - timedelta(hours=10), status=503)
    assert load(conn, [KILLINGTON], NOW) == {"killington": MountainOpen("open", 3)}


def test_lifts_do_not_matter(conn: sqlite3.Connection) -> None:
    """Before opening hours lifts read 0 while trails are open."""
    doc = json.loads(LOON)
    wide = doc["currentConditions"]["resortwide"]
    wide["numTrailsOpen"], wide["numLiftsOpen"] = 3, 0
    store(conn, json.dumps(doc).encode(), NOW, "loon", "boyne_reportpal")
    assert load(conn, MOUNTAINS, NOW)["loon"] == MountainOpen("open", 3)


def observe(conn: sqlite3.Connection, source: str, reported_at: str, trails: int) -> None:
    conn.execute(
        "INSERT INTO observation (mountain, source, obs_date, reported_at, trails_open)"
        " VALUES ('killington', ?, ?, ?, ?)",
        (source, reported_at[:10], reported_at, trails),
    )


def test_snocountry_only_fills_in_an_open_mountain(conn: sqlite3.Connection) -> None:
    observe(conn, "snocountry", "2026-11-28T06:52:00-05:00", 7)
    assert load(conn, [KILLINGTON], NOW)["killington"] == MountainOpen("open", 7)
    # The resort's own count wins.
    store(conn, killington_page(0), NOW - timedelta(hours=1))
    assert load(conn, [KILLINGTON], NOW)["killington"] == MountainOpen("closed", 0)


def test_snocountry_never_closes_a_mountain(conn: sqlite3.Connection) -> None:
    observe(conn, "snocountry", "2026-11-28T06:52:00-05:00", 0)
    assert load(conn, [KILLINGTON], NOW)["killington"] == MountainOpen("unknown", None)


def test_an_extracted_page_counts_as_the_resorts_own(conn: sqlite3.Connection) -> None:
    observe(conn, "resort_llm", "2026-11-28T11:50:00+00:00", 0)
    observe(conn, "snocountry", "2026-11-28T06:52:00-05:00", 7)
    assert load(conn, [KILLINGTON], NOW)["killington"] == MountainOpen("closed", 0)
