"""One unit for archived GFS and HRRR snowfall: 0.7 cm per mm of snow water.

Until the 2026-03-28 18Z model runs, Open-Meteo stored GFS and HRRR snow water
as precipitation x frozen percent x 0.7 and its API multiplied by 0.7 again
(open-meteo commit a8d928976 removed the first factor). The archive was not
rewritten, so its earlier hours hold 0.7 of the snowfall the same forecast
would have today (data-sources.md, "GFS and HRRR snowfall unit"). Every other
stored model has one unit throughout.

The factor belongs to the model run, so the first hour in today's unit moves
one day per Previous Runs lead day. Historical Forecast takes the newest run
before each hour.

`forecast_hourly.snowfall_in` always holds today's unit: the backfill
normalizers call `to_current_unit` on each response, and migration 0009
converted the rows stored before it, once. Raw responses in `fetch` keep the
unit they were served in. Precipitation was never scaled and is not changed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

OLD_FACTOR = 0.7
# The first GFS and HRRR runs stored without the extra factor.
FIRST_RUN = datetime(2026, 3, 28, 18, tzinfo=UTC)
PREVIOUS_RUNS_MODELS: frozenset[str] = frozenset({"gfs_global", "gfs_seamless", "ncep_hrrr_conus"})
# First Historical Forecast hour in today's unit (the only such model it may store).
HISTORICAL_FIRST_HOUR: dict[str, datetime] = {"ncep_hrrr_conus": FIRST_RUN - timedelta(hours=1)}


def previous_runs_first_hour(model: str, lead_day: int) -> datetime | None:
    """The first `_previous_day{lead_day}` hour in today's unit; None if never scaled."""
    if model not in PREVIOUS_RUNS_MODELS:
        return None
    return FIRST_RUN + timedelta(days=lead_day)


def historical_first_hour(model: str) -> datetime | None:
    """The first Historical Forecast hour in today's unit; None if never scaled."""
    return HISTORICAL_FIRST_HOUR.get(model)


def to_current_unit(
    snowfall_in: float | None, valid_at: datetime, first_hour: datetime | None
) -> float | None:
    """A served snowfall value (as stored, 3 decimals) in today's unit."""
    if snowfall_in is None or first_hour is None or valid_at >= first_hour:
        return snowfall_in
    return round(snowfall_in / OLD_FACTOR, 3)
