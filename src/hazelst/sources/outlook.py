"""The week-2 outlook's inputs (J55): CPC's 8-14 day outlook, the GEFS forecasts of the
AO, NAO, and PNA, the ensembles' daily weather, and the ensemble-mean flow over North
America. data-sources.md, "Outlook (J55)".

All four are collected once a day by `ingest-forecast` (`jobs.collect_outlook`),
never fail an ingest, and are read only by `outlook.load` and `outlook.flow` for the
report's "Looking ahead" section.

- **CPC 8-14 day outlook**: NOAA's map service, layer 0 (temperature) and 1
  (precipitation), queried at each mountain's point. One feature per point: the
  category (`Above`, `Below`, `Normal`, or `EC`, equal chances) and its probability.
- **Teleconnections**: CPC's daily GEFS index forecasts (`norm.daily.<idx>.gefs.*.csv`:
  lead, member, init date, value, valid date). Only the newest init is kept, as the
  members' mean per valid date.
- **Ensemble days**: Open-Meteo's Ensemble API, 3-hourly liquid and temperature and the
  daily high at every summit for GEFS 0.5° (31 members, 35 days) and ECMWF ENS 0.25° (51
  members, 15 days). Kept per model and day: how many members have 3″ or more of snow at
  any mountain, how many a lighter snow, rain, or ice, and each member's mean summit high.
  The liquid is typed here by temperature: the API's own `rain` and `snowfall` call much
  of the ensembles' precipitation rain at summits well below freezing.
- **Flow**: the same API's ensemble means of 500 hPa height and sea-level pressure on a
  5° by 10° grid over North America. Kept per day: both fields at 18Z, averaged over the models.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple

import httpx

from hazelst.config import Mountain
from hazelst.sources.base import Fetched, get
from hazelst.sources.open_meteo import FT_PER_M, NormalizeError
from hazelst.tags import FREEZING_F, WARM_F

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
LIGHT_IN = 1.0  # a lighter snow day: this much, under SIGNAL_IN
RAIN_IN = 0.1  # a rain day: under LIGHT_IN of snow and this much rain at any mountain
ICE_IN = 0.05  # an ice day: neither, and this much freezing rain at any mountain
SNOW_RATIO = 10.0  # inches of snow per inch of cold liquid (resorts report 9-15)
LIQUID, TEMP, T850 = "precipitation", "temperature_2m", "temperature_850hPa"
HIGH = "temperature_2m_max"
STEP = timedelta(hours=3)
TIMEZONE = "America/New_York"

FLOW_SOURCE = "open_meteo_flow"
FLOW_MODELS = ("ecmwf_ifs025_ensemble_mean", "ncep_gefs_ensemble_mean_seamless")
# 180 points: about 193 of Open-Meteo's 600 weighted calls a minute, beside the forecast's 160.
FLOW_LATS = tuple(range(20, 80, 5))
FLOW_LONS = tuple(range(-180, -30, 10))
FLOW_HOUR = "18:00"  # UTC: early afternoon in New England
HEIGHT = "geopotential_height_500hPa"
PRESSURE = "pressure_msl"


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
    members_light: int
    members_rain: int
    members_ice: int
    highs: list[int]  # each member's mean summit high, °F


class FlowRow(NamedTuple):
    valid_date: str
    heights: list[list[int]]  # m: a row per FLOW_LATS, a value per FLOW_LONS
    pressures: list[list[int]]  # hPa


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
        "hourly": f"{LIQUID},{TEMP},{T850}",
        "temporal_resolution": "hourly_3",
        "daily": HIGH,
        "models": ",".join(ENSEMBLE_MODELS),
        "forecast_days": ENSEMBLE_DAYS,
        "timezone": TIMEZONE,
        "precipitation_unit": "inch",
        "temperature_unit": "fahrenheit",
    }


def fetch_ensemble(client: httpx.Client, mountains: Sequence[Mountain]) -> Fetched:
    return get(
        client,
        ENSEMBLE_SOURCE,
        ENSEMBLE_URL,
        ensemble_params(mountains),
        meta={"mountains": [m.key for m in mountains]},
    )


def flow_params() -> dict[str, Any]:
    points = [(lat, lon) for lat in FLOW_LATS for lon in FLOW_LONS]
    return {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lon) for _, lon in points),
        "hourly": f"{HEIGHT},{PRESSURE}",
        "models": ",".join(FLOW_MODELS),
        "forecast_days": ENSEMBLE_DAYS,
        "temporal_resolution": "hourly_6",
    }


def fetch_flow(client: httpx.Client) -> Fetched:
    return get(client, FLOW_SOURCE, ENSEMBLE_URL, flow_params())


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


def _day_amounts(
    hourly: dict[str, list[float | None]], member: str, steps: Iterable[int]
) -> tuple[float, float, float] | None:
    """One member's (snow, rain, ice) inches over a day's steps at one summit, by the day
    cells' temperature rules (`tags.hour_flags`): rain above 33 °F, ice under a warm layer,
    else snow. None without a value."""
    snow = rain = ice = 0.0
    seen = False
    for i in steps:
        liquid, temp = hourly[LIQUID + member][i], hourly[TEMP + member][i]
        aloft = hourly[T850 + member][i]
        if liquid is None or temp is None:
            continue
        seen = True
        if temp > WARM_F:
            rain += liquid
        elif aloft is not None and aloft > FREEZING_F:
            ice += liquid
        else:
            snow += liquid * SNOW_RATIO
    return (snow, rain, ice) if seen else None


def normalize_ensemble(fetched: Fetched) -> list[EnsembleRow]:
    """Per model and day, the members with a value and what each brings at the mountain
    with the most of it: snow (`SIGNAL_IN` or more, or `LIGHT_IN` up to it), else rain,
    else ice. A member counts once."""
    try:
        data = fetched.json()
        blocks = data if isinstance(data, list) else [data]
        steps: dict[str, list[int]] = defaultdict(list)
        for i, at in enumerate(blocks[0]["hourly"]["time"]):
            # A step's liquid fell in the 3 hours before its time: midnight's, the day before.
            steps[(datetime.fromisoformat(at) - STEP).date().isoformat()].append(i)
        rows: list[EnsembleRow] = []
        for model, suffix in ENSEMBLE_MODELS.items():
            members = [
                k.removeprefix(LIQUID)
                for k in blocks[0]["hourly"]
                if k == f"{LIQUID}_{suffix}"
                or (k.startswith(f"{LIQUID}_member") and k.endswith(f"_{suffix}"))
            ]
            for d, day in enumerate(blocks[0]["daily"]["time"]):
                present = big = light = rain = ice = 0
                highs: list[int] = []
                for member in members:
                    amounts = [
                        a
                        for b in blocks
                        if (a := _day_amounts(b["hourly"], member, steps.get(day, [])))
                    ]
                    if not amounts:
                        continue
                    present += 1
                    snow_in, rain_in, ice_in = (max(kind) for kind in zip(*amounts, strict=True))
                    if snow_in >= SIGNAL_IN:
                        big += 1
                    elif snow_in >= LIGHT_IN:
                        light += 1
                    elif rain_in >= RAIN_IN:
                        rain += 1
                    elif ice_in >= ICE_IN:
                        ice += 1
                    high = [v for b in blocks if (v := b["daily"][HIGH + member][d]) is not None]
                    if high:
                        highs.append(round(sum(high) / len(high)))
                if present:
                    rows.append(EnsembleRow(model, day, present, big, light, rain, ice, highs))
        return rows
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise NormalizeError(f"ensemble {fetched.url}: {exc}") from exc


def normalize_flow(fetched: Fetched) -> list[FlowRow]:
    """Per day, both fields at `FLOW_HOUR`, averaged over the models that reach it.

    A day no model covers at every point is left out."""
    try:
        points = fetched.json()
        if len(points) != len(FLOW_LATS) * len(FLOW_LONS):
            raise NormalizeError(f"{len(points)} points")
        rows: list[FlowRow] = []
        for i, at in enumerate(points[0]["hourly"]["time"]):
            day, _, hour = at.partition("T")
            if hour != FLOW_HOUR:
                continue
            fields: list[list[list[int]]] = []
            for name in (HEIGHT, PRESSURE):
                means: list[int] = []
                for p in points:
                    values = [
                        v for m in FLOW_MODELS if (v := p["hourly"][f"{name}_{m}"][i]) is not None
                    ]
                    if values:
                        means.append(round(sum(values) / len(values)))
                if len(means) == len(points):
                    width = len(FLOW_LONS)
                    fields.append([means[j : j + width] for j in range(0, len(means), width)])
            if len(fields) == 2:
                rows.append(FlowRow(day, *fields))
        return rows
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise NormalizeError(f"flow {fetched.url}: {exc}") from exc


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
    params = [(fetch_id, *r[:-1], json.dumps(r.highs)) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO ensemble_snow (fetch_id, model, valid_date, members, members_3in,"
        " members_light, members_rain, members_ice, highs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params,
    )
    return len(params)


def store_flow(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[FlowRow]) -> int:
    params = [
        (fetch_id, r.valid_date, json.dumps(r.heights), json.dumps(r.pressures)) for r in rows
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO flow_day (fetch_id, valid_date, heights, pressures)"
        " VALUES (?, ?, ?, ?)",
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
