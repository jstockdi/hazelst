"""The "Looking ahead" outlook (J55): sources, the stored inputs, the check, the page."""

from __future__ import annotations

import gzip
import json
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
DAY = date(2026, 12, 31)
FETCHED = "2026-12-31T12:00:00+00:00"
AS_OF = datetime(2026, 12, 31, 13, tzinfo=UTC)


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


def flow_grid() -> base.Fetched:
    return fetched(src.FLOW_SOURCE, gzip.decompress((OUT / "flow.json.gz").read_bytes()))


# --- sources -------------------------------------------------------------------------


def test_cpc_category_and_dates_at_a_point() -> None:
    assert src.normalize_cpc(cpc("temp")) == src.CpcRow(
        "killington", "temp", "2026-12-31", "2027-01-08", "2027-01-14", "above", 80.0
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
    assert {r.init_date for r in rows} == {"2026-12-31"}  # the fixture holds two inits
    assert len(rows) == 16 and all(r.members == 31 for r in rows)
    assert rows[0].valid_date == "2026-12-31" and rows[-1].valid_date == "2027-01-15"


def test_ensemble_counts_each_member_once_by_what_it_brings() -> None:
    rows = {(r.model, r.valid_date): r for r in src.normalize_ensemble(ensemble())}
    assert rows["gfs05", "2027-01-08"][:6] == ("gfs05", "2027-01-08", 31, 4, 2, 8)
    assert rows["ecmwf_ifs025", "2027-01-08"][:6] == ("ecmwf_ifs025", "2027-01-08", 51, 18, 3, 1)
    assert len(rows) == 2 * 15
    for r in rows.values():
        assert r.members_3in + r.members_light + r.members_rain + r.members_ice <= r.members
    assert len(rows["gfs05", "2027-01-08"].highs) == 31


def ensemble_of(steps: list[tuple[float, float, float]], high: float = 30.0) -> base.Fetched:
    """One GEFS member at one summit for one day: (liquid, °F, 850 hPa °F) per 3 hours."""
    key = "_ncep_gefs05"
    liquid, temp, aloft = zip(*steps, strict=True)
    body = {
        "hourly": {
            "time": [f"2027-01-07T{3 * i + 3:02d}:00" for i in range(len(steps))],
            src.LIQUID + key: liquid,
            src.TEMP + key: temp,
            src.T850 + key: aloft,
        },
        "daily": {"time": ["2027-01-07"], src.HIGH + key: [high]},
    }
    return fetched(src.ENSEMBLE_SOURCE, json.dumps([body]).encode())


@pytest.mark.parametrize(
    ("steps", "kind"),
    [
        ([(0.2, 26.0, 25.0), (0.15, 28.0, 26.0)], "members_3in"),  # 0.35″ of cold liquid
        ([(0.15, 26.0, 25.0)], "members_light"),
        ([(0.15, 38.0, 36.0)], "members_rain"),
        ([(0.08, 28.0, 38.0)], "members_ice"),  # a warm layer over a freezing summit
        ([(0.12, 26.0, 25.0), (0.5, 40.0, 38.0)], "members_light"),  # snow first, then rain
        ([(0.02, 26.0, 25.0)], None),
    ],
)
def test_the_liquid_is_typed_by_temperature(
    steps: list[tuple[float, float, float]], kind: str | None
) -> None:
    """The API's own `rain` called precipitation at a 26 °F summit rain (2026-12-31)."""
    (row,) = src.normalize_ensemble(ensemble_of(steps))
    kinds = ("members_3in", "members_light", "members_rain", "members_ice")
    assert {k: getattr(row, k) for k in kinds} == {k: int(k == kind) for k in kinds}


def test_midnights_liquid_belongs_to_the_day_before() -> None:
    f = ensemble_of([(0.2, 26.0, 25.0), (0.15, 26.0, 25.0)])
    body = f.json()
    body[0]["hourly"]["time"] = ["2027-01-07T21:00", "2027-01-08T00:00"]
    (row,) = src.normalize_ensemble(fetched(src.ENSEMBLE_SOURCE, json.dumps(body).encode()))
    assert (row.valid_date, row.members_3in) == ("2027-01-07", 1)


def test_ensemble_request_is_one_call_at_the_summits() -> None:
    mountains = config.load_mountains(config.DEFAULT_MOUNTAINS)
    p = src.ensemble_params(mountains)
    assert p["models"] == "gfs05,ecmwf_ifs025"
    assert p["hourly"] == "precipitation,temperature_2m,temperature_850hPa"
    assert len(p["elevation"].split(",")) == len(mountains) == 8
    assert p["elevation"].split(",")[0] == "1293"  # Killington's summit, 4,241 ft


def test_flow_is_a_day_at_18z_on_the_grid() -> None:
    rows = src.normalize_flow(flow_grid())
    assert [r.valid_date for r in rows][:2] == ["2026-12-31", "2027-01-01"] and len(rows) == 15
    for field in (rows[0].heights, rows[0].pressures):
        assert len(field) == len(src.FLOW_LATS)
        assert {len(row) for row in field} == {len(src.FLOW_LONS)}
    south, north = rows[0].heights[0], rows[0].heights[-1]
    assert min(south) > 5700 and max(north) < 5500


def test_flow_leaves_out_a_day_no_model_covers() -> None:
    points = flow_grid().json()
    last = len(points[0]["hourly"]["time"]) - 1  # 18Z on the last day
    for m in src.FLOW_MODELS:
        points[7]["hourly"][f"{src.HEIGHT}_{m}"][last] = None
    rows = src.normalize_flow(fetched(src.FLOW_SOURCE, json.dumps(points).encode()))
    assert [r.valid_date for r in rows][-1] == "2027-01-13"


def test_flow_with_missing_points_is_rejected() -> None:
    body = json.dumps(flow_grid().json()[:-1]).encode()
    with pytest.raises(NormalizeError):
        src.normalize_flow(fetched(src.FLOW_SOURCE, body))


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
        f = base.Fetched(**{**flow_grid().__dict__, "fetched_at": fetched_at})
        src.store_flow(conn, base.store_fetch(conn, None, f), src.normalize_flow(f))
    return conn


def test_load_days_5_to_14(tmp_path: Path) -> None:
    got = ol.load(stored(tmp_path), DAY, AS_OF)
    assert got is not None
    assert (got.start, got.end) == (date(2027, 1, 4), date(2027, 1, 13))
    assert (got.temp, got.temp_prob, got.precip) == ("above", 80, "above")
    assert (got.cpc_from, got.cpc_to) == (date(2027, 1, 8), date(2027, 1, 14))
    assert got.indices == {"ao": -0.98, "nao": 0.23, "pna": 0.45}
    assert got.favors is None
    assert [d.date for d in got.days] == [DAY + timedelta(days=i) for i in range(4, 14)]
    # Each model counts once: 3″+ on 01-08 is (4/31 + 18/51) / 2.
    assert got.days[4] == OutlookDay(
        date=date(2027, 1, 8), share=0.24, light=0.06, rain=0.14, ice=0.05, high=(22, 29, 36)
    )
    assert got.storm_days == []  # no day reaches 0.3


def test_load_storm_days_at_the_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ol, "SIGNAL_SHARE", 0.2)
    got = ol.load(stored(tmp_path), DAY, AS_OF)
    assert got is not None
    assert got.storm_days == [date(2027, 1, 8)]


def test_load_reads_rows_from_before_the_new_columns(tmp_path: Path) -> None:
    conn = stored(tmp_path)
    conn.execute(
        "UPDATE ensemble_snow SET members_light = NULL, members_rain = NULL,"
        " members_ice = NULL, highs = NULL"
    )
    got = ol.load(conn, DAY, AS_OF)
    assert got is not None
    assert got.days[4] == OutlookDay(date=date(2027, 1, 8), share=0.24)


def test_flow_gives_each_outlook_day_a_map(tmp_path: Path) -> None:
    conn = stored(tmp_path)
    got = ol.flow(conn, DAY, AS_OF)
    assert [f.date for f in got] == [DAY + timedelta(days=i) for i in range(4, 14)]
    assert all(f.mild for f in got)
    assert ol.flow(conn, DAY, AS_OF + timedelta(days=3)) == []  # too old


def sloped(east: int, north: int) -> list[list[int]]:
    """Heights that rise by these many meters per grid step."""
    return [
        [5400 + east * i + north * j for i in range(len(src.FLOW_LONS))]
        for j in range(len(src.FLOW_LATS))
    ]


@pytest.mark.parametrize(
    ("heights", "direction"),
    [
        (sloped(0, -50), 270),  # low heights north: a west wind
        (sloped(50, 0), 180),  # low heights west: a south wind
        (sloped(-50, 0), 0),  # low heights east: a north wind
    ],
)
def test_the_wind_keeps_low_heights_on_its_left(heights: list[list[int]], direction: int) -> None:
    assert ol.wind_from(heights) == direction


def test_marks_are_deep_lows_and_strong_highs() -> None:
    field = [[1015] * len(src.FLOW_LONS) for _ in src.FLOW_LATS]
    field[5][4], field[5][10], field[8][7] = 990, 1035, 1010
    assert [(m.kind, m.lat, m.lon) for m in ol.marks(field)] == [
        ("L", src.FLOW_LATS[5], src.FLOW_LONS[4]),
        ("H", src.FLOW_LATS[5], src.FLOW_LONS[10]),
    ]


def test_load_leaves_out_old_inputs(tmp_path: Path) -> None:
    conn = stored(tmp_path, fetched_at="2026-12-28T12:00:00+00:00")
    assert ol.load(conn, DAY, AS_OF) is None


def test_load_reads_nothing_fetched_after_the_edition(tmp_path: Path) -> None:
    conn = stored(tmp_path)
    assert ol.load(conn, DAY, datetime(2026, 12, 31, 11, tzinfo=UTC)) is None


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
            grid = "pressure_msl" in url
            return httpx.Response(200, content=(flow_grid() if grid else ensemble()).body)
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
    assert summary[src.FLOW_SOURCE]["rows"] == 15
    ctx = jobs.JobContext(
        cfg=config.load({"HAZELST_DB": str(tmp_path / "h.db")}),
        conn=conn,
        client=outlook_client(),
        run_id=None,  # type: ignore[arg-type]
        for_date=DAY,
    )
    jobs.collect_outlook(ctx)  # the same day again
    assert {s["status"] for s in ctx.summary.values()} == {"skipped (fetched today)"}


def test_a_failed_input_leaves_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hazelst.sources.base.time.sleep", lambda _: None)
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


def risky(rain: float, ice: float) -> ReportDigest:
    day = OutlookDay(date=date(2026, 12, 5), share=0.4, light=0.1, rain=rain, ice=ice)
    return with_outlook(OUTLOOK.model_copy(update={"days": [day]}))


@pytest.mark.parametrize(
    ("text", "rain", "ice", "ok"),
    [
        ("Snow is likelier than rain around the 5th.", 0.1, 0.0, True),
        ("Rain is a risk around the 5th.", 0.05, 0.3, False),
        ("Freezing rain is a risk around the 5th.", 0.0, 0.1, True),
        ("Ice is a risk around the 5th.", 0.3, 0.05, False),
    ],
)
def test_rain_and_ice_need_a_day_that_brings_them(
    text: str, rain: float, ice: float, ok: bool
) -> None:
    assert (outlook_errors(text, risky(rain, ice)) == []) is ok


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
