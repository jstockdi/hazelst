"""HTML pages from the report payload and narrative (report-page.md, J35). Pure."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape
from markupsafe import Markup

from hazelst.config import TIMEZONE, Webcam
from hazelst.models import (
    BestBet,
    ForecastDay,
    HourForecast,
    MountainReport,
    Narrative,
    PrecipType,
    ReportPayload,
    VerificationSummary,
)
from hazelst.outlook import VERMONT
from hazelst.render import charts, outlook

# Drawer rows in this order: the global models, then the finer models. Every model a
# payload can carry has a name here (`open_meteo.KNOWN_MODELS`); `drawer` raises on any
# other key so no Open-Meteo id reaches the page.
MODEL_NAMES = {
    "gfs_global": "GFS",
    "ecmwf_ifs025": "ECMWF",
    "gem_global": "GEM",
    "ecmwf_ifs": "ECMWF 9 km",
    "ncep_hrrr_conus": "HRRR",
    "gem_hrdps_continental": "HRDPS",
    "ncep_nbm_conus": "NBM",
    "ecmwf_aifs025_single": "AIFS",
}
# Payloads stored before J34 carry the seamless ids as their GFS and GEM series.
LEGACY_MODELS = {"gfs_seamless": "gfs_global", "gem_seamless": "gem_global"}
EDITIONS = {"0700": "7:00 AM", "0815": "8:15 AM", "1440": "2:40 PM"}
ACCUMULATION_MIN_IN = 0.5

_env = Environment(
    loader=PackageLoader("hazelst.render", "templates"),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
_env.filters["num"] = charts.num
# The stylesheet URL carries a hash of its content, so a deploy that changes it
# is never served a stale copy from the Cloudflare or browser cache.
CSS_VERSION = hashlib.sha256(
    (Path(__file__).parent / "static" / "page.css").read_bytes()
).hexdigest()[:10]
_env.globals["css_version"] = CSS_VERSION
_env.globals["home"] = outlook.project(*VERMONT)  # Vermont's dot on the day maps


# --- narrative markdown --------------------------------------------------------------


METHOD_LABELS: dict[str, str] = {
    "raw_mean": "model mean",
    "resort_ratio": "resort-fitted",
    "ifs9_ratio": "ECMWF 9 km ratio",
    "hrrr_ratio": "HRRR ratio",
    "hrdps_ratio": "HRDPS ratio",
    "nbm_ratio": "NBM ratio",
    "aifs_ratio": "AIFS ratio",
    "fine_ratio": "fine-model ratio",
    "nbm_raw": "NBM snowfall",
    "six_mean": "six-model average",
}


MOUNTAIN_SECTION = "Mountain by mountain"
OUTLOOK_SECTION = "Looking ahead"


def md_to_html(md: str, tools: Mapping[str, Markup] | None = None) -> Markup:
    """The narrative subset: `## ` headings, paragraphs, and `**bold**`; everything escaped.

    `tools` (J53) maps a mountain name to its sheet buttons, put at the end of each
    "Mountain by mountain" paragraph that starts with "**<name>.**"."""
    out: list[str] = []
    section = ""
    for block in re.split(r"\n\s*\n", md.strip()):
        if not block.strip():
            continue
        text = html.escape(" ".join(block.split()), quote=False)
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        if text.startswith("## "):
            section = text[3:]
            anchor = ' id="ahead"' if section == OUTLOOK_SECTION else ""  # /patterns links here
            out.append(f"<h2{anchor}>{section}</h2>")
            continue
        lead = re.match(r"<b>(.+?)\.</b>", text)
        if tools and section == MOUNTAIN_SECTION and lead and lead.group(1) in tools:
            text += str(tools[lead.group(1)])  # str + Markup would escape the text
        out.append(f"<p>{text}</p>")
    return Markup("\n".join(out))


def parse_narrative(text: str) -> Narrative:
    """Front matter (`headline`, `best_bet`) and body, as in narrative.md "Output structure"."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        raise ValueError("narrative has no front matter")
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"')
    fields = dict(re.findall(r'(\w+): "([^"]*)"', meta.get("best_bet", "")))
    best = BestBet(**fields) if {"mountain", "day", "why"} <= fields.keys() else None
    return Narrative(headline=meta["headline"], best_bet=best, body_md=match.group(2))


# --- view helpers ----------------------------------------------------------------------


def local(value: datetime) -> datetime:
    return value.astimezone(ZoneInfo(TIMEZONE))


def clock(value: datetime) -> str:
    t = local(value)
    return f"{t.hour % 12 or 12}:{t:%M} {t:%p}"


def edition_label(payload: ReportPayload) -> str:
    """ "Thu 26 Nov 2026 · 7:00 AM": the report date and its edition (the issue time
    when the payload has no edition)."""
    d = payload.date
    edition = EDITIONS.get(payload.edition or "") or clock(payload.issued)
    return f"{d:%a} {d.day} {d:%b %Y} · {edition}"


RESORT_LABELS = {"resort": "resort", "resort_llm": "resort page", "snocountry": "SnoCountry"}
NO_REPORT = "no report"
RESULT_WORDS = (("HIT", "HIT"), ("MISS", "MISS"), ("NO_OBS", NO_REPORT))


def verification_counts(summary: VerificationSummary) -> str:
    """ "7:00 AM 5 HIT · 2 MISS; 8:15 AM 6 HIT · 1 MISS" (model mean, next 24 h)."""
    parts = []
    for edition, counts in summary.editions.items():
        tally = " · ".join(f"{counts[key]} {word}" for key, word in RESULT_WORDS if counts.get(key))
        parts.append(f"{EDITIONS.get(edition, edition)} {tally}")
    return "; ".join(parts)


# --- snow timeline ---------------------------------------------------------------------

TIMELINE_PAST_DAYS = 3  # resort-reported days left of the now rule
TIMELINE_DAYS = 4  # forecast days right of it, from 6 AM on the report date
# Palette D, one scale for reported and forecast cells: (upper bound in inches,
# background, text color). Bins take the amount as shown; below 0.5″ a cell is
# not filled.
SNOW_BINS: tuple[tuple[float, str, str], ...] = (
    (ACCUMULATION_MIN_IN, "#ffffff", "#8a9cab"),
    (1, "#f3f8c9", "#132534"),
    (3, "#c7e9b4", "#132534"),
    (6, "#7fcdbb", "#132534"),
    (12, "#2c7fb8", "#ffffff"),
    (math.inf, "#253494", "#ffffff"),
)
# Precip-type words on unfilled forecast cells; on a filled cell the word takes its text color.
WET_COLORS: dict[PrecipType, str] = {"rain": "#0f6b57", "ice": "#6d28d9", "mix": "#6d28d9"}
# The models disagree on a day when max - min >= max(1.5″, half the day's amount).
SPREAD_MIN_IN = 1.5
SPREAD_SHARE = 0.5


def _half_up(value: float, places: int = 0) -> float:
    scale: float = 10.0**places
    return math.floor(value * scale + 0.5 + 1e-9) / scale


def shown_snow(value: float) -> float:
    """The amount as the timeline shows it: tenths below 1″, whole inches from 1″ up.

    Tenths are taken first, so 0.97 shows as 1″ (not ".9″" or "1.0″")."""
    tenths = _half_up(value, 1)
    return _half_up(value) if tenths >= 1 else tenths


def snow_text(value: float) -> str:
    """3.4 -> "3″", 0.97 -> "1″", 0.6 -> ".6″", 0 -> "0″"."""
    shown = shown_snow(value)
    if shown >= 1:
        return f"{shown:.0f}″"
    return f".{round(shown * 10)}″" if shown > 0 else "0″"


def cell_text(value: float | None) -> str:
    """A drawer value: "·" for no value, "0" below 0.5″, else the amount as shown."""
    if value is None:
        return "·"
    return snow_text(value) if filled(value) else "0"


def filled(value: float) -> bool:
    return shown_snow(value) >= ACCUMULATION_MIN_IN


def snow_bin(value: float) -> tuple[str, str]:
    """(background, text color) for an amount, binned on the amount as shown."""
    shown = shown_snow(value)
    for top, background, color in SNOW_BINS:
        if shown < top:
            return background, color
    raise AssertionError("the last bin is unbounded")


def model_spread(day: ForecastDay, models: Iterable[str]) -> tuple[float, float] | None:
    """(min, max) of the models behind the day's amount when they disagree, else None.

    Disagree: max - min >= max(1.5″, half the day's amount). A day stored before J38
    has no range of its own; `models`' raw snow stands in."""
    if day.range is not None:
        lo, hi = day.range
    else:
        values = [day.by_model[m] for m in models if m in day.by_model]
        if len(values) < 2:
            return None
        lo, hi = min(values), max(values)
    return (lo, hi) if hi - lo >= max(SPREAD_MIN_IN, SPREAD_SHARE * day.snow_in) else None


@dataclass(frozen=True)
class TimelineCell:
    kind: str  # "past" | "fut"
    text: str  # amount ("3″", ".6″"), "0" (faint), or "" (no report, or a type word only)
    sub: str  # under a filled amount: the model range ("2-8", en dash) or the type word; else ""
    word: str  # an unfilled forecast cell's type word: "rain" | "ice" | "mix" | ""
    background: str  # "" when not filled
    color: str
    title: str
    note: str = ""  # the type word under the model range, where a filled day has both


@dataclass(frozen=True)
class DrawerRow:
    name: str
    cells: list[str]  # one per forecast day
    ours: bool = False


@dataclass(frozen=True)
class Drawer:
    rows: list[DrawerRow]  # Hazel St, then each model with a value on a shown day
    nws_1d: str
    nws_3d: str  # "3″ to Sun", or "·"


@dataclass(frozen=True)
class TimelineRow:
    key: str
    name: str
    past: list[TimelineCell]
    days: list[TimelineCell]
    drawer: Drawer


@dataclass(frozen=True)
class Timeline:
    past_days: list[tuple[str, str]]  # ("Wed", "25")
    days: list[tuple[str, str]]
    rows: list[TimelineRow]


def _day_parts(day: date) -> tuple[str, str]:
    return f"{day:%a}", str(day.day)


def _past_cell(day: date, snow_in: float | None, source: str | None) -> TimelineCell:
    label = f"{day:%a} {day.day}"
    if snow_in is None:
        return TimelineCell("past", "", "", "", "", "", f"{label} · no resort report")
    via = RESORT_LABELS.get(source or "", source or "")
    title = f"{label} · resort reported {charts.num(snow_in)}″" + (f" ({via})" if via else "")
    if not filled(snow_in):
        return TimelineCell("past", "0", "", "", "", "", title)
    background, color = snow_bin(snow_in)
    return TimelineCell("past", snow_text(snow_in), "", "", background, color, title)


def _forecast_cell(m: MountainReport, index: int, models: Sequence[str]) -> TimelineCell:
    day = m.forecast.days[index]
    wet = day.precip_type in WET_COLORS
    parts = [day.label, f"{charts.num(round(day.snow_in, 1))}″ snow"]
    if wet:
        parts.append(day.precip_type)
    parts.append(f"{day.precip_in:.2f}″ liquid")
    if day.hi_f is not None:
        parts.append(f"high {day.hi_f}°F")
    if day.gust_mph is not None:
        parts.append(f"gusts {day.gust_mph} mph")
    if "wind_hold_likely" in day.tags:
        parts.append("lift holds likely on wind")
    if index == 0 and m.forecast.day1_method:
        parts.append(f"day 1: {METHOD_LABELS.get(m.forecast.day1_method, m.forecast.day1_method)}")
    title = " · ".join(parts)
    if not filled(day.snow_in):
        if wet:
            return TimelineCell(
                "fut", "", "", day.precip_type, "", WET_COLORS[day.precip_type], title
            )
        return TimelineCell("fut", "0", "", "", "", "", title)
    background, color = snow_bin(day.snow_in)
    spread = model_spread(day, models)
    note = day.precip_type if wet and spread is not None else ""
    if spread is not None:
        sub = f"{_half_up(spread[0]):.0f}\u2013{_half_up(spread[1]):.0f}"
    else:
        sub = day.precip_type if wet else ""
    return TimelineCell("fut", snow_text(day.snow_in), sub, "", background, color, title, note)


def _past(m: MountainReport, days: Sequence[date]) -> list[tuple[float | None, str | None]]:
    by_date = {d.date: d for d in m.accumulation.days} if m.accumulation else {}
    return [(by_date[d].snow_in, by_date[d].source) if d in by_date else (None, None) for d in days]


class UnknownModelError(ValueError):
    """A payload model key with no drawer name in `MODEL_NAMES`."""


def drawer_models(by_model: dict[str, float]) -> dict[str, float]:
    """A day's model values keyed by `MODEL_NAMES` key (pre-J34 seamless ids mapped).

    Raises `UnknownModelError` on a key with no name, or a model given twice."""
    out: dict[str, float] = {}
    for key, value in by_model.items():
        model = LEGACY_MODELS.get(key, key)
        if model not in MODEL_NAMES:
            raise UnknownModelError(f"model {key!r} has no drawer name in MODEL_NAMES")
        if model in out:
            raise UnknownModelError(f"model {model!r} appears twice (as {key!r})")
        out[model] = value
    return out


def drawer(m: MountainReport, day_labels: Sequence[str]) -> Drawer:
    """The model drawer: Hazel St, each model with a value on a shown day, NWS."""
    days = m.forecast.days[:TIMELINE_DAYS]
    values = [drawer_models(d.by_model) for d in days]
    models = [k for k in MODEL_NAMES if any(k in v for v in values)]
    rows = [DrawerRow("Hazel St", [cell_text(d.snow_in) for d in days], ours=True)]
    rows += [DrawerRow(MODEL_NAMES[k], [cell_text(v.get(k)) for v in values]) for k in models]
    nws_1d = m.forecast.windows["1d"].nws_in if "1d" in m.forecast.windows else None
    nws_3d = m.forecast.windows["3d"].nws_in if "3d" in m.forecast.windows else None
    through = day_labels[2].split(" ")[0] if len(day_labels) > 2 else ""
    return Drawer(
        rows=rows,
        nws_1d=cell_text(nws_1d),
        nws_3d="·" if nws_3d is None else f"{cell_text(nws_3d)} to {through}",
    )


def snow_timeline(payload: ReportPayload) -> Timeline:
    """One row per mountain: the last 3 resort-reported days, then 4 forecast days.

    Rows sort by forecast snow over the 4 days; ties keep roster order."""
    past_dates = [payload.date - timedelta(days=n) for n in range(TIMELINE_PAST_DAYS, 0, -1)]
    ordered = sorted(
        payload.mountains,
        key=lambda m: -sum(d.snow_in for d in m.forecast.days[:TIMELINE_DAYS]),
    )
    rows = [
        TimelineRow(
            key=m.key,
            name=m.name,
            past=[
                _past_cell(d, v, s)
                for d, (v, s) in zip(past_dates, _past(m, past_dates), strict=True)
            ],
            days=[
                _forecast_cell(m, i, payload.used_models)
                for i in range(min(TIMELINE_DAYS, len(m.forecast.days)))
            ],
            drawer=drawer(m, payload.days),
        )
        for m in ordered
    ]
    return Timeline(
        past_days=[_day_parts(d) for d in past_dates],
        days=[(day.split(" ")[0], day.split(" ")[-1]) for day in payload.days[:TIMELINE_DAYS]],
        rows=rows,
    )


# --- live cams and hour by hour (J53) ---------------------------------------------------

GUST_HIGH_MPH = 40  # the sheet's gust turns red from here
COLD_F = 32  # and its temperature blue at or below this
COMPASS = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)
CAM_ICON = Markup(
    '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none"'
    ' stroke="currentColor" stroke-width="1.8" stroke-linecap="round">'
    '<rect x="2.5" y="6.5" width="13" height="11" rx="2"/>'
    '<path d="M15.5 10.5 21.5 7v10l-6-3.5z" stroke-linejoin="round"/></svg>'
)
HOURS_ICON = Markup(
    '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">'
    '<circle cx="8.5" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/>'
    '<path d="M8.5 2.5v1M3 8h1M4.6 4.1l.7.7M12.4 4.1l-.7.7" stroke="currentColor"'
    ' stroke-width="1.8" stroke-linecap="round"/>'
    '<path d="M8 20h10a3.5 3.5 0 0 0 .3-7 5 5 0 0 0-9.6 1.2A2.9 2.9 0 0 0 8 20z"'
    ' fill="var(--card)" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>'
)
SNOW_ICON = Markup(
    '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none"'
    ' stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9"/>'
    '<path d="M9.7 4.5 12 6.8l2.3-2.3M4.4 10.2l3.1-.8-.8-3.1M6.7 17.7l.8-3.1-3.1-.8'
    'M14.3 19.5 12 17.2l-2.3 2.3M19.6 13.8l-3.1.8.8 3.1M17.3 6.3l-.8 3.1 3.1.8"/></svg>'
)


def compass(degrees: float) -> str:
    """16-point compass direction the wind blows from: 0 -> "N", 135 -> "SE"."""
    return COMPASS[round((degrees % 360) / 22.5) % 16]


def hour_label(at: datetime) -> str:
    """The local hour: "12a", "9a", "12p", "3p"."""
    hour = local(at).hour
    return f"{hour % 12 or 12}{'a' if hour < 12 else 'p'}"


def amount_text(value: float) -> str:
    """An hour's amount: two decimals below 0.1″, one from 0.1″, no leading zero.

    0.04 -> ".04″", 0.4 -> ".4″", 1.25 -> "1.3″"."""
    hundredths = _half_up(value, 2)
    text = f"{hundredths:.2f}" if hundredths < 0.1 else f"{_half_up(value, 1):.1f}"
    return f"{text.removeprefix('0')}″"


@dataclass(frozen=True)
class SheetHour:
    hour: str  # "10a"
    temp: str  # "31°", or "" without a value
    cold: bool  # at or below 32 °F
    kind: str  # "snow" | "ice" | "rain" | "" (dry)
    precip: str  # ".4″ snow", ".02″ ice", ".04″ rain", or "0"
    background: str  # a snow chip's palette D fill; else ""
    color: str  # a snow chip's text color, or the ice / rain ink; else ""
    gust: str  # "28mph", or "" without a value
    direction: str  # "SE", or "" without a value
    high: bool  # gust >= 40 mph


def sheet_hour(h: HourForecast) -> SheetHour:
    kind = "" if h.precip == "dry" else h.precip
    background = color = ""
    if h.precip == "snow":
        background, color = snow_bin(max(h.amount_in, ACCUMULATION_MIN_IN))
    elif kind:
        color = WET_COLORS[h.precip]
    return SheetHour(
        hour=hour_label(h.at),
        temp="" if h.temp_f is None else f"{h.temp_f}°",
        cold=h.temp_f is not None and h.temp_f <= COLD_F,
        kind=kind,
        precip=f"{amount_text(h.amount_in)} {h.precip}" if kind else "0",
        background=background,
        color=color,
        gust="" if h.gust_mph is None else f"{h.gust_mph}mph",
        direction="" if h.wind_from is None else compass(h.wind_from),
        high=h.gust_mph is not None and h.gust_mph >= GUST_HIGH_MPH,
    )


def sheet_days(hours: Sequence[HourForecast]) -> list[tuple[str, list[SheetHour]]]:
    """The hours under a row per local calendar day: ("Sun 6", [...])."""
    out: list[tuple[str, list[SheetHour]]] = []
    for h in hours:
        day = local(h.at).date()
        label = f"{day:%a} {day.day}"
        if not out or out[-1][0] != label:
            out.append((label, []))
        out[-1][1].append(sheet_hour(h))
    return out


def sheets(
    payload: ReportPayload, webcams: Mapping[str, Sequence[Webcam]]
) -> dict[str, dict[str, Any]]:
    """Mountain key -> what its sheets show: the cams' embeds and the hour table.

    A mountain without cams has no "cams"; one without hours (payloads before J53)
    no "days"; one with neither is left out."""
    out: dict[str, dict[str, Any]] = {}
    for m in payload.mountains:
        sheet: dict[str, Any] = {"name": m.name}
        cams = webcams.get(m.key, ())
        if cams:
            sheet["cams"] = [{"name": c.name, "src": c.embed_url} for c in cams]
        if m.hourly:
            sheet["days"] = [
                {
                    "label": label,
                    "rows": [
                        [
                            r.hour,
                            r.temp,
                            int(r.cold),
                            r.kind,
                            r.precip,
                            r.background,
                            r.color,
                            r.gust,
                            r.direction,
                            int(r.high),
                        ]
                        for r in rows
                    ],
                }
                for label, rows in sheet_days(m.hourly)
            ]
        if len(sheet) > 1:
            out[m.key] = sheet
    return out


def tool_buttons(
    key: str, name: str, sheet: Mapping[str, Any], conditions_url: str | None = None
) -> Markup:
    """The camera and hour-by-hour buttons after a mountain's paragraph, then the
    snowflake link to the resort's conditions page."""
    name = html.escape(name)
    buttons = []
    if "cams" in sheet:
        buttons.append(
            f'<button class="tb" type="button" data-panel="cam" data-m="{key}"'
            f' aria-label="{name} live cams" aria-haspopup="dialog">{CAM_ICON}</button>'
        )
    if "days" in sheet:
        buttons.append(
            f'<button class="tb" type="button" data-panel="wx" data-m="{key}"'
            f' aria-label="{name} hour by hour" aria-haspopup="dialog">{HOURS_ICON}</button>'
        )
    if conditions_url:
        buttons.append(
            f'<a class="tb" href="{html.escape(conditions_url)}" target="_blank"'
            f' rel="noopener" aria-label="{name} conditions">{SNOW_ICON}</a>'
        )
    return Markup(f'<span class="tools">{"".join(buttons)}</span>')


def sheets_json(data: Mapping[str, Any]) -> Markup:
    """`data` as JSON safe inside a <script> element."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return Markup(text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


# --- pages -----------------------------------------------------------------------------


def render_report(
    payload: ReportPayload,
    narrative: Narrative,
    webcams: Mapping[str, Sequence[Webcam]] | None = None,
    conditions: Mapping[str, str] | None = None,
) -> str:
    """The report page: every page carries a checked narrative (J33).

    `webcams` (J53, from the roster at render time) and the payload's hours give a
    mountain its sheet buttons; a page with neither is as before J53. `conditions`
    (mountain key -> its resort conditions page, from the roster) adds the snowflake."""
    data = sheets(payload, webcams or {})
    conditions = conditions or {}
    tools = {
        m.name: tool_buttons(m.key, m.name, data.get(m.key, {}), conditions.get(m.key))
        for m in payload.mountains
        if m.key in data or conditions.get(m.key)
    }
    context: dict[str, Any] = {
        "p": payload,
        "narrative": narrative,
        "headline": narrative.headline,
        "body": md_to_html(narrative.body_md, tools),
        "edition": edition_label(payload),
        "timeline": snow_timeline(payload),
        "sheets": sheets_json(data) if data else None,
        "outlook": outlook.view(payload),
    }
    return _env.get_template("report.html").render(**context)


@dataclass(frozen=True)
class ArchiveEntry:
    date: date
    headline: str
    verification: str | None = None


def render_archive(entries: Sequence[ArchiveEntry]) -> str:
    return _env.get_template("archive.html").render(entries=entries)


def render_patterns() -> str:
    """The explainer: the flows, the PNA and NAO, and the storm types (the same for all days)."""
    return _env.get_template("patterns.html").render()


def render_not_found(message: str) -> str:
    return _env.get_template("missing.html").render(message=message)
