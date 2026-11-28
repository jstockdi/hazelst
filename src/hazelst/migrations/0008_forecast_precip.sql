-- Precipitation-type fields from Open-Meteo (J40, decisions row 37). Collection only: a side
-- table, so every reader of forecast_hourly is unchanged. One row per fetch, mountain, model,
-- elevation, and hour with at least one value; a field the model does not provide is NULL.
-- 850 hPa temperature and the freezing level of the global models stay in forecast_hourly.
-- The model run is valid_at - lead_h.
CREATE TABLE forecast_precip (
  fetch_id INT REFERENCES fetch, mountain TEXT REFERENCES mountain,
  model TEXT, elevation TEXT,               -- as forecast_hourly
  valid_at TEXT, lead_h INT,
  wet_bulb_f REAL, t850_f REAL, t925_f REAL,
  freezing_level_ft INT,
  weather_code INT,                         -- WMO code
  precip_type INT,                          -- ECMWF IFS 0.25 only: ptype, the model's grid cell
  snow_level_ft INT,                        -- NBM only, as the rest
  snow_prob_pct INT, rain_prob_pct INT, freezing_rain_prob_pct INT, ice_pellets_prob_pct INT,
  snow_water_in REAL,
  PRIMARY KEY (fetch_id, mountain, model, elevation, valid_at)
) WITHOUT ROWID;

-- The grid cell Open-Meteo serves for each model, mountain, and requested elevation, and that
-- cell's elevation. Reference data from `hazelst elevations model-grid`; a rerun adds rows,
-- and the newest checked_at at or before a fetch applies to it.
CREATE TABLE model_grid (
  model TEXT, mountain TEXT REFERENCES mountain,
  elevation TEXT,                           -- summit | base: the cell chosen depends on it
  checked_at TEXT,
  fetch_id INT REFERENCES fetch,            -- the elevation=nan request
  requested_ft INT,
  grid_lat REAL, grid_lon REAL, grid_elev_ft INT,
  PRIMARY KEY (model, mountain, elevation, checked_at)
);
