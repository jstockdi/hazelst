"""The outlook's charts and day maps, and the contour they draw."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from hazelst import contour
from hazelst.models import FlowDay, FlowMark, Outlook, OutlookDay, ReportPayload
from hazelst.outlook import VERMONT
from hazelst.render import outlook as view
from hazelst.render import page
from tests.pages import recorded_narrative, recorded_payload

START = date(2026, 11, 30)


def days(count: int = 10) -> list[OutlookDay]:
    return [
        OutlookDay(
            date=START + timedelta(days=i),
            share=0.2 if i else 0.0,
            light=0.1 if i else 0.0,
            rain=0.15 if i else 0.0,
            ice=0.05 if i else 0.0,
            high=(20, 28, 35),
        )
        for i in range(count)
    ]


def flow(day: date, marks: list[FlowMark] | None = None) -> FlowDay:
    ring = [(-195.0, 5.0), (-25.0, 5.0), (-25.0, 45.0), (-195.0, 45.0)]
    return FlowDay(date=day, mild=[ring], marks=marks or [], wind_from=250)


def payload(outlook: Outlook | None, maps: list[FlowDay]) -> ReportPayload:
    return recorded_payload().model_copy(update={"outlook": outlook, "flow": maps})


def outlook(d: list[OutlookDay]) -> Outlook:
    return Outlook(
        start=START, end=START + timedelta(days=9), indices={"pna": 0.68, "nao": -0.8}, days=d
    )


# --- contour ---------------------------------------------------------------------------


def test_a_contour_crosses_between_the_nodes() -> None:
    (ring,) = contour.rings([[0, 0, 0], [0, 0, 0], [10, 10, 10], [10, 10, 10]], 5, steps=1)
    assert sorted(ring) == [(0, 1.5), (0, 3), (2, 1.5), (2, 3)]  # the edge's straight runs: corners


def test_a_hole_is_its_own_ring() -> None:
    grid = [[10.0] * 7 for _ in range(7)]
    grid[3][3] = 0
    assert len(contour.rings(grid, 5, steps=1)) == 2
    assert contour.rings([[0.0] * 4] * 4, 5, steps=2) == []


def test_sample_passes_through_the_nodes() -> None:
    grid = [[1, 2, 4], [3, 5, 9], [2, 2, 2]]
    assert contour.sample(grid, 1, 1) == 5
    assert contour.sample(grid, 9, 9) == 2  # outside: the nearest edge


# --- the view --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lat", "lon", "at"),
    [
        (44, -72.7, (130.77, 51.06)),
        (60, -120, (60.83, 17.73)),
        (30, -150, (-15.03, 59.86)),
        (50, -60, (143.53, 29.57)),
    ],
)
def test_the_projection_is_the_base_maps(lat: float, lon: float, at: tuple[float, float]) -> None:
    """d3's own values for the `mini` projection in scripts/pattern_maps/build.mjs."""
    assert view.project(lat, lon) == pytest.approx(at, abs=0.06)


def test_bars_and_tiles_follow_the_shares() -> None:
    d = days()
    got = view.view(payload(outlook(d), [flow(x.date) for x in d]))
    assert got is not None and got.chances is not None and got.highs is not None
    column = got.chances.columns[1]
    assert (column.snow_pct, column.wet_pct) == (30, 20)
    assert (column.big, column.light, column.rain, column.ice) == (30, 15, 22.5, 7.5)
    assert got.tiles[0].kinds == []  # dry
    assert got.tiles[1].kinds == [("snow", 30), ("rain", 15)]  # at most two
    assert got.tiles[1].map.flow == "West"
    assert [(g.name, g.value, g.says) for g in got.gauges] == [
        ("PNA", "+0.7", "Positive: clippers favored"),
        ("NAO", "−0.8", "Negative: coastal storms favored"),  # noqa: RUF001
    ]


def test_a_mark_keeps_clear_of_vermont_and_the_edge() -> None:
    home = view.project(*VERMONT)
    marks = [
        FlowMark(kind="H", lat=45, lon=-70),
        FlowMark(kind="L", lat=70, lon=-180),  # off the map
    ]
    ((kind, x, y),) = view.day_map(flow(START, marks)).marks
    assert kind == "H"
    assert ((x - home[0]) ** 2 + (y - home[1]) ** 2) ** 0.5 == pytest.approx(17, abs=0.2)


def test_the_page_draws_the_section_after_the_sentences() -> None:
    d = days()
    n = recorded_narrative()
    n = n.model_copy(update={"body_md": n.body_md + "\n## Looking ahead\n\nQuiet at first.\n"})
    html = page.render_report(payload(outlook(d), [flow(x.date) for x in d]), n)
    assert html.index('<h2 id="ahead">Looking ahead</h2>') < html.index('<div class="ahead">')
    assert html.count('<figure class="day">') == 10
    assert html.count('<symbol id="b-mini"') == 1
    assert 'href="/patterns">How to read these patterns' in html


def test_a_payload_from_before_the_charts_shows_the_sentences_only() -> None:
    old = [OutlookDay(date=START, share=0.1)]
    for p in (payload(None, []), payload(outlook(old), [])):
        assert view.view(p) is None
        assert 'class="ahead"' not in page.render_report(p, recorded_narrative())


def test_charts_without_maps_when_the_flow_is_missing() -> None:
    html = page.render_report(payload(outlook(days()), []), recorded_narrative())
    assert "Chance of snow, rain or ice" in html and "The flow each day" not in html
