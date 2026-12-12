-- The week-2 outlook's inputs (J55), collected once a day by ingest-forecast and read
-- only by outlook.load for the report's "Looking ahead" section.

-- CPC 8-14 day outlook at each mountain's point (fetch.source 'cpc_outlook').
CREATE TABLE cpc_outlook (
  fetch_id INT REFERENCES fetch, mountain TEXT REFERENCES mountain,
  variable TEXT,                            -- temp | precip
  issued DATE, valid_from DATE, valid_to DATE,
  category TEXT,                            -- above | below | near | ec (equal chances)
  prob REAL,                                -- percent
  PRIMARY KEY (fetch_id, mountain, variable)
) WITHOUT ROWID;

-- GEFS forecasts of the AO, NAO, and PNA: the newest init's members' mean per valid
-- date (fetch.source 'cpc_teleconnection').
CREATE TABLE teleconnection (
  fetch_id INT REFERENCES fetch,
  idx TEXT,                                 -- ao | nao | pna
  init_date DATE, valid_date DATE,
  mean REAL, members INT,
  PRIMARY KEY (fetch_id, idx, valid_date)
) WITHOUT ROWID;

-- Ensemble daily snow (fetch.source 'open_meteo_ensemble'): per model and local day, the
-- members with a value and those with 3" or more at any mountain's summit.
CREATE TABLE ensemble_snow (
  fetch_id INT REFERENCES fetch,
  model TEXT,                               -- gfs05 | ecmwf_ifs025
  valid_date DATE,
  members INT, members_3in INT,
  PRIMARY KEY (fetch_id, model, valid_date)
) WITHOUT ROWID;
