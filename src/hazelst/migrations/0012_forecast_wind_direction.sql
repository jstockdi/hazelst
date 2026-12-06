-- 10 m wind direction per model-hour (J53), degrees the wind blows from, for the page's
-- hour-by-hour sheet. NULL on rows stored before J53 and for models that do not serve it.
ALTER TABLE forecast_hourly ADD COLUMN wd10 REAL;
