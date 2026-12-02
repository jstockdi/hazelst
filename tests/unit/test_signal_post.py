"""The Signal post: planning, retries, idempotency, and the material-change rule."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from prometheus_client import CollectorRegistry
from starlette.testclient import TestClient

from hazelst import backup as db_backup
from hazelst import cli, config, db, jobs, scheduler, signal_post, web
from hazelst.models import PrecipType, ReportPayload
from tests.drafts import report_config
from tests.support import FIXTURES, load_fixtures, replay_client

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 5)
HEADLINE = "4″ for Killington, Pico and Sugarbush Saturday; rain Monday"
TEXT = f"{HEADLINE}\n\nhttps://hazelst.thmxtp.com"


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 5, hour, minute, tzinfo=ET).astimezone(UTC)


# --- a report payload small enough to edit ------------------------------------------------

Days = list[tuple[float, PrecipType]]
CALM: Days = [(0.0, "dry")] * 5


def mountain(key: str, days: Days, state: str = "open", opens: str | None = None) -> dict[str, Any]:
    window = {
        "snow_in": 0.0,
        "range": (0.0, 0.0),
        "confidence": "high",
        "by_model": {},
        "base_snow_in": 0.0,
        "nws_in": None,
        "nws_ice_in": None,
        "nws_disagrees": False,
    }
    return {
        "key": key,
        "name": key.title(),
        "state": "VT",
        "summit_ft": 4000,
        "base_ft": 1000,
        "season_open": opens,
        "is_open": state != "closed",
        "open_state": state,
        "forecast": {
            "key": key,
            "windows": {k: window for k in ("1d", "3d", "5d")},
            "storm_type": "none",
            "days": [
                {
                    "date": (DAY + timedelta(days=i)).isoformat(),
                    "label": f"d{i}",
                    "snow_in": snow,
                    "precip_in": 0.1,
                    "precip_type": kind,
                    "hi_f": 30,
                    "lo_f": 20,
                    "gust_mph": 10,
                    "freezing_level_ft": 1000,
                    "tags": [],
                }
                for i, (snow, kind) in enumerate(days)
            ],
        },
    }


def payload(edition: str, *mountains: dict[str, Any]) -> ReportPayload:
    return ReportPayload.model_validate(
        {
            "date": DAY,
            "issued": at(7),
            "edition": edition,
            "anchor": at(6),
            "days": [],
            "past_days": [],
            "models": [],
            "used_models": [],
            "mountains": list(mountains) or [mountain("killington", CALM)],
        }
    )


def snow(*values: float, kind: PrecipType = "snow") -> Days:
    out: Days = list(CALM)
    for i, value in enumerate(values):
        out[i] = (value, kind if value else "dry")
    return out


def changes(
    old: dict[str, Any], new: dict[str, Any], headlines: tuple[str, str] = ("a", "b")
) -> list[str]:
    return signal_post.material_changes(
        headlines[0], payload("0700", old), headlines[1], payload("1440", new)
    )


# --- material change ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "fires"),
    [
        (3.0, 5.0, True),  # moved 2 in
        (5.0, 3.0, True),
        (3.0, 4.9, False),
        (2.95, 5.0, True),  # compared to the tenth
        (0.4, 1.4, True),  # crossed 0.5 in and moved 1 in
        (1.4, 0.4, True),
        (0.4, 1.3, False),  # crossed, moved 0.9 in
        (0.5, 1.5, False),  # already any new snow
        (0.0, 0.9, False),
        (0.0, 1.0, True),
        (1.0, 1.0, False),
    ],
)
def test_amount_rules(before: float, after: float, fires: bool) -> None:
    found = changes(
        mountain("killington", snow(before, kind="snow")),
        mountain("killington", snow(after, kind="snow")),
    )
    assert bool(found) is fires


@pytest.mark.parametrize(
    ("before", "after", "fires"),
    [
        ("snow", "rain", True),
        ("rain", "snow", True),
        ("snow", "ice", True),
        ("ice", "snow", True),
        ("rain", "ice", False),
        ("snow", "mix", False),
        ("mix", "rain", False),
        ("snow", "dry", False),
        ("dry", "rain", False),
        ("snow", "snow", False),
    ],
)
def test_precip_type_rule(before: PrecipType, after: PrecipType, fires: bool) -> None:
    found = changes(
        mountain("killington", [(1.0, before), *CALM[1:]]),
        mountain("killington", [(1.0, after), *CALM[1:]]),
    )
    assert bool(found) is fires


def test_the_headline_must_change_too() -> None:
    old, new = mountain("killington", snow(1.0)), mountain("killington", snow(9.0))
    assert changes(old, new)
    assert changes(old, new, ("same", "same")) == []


def test_every_forecast_day_counts_but_only_days_in_both() -> None:
    assert changes(mountain("loon", snow(0, 0, 0, 0, 1.0)), mountain("loon", snow(0, 0, 0, 0, 4.0)))
    short = mountain("loon", snow(1.0)[:1])
    assert not changes(short, mountain("loon", snow(1.0, 0, 0, 0, 4.0)))


@pytest.mark.parametrize(
    ("state", "opens", "fires"),
    [
        ("open", None, True),
        ("unknown", None, True),  # not known closed
        ("closed", None, False),
        ("closed", "2026-12-07", False),  # the change is on day 1, before it opens
        ("closed", "2026-12-05", False),
    ],
)
def test_closed_mountains_do_not_count(state: str, opens: str | None, fires: bool) -> None:
    old = mountain("sugarbush", snow(1.0), state, opens)
    new = mountain("sugarbush", snow(6.0), state, opens)
    assert bool(changes(old, new)) is fires


def test_a_mountain_counts_from_the_day_it_opens() -> None:
    old = mountain("sugarbush", snow(0, 0, 1.0), "closed", "2026-12-07")
    new = mountain("sugarbush", snow(0, 0, 6.0), "closed", "2026-12-07")
    assert changes(old, new)


# --- planning --------------------------------------------------------------------------------


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    c = config.load(
        {
            "HAZELST_DB": str(tmp_path / "h.db"),
            "HAZELST_SIGNAL_ENABLED": "true",
            "HAZELST_SIGNAL_URL": "http://sidecar.test:8081",
        }
    )
    conn = db.connect(c.settings.db_path)
    db.migrate(conn)
    conn.close()
    return c


def disabled(cfg: config.Config) -> config.Config:
    return cfg.model_copy(
        update={"settings": cfg.settings.model_copy(update={"signal_enabled": False})}
    )


def publish(
    cfg: config.Config, edition: str, headline: str = HEADLINE, days: Days | None = None
) -> None:
    conn = db.connect(cfg.settings.db_path)
    run_id = db.start_run(conn, "report-build", DAY)
    db.finish_run(conn, run_id, "ok")
    version = conn.execute("SELECT coalesce(max(version), 0) + 1 FROM report").fetchone()[0]
    body = payload(edition, mountain("killington", days or CALM)).model_dump_json()
    conn.execute(
        "INSERT INTO report (for_date, version, run_id, headline, narrative_md, payload, status,"
        " published_at) VALUES (?, ?, ?, ?, '', ?, 'published', ?)",
        (DAY.isoformat(), version, run_id, headline, body, at(7).isoformat()),
    )
    conn.close()


def rows(cfg: config.Config) -> list[sqlite3.Row]:
    conn = db.connect(cfg.settings.db_path)
    try:
        return conn.execute("SELECT * FROM signal_post ORDER BY id").fetchall()
    finally:
        conn.close()


def summary(cfg: config.Config) -> list[tuple[str, str, str, int]]:
    return [(r["edition"], r["kind"], r["status"], r["attempts"]) for r in rows(cfg)]


def after(cfg: config.Config, edition: str, now: datetime) -> dict[str, Any]:
    found = signal_post.after_publish(cfg, DAY, edition, now)
    assert found is not None
    return found


def test_the_text_is_the_headline_and_the_link() -> None:
    assert signal_post.message(HEADLINE) == TEXT


def test_the_code_default_is_off(cfg: config.Config) -> None:
    assert config.load({}).settings.signal_enabled is False
    off = disabled(cfg)
    publish(off, "0700")
    assert signal_post.after_publish(off, DAY, "0700", at(7, 2)) is None
    assert signal_post.plan_newest(off, DAY, at(7, 2))["reason"] == "disabled"
    assert signal_post.send_due(off, at(7, 3)) == []
    assert rows(off) == []


def test_the_morning_edition_is_queued_once_with_snow_or_without(cfg: config.Config) -> None:
    publish(cfg, "0700")
    assert after(cfg, "0700", at(7, 2))["status"] == "pending"
    assert after(cfg, "0700", at(7, 3))["reason"] == "already pending for 0700"
    publish(cfg, "0815", "Another headline")
    assert after(cfg, "0815", at(8, 16))["reason"] == "already pending for 0700"
    (row,) = rows(cfg)
    assert (row["text"], row["report_version"], row["kind"]) == (TEXT, 1, "morning")


def test_the_815_edition_is_the_morning_post_when_the_700_slot_published_nothing(
    cfg: config.Config,
) -> None:
    publish(cfg, "0815")
    assert after(cfg, "0815", at(8, 18))["status"] == "pending"
    assert summary(cfg) == [("0815", "morning", "pending", 0)]


@pytest.mark.parametrize(
    ("edition", "now", "status"),
    [
        ("0815", at(9, 59), "pending"),
        ("0815", at(10, 0), "skipped"),
        ("0700", at(10, 30), "skipped"),
        ("0815", at(7, 0) + timedelta(days=1), "skipped"),
    ],
)
def test_a_late_catch_up_is_not_the_morning_message(
    cfg: config.Config, edition: str, now: datetime, status: str
) -> None:
    publish(cfg, edition)
    assert after(cfg, edition, now)["status"] == status
    assert len(rows(cfg)) == (status == "pending")


def sent_morning(cfg: config.Config) -> None:
    publish(cfg, "0700")
    after(cfg, "0700", at(7, 2))
    sidecar = Fake()
    signal_post.send_due(cfg, at(7, 3), sidecar.client())
    assert summary(cfg) == [("0700", "morning", "sent", 1)]


def test_the_afternoon_edition_is_queued_only_on_a_material_change(cfg: config.Config) -> None:
    sent_morning(cfg)
    publish(cfg, "1440", "New words", snow(0.5))
    assert after(cfg, "1440", at(14, 42))["reason"] == "no material change"
    publish(cfg, "1440", HEADLINE, snow(6.0))
    assert after(cfg, "1440", at(14, 43))["reason"] == "no material change"
    publish(cfg, "1440", "New words", snow(6.0))
    planned = after(cfg, "1440", at(14, 44))
    assert planned["status"] == "pending" and planned["changes"] == [
        "killington 2026-12-05: 0.0 to 6.0 in"
    ]
    assert rows(cfg)[1]["text"] == "New words\n\nhttps://hazelst.thmxtp.com"


def test_the_afternoon_compares_with_the_version_that_was_posted(cfg: config.Config) -> None:
    sent_morning(cfg)
    publish(cfg, "0700", "Republished by hand", snow(6.0))  # never posted
    publish(cfg, "1440", "New words", snow(6.0))
    assert after(cfg, "1440", at(14, 42))["status"] == "pending"


def test_no_afternoon_post_without_a_morning_post_or_after_5_pm(cfg: config.Config) -> None:
    publish(cfg, "1440", "New words", snow(6.0))
    assert after(cfg, "1440", at(14, 42))["reason"] == "no morning post to compare"
    sent_morning(cfg)
    assert after(cfg, "1440", at(17, 0))["reason"] == "published after 17:00"
    assert after(cfg, "1440", at(16, 59))["status"] == "pending"


@pytest.mark.parametrize(("status", "queued"), [("unknown", True), ("failed", False)])
def test_an_afternoon_post_needs_a_morning_post_that_may_have_arrived(
    cfg: config.Config, status: str, queued: bool
) -> None:
    sent_morning(cfg)
    conn = db.connect(cfg.settings.db_path)
    conn.execute("UPDATE signal_post SET status = ?", (status,))
    conn.close()
    publish(cfg, "1440", "New words", snow(6.0))
    assert (after(cfg, "1440", at(14, 42))["status"] == "pending") is queued


# --- sending -----------------------------------------------------------------------------------


class Fake:
    """A fake sidecar that records each request and answers in turn."""

    def __init__(self, *answers: tuple[int, dict[str, Any]] | Exception) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200, json={"linked": True, "state": "linked", "group": "found", "x": "y"}
            )
        assert request.url.path == "/post"
        self.bodies.append(json.loads(request.content))
        answer = self.answers.pop(0) if self.answers else (200, {"outcome": "sent"})
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], json=answer[1])

    def client(self) -> httpx.Client:
        return httpx.Client(
            base_url="http://sidecar.test", transport=httpx.MockTransport(self._handle)
        )


def not_sent(reason: str = "not_linked") -> tuple[int, dict[str, Any]]:
    return 503, {"outcome": "not_sent", "reason": reason}


@pytest.fixture
def queued(cfg: config.Config) -> config.Config:
    publish(cfg, "0700")
    after(cfg, "0700", at(7, 2))
    return cfg


def test_a_sent_post_is_never_repeated(queued: config.Config) -> None:
    sidecar = Fake()
    (sent,) = signal_post.send_due(queued, at(7, 3), sidecar.client())
    assert sent["status"] == "sent"
    assert sidecar.bodies == [
        {
            "text": TEXT,
            "preview": {"url": "https://hazelst.thmxtp.com", "title": "Hazel St Forecast"},
        }
    ]
    for hour in (7, 8, 12):
        assert signal_post.send_due(queued, at(hour, 30), sidecar.client()) == []
    assert signal_post.recover(queued) == 0
    assert after(queued, "0700", at(7, 30))["reason"] == "already sent for 0700"
    assert signal_post.plan_newest(queued, DAY, at(9))["reason"] == "already sent for 0700"
    assert len(sidecar.bodies) == 1
    (row,) = rows(queued)
    assert row["status"] == "sent" and row["sent_at"] == at(7, 3).isoformat(timespec="seconds")


def test_four_attempts_over_30_minutes_then_it_gives_up(queued: config.Config) -> None:
    sidecar = Fake(*[not_sent()] * 9)
    tried = []
    now = at(7, 2)
    while now < at(9):
        for sent in signal_post.send_due(queued, now, sidecar.client()):
            tried.append((now, sent["status"]))
        now += timedelta(seconds=30)
    assert tried == [
        (at(7, 2), "pending"),
        (at(7, 7), "pending"),
        (at(7, 17), "pending"),
        (at(7, 32), "failed"),
    ]
    (row,) = rows(queued)
    assert (row["status"], row["attempts"], row["error"]) == ("failed", 4, "not_linked")


def test_a_retry_succeeds(queued: config.Config) -> None:
    sidecar = Fake(not_sent("offline"), httpx.ConnectError("refused"))
    signal_post.send_due(queued, at(7, 2), sidecar.client())
    signal_post.send_due(queued, at(7, 7), sidecar.client())
    (sent,) = signal_post.send_due(queued, at(7, 17), sidecar.client())
    assert (sent["status"], sent["attempt"]) == ("sent", 3)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("dropped"),
        httpx.ReadError("reset"),
        httpx.WriteTimeout("slow"),
        (504, {"outcome": "unknown", "reason": "no_answer"}),
        (500, {"error": "x"}),
        (200, {"unexpected": True}),
        (200, {"outcome": "not_sent"}),
        (503, {"outcome": "sent"}),
    ],
)
def test_an_unknown_outcome_is_final_and_never_resent(
    queued: config.Config, answer: tuple[int, dict[str, Any]] | Exception
) -> None:
    sidecar = Fake(answer)
    (sent,) = signal_post.send_due(queued, at(7, 2), sidecar.client())
    assert sent["status"] == "unknown"
    for minute in (7, 17, 32):
        assert signal_post.send_due(queued, at(7, minute), sidecar.client()) == []
    assert after(queued, "0700", at(7, 40))["reason"] == "already unknown for 0700"
    assert len(sidecar.bodies) == 1


def test_a_rejected_request_is_not_retried(queued: config.Config) -> None:
    sidecar = Fake((400, {"outcome": "rejected", "reason": "fields"}))
    (sent,) = signal_post.send_due(queued, at(7, 2), sidecar.client())
    assert sent["status"] == "failed"
    assert signal_post.send_due(queued, at(7, 30), sidecar.client()) == []


def test_a_restart_mid_send_leaves_unknown_not_a_second_post(queued: config.Config) -> None:
    conn = db.connect(queued.settings.db_path)
    assert signal_post._claim(conn, 1)
    assert not signal_post._claim(conn, 1)  # one claimant
    conn.close()
    sidecar = Fake()
    assert signal_post.send_due(queued, at(7, 5), sidecar.client()) == []
    scheduler.build(queued)  # the restart
    assert summary(queued) == [("0700", "morning", "unknown", 1)]
    assert signal_post.send_due(queued, at(7, 6), sidecar.client()) == []
    assert sidecar.bodies == []


def test_a_pending_post_outlives_a_restart_but_not_45_minutes(queued: config.Config) -> None:
    sidecar = Fake(not_sent())
    signal_post.send_due(queued, at(7, 2), sidecar.client())
    scheduler.build(queued)
    (sent,) = signal_post.send_due(queued, at(7, 48), sidecar.client())
    assert sent["status"] == "failed" and len(sidecar.bodies) == 1


# --- the schedule --------------------------------------------------------------------------------


def published(edition: str) -> Callable[..., dict[str, Any]]:
    def runner(cfg: config.Config, kind: str, day: date, **kw: Any) -> dict[str, Any]:
        return {"kind": kind, "status": "published", "edition": edition}

    return runner


def slot(kind: str, edition: str | None = None, rebuild: bool = False) -> scheduler.Slot:
    step = scheduler.Step(kind, edition=edition, rebuild=rebuild)
    return scheduler.Slot("s", at(7).astimezone(ET).time(), (step,))


def test_a_scheduled_edition_is_queued_and_other_steps_are_not(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "clock", lambda: at(7, 2))
    publish(cfg, "0700")
    scheduler.run_slot(cfg, slot("ingest-forecast"), day=DAY, runner=published("0700"))
    scheduler.run_slot(
        cfg, slot("report-build", rebuild=True), day=DAY, runner=published("0700")
    )  # the 15-minute rebuild never posts
    assert rows(cfg) == []
    scheduler.run_slot(
        cfg,
        slot("report-build", "0700"),
        day=DAY,
        runner=lambda *a, **k: {"kind": "report-build", "status": "skipped (already published)"},
    )
    assert rows(cfg) == []
    scheduler.run_slot(cfg, slot("report-build", "0700"), day=DAY, runner=published("0700"))
    assert summary(cfg) == [("0700", "morning", "pending", 0)]


def test_a_job_run_by_hand_queues_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "clock", lambda: datetime(2026, 11, 26, 12, 0, tzinfo=UTC))
    c = report_config(monkeypatch, tmp_path / "h.db")
    c = c.model_copy(update={"settings": c.settings.model_copy(update={"signal_enabled": True})})
    fixtures = [
        f
        for source in ("open_meteo", "nws", "discussions")
        for f in load_fixtures(FIXTURES / source / "2026-11-26")
    ]
    day = date(2026, 11, 26)
    jobs.run_job(c, "ingest-forecast", day, client=replay_client(fixtures))
    assert jobs.run_job(c, "report-build", day)["status"] == "published"
    assert rows(c) == []
    # The same report through its slot does queue one.
    runner: Any = lambda cfg, kind, d, **kw: jobs.run_job(  # noqa: E731
        cfg, kind, d, options={**kw["options"], "force": True}
    )
    scheduler.run_slot(c, slot("report-build", "0700"), day=day, runner=runner)
    assert summary(c) == [("0700", "morning", "pending", 0)]


def test_a_post_error_never_fails_the_slot(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*args: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(signal_post, "after_publish", boom)
    monkeypatch.setattr(signal_post, "send_due", boom)
    monkeypatch.setattr(signal_post, "recover", boom)
    results = scheduler.run_slot(
        cfg, slot("report-build", "0700"), day=DAY, runner=published("0700")
    )
    assert results[0]["status"] == "published"
    scheduler.send_signal_posts(cfg)
    scheduler.recover_signal_posts(cfg)
    assert capsys.readouterr().out.count('"step": "signal-post", "status": "error"') == 3


def test_sending_does_not_wait_for_the_job_lock(
    queued: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidecar = Fake()
    monkeypatch.setattr(signal_post, "make_client", lambda cfg: sidecar.client())
    monkeypatch.setattr(jobs, "clock", lambda: at(7, 3))
    with db.job_lock(queued.settings.db_path):
        scheduler.send_signal_posts(queued)
    assert summary(queued) == [("0700", "morning", "sent", 1)]


def test_the_send_job_is_scheduled_only_when_enabled(cfg: config.Config) -> None:
    ids = {j.id for j in scheduler.build(cfg).get_jobs()}
    assert scheduler.SIGNAL_POST_ID in ids
    assert scheduler.SIGNAL_POST_ID not in {j.id for j in scheduler.build(disabled(cfg)).get_jobs()}


# --- metric, CLI, backup -----------------------------------------------------------------------


def metrics(cfg: config.Config) -> str:
    app = web.create_app(cfg.settings.db_path, registry=CollectorRegistry())
    return TestClient(app).get("/metrics").text


def test_metric_follows_the_newest_finished_post(queued: config.Config) -> None:
    assert "hazelst_signal_post_failed" not in metrics(queued)  # pending: no outcome yet
    for status, value in (("failed", "1.0"), ("unknown", "1.0"), ("sent", "0.0")):
        conn = db.connect(queued.settings.db_path)
        conn.execute("UPDATE signal_post SET status = ?", (status,))
        conn.close()
        assert f"hazelst_signal_post_failed {value}" in metrics(queued)


def missed_metric(cfg: config.Config, now: datetime, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(web, "clock", lambda: now)
    app = web.create_app(
        cfg.settings.db_path,
        registry=CollectorRegistry(),
        signal_enabled=cfg.settings.signal_enabled,
    )
    text = TestClient(app).get("/metrics").text
    found = [line for line in text.splitlines() if line.startswith("hazelst_signal_post_missed ")]
    return found[0].split()[1] if found else "absent"


def test_a_morning_with_no_post_is_missed_from_11(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert missed_metric(cfg, at(10, 59), monkeypatch) == "0.0"
    assert missed_metric(cfg, at(11), monkeypatch) == "1.0"
    assert missed_metric(cfg, at(11) + timedelta(days=1, hours=-1), monkeypatch) == "0.0"
    assert missed_metric(disabled(cfg), at(11), monkeypatch) == "absent"


def test_a_morning_post_still_unsent_at_11_is_missed(
    queued: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    for status, value in (
        ("pending", "1.0"),
        ("sending", "1.0"),
        ("sent", "0.0"),
        ("failed", "0.0"),
        ("unknown", "0.0"),
    ):
        conn = db.connect(queued.settings.db_path)
        conn.execute("UPDATE signal_post SET status = ?", (status,))
        conn.close()
        assert missed_metric(queued, at(11), monkeypatch) == value, status


def test_status_command(
    queued: config.Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HAZELST_DB", str(queued.settings.db_path))
    monkeypatch.setenv("HAZELST_SIGNAL_ENABLED", "true")
    monkeypatch.setattr(signal_post, "make_client", lambda cfg: Fake().client())
    assert cli.main(["signal", "status"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["enabled"] is True
    assert out["sidecar"] == {"linked": True, "state": "linked", "group": "found"}
    assert [p["status"] for p in out["posts"]] == ["pending"]
    assert set(out["next_editions"]) == {"0700", "0815", "1440"}
    monkeypatch.setattr(
        signal_post,
        "make_client",
        lambda cfg: httpx.Client(
            base_url="http://x",
            transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))),
        ),
    )
    assert cli.main(["signal", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["sidecar"] == {"error": "ConnectError"}


def test_post_command_posts_the_newest_edition_once(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sidecar = Fake()
    monkeypatch.setenv("HAZELST_DB", str(cfg.settings.db_path))
    monkeypatch.setenv("HAZELST_SIGNAL_ENABLED", "true")
    monkeypatch.setattr(signal_post, "make_client", lambda c: sidecar.client())
    monkeypatch.setattr(jobs, "today", lambda c: DAY)
    publish(cfg, "0700", "Older")
    publish(cfg, "0815")
    for _ in range(2):
        assert cli.main(["signal", "post"]) == 0
    assert [b["text"] for b in sidecar.bodies] == [TEXT]
    assert summary(cfg) == [("0815", "morning", "sent", 1)]
    assert "already sent for 0815" in capsys.readouterr().out
    monkeypatch.setenv("HAZELST_SIGNAL_ENABLED", "false")
    assert cli.main(["signal", "post"]) == 0
    assert len(sidecar.bodies) == 1


def test_the_backup_is_the_database_file_only(queued: config.Config, tmp_path: Path) -> None:
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "account.db").write_text("keys")
    conn = db.connect(queued.settings.db_path)
    result = db_backup.snapshot(conn, db_backup.backup_dir(queued.settings.db_path), DAY)
    conn.close()
    assert [p.name for p in result.path.parent.iterdir()] == ["hazelst-2026-12-05.db"]
