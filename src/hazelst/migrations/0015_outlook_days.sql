-- The outlook's charts and daily maps: what each ensemble member brings, and the
-- expected flow over North America. Read only by outlook.load and outlook.flow.

-- Beside members_3in, which counts snow typed by temperature from this migration on
-- (sources.outlook.normalize_ensemble). NULL on rows stored before it.
ALTER TABLE ensemble_snow ADD COLUMN members_light INT; -- 1" to under 3" of snow at the snowiest mountain
ALTER TABLE ensemble_snow ADD COLUMN members_rain INT;  -- less snow, and rain at any mountain
ALTER TABLE ensemble_snow ADD COLUMN members_ice INT;   -- neither, and freezing rain at any mountain
ALTER TABLE ensemble_snow ADD COLUMN highs TEXT;        -- JSON: each member's mean summit high, deg F

-- The ensemble-mean flow at 18Z (fetch.source 'open_meteo_flow') on sources.outlook's
-- FLOW_LATS x FLOW_LONS grid: JSON rows, one per latitude, averaged over the models.
CREATE TABLE flow_day (
  fetch_id INT REFERENCES fetch,
  valid_date DATE,
  heights TEXT,                             -- 500 hPa geopotential height, m
  pressures TEXT,                           -- sea-level pressure, hPa
  PRIMARY KEY (fetch_id, valid_date)
) WITHOUT ROWID;
