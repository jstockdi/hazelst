import json
import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from prometheus_client import CollectorRegistry
from starlette.testclient import TestClient

from hazelst import db, web
from hazelst.config import Webcam
from hazelst.models import Narrative, ReportPayload
from tests.pages import recorded_narrative, recorded_payload, sample_narrative, sample_payload


def insert(
    conn: sqlite3.Connection,
    payload: ReportPayload,
    *,
    version: int = 1,
    status: str = "published",
    narrative: Narrative | None = None,
) -> None:
    n = narrative
    conn.execute(
        "INSERT INTO report (for_date, version, run_id, headline, best_bet, narrative_md,"
        " payload, status, published_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)",
        (
            payload.date.isoformat(),
            version,
            n.headline if n else None,
            n.best_bet.model_dump_json() if n and n.best_bet else None,
            n.body_md if n else None,
            payload.model_dump_json(),
            status,
            payload.issued.isoformat(),
        ),
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "hazelst.db"
    conn = db.connect(path)
    db.migrate(conn)
    insert(conn, sample_payload(), narrative=sample_narrative())
    insert(conn, recorded_payload(), narrative=recorded_narrative())
    conn.close()
    return path


def client(path: Path) -> TestClient:
    return TestClient(web.create_app(path, registry=CollectorRegistry()))


def test_today_falls_back_to_latest(db_path: Path) -> None:
    resp = client(db_path).get("/")
    assert resp.status_code == 200
    assert "Hazel St Forecast · 2026-11-26" in resp.text
    assert recorded_narrative().headline in resp.text


def test_rows_from_before_j33_without_prose_are_not_shown(db_path: Path) -> None:
    # A `numbers_only` row (written before J33) never replaces the published edition.
    conn = db.connect(db_path)
    newer = recorded_payload().model_copy(update={"edition": "1440"})
    insert(conn, newer, version=2, status="numbers_only")
    only_numbers = sample_payload().model_copy(update={"date": date(2026, 11, 24)})
    insert(conn, only_numbers, status="numbers_only")
    conn.close()
    c = client(db_path)
    html = c.get("/d/2026-11-26").text
    assert recorded_narrative().headline in html and "<footer>Thu 26 Nov 2026 · 7:00 AM · " in html
    assert c.get("/d/2026-11-24").status_code == 404
    assert 'href="/d/2026-11-24"' not in c.get("/archive").text


def test_report_by_date_with_narrative(db_path: Path) -> None:
    resp = client(db_path).get("/d/2026-11-25")
    assert resp.status_code == 200
    assert "Best bet" in resp.text and "<h2>The storm</h2>" in resp.text


def test_missing_and_invalid_dates(db_path: Path) -> None:
    c = client(db_path)
    assert c.get("/d/2026-01-01").status_code == 404
    assert c.get("/d/not-a-date").status_code == 404
    assert c.get("/api/report/2026-01-01.json").status_code == 404
    assert c.get("/api/report/x.json").status_code == 404


def test_report_json(db_path: Path) -> None:
    resp = client(db_path).get("/api/report/2026-11-26.json")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "published"
    killington = next(m for m in body["mountains"] if m["key"] == "killington")
    assert set(killington["forecast"]["windows"]) == {"1d", "3d", "5d"}
    assert ReportPayload.model_validate(body).date.isoformat() == "2026-11-26"


def test_archive_lists_dates_newest_first(db_path: Path) -> None:
    html = client(db_path).get("/archive").text
    assert html.index('href="/d/2026-11-26"') < html.index('href="/d/2026-11-25"')
    assert "Ski the cold, quiet Thanksgiving morning" in html


def test_patterns_page(db_path: Path) -> None:
    html = client(db_path).get("/patterns").text
    assert html.count('<div class="sr">') == 10  # the storm types
    assert 'href="/#ahead"' in html
    for name in set(re.findall(r'href="#(b-\w+)"', html)):
        assert f'<symbol id="{name}"' in html
    for name in set(re.findall(r"url\(#(\w+)\)", html)):
        assert f'<marker id="{name}"' in html


def test_new_version_replaces_cached_page(db_path: Path) -> None:
    c = client(db_path)
    assert "8:15 AM edition" not in c.get("/d/2026-11-26").text
    conn = db.connect(db_path)
    payload = recorded_payload().model_copy(update={"edition": "0815"})
    insert(conn, payload, version=2, narrative=sample_narrative())
    conn.close()
    html = c.get("/d/2026-11-26").text
    assert sample_narrative().headline in html and "<footer>Thu 26 Nov 2026 · 8:15 AM · " in html


def test_static_fonts_and_css(db_path: Path) -> None:
    c = client(db_path)
    css = c.get("/static/page.css")
    assert css.status_code == 200 and "@font-face" in css.text
    font = c.get("/static/fonts/fraunces-latin-500-normal.woff2")
    assert font.status_code == 200 and font.content[:4] == b"wOF2"


def test_empty_database(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    conn = db.connect(path)
    db.migrate(conn)
    conn.close()
    resp = client(path).get("/")
    assert resp.status_code == 404 and "No report yet." in resp.text
    assert "No reports yet." in client(path).get("/archive").text
    assert json.loads(client(path).get("/health").text)["status"] == "ok"


def test_page_renders_payload_from_a_newer_release(tmp_path: Path) -> None:
    """After a rollback, rows written by the newer image carry fields this one lacks."""
    payload = json.loads(sample_payload().model_dump_json())
    payload["field_from_next_release"] = {"x": 1}
    payload["mountains"][0]["another_new_field"] = 2
    path = tmp_path / "hazelst.db"
    conn = db.connect(path)
    db.migrate(conn)
    conn.execute(
        "INSERT INTO report (for_date, version, headline, narrative_md, payload, status,"
        " published_at) VALUES (?, 1, 'h', '## The storm', ?, 'published', ?)",
        (payload["date"], json.dumps(payload), payload["issued"]),
    )
    conn.close()
    resp = client(path).get(f"/d/{payload['date']}")
    assert resp.status_code == 200
    assert client(path).get("/archive").status_code == 200
    with pytest.raises(ValueError, match="extra"):
        ReportPayload.model_validate(payload)


def test_roster_webcams_reach_every_page(db_path: Path) -> None:
    """J53: cams come from the roster at render time, so older pages get them too."""
    cam = Webcam(name="Summit", youtube="Ab3_-9xYz0Q")
    app = web.create_app(db_path, registry=CollectorRegistry(), webcams={"killington": (cam,)})
    html = TestClient(app).get("/d/2026-11-26").text
    assert 'data-panel="cam" data-m="killington"' in html
    assert cam.embed_url.replace("&", "\\u0026") in html  # JSON in a script element
    assert 'data-panel="cam"' not in client(db_path).get("/d/2026-11-26").text
