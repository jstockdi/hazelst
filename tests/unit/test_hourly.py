"""The hour-by-hour sheet's 48 hours (J53, hourly.py)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta

from hazelst import hourly, tags
from hazelst.models import Forecast, ForecastDay, HourForecast, MountainForecast
from hazelst.render.page import shown_snow
from hazelst.sources.nws import GridRow
from hazelst.sources.open_meteo import HourlyRow

DAY = date(2026, 1, 10)
ANCHOR = datetime(2026, 1, 10, 11, tzinfo=UTC)  # 6 AM EST
ISSUED = datetime(2026, 1, 10, 12, 40, tzinfo=UTC)  # 7:40 AM; the sheet starts at 8 AM
USED = ["gfs_global", "ecmwf_ifs025", "gem_global"]
NBM, GFS = "ncep_nbm_conus", "gfs_global"
DRY = {"snowfall_in": 0.0, "precip_in": 0.0, "temp_f": 20.0, "gust_mph": 20.0, "wd10": 300.0}


def at(hour: int) -> datetime:
    """Hour `hour` after the anchor (hour 0 is 6 AM on DAY)."""
    return ANCHOR + timedelta(hours=hour)


def rows(
    model: str,
    changes: Mapping[int, Mapping[str, float | None]] | None = None,
    hours: range = range(120),
    **values: float | None,
) -> list[HourlyRow]:
    """One model's summit hours from the anchor: `DRY`, then `values`, then `changes`."""
    out = []
    for h in hours:
        v: dict[str, float | None] = {**DRY, **values, **(changes or {}).get(h, {})}
        out.append(
            HourlyRow(
                mountain="killington",
                model=model,
                elevation="summit",
                issued_at=None,
                valid_at=at(h).isoformat(),
                lead_h=None,
                snowfall_in=v["snowfall_in"],
                precip_in=v["precip_in"],
                temp_f=v["temp_f"],
                gust_mph=v["gust_mph"],
                freezing_level_ft=None,
                snow_depth_in=None,
                t850_f=v.get("t850_f", 10.0),
                rh850=None,
                ws850_mph=None,
                wd850=None,
                wd10=v["wd10"],
            )
        )
    return out


def day(index: int, snow_in: float) -> ForecastDay:
    d = DAY + timedelta(days=index)
    return ForecastDay(
        date=d,
        label=f"{d:%a} {d.day:02d}",
        snow_in=snow_in,
        precip_in=0.0,
        precip_type="snow" if snow_in else "dry",
        hi_f=None,
        lo_f=None,
        gust_mph=None,
        freezing_level_ft=None,
        tags=[],
    )


def forecast(*snow: float, day1_method: str | None = None) -> Forecast:
    snow = snow + (0.0,) * (5 - len(snow))
    return Forecast(
        date=DAY,
        anchor=ANCHOR,
        as_of=ISSUED,
        ingest_run_id=None,
        models=[],
        used_models=USED,
        storm_words={},
        mountains=[
            MountainForecast(
                key="killington",
                windows={},
                days=[day(i, s) for i, s in enumerate(snow)],
                storm_type="none",
                day1_method=day1_method,
            )
        ],
    )


def build(
    f: Forecast, hourly_rows: list[HourlyRow], nws: list[GridRow] | None = None
) -> list[HourForecast]:
    return hourly.build(f, hourly_rows, nws or [], issued=ISSUED)["killington"]


def allocated(f: Forecast, hourly_rows: list[HourlyRow]) -> dict[datetime, float]:
    """The snow each hour of the four day cells holds."""
    table = {(r.model, datetime.fromisoformat(r.valid_at)): r for r in hourly_rows}
    known: dict[datetime, hourly.ModelHour] = {}

    def hour(t: datetime) -> hourly.ModelHour:
        return known.setdefault(t, hourly.model_hour(table, [], t))

    return hourly.snow_by_hour(f.mountains[0], table, hour, anchor=ANCHOR, used=USED)


# --- hours ---------------------------------------------------------------------------


def test_48_hours_from_the_first_whole_hour_after_issue() -> None:
    hours = build(forecast(), rows(NBM) + rows(GFS))
    assert len(hours) == 48
    assert hours[0].at == at(2) and hours[-1].at == at(49)
    assert hourly.first_hour(ISSUED) == at(2)
    assert hourly.first_hour(at(2)) == at(2)


def test_no_rows_no_hours() -> None:
    assert hourly.build(forecast(), [], [], issued=ISSUED) == {}
    assert hourly.build(forecast(), rows("ecmwf_ifs025"), [], issued=ISSUED) == {}


def test_nbm_first_then_gfs_per_hour_and_value() -> None:
    nbm = rows(NBM, {2: {"temp_f": None, "wd10": None}, 3: {"gust_mph": None}}, temp_f=30.4)
    nbm = [r for r in nbm if r.valid_at != at(4).isoformat()]  # no NBM row at all
    gfs = rows(GFS, temp_f=10.0, gust_mph=55.0, wd10=90.0)
    first, second, third, fourth = build(forecast(), nbm + gfs)[:4]
    assert (first.temp_f, first.gust_mph, first.wind_from) == (10, 20, 90)
    assert (second.temp_f, second.gust_mph, second.wind_from) == (30, 55, 300)
    assert (third.temp_f, third.gust_mph, third.wind_from) == (10, 55, 90)
    assert (fourth.temp_f, fourth.gust_mph, fourth.wind_from) == (30, 20, 300)


def test_rows_without_direction_have_none() -> None:
    hours = build(forecast(), rows(GFS, wd10=None))
    assert {h.wind_from for h in hours} == {None}


# --- snow ----------------------------------------------------------------------------


def test_snow_adds_up_to_each_day_cell() -> None:
    # NBM's snow falls 8 AM - 1 PM on day 1 and overnight into day 2.
    shape = {h: {"snowfall_in": 0.2 + 0.1 * (h % 3), "precip_in": 0.02} for h in range(2, 8)}
    shape |= {h: {"snowfall_in": 0.05, "precip_in": 0.005} for h in range(30, 41)}
    f = forecast(3.4, 0.64, 0.0, 12.6)
    snow = allocated(f, rows(NBM, shape) + rows(GFS))
    for index, cell in enumerate(f.mountains[0].days[:4]):
        total = sum(snow[at(24 * index + i)] for i in range(24))
        assert round(total, 2) == shown_snow(cell.snow_in)  # 3, .6, 0, 13
    day1 = [snow[at(h)] for h in range(24)]
    assert day1[2:8] == [0.67, 0.33, 0.5, 0.67, 0.33, 0.5]  # 3″ in NBM's 4 : 2 : 3 shape
    assert day1[:2] == [0.0, 0.0] and sum(day1[8:]) == 0


def test_the_sheet_shows_the_day_cells_snow() -> None:
    shape = {h: {"snowfall_in": 0.3, "precip_in": 0.03} for h in range(3, 9)}
    hours = build(forecast(1.2), rows(NBM, shape) + rows(GFS))
    snow = [h for h in hours if h.precip == "snow"]
    assert [h.at for h in snow] == [at(h) for h in range(3, 9)]
    assert round(sum(h.amount_in for h in snow), 2) == 1.0  # 1.2 shows as 1″
    assert {h.amount_in for h in snow} == {0.17, 0.16}


def test_snow_goes_to_nbms_snow_hours() -> None:
    # NBM snows at 8 and 9 AM; at 10 AM its snow is under 5x the liquid, so the hour is rain.
    shape = {
        2: {"snowfall_in": 0.2, "precip_in": 0.02},
        3: {"snowfall_in": 0.2, "precip_in": 0.02},
        4: {"snowfall_in": 0.2, "precip_in": 0.1, "temp_f": 36.0},
    }
    hours = build(forecast(0.8), rows(NBM, shape) + rows(GFS))
    assert [(h.precip, h.amount_in) for h in hours[:3]] == [
        ("snow", 0.4),
        ("snow", 0.4),
        ("rain", 0.1),
    ]


def test_without_nbm_snow_the_cells_models_shape_it() -> None:
    gfs = rows(GFS, {10: {"snowfall_in": 0.3}, 11: {"snowfall_in": 0.1}})
    ecmwf = rows("ecmwf_ifs025", {10: {"snowfall_in": 0.1}, 11: {"snowfall_in": 0.3}})
    hrrr = rows("ncep_hrrr_conus", {12: {"snowfall_in": 0.4}})
    snow = allocated(forecast(0.6), rows(NBM) + gfs + ecmwf + hrrr)
    assert (snow[at(10)], snow[at(11)], snow[at(12)]) == (0.3, 0.3, 0.0)
    # On day 1 under the six-model average, the finer models it averages count too.
    snow = allocated(forecast(0.6, day1_method="six_mean"), rows(NBM) + gfs + ecmwf + hrrr)
    assert (snow[at(10)], snow[at(11)], snow[at(12)]) == (0.2, 0.2, 0.2)


def test_without_any_snow_shape_the_cell_spreads_evenly() -> None:
    snow = allocated(forecast(0.5), rows(NBM) + rows(GFS))
    assert sorted({snow[at(h)] for h in range(24)}) == [0.02, 0.03]
    assert round(sum(snow[at(h)] for h in range(24)), 2) == 0.5


def test_past_the_last_day_cell_nbm_snow_is_kept() -> None:
    f = forecast()
    f = f.model_copy(update={"mountains": [f.mountains[0].model_copy(update={"days": []})]})
    hours = build(f, rows(NBM, {5: {"snowfall_in": 0.33, "precip_in": 0.03}}) + rows(GFS))
    assert [(h.at, h.precip, h.amount_in) for h in hours if h.precip != "dry"] == [
        (at(5), "snow", 0.33)
    ]


def test_spread_sums_exactly() -> None:
    assert hourly.spread(1.0, [1, 1, 1]) == [0.34, 0.33, 0.33]
    assert hourly.spread(0.0, [1, 1]) == [0.0, 0.0]
    assert hourly.spread(0.3, [0, 0]) == [0.0, 0.0]
    assert round(sum(hourly.spread(13.0, [0.1, 0.7, 0.13, 0.07])), 2) == 13.0


# --- ice, rain, dry ----------------------------------------------------------------------


def test_ice_is_the_nws_grid_prorated_into_the_hour() -> None:
    # Freezing rain 8-10 AM: 31 F at the summit under a warm layer.
    wet = {"precip_in": 0.05, "temp_f": 31.0, "t850_f": 36.0}
    nbm = rows(NBM, {2: wet, 3: wet, 4: wet})
    grid = [
        GridRow("killington", "iceAccumulation", at(1).isoformat(), 2, 1.524, "mm"),  # .03″/h
        GridRow("killington", "iceAccumulation", at(3).isoformat(), 6, 0.0, "mm"),
    ]
    hours = build(forecast(), nbm + rows(GFS), grid)
    assert [(h.precip, h.amount_in) for h in hours[:3]] == [
        ("ice", 0.03),  # 7-8 AM and 8-9 AM, inside the first interval
        ("ice", 0.03),
        ("ice", 0.05),  # 9-10 AM: NWS has none, so the liquid
    ]


def test_nws_ice_alone_makes_an_ice_hour() -> None:
    grid = [GridRow("killington", "iceAccumulation", at(1).isoformat(), 1, 0.508, "mm")]
    first = build(forecast(), rows(NBM) + rows(GFS), grid)[0]
    assert (first.precip, first.amount_in) == ("ice", 0.02)


def test_rain_is_the_liquid_and_light_hours_are_dry() -> None:
    nbm = rows(
        NBM,
        {
            2: {"precip_in": 0.04, "temp_f": 38.0},
            3: {"precip_in": 0.004, "temp_f": 38.0},
            4: {"precip_in": 0.02, "snowfall_in": 0.01, "temp_f": 33.0},  # mix shows as rain
        },
    )
    hours = build(forecast(), nbm + rows(GFS))
    assert [(h.precip, h.amount_in) for h in hours[:4]] == [
        ("rain", 0.04),
        ("dry", 0.0),
        ("rain", 0.02),
        ("dry", 0.0),
    ]


def test_hour_precip_uses_the_day_rules() -> None:
    def kind(snow: float, ice: float | None = None, **h: float) -> str:
        return tags.hour_precip(tags.Hour(**h), snow_in=snow, ice_in=ice)

    assert kind(0.0, precip_in=0.005, temp_f=20) == "dry"
    assert kind(0.004, precip_in=0.0, temp_f=20) == "dry"
    assert kind(0.1, precip_in=0.0, temp_f=20) == "snow"
    assert kind(0.1, precip_in=0.02, temp_f=36) == "snow"  # 5x the liquid or more
    assert kind(0.05, precip_in=0.02, temp_f=36) == "rain"
    assert kind(0.0, precip_in=0.02, temp_f=31, t850_f=35) == "ice"
    assert kind(0.0, 0.01, precip_in=0.0, temp_f=20) == "ice"
    assert kind(0.0, precip_in=0.02, temp_f=33, t850_f=20) == "mix"
