"""The week-2 outlook's inputs (J55): CPC's 8-14 day outlook, the GEFS forecasts of the
AO, NAO, and PNA, and the ensembles' daily snow. data-sources.md, "Outlook (J55)".

All three are collected once a day by `ingest-forecast` (`jobs.collect_outlook`),
never fail an ingest, and are read only by `outlook.load` for the report's
"Looking ahead" section.

- **CPC 8-14 day outlook**: NOAA's map service, layer 0 (temperature) and 1
  (precipitation), queried at each mountain's point. One feature per point: the
  category (`Above`, `Below`, `Normal`, or `EC`, equal chances) and its probability.
- **Teleconnections**: CPC's daily GEFS index forecasts (`norm.daily.<idx>.gefs.*.csv`:
  lead, member, init date, value, valid date). Only the newest init is kept, as the
  members' mean per valid date.
- **Ensemble snow**: Open-Meteo's Ensemble API, daily `snowfall_sum` at every summit for
  GEFS 0.5° (31 members, 35 days) and ECMWF ENS 0.25° (51 members, 15 days). Kept per
  model and day: how many members have 3″ or more at any mountain.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from typing import Any, NamedTuple

import httpx

from hazelst.config import Mountain
from hazelst.sources.base import Fetched, get
from hazelst.sources.open_meteo import FT_PER_M, NormalizeError

CPC_SOURCE = "cpc_outlook"
CPC_URL = (
    "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/"
    "cpc_8_14_day_outlk/MapServer/{layer}/query"
)
CPC_LAYERS: dict[str, int] = {"temp": 0, "precip": 1}
CPC_CATEGORIES = {
    "above": "above",
    "below": "below",
    "normal": "near",
    "near normal": "near",
    "near-normal": "near",
    "ec": "ec",
    "equal chances": "ec",
}

INDEX_SOURCE = "cpc_teleconnection"
INDEX_URL = "https://ftp.cpc.ncep.noaa.gov/cwlinks/norm.daily.{file}.120days.csv"
INDEX_FILES: dict[str, str] = {
    "ao": "ao.gefs.z1000",
    "nao": "nao.gefs.z500",
    "pna": "pna.gefs.z500",
}

ENSEMBLE_SOURCE = "open_meteo_ensemble"
ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
# Open-Meteo model id -> the suffix its daily variables carry.
ENSEMBLE_MODELS: dict[str, str] = {"gfs05": "ncep_gefs05", "ecmwf_ifs025": "ecmwf_ifs025_ensemble"}
ENSEMBLE_DAYS = 15
SIGNAL_IN = 3.0  # a member's day counts with this much snow at any mountain
TIMEZONE = "America/New_York"


class CpcRow(NamedTuple):
    mountain: str
    variable: str  # temp | precip
    issued: str  # dates, ISO
    valid_from: str
    valid_to: str
    category: str  # above | below | near | ec
    prob: float | None  # percent


class IndexRow(NamedTuple):
    idx: str  # ao | nao | pna
    init_date: str
    valid_date: str
    mean: float
    members: int


class EnsembleRow(NamedTuple):
    model: str
    valid_date: str
    members: int
    members_3in: int


# --- fetch --------------------------------------------------------------------------


def cpc_params(m: Mountain) -> dict[str, Any]:
    return {
        "geometry": f"{m.lon},{m.lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "fcst_date,start_date,end_date,prob,cat",
        "returnGeometry": "false",
        "f": "json",
    }


def fetch_cpc(client: httpx.Client, mountains: Sequence[Mountain]) -> list[Fetched]:
    return [
        get(
            client,
            CPC_SOURCE,
            CPC_URL.format(layer=layer),
            cpc_params(m),
            meta={"mountain": m.key, "variable": variable},
        )
        for m in mountains
        for variable, layer in CPC_LAYERS.items()
    ]


def fetch_indices(client: httpx.Client) -> list[Fetched]:
    return [
        get(client, INDEX_SOURCE, INDEX_URL.format(file=file), meta={"index": idx})
        for idx, file in INDEX_FILES.items()
    ]


def ensemble_params(mountains: Sequence[Mountain]) -> dict[str, Any]:
    return {
        "latitude": ",".join(str(m.lat) for m in mountains),
        "longitude": ",".join(str(m.lon) for m in mountains),
        "elevation": ",".join(str(round(m.summit_ft / FT_PER_M)) for m in mountains),
        "daily": "snowfall_sum",
        "models": ",".join(ENSEMBLE_MODELS),
        "forecast_days": ENSEMBLE_DAYS,
        "timezone": TIMEZONE,
        "precipitation_unit": "inch",
    }


def fetch_ensemble(client: httpx.Client, mountains: Sequence[Mountain]) -> Fetched:
    return get(
        client,
        ENSEMBLE_SOURCE,
        ENSEMBLE_URL,
        ensemble_params(mountains),
        meta={"mountains": [m.key for m in mountains]},
    )


# --- normalize ----------------------------------------------------------------------


def _day(ms: Any) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, UTC).date().isoformat()


def normalize_cpc(fetched: Fetched) -> CpcRow | None:
    """The category at the mountain's point; None when no polygon covers it."""
    try:
        features = fetched.json()["features"]
        if not features:
            return None
        a = features[0]["attributes"]
        category = CPC_CATEGORIES.get(str(a["cat"]).strip().lower())
        if category is None:
            raise NormalizeError(f"unknown category {a['cat']!r}")
        prob = a.get("prob")
        return CpcRow(
            mountain=str(fetched.meta["mountain"]),
            variable=str(fetched.meta["variable"]),
            issued=_day(a["fcst_date"]),
            valid_from=_day(a["start_date"]),
            valid_to=_day(a["end_date"]),
            category=category,
            prob=None if prob is None else float(prob),
        )
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise NormalizeError(f"cpc {fetched.url}: {exc}") from exc


def normalize_index(fetched: Fetched) -> list[IndexRow]:
    """The newest init's members' mean per valid date."""
    idx = str(fetched.meta["index"])
    try:
        reader = csv.DictReader(io.StringIO(fetched.body.decode()))
        column = f"{idx}_index"
        by_init: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        for row in reader:
            value = row.get(column)
            if value in (None, ""):
                continue
            by_init[row["time"]][row["valid_time"]].append(float(value))
        if not by_init:
            raise NormalizeError("no rows")
        init = max(by_init)
        return [
            IndexRow(idx, init, valid, round(sum(v) / len(v), 3), len(v))
            for valid, v in sorted(by_init[init].items())
        ]
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise NormalizeError(f"index {fetched.url}: {exc}") from exc


def normalize_ensemble(fetched: Fetched) -> list[EnsembleRow]:
    """Per model and day: members with a value, and those with `SIGNAL_IN` at any mountain."""
    try:
        data = fetched.json()
        blocks = data if isinstance(data, list) else [data]
        days: list[str] = blocks[0]["daily"]["time"]
        rows: list[EnsembleRow] = []
        for model, suffix in ENSEMBLE_MODELS.items():
            keys = [
                k
                for k in blocks[0]["daily"]
                if k == f"snowfall_sum_{suffix}"
                or (k.startswith("snowfall_sum_member") and k.endswith(f"_{suffix}"))
            ]
            for i, day in enumerate(days):
                values = [[b["daily"][k][i] for b in blocks] for k in keys]
                present = [v for v in values if any(x is not None for x in v)]
                if not present:
                    continue
                hits = sum(1 for v in present if max(x or 0.0 for x in v) >= SIGNAL_IN)
                rows.append(EnsembleRow(model, day, len(present), hits))
        return rows
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise NormalizeError(f"ensemble {fetched.url}: {exc}") from exc


# --- store --------------------------------------------------------------------------


def store_cpc(conn: sqlite3.Connection, fetch_id: int, row: CpcRow) -> int:
    conn.execute(
        "INSERT OR REPLACE INTO cpc_outlook (fetch_id, mountain, variable, issued, valid_from,"
        " valid_to, category, prob) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fetch_id, *row),
    )
    return 1


def store_indices(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[IndexRow]) -> int:
    params = [(fetch_id, *r) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO teleconnection (fetch_id, idx, init_date, valid_date, mean,"
        " members) VALUES (?, ?, ?, ?, ?, ?)",
        params,
    )
    return len(params)


def store_ensemble(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[EnsembleRow]) -> int:
    params = [(fetch_id, *r) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO ensemble_snow (fetch_id, model, valid_date, members, members_3in)"
        " VALUES (?, ?, ?, ?, ?)",
        params,
    )
    return len(params)


def fetched_today(conn: sqlite3.Connection, source: str, day: date, tz: str) -> bool:
    """A successful fetch of `source` on local `day` is already stored."""
    from zoneinfo import ZoneInfo

    start = datetime.combine(day, datetime.min.time(), ZoneInfo(tz)).astimezone(UTC)
    row = conn.execute(
        "SELECT 1 FROM fetch WHERE source = ? AND http_status = 200 AND fetched_at >= ? LIMIT 1",
        (source, start.isoformat(timespec="seconds")),
    ).fetchone()
    return row is not None
