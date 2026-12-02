"""Post the published headline to the Signal group (J46; agent-runs.md, "Signal post").

The scheduler calls `after_publish` when a scheduled edition is published and
`send_due` every 30 seconds. The message leaves through the `hazelst-signal`
sidecar, which holds the account and the one group it may post to. Nothing here
runs inside a job or holds the job lock, so a failed send never delays a report.

A row in `signal_post` is claimed (`sending`) before the request leaves. When the
outcome cannot be known (a timeout, a dropped connection, a restart mid-send) the
row becomes `unknown` and is never sent again: a missed message is better than a
duplicate.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from hazelst import config, db, learn
from hazelst.models import READ_STORED, ReportPayload
from hazelst.open_state import closed_on

PAGE_URL = "https://hazelst.thmxtp.com"
PREVIEW_TITLE = "Hazel St Forecast"

MORNING_EDITIONS = ("0700", "0815")
AFTERNOON_EDITION = "1440"
# An edition published later than this (a catch-up after an outage) is not posted.
CUTOFFS = {"morning": dtime(10, 0), "afternoon": dtime(17, 0)}

# Waits after the first, second, and third attempt: four attempts over 30 minutes.
RETRY_AFTER = (timedelta(minutes=5), timedelta(minutes=10), timedelta(minutes=15))
EXPIRES_AFTER = timedelta(minutes=45)

# A morning post is queued before the 10:00 cutoff and given up 45 minutes later,
# so by 11:00 today's morning row is final. With none by then, the post was missed.
MORNING_DEADLINE = dtime(11, 0)
FINAL = ("sent", "failed", "unknown")

MOVED_IN = 2.0  # a day's amount moved this much
CROSSED_IN = 1.0  # or crossed the any-new-snow line and moved this much
ANY_SNOW_IN = learn.SNOW_DAY_IN
SNOW_TYPES = frozenset({"snow"})
WET_TYPES = frozenset({"rain", "ice"})

# The sidecar gives a send 60 s plus a 10 s reachability check.
TIMEOUT = httpx.Timeout(90.0, connect=5.0)


def message(headline: str) -> str:
    return f"{headline}\n\n{PAGE_URL}"


def kind_of(edition: str) -> str:
    return "afternoon" if edition == AFTERNOON_EDITION else "morning"


# --- material change -------------------------------------------------------------------


def _changes(old: ReportPayload, new: ReportPayload) -> list[str]:
    """Every forecast change at an open mountain that is big enough to message about."""
    before = {m.key: {d.date: d for d in m.forecast.days} for m in old.mountains}
    found: list[str] = []
    for m in new.mountains:
        for day in m.forecast.days:
            was = before.get(m.key, {}).get(day.date)
            if was is None or closed_on(m.open_state, m.season_open, day.date, new.date):
                continue
            a, b = round(was.snow_in, 1), round(day.snow_in, 1)
            moved = round(abs(b - a), 1)
            crossed = (a < ANY_SNOW_IN) != (b < ANY_SNOW_IN)
            if moved >= MOVED_IN:
                found.append(f"{m.key} {day.date}: {a} to {b} in")
            elif crossed and moved >= CROSSED_IN:
                found.append(f"{m.key} {day.date}: {a} to {b} in, across {ANY_SNOW_IN} in")
            types = {was.precip_type, day.precip_type}
            if types & SNOW_TYPES and types & WET_TYPES:
                found.append(f"{m.key} {day.date}: {was.precip_type} to {day.precip_type}")
    return found


def material_changes(
    old_headline: str, old: ReportPayload, new_headline: str, new: ReportPayload
) -> list[str]:
    """Why the afternoon edition is worth a second message; empty when it is not.

    The headline text changed, and at a mountain not known closed on that day, in a
    forecast day both editions cover: the amount moved by 2 in, or it crossed the
    0.5 in any-new-snow line and moved by 1 in, or the summit type changed between
    snow and rain or ice. Amounts are compared to the tenth the page shows.
    """
    if old_headline == new_headline:
        return []
    return _changes(old, new)


# --- planning ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    version: int
    edition: str
    headline: str
    payload: ReportPayload


def _report(conn: sqlite3.Connection, day: date, where: str, value: object) -> Report | None:
    row = conn.execute(
        "SELECT version, headline, payload FROM report WHERE for_date = ?"
        f" AND status = 'published' AND {where} ORDER BY version DESC LIMIT 1",
        (day.isoformat(), value),
    ).fetchone()
    if row is None:
        return None
    payload = ReportPayload.model_validate_json(row["payload"], context=READ_STORED)
    return Report(int(row["version"]), payload.edition or "", row["headline"] or "", payload)


def _by_edition(conn: sqlite3.Connection, day: date, edition: str) -> Report | None:
    return _report(conn, day, "json_extract(payload, '$.edition') = ?", edition)


def _newest(conn: sqlite3.Connection, day: date) -> Report | None:
    return _report(conn, day, "version >= ?", 0)


def _row(conn: sqlite3.Connection, day: date, kind: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM signal_post WHERE for_date = ? AND kind = ?", (day.isoformat(), kind)
    ).fetchone()
    return row


def morning_missed(conn: sqlite3.Connection, now: datetime, timezone: str) -> bool:
    """True from 11:00 local when today's morning post never reached a final status:
    no row was queued (no scheduled edition published before 10:00), or it is still
    pending or sending. A `failed` or `unknown` post is reported by
    `hazelst_signal_post_failed` instead."""
    local = now.astimezone(ZoneInfo(timezone))
    if local.time() < MORNING_DEADLINE:
        return False
    row = _row(conn, local.date(), "morning")
    return row is None or row["status"] not in FINAL


def _afternoon_reasons(conn: sqlite3.Connection, day: date, report: Report) -> list[str] | str:
    """The material changes since the morning post, or why there is nothing to compare."""
    morning = _row(conn, day, "morning")
    if morning is None or morning["status"] not in ("sent", "unknown"):
        return "no morning post to compare"
    base = _report(conn, day, "version = ?", morning["report_version"])
    if base is None:
        return "the morning report is missing"
    return material_changes(base.headline, base.payload, report.headline, report.payload)


def _insert(conn: sqlite3.Connection, day: date, report: Report, now: datetime) -> bool:
    stamp = now.astimezone(UTC).isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT OR IGNORE INTO signal_post (for_date, edition, kind, report_version, text,"
        " status, created_at, next_attempt_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
        (
            day.isoformat(),
            report.edition,
            kind_of(report.edition),
            report.version,
            message(report.headline),
            stamp,
            stamp,
        ),
    )
    return cur.rowcount == 1


def plan(
    conn: sqlite3.Connection, cfg: config.Config, day: date, edition: str, now: datetime
) -> dict[str, Any]:
    """Queue the post for a scheduled edition just published, or say why there is none."""
    kind = kind_of(edition)
    skip: dict[str, Any] = {"edition": edition, "kind": kind, "status": "skipped"}
    local = now.astimezone(ZoneInfo(cfg.timezone))
    if local.date() != day or local.time() >= CUTOFFS[kind]:
        return {**skip, "reason": f"published after {CUTOFFS[kind]:%H:%M}"}
    existing = _row(conn, day, kind)
    if existing is not None:
        return {**skip, "reason": f"already {existing['status']} for {existing['edition']}"}
    report = _by_edition(conn, day, edition)
    if report is None:
        return {**skip, "reason": "not published"}
    reasons: list[str] | str = []
    if kind == "afternoon":
        reasons = _afternoon_reasons(conn, day, report)
        if not reasons or isinstance(reasons, str):
            return {**skip, "reason": reasons or "no material change"}
    if not _insert(conn, day, report, now):
        return {**skip, "reason": "already planned"}
    return {"edition": edition, "kind": kind, "status": "pending", "changes": reasons}


def after_publish(
    cfg: config.Config, day: date, edition: str, now: datetime
) -> dict[str, Any] | None:
    """The scheduler's hook after a scheduled edition is published; None when disabled."""
    if not cfg.settings.signal_enabled:
        return None
    conn = db.connect(cfg.settings.db_path)
    try:
        return plan(conn, cfg, day, edition, now)
    finally:
        conn.close()


def plan_newest(cfg: config.Config, day: date, now: datetime) -> dict[str, Any]:
    """Queue today's newest published edition by hand (`hazelst signal post`): no cutoff
    and no material-change test, but the same one row per date and kind."""
    if not cfg.settings.signal_enabled:
        return {"status": "skipped", "reason": "disabled"}
    conn = db.connect(cfg.settings.db_path)
    try:
        report = _newest(conn, day)
        if report is None or report.edition not in (*MORNING_EDITIONS, AFTERNOON_EDITION):
            return {"status": "skipped", "reason": f"no edition published for {day}"}
        kind = kind_of(report.edition)
        found = {"edition": report.edition, "kind": kind}
        if not _insert(conn, day, report, now):
            row = _row(conn, day, kind)
            reason = f"already {row['status']} for {row['edition']}" if row else "already planned"
            return {**found, "status": "skipped", "reason": reason}
        return {**found, "status": "pending"}
    finally:
        conn.close()


# --- sending -----------------------------------------------------------------------------


def make_client(cfg: config.Config) -> httpx.Client:
    """The sidecar's client (patched in tests). No proxy: the sidecar is on a private network."""
    return httpx.Client(base_url=cfg.settings.signal_url, timeout=TIMEOUT, trust_env=False)


def deliver(client: httpx.Client, text: str) -> tuple[str, str | None]:
    """(`sent` | `not_sent` | `rejected` | `unknown`, reason) of one request to the sidecar."""
    body = {"text": text, "preview": {"url": PAGE_URL, "title": PREVIEW_TITLE}}
    try:
        response = client.post("/post", json=body)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        return "not_sent", f"sidecar unreachable ({type(exc).__name__})"
    except httpx.HTTPError as exc:
        return "unknown", type(exc).__name__
    try:
        answer = response.json()
        outcome, reason = answer["outcome"], answer.get("reason")
    except (ValueError, KeyError, TypeError, AttributeError):
        return "unknown", f"HTTP {response.status_code}"
    if (response.status_code, outcome) in {(200, "sent"), (503, "not_sent"), (504, "unknown")}:
        return outcome, reason
    if outcome == "rejected" and 400 <= response.status_code < 500:
        return "rejected", reason
    return "unknown", f"HTTP {response.status_code}"


def _claim(conn: sqlite3.Connection, row_id: int) -> bool:
    cur = conn.execute(
        "UPDATE signal_post SET status = 'sending', attempts = attempts + 1"
        " WHERE id = ? AND status = 'pending'",
        (row_id,),
    )
    return cur.rowcount == 1


def _finish(
    conn: sqlite3.Connection,
    row_id: int,
    status: str,
    *,
    error: str | None = None,
    sent_at: datetime | None = None,
    next_at: datetime | None = None,
) -> None:
    def stamp(at: datetime | None) -> str | None:
        return at.astimezone(UTC).isoformat(timespec="seconds") if at else None

    conn.execute(
        "UPDATE signal_post SET status = ?, error = ?, sent_at = ?, next_attempt_at = ?"
        " WHERE id = ?",
        (status, error, stamp(sent_at), stamp(next_at), row_id),
    )


def send_due(
    cfg: config.Config, now: datetime, client: httpx.Client | None = None
) -> list[dict[str, Any]]:
    """Send every pending row that is due; returns one summary per attempt."""
    if not cfg.settings.signal_enabled:
        return []
    conn = db.connect(cfg.settings.db_path)
    out: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT * FROM signal_post WHERE status = 'pending' AND next_attempt_at <= ?"
            " ORDER BY id",
            (now.astimezone(UTC).isoformat(timespec="seconds"),),
        ).fetchall()
        for row in rows:
            found = {"for_date": row["for_date"], "edition": row["edition"], "kind": row["kind"]}
            if now - datetime.fromisoformat(row["created_at"]) > EXPIRES_AFTER:
                error = row["error"] or "not attempted in time"
                _finish(conn, row["id"], "failed", error=error)
                out.append({**found, "status": "failed", "reason": error})
                continue
            if not _claim(conn, row["id"]):
                continue
            own = client or make_client(cfg)
            try:
                outcome, reason = deliver(own, row["text"])
            finally:
                if client is None:
                    own.close()
            attempt = int(row["attempts"]) + 1
            if outcome == "sent":
                status = "sent"
                _finish(conn, row["id"], status, sent_at=now)
            elif outcome == "not_sent" and attempt <= len(RETRY_AFTER):
                status = "pending"
                next_at = now + RETRY_AFTER[attempt - 1]
                _finish(conn, row["id"], status, error=reason, next_at=next_at)
            else:
                status = "unknown" if outcome == "unknown" else "failed"
                _finish(conn, row["id"], status, error=reason)
            out.append({**found, "status": status, "attempt": attempt, "reason": reason})
    finally:
        conn.close()
    return out


def recover(cfg: config.Config) -> int:
    """At startup: a row left `sending` was interrupted, so its outcome is unknown."""
    conn = db.connect(cfg.settings.db_path)
    try:
        cur = conn.execute(
            "UPDATE signal_post SET status = 'unknown', error = 'interrupted'"
            " WHERE status = 'sending'"
        )
        return cur.rowcount
    finally:
        conn.close()


# --- status --------------------------------------------------------------------------------


def status(cfg: config.Config, client: httpx.Client | None = None) -> dict[str, Any]:
    """`hazelst signal status`: the switch, the sidecar's health, and the last posts."""
    own = client or make_client(cfg)
    try:
        health = own.get("/health", timeout=10.0).json()
        sidecar = {k: health.get(k) for k in ("linked", "state", "group")}
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        sidecar = {"error": type(exc).__name__}
    finally:
        if client is None:
            own.close()
    conn = db.connect(cfg.settings.db_path, readonly=True)
    try:
        rows = conn.execute(
            "SELECT for_date, edition, kind, report_version, status, attempts, error, created_at,"
            " next_attempt_at, sent_at, text FROM signal_post ORDER BY id DESC LIMIT 5"
        ).fetchall()
    finally:
        conn.close()
    return {
        "enabled": cfg.settings.signal_enabled,
        "sidecar": sidecar,
        "posts": [dict(r) for r in rows],
    }
