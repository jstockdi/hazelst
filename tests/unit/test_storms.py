"""Storm types (J54): discussion keywords, dated mentions, storms, and the model track."""

import gzip
import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from hazelst import storms
from hazelst.models import ForecastDay, MountainForecast
from hazelst.sources import discussions as dz
from hazelst.sources import open_meteo, open_meteo_track
from hazelst.sources.base import Fetched
from tests.support import FIXTURES

STORMS = FIXTURES / "storms"
ET = ZoneInfo("America/New_York")


def anchor(day: date) -> datetime:
    return datetime.combine(day, time(6), ET)


def afd(day: date) -> dict[str, str]:
    data: dict[str, str] = json.loads(gzip.decompress((STORMS / f"{day}-afd.json.gz").read_bytes()))
    return data


def pressure_fetch(day: date) -> Fetched:
    body = gzip.decompress((STORMS / f"{day}-pressure.json.gz").read_bytes())
    return Fetched(
        source=open_meteo_track.SOURCE,
        url=open_meteo.FORECAST_URL,
        params=open_meteo_track.params(),
        http_status=200,
        fetched_at=f"{day}T11:00:00+00:00",
        ms=1,
        body=body,
        meta={"points": list(open_meteo_track.POINTS)},
    )


def pressure(day: date) -> dict[str, list[tuple[datetime, float]]]:
    from hazelst.derive import pressure_series

    return pressure_series(open_meteo_track.normalize(pressure_fetch(day)))


def mountain(
    day: date, wet: list[int], tags: dict[int, list[str]] | None = None
) -> MountainForecast:
    """One mountain whose report days `wet` have 0.5″ liquid and 4″ of snow."""
    days = []
    for i in range(5):
        d = day + timedelta(days=i)
        days.append(
            ForecastDay(
                date=d,
                label=f"{d:%a} {d.day:02d}",
                snow_in=4.0 if i in wet else 0.0,
                precip_in=0.5 if i in wet else 0.0,
                precip_type="snow" if i in wet else "dry",
                hi_f=25,
                lo_f=15,
                gust_mph=20,
                freezing_level_ft=1000,
                tags=(tags or {}).get(i, []),
            )
        )
    return MountainForecast(key="killington", windows={}, days=days, storm_type="none")


def mentions(day: date) -> list[dz.Mention]:
    weekdays = [(day + timedelta(days=i)).strftime("%A") for i in range(5)]
    texts = afd(day)
    return [m for office in dz.OFFICES for m in dz.dated_mentions(texts[office], weekdays)]


# --- keywords ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "storm_type"),
    [
        ("A weak clipper system brings snow Sunday night.", "clipper"),
        ("A strong nor'easter tracks near the 40N 70W benchmark.", "coastal"),
        ("Energy transfers to a secondary low tracking along the New England coast.", "miller_b"),
        ("The low is expected to pass over the northern St. Lawrence Valley.", "st_lawrence"),
        ("The primary low pressure system tracks to our west.", "st_lawrence"),
        (
            "Enhanced convergence closer to the center of the low as it tracks just to our west.",
            "st_lawrence",
        ),
        ("A storm will track west of New England and bring a soaking rainfall.", "st_lawrence"),
        (
            "Low pressure passing well north of the forecast area brings a cold front.",
            "st_lawrence",
        ),
        ("A low will travel northward through the eastern United States.", "inland_runner"),
        ("Overrunning snow develops ahead of the warm front.", "overrunning"),
        ("Lake effect snow showers develop downwind of Lake Ontario.", "lake_effect"),
        ("Cold air damming keeps the valleys below freezing.", "ice_storm"),
    ],
)
def test_each_type_from_discussion_text(text: str, storm_type: str) -> None:
    assert set(dz.storm_counts(text)) == {storm_type}


@pytest.mark.parametrize(
    "text",
    [
        "Temperatures stay below freezing in the northern St. Lawrence Valley.",
        "Snow showers redevelop during the day in the favored upslope areas.",
        "High pressure keeps quiet weather in place.",
    ],
)
def test_places_and_showers_are_not_storm_types(text: str) -> None:
    assert dz.storm_counts(text) == {}


def test_most_named_wins_over_first_named() -> None:
    assert storms.named_type({"clipper": 1, "coastal": 3}) == "coastal"
    assert storms.named_type({"clipper": 2, "coastal": 2}) == "clipper"  # tie: table order


def test_a_track_before_a_process() -> None:
    assert storms.named_type({"lake_effect": 5, "st_lawrence": 1}) == "st_lawrence"
    assert storms.named_type({"lake_effect": 5, "overrunning": 1}) == "lake_effect"
    assert storms.named_type({}) is None


def test_miller_b_from_transfer_wording_beside_a_track() -> None:
    assert storms.named_type({"coastal": 4, "miller_b": 1}) == "miller_b"
    assert storms.named_type({"st_lawrence": 1, "miller_b": 1}) == "miller_b"
    assert storms.named_type({"miller_b": 1}) == "miller_b"  # named outright


# --- dated mentions ------------------------------------------------------------------

DAYS = ["Thursday", "Friday", "Saturday", "Sunday", "Monday"]


def test_a_sentence_takes_the_days_it_names() -> None:
    text = (
        "\n.SYNOPSIS...\nA clipper brings snow Saturday. A nor'easter is possible"
        " this weekend.\n\n.NEAR TERM /THROUGH TONIGHT/...\nA cutter brings rain.\n"
    )
    got = dz.dated_mentions(text, DAYS)
    assert got == [
        dz.Mention("clipper", frozenset({2})),
        dz.Mention("coastal", frozenset({2, 3})),
        dz.Mention("st_lawrence", frozenset({0})),  # the near term, no day named
    ]


def test_summary_sections_with_no_day_are_undated() -> None:
    text = "\n.KEY MESSAGES...\nA clipper slides through New England.\n"
    assert dz.dated_mentions(text, DAYS) == [dz.Mention("clipper", frozenset())]
    text = "\n.KEY MESSAGES...\nA clipper slides through late today and tonight.\n"
    assert dz.dated_mentions(text, DAYS) == [dz.Mention("clipper", frozenset({0}))]


def test_a_sentence_without_a_day_takes_the_paragraphs_last_day() -> None:
    text = (
        "\n.DISCUSSION...\nRain arrives Saturday. A secondary low forms along the coast.\n\n"
        "A clipper follows.\n"
    )
    assert dz.dated_mentions(text, DAYS) == [
        dz.Mention("miller_b", frozenset({2})),
        dz.Mention("clipper", frozenset()),  # a new paragraph starts undated
    ]


SAT_DAYS = ["Saturday", "Sunday", "Monday", "Tuesday", "Wednesday"]


@pytest.mark.parametrize(
    ("sentence", "days", "want"),
    [
        ("A clipper brings snow Monday.", SAT_DAYS, {2}),
        ("A clipper brings snow next Monday.", SAT_DAYS, {2}),
        ("A clipper brings snow this weekend.", SAT_DAYS, {0, 1}),
        ("A clipper brings snow this weekend.", ["Sunday", "Monday"], {0}),
        ("A clipper brings snow next weekend.", DAYS, {2, 3}),
        ("A clipper brings snow Saturday.", [*SAT_DAYS, "Thursday", "Friday", "Saturday"], {0}),
        (
            "A clipper brings snow next Saturday.",
            [*SAT_DAYS, "Thursday", "Friday", "Saturday"],
            {7},
        ),
    ],
)
def test_a_weekday_is_its_first_occurrence(sentence: str, days: list[str], want: set[int]) -> None:
    text = f"\n.DISCUSSION...\n{sentence}\n"
    assert dz.dated_mentions(text, days) == [dz.Mention("clipper", frozenset(want))]


def test_days_past_the_report_name_no_storm() -> None:
    # GYX, 2026-12-12 (a Saturday): the week-end coastal storm is past the report's days,
    # and the paragraph's next sentence carries those days, not the section's.
    text = (
        "\n.LONG TERM /MONDAY THROUGH FRIDAY/...\nRain Tuesday with a low that tracks to our"
        " west.\n\nThere is a moderate chance of a coastal storm late in the week or early"
        " next weekend. Ensemble guidance keeps a coastal storm in play.\n\nFriday's"
        " nor'easter may be close.\n"
    )
    assert dz.dated_mentions(text, SAT_DAYS) == [dz.Mention("st_lawrence", frozenset({3}))]


@pytest.mark.parametrize(
    "text",
    [
        "The lack of cold air damming lets the winds reach farther.",
        "This is not a nor'easter.",
        "No clipper is expected.",
    ],
)
def test_a_negated_type_is_not_named(text: str) -> None:
    assert dz.storm_counts(text) == {}
    assert dz.dated_mentions(f"\n.DISCUSSION...\n{text}\n", DAYS) == []


def test_aviation_sections_are_skipped() -> None:
    text = "\n.AVIATION /12Z THROUGH SUNDAY/...\nA clipper brings MVFR Saturday.\n"
    assert dz.dated_mentions(text, DAYS) == []


# --- storms --------------------------------------------------------------------------


def test_wet_days_split_into_storms() -> None:
    assert storms.spans([False, True, True, False, True]) == [(1, 2), (4, 4)]
    assert storms.spans([False] * 5) == []


def test_each_storm_counts_only_mentions_of_its_days() -> None:
    day = date(2026, 1, 8)  # Thursday
    ments = [
        dz.Mention("clipper", frozenset({0})),
        dz.Mention("coastal", frozenset({3})),
        dz.Mention("coastal", frozenset({3, 4})),
    ]
    found = storms.find_storms([mountain(day, [0, 3, 4])], ments, anchor=anchor(day))
    assert [(s.start, s.end, s.storm_type, s.source) for s in found] == [
        (day, day, "clipper", "discussion"),
        (day + timedelta(days=3), day + timedelta(days=4), "coastal", "discussion"),
    ]


def test_undated_mentions_name_the_only_storm() -> None:
    day = date(2026, 1, 8)
    ments = [dz.Mention("clipper", frozenset())]
    found = storms.find_storms([mountain(day, [1])], ments, anchor=anchor(day))
    assert [s.storm_type for s in found] == ["clipper"]
    found = storms.find_storms([mountain(day, [1, 3])], ments, anchor=anchor(day))
    assert [s.storm_type for s in found] == ["none", "none"]


def test_upslope_from_the_tag_when_nothing_is_named() -> None:
    day = date(2026, 1, 8)
    m = mountain(day, [2], tags={2: ["nw_upslope"]})
    found = storms.find_storms([m], [], anchor=anchor(day))
    assert [(s.storm_type, s.source) for s in found] == [("upslope", "tag")]


# --- model track ---------------------------------------------------------------------


def test_normalize_keeps_every_point_and_hour() -> None:
    rows = open_meteo_track.normalize(pressure_fetch(date(2026, 2, 22)))
    assert {r.point for r in rows} == set(open_meteo_track.POINTS)
    assert len(rows) == len(open_meteo_track.POINTS) * 8 * 24
    assert rows[0] == open_meteo_track.PressureRow(
        "benchmark", "gfs_global", "2026-02-21T00:00:00+00:00", rows[0].pressure_hpa
    )


def test_normalize_rejects_a_missing_point() -> None:
    f = pressure_fetch(date(2026, 2, 22))
    one = json.loads(f.body)[0]
    with pytest.raises(open_meteo.NormalizeError):
        open_meteo_track.normalize(Fetched(**{**f.__dict__, "body": json.dumps([one]).encode()}))


# Recorded 2025-26 storms: the report date, the storm's report days, the type the three
# offices' discussions name, and the track GFS pressure gives.
RECORDED = [
    # GYX: "a clipper slides through New England" late Monday; too weak to dip.
    (date(2026, 1, 5), [0], "clipper", "none"),
    # BTV/GYX: Friday's low "crosses to our northwest", "passing well north".
    (date(2026, 1, 8), [1], "st_lawrence", "st_lawrence"),
    # BTV: energy transfers to a secondary low along the New England coast.
    (date(2026, 2, 10), [0, 1], "miller_b", "miller_b"),
    # GYX: "a strong coastal low closer to the coast"; 971 hPa near the benchmark.
    (date(2026, 2, 22), [0, 1], "coastal", "coastal"),
]


@pytest.mark.parametrize(("day", "wet", "storm_type", "track"), RECORDED)
def test_recorded_storms(day: date, wet: list[int], storm_type: str, track: str) -> None:
    found = storms.find_storms(
        [mountain(day, wet)], mentions(day), anchor=anchor(day), pressure=pressure(day)
    )
    assert [(s.storm_type, s.track_model, s.track_disagrees) for s in found] == [
        (storm_type, track, False)
    ]


def test_a_different_model_track_is_flagged() -> None:
    day = date(2026, 2, 22)  # a coastal track named a cutter
    ments = [dz.Mention("st_lawrence", frozenset({0}))]
    (storm,) = storms.find_storms(
        [mountain(day, [0, 1])], ments, anchor=anchor(day), pressure=pressure(day)
    )
    assert (storm.storm_type, storm.track_model, storm.track_disagrees) == (
        "st_lawrence",
        "coastal",
        True,
    )


def test_no_flag_for_processes_clippers_or_no_track() -> None:
    assert not storms.disagrees(["lake_effect"], "coastal")
    assert not storms.disagrees(["clipper"], "st_lawrence")
    assert not storms.disagrees(["coastal"], "none")
    assert not storms.disagrees(["coastal"], None)
    assert not storms.disagrees(["coastal"], "miller_b")  # a Miller B ends as a coastal low
    assert storms.disagrees(["inland_runner"], "coastal")
    # Two lows: the model agrees with either.
    assert not storms.disagrees(["coastal", "st_lawrence"], "st_lawrence")


# 2026-12-14 (a Monday): BTV puts Monday's and Tuesday's rain on a low up the St.
# Lawrence Valley; ALY names Wednesday's coastal low twice.
DEC_14 = {
    "BTV": (
        "\n.KEY MESSAGES...\nKEY MESSAGE 1: Breezy and mild conditions will be the rule over the"
        " next 24-36 hours as low pressure currently located near the ArkLaTex region is progged"
        " to lift northeast today, up along the St Lawrence Valley tonight, and then cross"
        " southeastern Canada well to our north on Tuesday.\n"
    ),
    "ALY": (
        "\n.KEY MESSAGES...\nCold air advection continues through the day Wednesday. If the coastal"
        " low in the Gulf of Maine undergoes rapid cyclogenesis, that would support deeper mixing."
        " Snow is likely due to the developing coastal low.\n"
    ),
}


def test_two_lows_in_one_wet_run_are_listed_in_order() -> None:
    day = date(2026, 12, 14)
    names = [(day + timedelta(days=i)).strftime("%A") for i in range(5)]
    ments = [m for text in DEC_14.values() for m in dz.dated_mentions(text, names)]
    (storm,) = storms.find_storms([mountain(day, [0, 1, 2])], ments, anchor=anchor(day))
    assert storm.storm_type == "coastal"
    assert [(low.storm_type, low.start.day, low.end.day) for low in storm.lows] == [
        ("st_lawrence", 14, 15),
        ("coastal", 16, 16),
    ]


@pytest.mark.parametrize(
    "ments",
    [
        [dz.Mention("coastal", frozenset({1}))],  # one low
        # Two names for the same day are two offices on one low, not two lows.
        [dz.Mention("clipper", frozenset({0})), dz.Mention("coastal", frozenset({0, 1}))],
        # A process is no low; nor is a track on a day outside the storm.
        [dz.Mention("overrunning", frozenset({0})), dz.Mention("coastal", frozenset({1}))],
        [dz.Mention("clipper", frozenset({0})), dz.Mention("coastal", frozenset({4}))],
        # A Miller B already names both lows.
        [dz.Mention("st_lawrence", frozenset({0})), dz.Mention("miller_b", frozenset({1}))],
    ],
)
def test_one_low_lists_none(ments: list[dz.Mention]) -> None:
    day = date(2026, 12, 14)
    (storm,) = storms.find_storms([mountain(day, [0, 1])], ments, anchor=anchor(day))
    assert storm.lows == []


def test_st_lawrence_with_its_period_stays_in_one_sentence() -> None:
    text = "\n.DISCUSSION...\nThe low tracks up the St. Lawrence Valley Friday.\n"
    assert dz.dated_mentions(text, DAYS) == [dz.Mention("st_lawrence", frozenset({1}))]


def test_a_broad_deep_low_takes_the_track_of_the_lower_pressure() -> None:
    # 2026-12-15: every point dips 23-29 hPa below its baseline, about alike, but the
    # low's center passes Massena (992 hPa) while the Gulf of Maine bottoms at 999.
    # Here the two dip the same 28 hPa from different baselines.
    start = datetime(2026, 12, 13, 18, tzinfo=UTC)
    hours = [start + timedelta(hours=h) for h in range(96)]

    def series(base: float, low: float, hour: int) -> list[tuple[datetime, float]]:
        return [
            (t, base - (base - low) * max(0, 1 - abs(h - hour) / 30)) for h, t in enumerate(hours)
        ]

    pressure = {
        "albany": series(1022.0, 998.0, 36),
        "massena": series(1020.0, 992.0, 36),
        "montreal": series(1020.0, 993.0, 37),
        "benchmark": series(1024.0, 1000.0, 35),
        "gulf_of_maine": series(1027.0, 999.0, 39),
    }
    a, b = start + storms.EDGE, start + timedelta(hours=96) - storms.EDGE
    dips = {p: storms.dip(p, s, a, b) for p, s in pressure.items()}
    assert dips["massena"].hpa == dips["gulf_of_maine"].hpa == -28.0  # type: ignore[union-attr]
    assert storms.model_track(pressure, a, b) == "st_lawrence"


def test_no_track_without_pressure() -> None:
    day = date(2026, 2, 22)
    (storm,) = storms.find_storms([mountain(day, [0])], [], anchor=anchor(day))
    assert storm.track_model is None and not storm.track_disagrees


# --- collection ----------------------------------------------------------------------


def test_track_points_are_one_request(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    body = gzip.decompress((STORMS / "2026-02-22-pressure.json.gz").read_bytes())

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        f = open_meteo_track.fetch(client)
    assert len(seen) == 1 and f.http_status == 200
    q = seen[0].url.params
    assert q["hourly"] == "pressure_msl" and q["models"] == "gfs_global"
    assert len(q["latitude"].split(",")) == len(open_meteo_track.POINTS)
    assert datetime.fromisoformat(open_meteo_track.normalize(f)[0].valid_at).tzinfo == UTC


def _is_track(request: httpx.Request) -> bool:
    return bool(request.url.params.get("hourly") == "pressure_msl")


def test_ingest_stores_the_track_points_and_derive_reads_them(tmp_path: Path) -> None:
    from hazelst import derive
    from tests.unit.test_open_meteo_precip import client_with, run_ingest

    body = gzip.decompress((STORMS / "2026-02-22-pressure.json.gz").read_bytes())

    def track(request: httpx.Request) -> httpx.Response | None:
        return httpx.Response(200, content=body) if _is_track(request) else None

    summary, conn = run_ingest(tmp_path, client_with(track))
    assert summary["open_meteo_track"]["status"] == "ok"
    expected = len(open_meteo_track.POINTS) * 8 * 24
    assert summary["open_meteo_track"]["forecast_pressure"] == expected
    run_id = conn.execute("SELECT id FROM run WHERE kind = 'ingest-forecast'").fetchone()[0]
    inputs = derive.load_inputs(conn, run_id, datetime.now(UTC))
    assert len(inputs.pressure) == expected
    assert set(derive.pressure_series(inputs.pressure)) == set(open_meteo_track.POINTS)


def test_a_failed_track_fetch_never_fails_the_ingest(tmp_path: Path) -> None:
    from tests.unit.test_open_meteo_precip import client_with, run_ingest

    def down(request: httpx.Request) -> httpx.Response | None:
        return httpx.Response(503) if _is_track(request) else None

    summary, conn = run_ingest(tmp_path, client_with(down))
    assert summary["open_meteo_track"] == {
        "status": "failed",
        "ms": summary["open_meteo_track"]["ms"],
        "forecast_pressure": 0,
        "error": "HTTP 503",
    }
    assert conn.execute("SELECT status FROM run").fetchone()[0] == "ok"
    (status,) = conn.execute(
        "SELECT http_status FROM fetch WHERE source = 'open_meteo_track'"
    ).fetchone()
    assert status == 503
