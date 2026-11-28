-- One unit for archived GFS and HRRR snowfall (J41, decisions row 38): rows from model runs
-- before 2026-03-28 18Z hold 0.7 of today's snowfall. Backfills from here on are converted
-- as they are read (sources/snow_unit.py), so this runs once, on the rows already stored.
UPDATE forecast_hourly SET snowfall_in = round(snowfall_in / 0.7, 3)
WHERE fetch_id IN (SELECT id FROM fetch WHERE source = 'open_meteo_previous_runs')
  AND model IN ('gfs_global', 'gfs_seamless', 'ncep_hrrr_conus')
  AND snowfall_in > 0
  AND valid_at < CASE lead_h
    WHEN 0 THEN '2026-03-29T18:00:00+00:00'
    WHEN 24 THEN '2026-03-30T18:00:00+00:00'
    WHEN 48 THEN '2026-03-31T18:00:00+00:00'
    WHEN 72 THEN '2026-04-01T18:00:00+00:00'
    WHEN 96 THEN '2026-04-02T18:00:00+00:00'
  END;
-- HRRR short-lead rows a database from before J34 may still hold.
UPDATE forecast_hourly SET snowfall_in = round(snowfall_in / 0.7, 3)
WHERE fetch_id IN (SELECT id FROM fetch WHERE source = 'open_meteo_historical_forecast')
  AND model = 'ncep_hrrr_conus'
  AND snowfall_in > 0
  AND valid_at < '2026-03-28T17:00:00+00:00';
