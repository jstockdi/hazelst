"""Pydantic models for the forecast numbers (forecast-method.md, "JSON shape")."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator

WindowKey = Literal["1d", "3d", "5d"]
Confidence = Literal["high", "medium", "low"]
PrecipType = Literal["snow", "ice", "rain", "mix", "dry"]
Elevation = Literal["summit", "base"]
# The summit sky through the lift day (derive.day_sky): sun, a mix of sun and clouds, or gray.
Sky = Literal["sunny", "partly_sunny", "cloudy"]
# J54: the tracks (how the low moves), then the processes, then `upslope` (the tag).
StormType = Literal[
    "clipper",
    "coastal",
    "miller_b",
    "st_lawrence",
    "inland_runner",
    "overrunning",
    "lake_effect",
    "ice_storm",
    "upslope",
    "none",
]
TrackType = Literal["clipper", "coastal", "miller_b", "st_lawrence", "inland_runner", "none"]
OpenState = Literal["open", "closed", "unknown"]


# Validation context for reading stored payloads: fields a newer release added
# are dropped instead of rejected, so a rolled-back image still renders them.
READ_STORED = {"ignore_unknown_fields": True}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_unknown_when_reading(cls, data: Any, info: ValidationInfo) -> Any:
        if isinstance(data, dict) and (info.context or {}).get("ignore_unknown_fields"):
            return {k: v for k, v in data.items() if k in cls.model_fields}
        return data


class ForecastWindow(_Model):
    """New snow expected from 6 AM over 24 / 72 / 120 h, summit elevation."""

    snow_in: float
    range: tuple[float, float]
    confidence: Confidence
    by_model: dict[str, float | None]
    base_snow_in: float
    nws_in: float | None
    nws_ice_in: float | None
    nws_disagrees: bool
    # The `corrected` method's value, set only where `method_gate` chose it (method.py).
    corrected_in: float | None = None
    # The model mean, set when the headline comes from `resort_ratio` (ratio.py gate).
    raw_mean_in: float | None = None


class ForecastDay(_Model):
    """One 6 AM -> 6 AM day at one mountain (summit unless named)."""

    date: date
    label: str
    snow_in: float
    precip_in: float
    precip_type: PrecipType
    hi_f: int | None
    lo_f: int | None
    gust_mph: int | None
    freezing_level_ft: int | None
    tags: list[str]
    # The same day at the base, and the elevations with freezing rain (tags.day_precip).
    # None / empty on payloads stored before J33.
    base_precip_type: PrecipType | None = None
    freezing_rain_at: list[Elevation] = []
    # Each model's summit snowfall for the day as Open-Meteo reports it (global
    # and finer models, before any ratio), where the run covers >= 23 hours of
    # the day; the page's model drawer (J35). Day 1's is each model times its ratio
    # where `day1_method` is set (J45). Empty on payloads stored before J35.
    by_model: dict[str, float] = {}
    # The min-max of the models behind `snow_in` (same method, same models), for the
    # page's in-cell range; day 1's is the 1d window's. None on payloads stored before J38.
    range: tuple[float, float] | None = None
    # The summit sky from 9 AM to 4 PM (derive.day_sky); None on payloads stored
    # before it, or when no model gave a weather code for those hours.
    sky: Sky | None = None


ForecastMethod = Literal["raw_mean", "resort_ratio"]


class MountainForecast(_Model):
    key: str
    windows: dict[WindowKey, ForecastWindow]
    days: list[ForecastDay]
    storm_type: StormType
    # The method behind snow_in, range, by_model, and the days' snow (`method_gate`, method.py).
    method: ForecastMethod = "raw_mean"
    # The candidate behind day 1 and the 1d window (fine.py), when chosen and available;
    # days 2-5 stay on `method`.
    day1_method: str | None = None


class StormLow(_Model):
    """One low of a storm that has more than one: its track type and the storm days the
    forecasters' discussions give it."""

    storm_type: StormType
    start: date
    end: date


class Storm(_Model):
    """One storm: a run of wet report days and its type (storms.py, J54).

    `storm_type` is the type the forecasters' discussions name most for these days
    (`source` "discussion"), else `upslope` from the tag (`source` "tag"), else `none`.
    `track_model` is where GFS sea-level pressure puts the low (None without pressure
    rows); `track_disagrees` when both are tracks and differ. `lows` lists the lows in
    order when the discussions name different tracks on later days, else it is empty.
    """

    start: date
    end: date
    storm_type: StormType
    source: Literal["discussion", "tag"] | None = None
    track_model: TrackType | None = None
    track_disagrees: bool = False
    lows: list[StormLow] = []


class OutlookDay(_Model):
    """One outlook day: the shares of ensemble members (0-1) by what they bring at any
    mountain. A member counts once: 3″+ of snow, a lighter snow, rain, or ice. The last
    four are None on payloads and rows stored before they were kept."""

    date: date
    share: float  # 3″ or more
    light: float | None = None  # 1″ to under 3″
    rain: float | None = None
    ice: float | None = None
    high: tuple[int, int, int] | None = None  # mean summit high, °F: 10th, 50th, 90th percentile


class Outlook(_Model):
    """The "Looking ahead" inputs for days 5-14 (outlook.py, J55). Pattern only: no
    amounts. `storm_days` and `temp` are what a later score checks."""

    start: date  # day 5
    end: date  # day 14
    temp: Literal["above", "near", "below", "ec"] | None = None  # CPC 8-14, most mountains
    temp_prob: float | None = None
    precip: Literal["above", "near", "below", "ec"] | None = None
    precip_prob: float | None = None
    cpc_from: date | None = None
    cpc_to: date | None = None
    indices: dict[str, float] = {}  # ao / nao / pna: GEFS mean over days 8-14
    favors: StormType | None = None  # the storm type the pattern favors
    days: list[OutlookDay] = []  # days 5-14
    storm_days: list[date] = []  # days whose share reaches outlook.SIGNAL_SHARE


class FlowMark(_Model):
    """A surface low or high on a day's flow map."""

    kind: Literal["L", "H"]
    lat: float
    lon: float


class FlowDay(_Model):
    """One outlook day's expected flow over North America (outlook.flow): the ensemble
    mean at 18Z. For the page's maps only; the digest leaves it out."""

    date: date
    mild: list[list[tuple[float, float]]]  # (lon, lat) rings around the jet's mild side
    marks: list[FlowMark] = []
    wind_from: int  # degrees: the 500 hPa wind over Vermont


class ModelRun(_Model):
    """A model's run as used by one derive: its age at `as_of` and whether it was used."""

    model: str
    issued_at: datetime | None
    age_h: float | None
    stale: bool


class Forecast(_Model):
    """Everything `derive` produces for one report date."""

    date: date
    anchor: datetime
    as_of: datetime
    ingest_run_id: int | None
    models: list[ModelRun]
    used_models: list[str]
    storm_words: dict[str, list[str]]
    mountains: list[MountainForecast]
    storms: list[Storm] = []  # J54; empty on forecasts derived before it

    def mountain(self, key: str) -> MountainForecast:
        for m in self.mountains:
            if m.key == key:
                return m
        raise KeyError(key)


# --- report payload (stored in report.payload, served at /api/report/<date>.json) ---------

# Every report row is a checked narrative (J33). Rows written before J33 may say
# `numbers_only`; they are kept for history and never shown.
ReportStatus = Literal["published"]


class BestBet(_Model):
    mountain: str
    day: str
    why: str


class ContextReport(_Model):
    """A snow value for a mountain-day that the resort did not report (decisions row 24).

    NOHRSC at the mountain's pixel, or a PNS / LSR / GHCN report within 20 mi.
    Shown and stored beside the resort's number, never in place of it.
    """

    source: str  # nohrsc | pns | lsr | ghcn
    place: str
    snow_in: float
    elev_ft: int | None = None  # report elevation; NOHRSC: the pixel center's
    distance_mi: float | None = None  # from the mountain's point; None for NOHRSC
    hours: int | None = None  # 24, or None for an unknown span (LSR, storm total)
    ending_at: str | None = None  # UTC ISO time the report's span ends


class AccumulationDay(_Model):
    """One 6 AM -> 6 AM day: the resort-reported value, and the other sources beside it."""

    date: date
    snow_in: float | None = None  # resort-reported; None = no report
    source: str | None = None  # resort | resort_llm | snocountry
    context: list[ContextReport] = []


class Accumulation(_Model):
    """Snow that has fallen, as the resort reports it, chosen by `verify.accumulation`.

    `last7_in` holds the resort-reported value for each of the 7 days before
    the report date (6 AM to 6 AM, oldest first; None = no report); `days`
    holds the same values with the non-resort context for each day. `source`
    is where the season total and base came from, and `sources` every
    resort-reported source used.
    """

    source: str
    last7_in: list[float | None]
    season_in: float | None = None
    base_in: float | None = None
    sources: list[str] = []
    days: list[AccumulationDay] = []

    @property
    def has_resort_data(self) -> bool:
        """True when the resort reported anything: a season total, base, or a day's snow."""
        return (
            self.season_in is not None
            or self.base_in is not None
            or any(v is not None for v in self.last7_in)
        )


class VerificationSummary(_Model):
    """Result counts for the model mean's 1d forecast, per edition, for one date."""

    for_date: date
    editions: dict[str, dict[str, int]]  # edition -> {HIT | MISS | NO_OBS: count}


HourPrecip = Literal["snow", "ice", "rain", "dry"]


class HourForecast(_Model):
    """One summit hour of the page's hour-by-hour sheet (J53, forecast-method.md).

    NBM's value, GFS's where NBM has none. `amount_in` is the accumulation for snow
    (the day cell's amount spread by NBM's hourly shape) and ice (NWS ice accretion),
    the liquid for rain, and 0 when dry.
    """

    at: datetime  # valid time; precipitation is the hour ending then
    temp_f: int | None
    gust_mph: int | None
    wind_from: int | None  # degrees; None from ingests before J53
    precip: HourPrecip
    amount_in: float


class MountainReport(_Model):
    key: str
    name: str
    state: str
    summit_ft: int
    base_ft: int
    season_open: date | None
    is_open: bool  # not known closed on the report date
    open_state: OpenState = "unknown"  # from the resort's own trail counts (open_state.py)
    trails_open: int | None = None  # its newest trail count
    forecast: MountainForecast
    accumulation: Accumulation | None = None
    alerts: list[str] = []
    powder_score: int | None = None
    # The next 48 hours from the first whole hour after `issued` (J53); empty before J53.
    hourly: list[HourForecast] = []


class Narrative(_Model):
    """The written report: front matter plus markdown sections (narrative.md)."""

    headline: str
    best_bet: BestBet | None = None
    body_md: str = ""


class ReportPayload(_Model):
    """The page JSON for one date and edition."""

    date: date
    issued: datetime
    edition: str | None = None  # 0700 | 0815 | 1440
    # Always "published"; kept so an image from before J33 can still read new rows.
    status: ReportStatus = "published"
    anchor: datetime
    days: list[str]  # day labels, 6 AM -> 6 AM, "Wed 25"
    past_days: list[str]  # the 7 days before the anchor, oldest first
    models: list[ModelRun]
    used_models: list[str]
    discussions: dict[str, str] = {}  # office -> summary text
    storm_words: dict[str, list[str]] = {}
    storms: list[Storm] = []  # J54: each storm's days and type; empty before J54
    outlook: Outlook | None = None  # J55: days 5-14; None before J55 or with no inputs
    flow: list[FlowDay] = []  # the outlook days' maps; empty before they were kept
    sources_unavailable: list[str] = []
    notes: list[str] = []  # edition notes, e.g. published without ECMWF 06Z (JSON only, J35)
    verification: VerificationSummary | None = None  # the newest verified date before this one
    mountains: list[MountainReport]

    def mountain(self, key: str) -> MountainReport:
        for m in self.mountains:
            if m.key == key:
                return m
        raise KeyError(key)
