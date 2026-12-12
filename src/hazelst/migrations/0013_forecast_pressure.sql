-- Sea-level pressure at fixed points around New England (J54): the storm track check.
-- One row per fetch, point, model, and hour; fetch.source 'open_meteo_track'. Read by
-- derive for the storms' model track only.
CREATE TABLE forecast_pressure (
  fetch_id INT REFERENCES fetch,
  point TEXT,                               -- open_meteo_track.POINTS key
  model TEXT,
  valid_at TEXT,
  pressure_hpa REAL,
  PRIMARY KEY (fetch_id, point, model, valid_at)
) WITHOUT ROWID;
