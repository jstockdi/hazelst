"""Sea-level pressure at fixed points around New England (J54): the storm track check.

One request per ingest: GFS `pressure_msl` at `POINTS`, from one past day through
the forecast. `storms.model_track` reads where each storm's low passes from which
point's pressure falls furthest below its own median. The rows go to
`forecast_pressure`; the fetch carries its own `source`, so no reader of the
forecast sees it. Collection never fails an ingest: a failure is recorded in
`fetch` and the storms carry no model track.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, NamedTuple

import httpx

from hazelst.sources.base import Fetched, get
from hazelst.sources.open_meteo import FORECAST_URL, NormalizeError

SOURCE = "open_meteo_track"
MODEL = "gfs_global"
VARIABLE = "pressure_msl"
PAST_DAYS = 1
FORECAST_DAYS = 7

# Point -> (lat, lon). The benchmark and the Gulf of Maine are the coastal track; Albany
# the Hudson (inland runner); Massena and Montreal the St. Lawrence Valley.
POINTS: dict[str, tuple[float, float]] = {
    "benchmark": (40.0, -70.0),
    "gulf_of_maine": (43.5, -68.5),
    "albany": (42.65, -73.75),
    "massena": (44.93, -74.89),
    "montreal": (45.5, -73.57),
}


class PressureRow(NamedTuple):
    point: str
    model: str
    valid_at: str  # ISO 8601 UTC, "2026-12-12T06:00:00+00:00"
    pressure_hpa: float


def params() -> dict[str, Any]:
    return {
        "latitude": ",".join(str(lat) for lat, _ in POINTS.values()),
        "longitude": ",".join(str(lon) for _, lon in POINTS.values()),
        "hourly": VARIABLE,
        "models": MODEL,
        "timezone": "GMT",
        "past_days": PAST_DAYS,
        "forecast_days": FORECAST_DAYS,
    }


def fetch(client: httpx.Client) -> Fetched:
    return get(client, SOURCE, FORECAST_URL, params(), meta={"points": list(POINTS)})


def normalize(fetched: Fetched) -> list[PressureRow]:
    """One row per point and hour with a value; points in `POINTS` order."""
    try:
        data = fetched.json()
        blocks = data if isinstance(data, list) else [data]
        if len(blocks) != len(POINTS):
            raise NormalizeError(f"{len(blocks)} locations for {len(POINTS)} points")
        rows: list[PressureRow] = []
        for point, block in zip(POINTS, blocks, strict=True):
            hourly = block["hourly"]
            for when, value in zip(hourly["time"], hourly[VARIABLE], strict=True):
                if value is None:
                    continue
                at = datetime.fromisoformat(when).replace(tzinfo=UTC)
                rows.append(PressureRow(point, MODEL, at.isoformat(), float(value)))
        return rows
    except (KeyError, TypeError, ValueError) as exc:
        raise NormalizeError(f"track {fetched.url}: {exc}") from exc


def store(conn: sqlite3.Connection, fetch_id: int, rows: Iterable[PressureRow]) -> int:
    params_ = [(fetch_id, *r) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO forecast_pressure (fetch_id, point, model, valid_at, pressure_hpa)"
        " VALUES (?, ?, ?, ?, ?)",
        params_,
    )
    return len(params_)
