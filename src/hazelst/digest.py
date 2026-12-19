"""DB -> `ReportDigest`: the only input `report-write` sees (technical-design §5).

The digest carries the derived numbers (windows, days with `precip_type` and
tags), the NWS discussions (Key Messages + Discussion only), active alerts,
and yesterday's verification. `report_check` checks a draft against the same
digest, so every claim the draft makes is traceable to it.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from hazelst.models import (
    Accumulation,
    Elevation,
    OpenState,
    Outlook,
    PrecipType,
    ReportPayload,
    Sky,
    StormLow,
    StormType,
    TrackType,
)
from hazelst.open_state import closed_on

WindowKey = Literal["1d", "3d", "5d"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DigestWindow(_Model):
    snow_in: float
    lo_in: float
    hi_in: float
    confidence: Literal["high", "medium", "low"]
    by_model: dict[str, float | None] = Field(default_factory=dict)
    base_snow_in: float | None = None
    nws_in: float | None = None
    nws_ice_in: float | None = None
    nws_disagrees: bool = False


# Day tags the digest carries. The precip tags (`mixing_base`, `rain_summit`,
# `freezing_rain`) are not passed on: `precip_type`, `base_precip_type`, and
# `freezing_rain_at` state the same facts per elevation, so the writer never sees a
# tag that disagrees with a type.
DIGEST_TAGS = ("nw_upslope", "wind_hold_watch", "wind_hold_likely")


class DigestDay(_Model):
    """One mountain-day. `precip_type` is at the summit, `base_precip_type` at the base;
    `freezing_rain_at` lists the elevations where freezing rain falls that day."""

    date: dt.date
    snow_in: float
    precip_in: float
    precip_type: PrecipType
    base_precip_type: PrecipType
    freezing_rain_at: list[Elevation] = Field(default_factory=list)
    hi_f: float | None = None
    lo_f: float | None = None
    gust_mph: float | None = None
    freezing_level_ft: float | None = None
    # The summit sky from 9 AM to 4 PM; None when it is not known.
    sky: Sky | None = None
    tags: list[str] = Field(default_factory=list)

    def type_at(self, elevation: Elevation) -> PrecipType:
        return self.precip_type if elevation == "summit" else self.base_precip_type


class DigestAlert(_Model):
    event: str
    headline: str | None = None
    onset: str | None = None
    expires: str | None = None


class DigestContext(_Model):
    """A non-resort snow value for one past day: never the mountain's own snowfall."""

    date: dt.date
    source: str  # nohrsc | pns | lsr | ghcn
    place: str
    snow_in: float
    elev_ft: int | None = None
    distance_mi: float | None = None


class DigestAccumulation(_Model):
    """Resort-reported snow (`last7_in`: None = no report), and, apart from it, the
    other sources for the same days (`not_resort_reported`, at most NOHRSC plus the
    three highest point reports per day)."""

    source: str
    last7_in: list[float | None] = Field(default_factory=list)
    season_in: float | None = None
    base_in: float | None = None
    not_resort_reported: list[DigestContext] = Field(default_factory=list)


class DigestMountain(_Model):
    key: str
    name: str
    state: str
    summit_ft: int
    base_ft: int
    season_open: dt.date | None = None
    open_state: OpenState = "unknown"  # from the resort's own trail counts
    trails_open: int | None = None
    favored_by: list[str] = Field(default_factory=list)
    windows: dict[WindowKey, DigestWindow]
    forecast_method: Literal["raw_mean", "resort_ratio"] = "raw_mean"
    day1_method: str | None = None  # the candidate behind day 1, when one is used
    days: list[DigestDay]
    storm_type: StormType | None = None
    alerts: list[DigestAlert] = Field(default_factory=list)
    accumulation: DigestAccumulation | None = None

    def day(self, when: dt.date) -> DigestDay | None:
        return next((d for d in self.days if d.date == when), None)

    def closed_on(self, when: dt.date, report_date: dt.date) -> bool:
        """Known closed on `when` (an unknown open state is not closed)."""
        return closed_on(self.open_state, self.season_open, when, report_date)


class DigestDiscussion(_Model):
    office: str  # BTV | ALY | GYX | WPC
    kind: str = "AFD"  # AFD | WPC
    issued_at: str | None = None
    text: str  # summary sections, whitespace-normalized
    storm_words: list[str] = Field(default_factory=list)  # sources.discussions.STORM_WORDS keys


class DigestStorm(_Model):
    """One storm (storms.py, J54): its days and the type the discussions name for them.
    `track_model` is where model pressure puts the low; `track_disagrees` flags a
    different track from the named one. `lows`, when not empty, are its lows in order."""

    start: dt.date
    end: dt.date
    storm_type: StormType
    track_model: TrackType | None = None
    track_disagrees: bool = False
    lows: list[StormLow] = Field(default_factory=list)


class DigestVerification(_Model):
    mountain: str
    window: str
    forecast_in: float | None
    observed_in: float | None
    result: str  # HIT | MISS | NO_OBS


class ReportDigest(_Model):
    date: dt.date
    edition: Literal["0700", "0815", "1440"] = "0700"
    issued: str
    days: list[dt.date]
    mountains: list[DigestMountain]
    discussions: list[DigestDiscussion] = Field(default_factory=list)
    storms: list[DigestStorm] = Field(default_factory=list)
    outlook: Outlook | None = None  # J55: days 5-14, pattern only
    stale_models: list[str] = Field(default_factory=list)
    verification: list[DigestVerification] = Field(default_factory=list)

    def mountain(self, key: str) -> DigestMountain | None:
        return next((m for m in self.mountains if m.key == key), None)


# --- build ------------------------------------------------------------------------

CONTEXT_PER_DAY = 3  # point reports per day in the digest, highest elevation first


def digest_accumulation(acc: Accumulation) -> DigestAccumulation:
    """The page's accumulation for the writer, with each day's context kept apart."""
    context: list[DigestContext] = []
    for day in acc.days:
        grid = [c for c in day.context if c.source == "nohrsc"]
        points = sorted(
            (c for c in day.context if c.source != "nohrsc"),
            key=lambda c: (c.elev_ft is None, -(c.elev_ft or 0), c.distance_mi or 0),
        )[:CONTEXT_PER_DAY]
        context += [
            DigestContext(
                date=day.date,
                source=c.source,
                place=c.place,
                snow_in=c.snow_in,
                elev_ft=c.elev_ft,
                distance_mi=c.distance_mi,
            )
            for c in (*grid, *points)
        ]
    return DigestAccumulation(
        source=acc.source,
        last7_in=list(acc.last7_in),
        season_in=acc.season_in,
        base_in=acc.base_in,
        not_resort_reported=context,
    )


def _required(value: PrecipType | None, mountain: str, day: dt.date) -> PrecipType:
    if value is None:
        raise ValueError(f"{mountain} {day}: payload has no base_precip_type (derived before J33)")
    return value


def from_payload(
    payload: ReportPayload, verification: Sequence[DigestVerification] = ()
) -> ReportDigest:
    """The digest for one edition, from the page JSON the job already built."""
    mountains = [
        DigestMountain(
            key=m.key,
            name=m.name,
            state=m.state,
            summit_ft=m.summit_ft,
            base_ft=m.base_ft,
            season_open=m.season_open,
            open_state=m.open_state,
            trails_open=m.trails_open,
            windows={
                key: DigestWindow(
                    snow_in=w.snow_in,
                    lo_in=w.range[0],
                    hi_in=w.range[1],
                    confidence=w.confidence,
                    by_model=dict(w.by_model),
                    base_snow_in=w.base_snow_in,
                    nws_in=w.nws_in,
                    nws_ice_in=w.nws_ice_in,
                    nws_disagrees=w.nws_disagrees,
                )
                for key, w in m.forecast.windows.items()
            },
            forecast_method=m.forecast.method,
            day1_method=m.forecast.day1_method,
            days=[
                DigestDay(
                    date=d.date,
                    snow_in=d.snow_in,
                    precip_in=d.precip_in,
                    precip_type=d.precip_type,
                    base_precip_type=_required(d.base_precip_type, m.key, d.date),
                    freezing_rain_at=list(d.freezing_rain_at),
                    hi_f=d.hi_f,
                    lo_f=d.lo_f,
                    gust_mph=d.gust_mph,
                    freezing_level_ft=d.freezing_level_ft,
                    sky=d.sky,
                    tags=[t for t in d.tags if t in DIGEST_TAGS],
                )
                for d in m.forecast.days
            ],
            storm_type=m.forecast.storm_type,
            alerts=[DigestAlert(event=e) for e in m.alerts],
            accumulation=digest_accumulation(m.accumulation) if m.accumulation else None,
        )
        for m in payload.mountains
    ]
    days = [d.date for d in payload.mountains[0].forecast.days] if payload.mountains else []
    return ReportDigest(
        date=payload.date,
        edition=payload.edition or "0700",
        issued=payload.issued.isoformat(timespec="seconds"),
        days=days,
        mountains=mountains,
        discussions=[
            DigestDiscussion(
                office=office, text=text, storm_words=payload.storm_words.get(office, [])
            )
            for office, text in payload.discussions.items()
        ],
        storms=[
            DigestStorm(
                start=s.start,
                end=s.end,
                storm_type=s.storm_type,
                track_model=s.track_model,
                track_disagrees=s.track_disagrees,
                lows=s.lows,
            )
            for s in payload.storms
        ],
        outlook=payload.outlook,
        stale_models=[r.model for r in payload.models if r.stale],
        verification=list(verification),
    )


def yesterday_verification(conn: sqlite3.Connection, for_date: dt.date) -> list[DigestVerification]:
    """How the previous day's 7:00 raw-mean 1d forecast scored, per mountain."""
    rows = conn.execute(
        "SELECT mountain, window, forecast_in, observed_in, result FROM verification"
        " WHERE for_date = ? AND edition = '0700' AND method = 'raw_mean' AND window = '1d'"
        " ORDER BY mountain",
        ((for_date - dt.timedelta(days=1)).isoformat(),),
    ).fetchall()
    return [
        DigestVerification(
            mountain=r[0], window=r[1], forecast_in=r[2], observed_in=r[3], result=r[4]
        )
        for r in rows
    ]


def build(conn: sqlite3.Connection, payload: ReportPayload) -> ReportDigest:
    return from_payload(payload, yesterday_verification(conn, payload.date))
