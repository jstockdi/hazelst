"""NWS Area Forecast Discussions (AFD) for BTV, ALY, and GYX.

Each ingest fetches an office's AFD list and its latest product. The stored
`discussion.text` is the full product text; `summary()` keeps the
forecaster's sections and `storm_words()` matches track and pattern keywords.
Both normalize whitespace first: product text wraps lines mid-phrase, so
"travel northward through the\\neastern" must still match.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Sequence
from typing import NamedTuple

import httpx

from hazelst.sources.base import Fetched, get

LIST_SOURCE = "nws_afd_list"
PRODUCT_SOURCE = "nws_afd"
API = "https://api.weather.gov"
OFFICES: tuple[str, ...] = ("BTV", "ALY", "GYX")

SUMMARY_SECTIONS = (
    ".WHAT HAS CHANGED",
    ".KEY MESSAGES",
    ".SYNOPSIS",
    ".DISCUSSION",
    ".NEAR TERM",
    ".SHORT TERM",
    ".LONG TERM",
)
SECTION_START = re.compile(r"\n(?=\.[A-Z][^\n]*?\.\.\.)")

# Keyword -> pattern, matched case-insensitively on whitespace-normalized text.
# The storm types come first (`STORM_TYPES`, J54); the rest are pattern hints. Each
# pattern names how the low moves or what drives the snow, not a place: "the St.
# Lawrence Valley" alone is a forecast zone, so `st_lawrence` needs a low that tracks
# there, and "snow showers redevelop" is not a Miller B.
STORM_WORDS: tuple[tuple[str, str], ...] = (
    ("clipper", r"\bclipper\b"),
    ("coastal", r"nor'?easter|coastal (?:low|storm|system)|offshore low|benchmark"),
    (
        "miller_b",
        r"miller[- ]b\b|energy transfers?|transfers? (?:its )?energy"
        r"|transfer(?:s|red|ring)? to (?:a |an )?(?:secondary|coastal|new|area of low)"
        r"|(?:redevelop\w*|secondary low)\b[^.]{0,60}\b(?:coast|gulf of maine|offshore)",
    ),
    (
        "st_lawrence",
        r"(?:low|system|storm|cyclone|center)\b[^.]{0,40}\b(?:track|move|lift|pass|ride|head)\w*"
        r"\b[^.]{0,40}\b(?:st\.?|saint) lawrence"
        # "low pressure currently located near the ArkLaTex region is progged to lift ..."
        r"|low pressure\b[^.]{40,100}\b(?:track|move|lift|pass|ride|head)\w*"
        r"\b[^.]{0,40}\b(?:st\.?|saint) lawrence"
        r"|(?:low|system|storm|cyclone)\b[^.]{0,40}\b(?:track|pass|cross|mov|lift)\w*"
        r" (?:just |well |far )?(?:to (?:our|the) (?:north)?west|(?:west|north) of"
        r" (?:(?:our|the) (?:region|area|forecast area|international border)|new england))"
        r"|low track (?:north of the international border|out of the great lakes)"
        r"|lakes? cutter|great lakes (?:low|cutter)|\bcutter\b|north of montreal",
    ),
    (
        "inland_runner",
        r"inland runner|appalachian runner|track(?:s|ing)? (?:up|along) the"
        r" (?:hudson|connecticut|appalachian)|track(?:s|ing)? through the eastern"
        r"|travel northward through the eastern",
    ),
    ("overrunning", r"overrunning|isentropic (?:lift|ascent|upglide)"),
    ("lake_effect", r"lake[- ](?:effect|enhanced)"),
    ("ice_storm", r"ice storm|cold[- ]air damming"),
    ("upslope", r"upslope|northwest flow|nw flow|terrain-enhanced"),
    ("freezing_rain", r"freezing rain|\bice accumulation|glaze"),
    ("low_level_jet", r"low[- ]level jet"),
)
# Tracks: how the low moves. A storm's type is its most-named track; the process types
# (and `upslope`, from the tag) only when no track is named.
TRACKS = ("clipper", "coastal", "miller_b", "st_lawrence", "inland_runner")
PROCESSES = ("overrunning", "lake_effect", "ice_storm")
STORM_TYPES = (*TRACKS, *PROCESSES)


class NormalizeError(ValueError):
    """A response does not have the expected shape."""


class DiscussionRow(NamedTuple):
    product_id: str
    office: str
    kind: str
    issued_at: str
    text: str


# --- fetch --------------------------------------------------------------------------


def list_url(office: str, kind: str = "AFD") -> str:
    return f"{API}/products/types/{kind}/locations/{office}"


def latest_product_id(fetched: Fetched) -> str:
    try:
        return str(fetched.json()["@graph"][0]["id"])
    except (KeyError, IndexError, TypeError) as exc:
        raise NormalizeError(f"product list {fetched.url}: {exc}") from exc


def fetch(client: httpx.Client, offices: Sequence[str] = OFFICES) -> list[Fetched]:
    """For each office, the AFD list and the latest AFD product."""
    out: list[Fetched] = []
    for office in offices:
        listing = get(client, LIST_SOURCE, list_url(office), meta={"office": office})
        out.append(listing)
        if listing.http_status != 200:
            continue
        product_id = latest_product_id(listing)
        out.append(
            get(
                client,
                PRODUCT_SOURCE,
                f"{API}/products/{product_id}",
                meta={"office": office, "kind": "AFD"},
            )
        )
    return out


def label(fetched: Fetched) -> str:
    kind = "afd-list" if fetched.source == LIST_SOURCE else "afd"
    return f"{kind}-{fetched.meta['office']}"


# --- normalize ----------------------------------------------------------------------


def normalize(fetched: Fetched) -> DiscussionRow:
    """A `discussion` row from one product response."""
    try:
        data = fetched.json()
        office = str(data.get("issuingOffice") or fetched.meta["office"])
        return DiscussionRow(
            product_id=str(data["id"]),
            office=office[1:] if len(office) == 4 and office.startswith("K") else office,
            kind=str(data.get("productCode") or fetched.meta.get("kind", "AFD")),
            issued_at=str(data["issuanceTime"]),
            text=str(data["productText"]),
        )
    except (KeyError, TypeError) as exc:
        raise NormalizeError(f"product {fetched.url}: {exc}") from exc


def normalize_whitespace(text: str) -> str:
    """Join wrapped lines: single spaces inside paragraphs, one blank line between them."""
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    return "\n\n".join(" ".join(p.split()) for p in paragraphs if p.strip())


def _head(section: str) -> str:
    """A section's name without its time range: ".NEAR TERM /UNTIL 6 PM/..." -> ".NEAR TERM"."""
    return section.strip().split("...")[0].split(" /")[0]


def summary(text: str) -> str:
    """The forecaster's summary sections (Key Messages, Discussion, …), whitespace-normalized.

    Aviation, marine, hydrology, and watches/warnings sections are dropped; text
    with none of the summary sections is returned whole.
    """
    keep = [
        section.strip()
        for section in SECTION_START.split(text)
        if _head(section) in SUMMARY_SECTIONS
    ]
    body = "\n\n".join(keep) or text
    return normalize_whitespace(body.replace("&&", ""))


def storm_words(text: str) -> list[str]:
    """Keywords from `STORM_WORDS` found in `text`, in table order."""
    flat = " ".join(text.split())
    return [name for name, pattern in STORM_WORDS if re.search(pattern, flat, re.IGNORECASE)]


# "The lack of cold air damming", "no coastal low": a negated type is not named.
NEGATED = re.compile(
    r"\b(?:lack of|absence of|no|not|without|never)\s+(?:\w+\s+){0,2}$", re.IGNORECASE
)


def _named(storm_type: str, text: str) -> int:
    """How many times `text` names `storm_type`, leaving out negated mentions."""
    pattern = dict(STORM_WORDS)[storm_type]
    return sum(
        1
        for m in re.finditer(pattern, text, re.IGNORECASE)
        if not NEGATED.search(text[max(0, m.start() - 40) : m.start()])
    )


def storm_counts(text: str) -> dict[str, int]:
    """How many times each storm type (`STORM_TYPES`) is named in `text`."""
    flat = " ".join(text.split())
    counts = {t: _named(t, flat) for t in STORM_TYPES}
    return {t: n for t, n in counts.items() if n}


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY = re.compile(r"\b(mon|tues|wednes|thurs|fri|satur|sun)day\b", re.IGNORECASE)
WEEKEND = re.compile(r"\bweekend\b", re.IGNORECASE)
# The discussions the report reads are issued on the report day: today is day 0.
TODAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b", re.IGNORECASE)
TOMORROW = re.compile(r"\btomorrow\b", re.IGNORECASE)
NEXT = re.compile(r"\bnext\s+(weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\bSt\.)\s+(?=[A-Z])")  # not "St. Lawrence"
# The days a forecaster section covers when a sentence names none, as indexes into the
# report's days: the near term is through tonight, the short term the next two days,
# the long term the rest. The summary sections cover every day.
SECTION_DAYS: dict[str, tuple[int, int | None]] = {
    ".NEAR TERM": (0, 1),
    ".SHORT TERM": (1, 3),
    ".LONG TERM": (3, None),
}


class Mention(NamedTuple):
    """One storm type named in one sentence, and the report days that sentence is about
    (empty: no day named and the section covers every day)."""

    storm_type: str
    days: frozenset[int]


def _first(days: Sequence[str], name: str, start: int) -> set[int]:
    """The first index from `start` whose weekday is `name`, as a set (empty: none)."""
    return set([i for i in range(start, len(days)) if days[i] == name][:1])


def _sentence_days(sentence: str, days: Sequence[str]) -> frozenset[int] | None:
    """Indexes into `days` (weekday names, lower case) the sentence names; None when it
    names no day, empty when every day it names is past the report. A weekday is its first
    occurrence; "next Monday" its first from day 2 on; "next weekend" the first weekend
    whose Saturday is day 2 or later."""
    nexts = {m.group(1).lower() for m in NEXT.finditer(sentence)}
    named = {m.group(1).lower() + "day" for m in WEEKDAY.finditer(sentence)}
    found: set[int] = set()
    for name in named:
        found |= _first(days, name, 2 if name in nexts else 0)
    if WEEKEND.search(sentence):
        start = 2 if "weekend" in nexts else 0
        if sat := _first(days, "saturday", start):
            found |= sat | ({min(sat) + 1} & set(range(len(days))))
        elif start == 0:
            found |= _first(days, "sunday", 0)  # the report starts on a Sunday
    if TODAY.search(sentence):
        found.add(0)
    if TOMORROW.search(sentence) and len(days) > 1:
        found.add(1)
    if found or named or WEEKEND.search(sentence):
        return frozenset(found)
    return None


def dated_mentions(text: str, days: Sequence[str]) -> list[Mention]:
    """Each storm type named in the forecaster's sections, sentence by sentence, with the
    report days the sentence is about (`days`: each report day's weekday name, report day
    first). A sentence that names no day is about the days the paragraph named last, or,
    before any, its section's days (`SECTION_DAYS`). A sentence about days past the report,
    and the paragraph's sentences after it that name no day, are left out, as are negated
    mentions."""
    days = [d.lower() for d in days]
    out: list[Mention] = []
    for section in SECTION_START.split(text):
        head = _head(section)
        if head not in SUMMARY_SECTIONS:
            continue
        lo, hi = SECTION_DAYS.get(head, (0, 0))
        default = frozenset(range(len(days))[lo:hi])
        body = normalize_whitespace(section.replace("&&", ""))
        for paragraph in body.split("\n\n"):
            current: frozenset[int] | None = default
            for sentence in SENTENCE_END.split(paragraph):
                named = _sentence_days(sentence, days)
                if named is not None:
                    current = named or None
                if current is None:
                    continue
                for storm_type in STORM_TYPES:
                    out += [Mention(storm_type, current)] * _named(storm_type, sentence)
    return out


# --- store --------------------------------------------------------------------------


def store(conn: sqlite3.Connection, rows: Iterable[DiscussionRow]) -> int:
    """Insert discussions; a product already stored is left as is."""
    params = [tuple(r) for r in rows]
    conn.executemany(
        "INSERT OR IGNORE INTO discussion (product_id, office, kind, issued_at, text)"
        " VALUES (?, ?, ?, ?, ?)",
        params,
    )
    return len(params)
