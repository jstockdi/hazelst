"""The "Looking ahead" outlook (J55): sources, the stored inputs, the check, the page."""

from __future__ import annotations

import gzip
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from hazelst import config, db, jobs, narrative
from hazelst import outlook as ol
from hazelst.agents.schemas import ReportDraft
from hazelst.digest import ReportDigest
from hazelst.models import Outlook, OutlookDay
from hazelst.report_check import check
from hazelst.sources import base
from hazelst.sources import outlook as src
from hazelst.sources.open_meteo import NormalizeError
from tests.support import FIXTURES
from tests.unit.test_report_check import digest, with_draft

OUT = FIXTURES / "outlook"
DAY = date(2026, 12, 12)
FETCHED = "2026-12-12T12:00:00+00:00"
AS_OF = datetime(2026, 12, 12, 13, tzinfo=UTC)


def fetched(source: str, body: bytes, **meta: Any) -> base.Fetched:
    return base.Fetched(source, "https://example.test", {}, 200, FETCHED, 1, body, meta)


def cpc(variable: str, mountain: str = "killington") -> base.Fetched:
    body = (OUT / f"cpc-{variable}-killington.json").read_bytes()
    return fetched(src.CPC_SOURCE, body, mountain=mountain, variable=variable)


def index(idx: str) -> base.Fetched:
    return fetched(
        src.INDEX_SOURCE, gzip.decompress((OUT / f"{idx}.csv.gz").read_bytes()), index=idx
    )


def ensemble() -> base.Fetched:
    return fetched(src.ENSEMBLE_SOURCE, gzip.decompress((OUT / "ensemble.json.gz").read_bytes()))


# --- sources -------------------------------------------------------------------------


def test_cpc_category_and_dates_at_a_point() -> None:
    assert src.normalize_cpc(cpc("temp")) == src.CpcRow(
        "killington", "temp", "2026-12-11", "2026-12-19", "2026-12-25", "above", 70.0
    )
    assert src.normalize_cpc(cpc("precip")).category == "above"  # type: ignore[union-attr]


def test_cpc_point_outside_every_polygon_is_none() -> None:
    empty = fetched(src.CPC_SOURCE, b'{"features": []}', mountain="loon", variable="temp")
    assert src.normalize_cpc(empty) is None


def test_cpc_unknown_category_is_rejected() -> None:
    body = cpc("temp").body.replace(b'"Above"', b'"Sideways"')
    with pytest.raises(NormalizeError):
        src.normalize_cpc(fetched(src.CPC_SOURCE, body, mountain="loon", variable="temp"))


def test_index_keeps_the_newest_init_as_the_members_mean() -> None:
    rows = src.normalize_index(index("nao"))
    assert {r.init_date for r in rows} == {"2026-12-11"}  # the fixture holds two inits
    assert len(rows) == 16 and all(r.members == 31 for r in rows)
    assert rows[0].valid_date == "2026-12-11" and rows[-1].valid_date == "2026-12-26"


def test_ensemble_counts_members_with_3in_at_any_mountain() -> None:
    rows = {(r.model, r.valid_date): r for r in src.normalize_ensemble(ensemble())}
    assert rows["gfs05", "2026-12-21"] == src.EnsembleRow("gfs05", "2026-12-21", 31, 9)
    assert rows["ecmwf_ifs025", "2026-12-16"] == src.EnsembleRow(
        "ecmwf_ifs025", "2026-12-16", 51, 11
    )
    assert len(rows) == 2 * 15


def test_ensemble_request_is_one_call_at_the_summits() -> None:
    mountains = config.load_mountains(config.DEFAULT_MOUNTAINS)
    p = src.ensemble_params(mountains)
    assert p["models"] == "gfs05,ecmwf_ifs025" and p["daily"] == "snowfall_sum"
    assert len(p["elevation"].split(",")) == len(mountains) == 8
    assert p["elevation"].split(",")[0] == "1293"  # Killington's summit, 4,241 ft


# --- the pattern ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("indices", "favors"),
    [
        ({"nao": -0.8, "pna": 0.9}, "coastal"),  # blocking wins
        ({"nao": 0.2, "pna": -0.7}, "st_lawrence"),
        ({"nao": 0.2, "pna": 0.6}, "clipper"),
        ({"nao": 0.42, "pna": 0.24, "ao": -0.55}, None),  # 2026-12-12: no strong signal
        ({}, None),
    ],
)
def test_the_pattern_favors(indices: dict[str, float], favors: str | None) -> None:
    assert ol.favors(indices) == favors


# --- load ----------------------------------------------------------------------------


def stored(tmp_path: Path, fetched_at: str = FETCHED) -> Any:
    conn = db.connect(tmp_path / "h.db")
    db.migrate(conn)
    db.sync_mountains(conn, config.load_mountains(config.DEFAULT_MOUNTAINS))
    with db.transaction(conn):
        for m in ("killington", "pico", "loon"):
            for v in ("temp", "precip"):
                f = cpc(v, m)
                f = base.Fetched(**{**f.__dict__, "fetched_at": fetched_at})
                row = src.normalize_cpc(f)
                assert row is not None
                src.store_cpc(conn, base.store_fetch(conn, None, f), row)
        for idx in ("ao", "nao", "pna"):
            f = base.Fetched(**{**index(idx).__dict__, "fetched_at": fetched_at})
            src.store_indices(conn, base.store_fetch(conn, None, f), src.normalize_index(f))
        f = base.Fetched(**{**ensemble().__dict__, "fetched_at": fetched_at})
        src.store_ensemble(conn, base.store_fetch(conn, None, f), src.normalize_ensemble(f))
    return conn


def test_load_days_5_to_14(tmp_path: Path) -> None:
    got = ol.load(stored(tmp_path), DAY, AS_OF)
    assert got is not None
    assert (got.start, got.end) == (date(2026, 12, 16), date(2026, 12, 25))
    assert (got.temp, got.temp_prob, got.precip) == ("above", 70, "above")
    assert (got.cpc_from, got.cpc_to) == (date(2026, 12, 19), date(2026, 12, 25))
    assert got.indices == {"ao": -0.55, "nao": 0.42, "pna": 0.24}
    assert got.favors is None
    assert [d.date for d in got.days] == [DAY + timedelta(days=i) for i in range(4, 14)]
    # Each model counts once: 12-21 is (9/31 + 10/51) / 2.
    assert next(d.share for d in got.days if d.date == date(2026, 12, 21)) == 0.24
    assert got.storm_days == []  # no day reaches 0.3


def test_load_storm_days_at_the_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ol, "SIGNAL_SHARE", 0.2)
    got = ol.load(stored(tmp_path), DAY, AS_OF)
    assert got is not None
    assert got.storm_days == [date(2026, 12, 21)]  # 0.24; 12-18 is 0.16


def test_load_leaves_out_old_inputs(tmp_path: Path) -> None:
    conn = stored(tmp_path, fetched_at="2026-12-09T12:00:00+00:00")
    assert ol.load(conn, DAY, AS_OF) is None


def test_load_reads_nothing_fetched_after_the_edition(tmp_path: Path) -> None:
    conn = stored(tmp_path)
    assert ol.load(conn, DAY, datetime(2026, 12, 12, 11, tzinfo=UTC)) is None


# --- collection ----------------------------------------------------------------------


def outlook_client(fail: str | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if fail and fail in url:
            return httpx.Response(503)
        if "cpc_8_14" in url:
            layer = "temp" if "/MapServer/0/" in url else "precip"
            return httpx.Response(200, content=cpc(layer).body)
        if "cwlinks" in url:
            idx = next(i for i, f in src.INDEX_FILES.items() if f in url)
            return httpx.Response(200, content=index(idx).body)
        if "ensemble-api" in url:
            return httpx.Response(200, content=ensemble().body)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def collect(tmp_path: Path, client: httpx.Client) -> tuple[dict[str, Any], Any]:
    cfg = config.load({"HAZELST_DB": str(tmp_path / "h.db")})
    conn = db.connect(cfg.settings.db_path)
    db.migrate(conn)
    db.sync_mountains(conn, cfg.mountains)
    ctx = jobs.JobContext(cfg=cfg, conn=conn, client=client, run_id=None, for_date=DAY)  # type: ignore[arg-type]
    jobs.collect_outlook(ctx)
    return ctx.summary, conn


def test_collect_stores_every_input_once_a_day(tmp_path: Path) -> None:
    summary, conn = collect(tmp_path, outlook_client())
    assert summary[src.CPC_SOURCE]["rows"] == 16
    assert summary[src.INDEX_SOURCE]["rows"] == 3 * 16
    assert summary[src.ENSEMBLE_SOURCE]["rows"] == 2 * 15
    ctx = jobs.JobContext(
        cfg=config.load({"HAZELST_DB": str(tmp_path / "h.db")}),
        conn=conn,
        client=outlook_client(),
        run_id=None,  # type: ignore[arg-type]
        for_date=DAY,
    )
    jobs.collect_outlook(ctx)  # the same day again
    assert {s["status"] for s in ctx.summary.values()} == {"skipped (fetched today)"}


def test_a_failed_input_leaves_the_others(tmp_path: Path) -> None:
    summary, conn = collect(tmp_path, outlook_client(fail="ensemble-api"))
    assert summary[src.ENSEMBLE_SOURCE]["status"] == "failed"
    assert summary[src.CPC_SOURCE]["status"] == "ok"
    assert summary[src.INDEX_SOURCE]["status"] == "ok"
    (status,) = conn.execute(
        "SELECT http_status FROM fetch WHERE source = ?", (src.ENSEMBLE_SOURCE,)
    ).fetchone()
    assert status == 503  # recorded, though it failed


# --- the check -----------------------------------------------------------------------

OUTLOOK = Outlook(
    start=date(2026, 11, 29),
    end=date(2026, 12, 8),
    temp="below",
    temp_prob=50,
    precip="above",
    precip_prob=40,
    indices={"nao": -0.9, "pna": 0.3, "ao": -1.1},
    favors="coastal",
    days=[OutlookDay(date=date(2026, 12, 5), share=0.4)],
    storm_days=[date(2026, 12, 5)],
)
GOOD = (
    "A negative NAO favors coastal storms into early December, with a storm signal"
    " around Saturday the 5th; temperatures lean colder than normal."
)


def with_outlook(o: Outlook | None = OUTLOOK) -> ReportDigest:
    return digest(outlook=None if o is None else o.model_dump(mode="json"))


def outlook_errors(text: str, d: ReportDigest | None = None) -> list[str]:
    return [str(e) for e in check(with_draft(outlook=text), d or with_outlook())]


def test_a_dated_storm_signal_passes() -> None:
    assert outlook_errors(GOOD) == []


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("A storm signal around the 5th could bring 6″ to the region.", "outlook"),
        ("A storm signal around the 5th could bring 6 inches.", "outlook"),
        ("Sugarloaf has a storm signal around the 5th.", "outlook"),
        ("The Maine mountains have a storm signal around the 5th.", "outlook"),
        ("A storm signal around the 5th, and milder than normal.", "outlook"),
        ("A storm signal around the 5th from a cutter.", "storm_type"),
    ],
)
def test_the_outlook_rejects(text: str, rule: str) -> None:
    errors = outlook_errors(text)
    assert [e.split(":")[0] for e in errors] == [rule], errors


def test_a_cold_front_is_not_a_temperature_claim() -> None:
    text = "A cold front around the 5th, then a coastal storm signal."
    assert outlook_errors(text, with_outlook(OUTLOOK.model_copy(update={"temp": "ec"}))) == []


def test_the_outlook_is_required_when_the_digest_has_one() -> None:
    assert [e.split(":")[0] for e in outlook_errors("")] == ["outlook"]


def test_no_outlook_without_one_in_the_digest() -> None:
    assert outlook_errors("", with_outlook(None)) == []
    assert [e.split(":")[0] for e in outlook_errors(GOOD, with_outlook(None))] == ["outlook"]


def test_outlook_weekdays_stay_out_of_the_other_sections() -> None:
    """A weekday past the forecast days still fails in the storm, not in the outlook."""
    draft = with_draft(outlook=GOOD)
    assert check(draft, with_outlook()) == []
    late = with_draft(outlook=GOOD, storm=draft.storm + " Another storm arrives Saturday the 5th.")
    assert "outlook" not in {e.rule for e in check(late, with_outlook())}


# --- the page ------------------------------------------------------------------------


def test_looking_ahead_follows_the_cautions() -> None:
    draft = with_draft(outlook=GOOD)
    md = narrative.body_markdown(draft, with_outlook())
    assert md.index("## Cautions") < md.index("## Looking ahead") < md.index(GOOD)
    assert "## Looking ahead" not in narrative.body_markdown(with_draft(outlook=""), digest())


def test_a_stored_draft_without_an_outlook_still_loads() -> None:
    data = with_draft().model_dump(mode="json")
    data.pop("outlook")
    assert ReportDraft.model_validate(data).outlook == ""
