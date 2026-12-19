"""Open-Meteo precipitation-type fields (J40): collected at every ingest.

Only the summit `weather_code` is read, by `derive` for each day's sky.

Three requests per elevation, sent one at a time after every existing source
is stored, each with its own variables (`GROUPS`): the global models, the
finer models, and NBM alone (its probabilities and snow level would be
undefined columns for the others, and Open-Meteo counts variables x models).
The rows go to `forecast_precip`, never `forecast_hourly`, and the fetches
carry their own `source`, so the snow numbers never see them.

`grid_cells()` reads the grid cell behind each model's series once
(`model_grid`). Open-Meteo picks the cell by elevation match, so summit and
base can come from different cells, and an `elevation=nan` request at the
mountain's own point can describe a third: the cell is located first, then its
elevation is read at the cell's own coordinates. See docs/design/data-sources.md.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

import httpx

from hazelst.config import Mountain
from hazelst.sources import open_meteo
from hazelst.sources.base import Fetched, SourceError, failed, get, utc_now
from hazelst.sources.open_meteo import ELEVATIONS, FT_PER_M, Elevation, NormalizeError

SOURCE = "open_meteo_precip"
GRID_SOURCE = "open_meteo_grid"

# Open-Meteo hourly variable -> (forecast_precip column, kind of value).
VARIABLES: dict[str, tuple[str, str]] = {
    "wet_bulb_temperature_2m": ("wet_bulb_f", "temp"),
    "temperature_850hPa": ("t850_f", "temp"),
    "temperature_925hPa": ("t925_f", "temp"),
    "freezing_level_height": ("freezing_level_ft", "height"),
    "weather_code": ("weather_code", "code"),
    "precipitation_type": ("precip_type", "code"),
    "snowfall_height": ("snow_level_ft", "height"),
    "snowfall_probability": ("snow_prob_pct", "percent"),
    "rain_probability": ("rain_prob_pct", "percent"),
    "freezing_rain_probability": ("freezing_rain_prob_pct", "percent"),
    "ice_pellets_probability": ("ice_pellets_prob_pct", "percent"),
    "snowfall_water_equivalent": ("snow_water_in", "water"),
}

NBM = "ncep_nbm_conus"
# One request carries every mountain; no retry storm: a missed run is recorded, not chased.
TIMEOUT_S = 15.0
RETRIES = 1
BUDGET_S = 60.0  # no request starts after this; the rest are recorded as skipped


@dataclass(frozen=True)
class Group:
    """One request per elevation: these models, these variables, these days."""

    name: str
    models: tuple[str, ...]
    variables: tuple[str, ...]
    forecast_days: int


GROUPS: tuple[Group, ...] = (
    # 850 hPa and the freezing level of these models are in forecast_hourly.
    Group(
        "global",
        open_meteo.MODELS,
        (
            "wet_bulb_temperature_2m",
            "temperature_925hPa",
            "weather_code",
            "precipitation_type",
        ),
        open_meteo.FORECAST_DAYS,
    ),
    Group(
        "fine",
        tuple(m for m in open_meteo.FINE_MODELS if m != NBM),
        (
            "wet_bulb_temperature_2m",
            "temperature_850hPa",
            "temperature_925hPa",
            "freezing_level_height",
            "weather_code",
        ),
        open_meteo.FINE_FORECAST_DAYS,
    ),
    Group(
        "nbm",
        (NBM,),
        (
            "wet_bulb_temperature_2m",
            "weather_code",
            "snowfall_height",
            "snowfall_probability",
            "rain_probability",
            "freezing_rain_probability",
            "ice_pellets_probability",
            "snowfall_water_equivalent",  # native liquid ratio: not derivable for NBM
        ),
        open_meteo.FORECAST_DAYS,
    ),
)
# 6 AM local falls on the day before the current GMT date in the evening.
PAST_DAYS = 1


class PrecipRow(NamedTuple):
    """One `forecast_precip` row, in column order after `fetch_id`."""

    mountain: str
    model: str
    elevation: str
    valid_at: str
    lead_h: int | None
    wet_bulb_f: float | None = None
    t850_f: float | None = None
    t925_f: float | None = None
    freezing_level_ft: int | None = None
    weather_code: int | None = None
    precip_type: int | None = None
    snow_level_ft: int | None = None
    snow_prob_pct: int | None = None
    rain_prob_pct: int | None = None
    freezing_rain_prob_pct: int | None = None
    ice_pellets_prob_pct: int | None = None
    snow_water_in: float | None = None


# --- fetch --------------------------------------------------------------------------


def group_params(
    mountains: Sequence[Mountain], elevation: Elevation, group: Group
) -> dict[str, Any]:
    params = open_meteo.forecast_params(mountains, elevation, group.models)
    params.update(
        {
            "hourly": ",".join(group.variables),
            "past_days": PAST_DAYS,
            "forecast_days": group.forecast_days,
        }
    )
    return params


def fetch(
    client: httpx.Client,
    mountains: Sequence[Mountain],
    *,
    budget_s: float = BUDGET_S,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[Fetched]:
    """Every group at summit and base, one request at a time. A request that gets no
    response, or is not sent because `budget_s` is spent, comes back with status 0 and
    `meta.error`; nothing raises."""
    started = monotonic()
    keys = [m.key for m in mountains]
    out: list[Fetched] = []
    for group in GROUPS:
        for elevation in ELEVATIONS:
            params = group_params(mountains, elevation, group)
            meta = {
                "elevation": elevation,
                "mountains": keys,
                "models": list(group.models),
                "group": group.name,
            }
            url = open_meteo.FORECAST_URL
            if monotonic() - started > budget_s:
                out.append(failed(SOURCE, url, params, meta, "not sent: time budget spent"))
                continue
            try:
                out.append(
                    get(
                        client,
                        SOURCE,
                        url,
                        params,
                        meta=meta,
                        retries=RETRIES,
                        timeout_s=TIMEOUT_S,
                    )
                )
            except Exception as exc:  # one request never loses the others
                error = f"{type(exc).__name__}: {exc}"
                out.append(failed(SOURCE, url, params, meta, error))
    return out


def label(fetched: Fetched) -> str:
    """Fixture file name."""
    return f"precip-{fetched.meta['elevation']}-{fetched.meta['group']}"


# --- normalize ----------------------------------------------------------------------


def _convert(value: float, unit: str, kind: str) -> float | int:
    if kind == "temp" and unit == "°F":
        return round(value, 3)
    if kind == "temp" and unit == "°C":
        return round(value * 9 / 5 + 32, 3)
    if kind == "height" and unit == "ft":
        return round(value)
    if kind == "height" and unit == "m":
        return round(value * FT_PER_M)
    if kind == "percent" and unit == "%":
        return round(value)
    if kind == "code" and unit in ("", "wmo code"):
        return int(value)
    if kind == "water" and unit == "inch":
        return round(value, 4)
    if kind == "water" and unit == "mm":
        return round(value / 25.4, 4)
    raise NormalizeError(f"unexpected unit {unit!r} for {kind}")


def normalize(
    fetched: Fetched, issued: Mapping[str, datetime], *, since: str | None = None
) -> list[PrecipRow]:
    """Rows for every mountain, model, and hour with at least one value.

    A variable the model does not provide (`undefined`, or absent) is NULL.
    `issued` maps each model to its run time (`lead_h` is NULL without one);
    `since` (`valid_at` text) drops earlier hours.
    """
    data = fetched.json()
    locations: list[dict[str, Any]] = data if isinstance(data, list) else [data]
    keys = [str(k) for k in fetched.meta["mountains"]]
    models = [str(m) for m in fetched.meta["models"]]
    elevation = str(fetched.meta["elevation"])
    if len(locations) != len(keys):
        raise NormalizeError(f"{len(locations)} locations for {len(keys)} mountains")
    rows: list[PrecipRow] = []
    for key, loc in zip(keys, locations, strict=True):
        if loc.get("utc_offset_seconds", 0) != 0:
            raise NormalizeError("expected GMT times")
        hourly: dict[str, list[Any]] = loc["hourly"]
        units: dict[str, str] = loc.get("hourly_units", {})
        times = [open_meteo.valid_at(t) for t in hourly["time"]]
        texts = [open_meteo.isoformat(t) for t in times]
        for model in models:
            columns: dict[str, list[float | int | None]] = {}
            for var, (column, kind) in VARIABLES.items():
                name = var if len(models) == 1 else f"{var}_{model}"
                values = hourly.get(name)
                unit = units.get(name, "undefined")
                if values is None or unit == "undefined":
                    continue
                columns[column] = [None if v is None else _convert(v, unit, kind) for v in values]
            run = issued.get(model)
            for i, valid in enumerate(times):
                values_at: dict[str, Any] = {c: series[i] for c, series in columns.items()}
                if all(v is None for v in values_at.values()):
                    continue
                if since is not None and texts[i] < since:
                    continue
                lead = round((valid - run).total_seconds() / 3600) if run else None
                rows.append(PrecipRow(key, model, elevation, texts[i], lead, **values_at))
    return rows


def store(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[PrecipRow]) -> dict[str, int]:
    """Insert one fetch's rows; returns the rows written per model."""
    columns = ("fetch_id", *PrecipRow._fields)
    params = [(fetch_id, *r) for r in rows]
    conn.executemany(
        f"INSERT OR REPLACE INTO forecast_precip ({', '.join(columns)})"
        f" VALUES ({', '.join('?' for _ in columns)})",
        params,
    )
    return dict(Counter(str(p[2]) for p in params))


# --- grid cells (reference data) ---------------------------------------------------------

# Open-Meteo returns the cell's coordinates; a cell read back at them must be the same one.
SAME_CELL_DEG = 0.001
GRID_PAUSE_S = 2.0


class GridRow(NamedTuple):
    """One `model_grid` row, in column order after `fetch_id`, and the request behind it."""

    model: str
    mountain: str
    elevation: str
    requested_ft: int
    grid_lat: float
    grid_lon: float
    grid_elev_ft: int | None


def _grid_params(
    model: str, lat: Iterable[float], lon: Iterable[float], elev: str
) -> dict[str, Any]:
    return {
        "latitude": ",".join(str(v) for v in lat),
        "longitude": ",".join(str(v) for v in lon),
        "elevation": elev,
        "hourly": "temperature_2m",
        "models": model,
        "timezone": "GMT",
        "forecast_days": 1,
    }


def grid_cells(
    client: httpx.Client,
    mountains: Sequence[Mountain],
    *,
    pause: Callable[[float], None] = time.sleep,
) -> tuple[list[tuple[Fetched, Fetched, list[GridRow]]], dict[str, str]]:
    """Each model's cell for every mountain at summit and base, and the cell's elevation.

    Two requests per model: the cells chosen for the requested elevations, then
    `elevation=nan` at those cells' coordinates. Returns (both fetches, the rows)
    per model, and the models that failed. A cell that does not read back at the same
    coordinates keeps its location with `grid_elev_ft` NULL.
    """
    points = [
        (m, e, m.summit_ft if e == "summit" else m.base_ft) for e in ELEVATIONS for m in mountains
    ]
    out: list[tuple[Fetched, Fetched, list[GridRow]]] = []
    errors: dict[str, str] = {}
    for model in open_meteo.KNOWN_MODELS:
        meta = {"model": model, "points": [[m.key, e] for m, e, _ in points]}
        try:
            located = get(
                client,
                GRID_SOURCE,
                open_meteo.FORECAST_URL,
                _grid_params(
                    model,
                    (m.lat for m, _, _ in points),
                    (m.lon for m, _, _ in points),
                    ",".join(str(round(ft / FT_PER_M)) for _, _, ft in points),
                ),
                meta={**meta, "step": "locate"},
            )
            pause(GRID_PAUSE_S)
            if located.http_status != 200:
                raise NormalizeError(f"locate: HTTP {located.http_status}")
            cells = located.json()
            read = get(
                client,
                GRID_SOURCE,
                open_meteo.FORECAST_URL,
                _grid_params(
                    model,
                    (c["latitude"] for c in cells),
                    (c["longitude"] for c in cells),
                    ",".join("nan" for _ in cells),
                ),
                meta={**meta, "step": "elevation"},
            )
            pause(GRID_PAUSE_S)
            if read.http_status != 200:
                raise NormalizeError(f"elevation: HTTP {read.http_status}")
            rows = []
            for (m, e, ft), cell, back in zip(points, cells, read.json(), strict=True):
                same = all(
                    abs(cell[k] - back[k]) < SAME_CELL_DEG for k in ("latitude", "longitude")
                )
                elev = back.get("elevation") if same else None
                rows.append(
                    GridRow(
                        model,
                        m.key,
                        e,
                        ft,
                        round(cell["latitude"], 5),
                        round(cell["longitude"], 5),
                        None if elev is None else round(elev * FT_PER_M),
                    )
                )
            out.append((located, read, rows))
        except (SourceError, NormalizeError, KeyError, TypeError, ValueError) as exc:
            errors[model] = f"{type(exc).__name__}: {exc}"
    return out, errors


def store_grid(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[GridRow]) -> int:
    now = utc_now()
    params = [(fetch_id, now, *r) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO model_grid (fetch_id, checked_at, model, mountain, elevation,"
        " requested_ft, grid_lat, grid_lon, grid_elev_ft) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params,
    )
    return len(params)
