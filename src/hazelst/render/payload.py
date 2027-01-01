"""Assemble the page JSON (`ReportPayload`) from a derived forecast. Pure."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from hazelst.config import Mountain
from hazelst.models import (
    Accumulation,
    FlowDay,
    Forecast,
    HourForecast,
    MountainReport,
    Outlook,
    ReportPayload,
    VerificationSummary,
)
from hazelst.open_state import MountainOpen, closed_on
from hazelst.sources import discussions


def is_open(mountain: Mountain, found: MountainOpen, day: date) -> bool:
    """Open on the report date unless known closed (unknown counts as open)."""
    return not closed_on(found.state, mountain.season_open, day, day)


def build_payload(
    forecast: Forecast,
    mountains: Sequence[Mountain],
    *,
    issued: datetime,
    edition: str | None = None,
    alerts: Mapping[str, Sequence[str]] | None = None,
    discussion_texts: Mapping[str, str] | None = None,
    accumulation: Mapping[str, Accumulation] | None = None,
    sources_unavailable: Sequence[str] = (),
    notes: Sequence[str] = (),
    verification: VerificationSummary | None = None,
    open_states: Mapping[str, MountainOpen] | None = None,
    hourly: Mapping[str, Sequence[HourForecast]] | None = None,
    outlook: Outlook | None = None,
    flow: Sequence[FlowDay] = (),
) -> ReportPayload:
    alerts = alerts or {}
    hourly = hourly or {}
    accumulation = accumulation or {}
    open_now = {m.key: (open_states or {}).get(m.key, MountainOpen()) for m in mountains}
    reports = [
        MountainReport(
            key=m.key,
            name=m.name,
            state=m.state,
            summit_ft=m.summit_ft,
            base_ft=m.base_ft,
            season_open=m.season_open,
            is_open=is_open(m, open_now[m.key], forecast.date),
            open_state=open_now[m.key].state,
            trails_open=open_now[m.key].trails_open,
            forecast=forecast.mountain(m.key),
            accumulation=accumulation.get(m.key),
            alerts=sorted(set(alerts.get(m.key, []))),
            hourly=list(hourly.get(m.key, [])),
        )
        for m in mountains
    ]
    first = forecast.mountains[0].days if forecast.mountains else []
    anchor = forecast.anchor
    return ReportPayload(
        date=forecast.date,
        issued=issued,
        edition=edition,
        anchor=anchor,
        days=[d.label for d in first],
        past_days=[
            f"{(anchor - timedelta(days=n)):%a} {(anchor - timedelta(days=n)).day:02d}"
            for n in range(7, 0, -1)
        ],
        models=forecast.models,
        used_models=forecast.used_models,
        discussions={
            office: discussions.summary(text) for office, text in (discussion_texts or {}).items()
        },
        storm_words=forecast.storm_words,
        storms=forecast.storms,
        outlook=outlook,
        flow=list(flow),
        sources_unavailable=list(sources_unavailable),
        notes=list(notes),
        verification=verification,
        mountains=reports,
    )
