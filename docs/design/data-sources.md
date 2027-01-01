# Data Sources

Rule: **every source is fetched and used as data.** No link-only sources — if
the pipeline cannot read it into the JSON, it is not in the report.

All sources below are free and keyless (NWS requires a `User-Agent` header).

## Forecast

| Source | Endpoint | Fields used | Feeds |
|--------|----------|-------------|-------|
| **Open-Meteo Forecast** | `api.open-meteo.com/v1/forecast` — one call per elevation for all mountains (comma-separated `latitude`/`longitude`/`elevation` in meters; response is a list); `precipitation_unit=inch`, `past_days=7` | Hourly `snowfall`, `precipitation`, `temperature_2m`, `wind_speed_10m`, `wind_gusts_10m`, `wind_direction_10m` (J53), `freezing_level_height`; pressure-level `wind_direction_850hPa`, `wind_speed_850hPa`, `temperature_850hPa`, `relative_humidity_850hPa`. `elevation=` set to summit, then base. Models: GFS global, ECMWF IFS 0.25°, GEM global (J34: the pure global models, not the `*_seamless` blends); a second call per elevation for the finer models (J29: ECMWF IFS 9 km, HRRR, HRDPS, NBM, AIFS; `snowfall`, `precipitation`, `temperature_2m`, and from J53 `wind_gusts_10m`, `wind_direction_10m`); then the precipitation-type fields (J40), collected only | 1d/3d/5d snow, ranges, temps, gusts, mixing, upslope tag; day-1 candidates (finer models); the page's hour-by-hour sheet (NBM, GFS where NBM has none; J53) |
| **NWS gridpoint** | `api.weather.gov/gridpoints/{office}/{x},{y}` (grid from `/points/{lat},{lon}`, cached) | `snowfallAmount`, `iceAccumulation` (mm, ISO-8601 intervals, ~3 days), `windGust` | Cross-check of 1d/3d totals; ice |
| **NWS alerts** | `api.weather.gov/alerts/active?point={lat},{lon}` | Event, headline, onset/expires | Cautions section |
| **NWS Area Forecast Discussion** | `api.weather.gov/products/types/AFD/locations/{BTV,ALY,GYX}` | Key Messages + Discussion text | Narrative: storm type, timing, mixing, confidence |
| **WPC discussions** | `api.weather.gov/products/types/{PMD,QPF}/...` (confirm product codes) | Short-range and winter-weather discussion text | Narrative: national storm track |

### Open-Meteo request details (verified 2026-11-26)

- Request: `timezone=GMT` (stored times are UTC; a local-time response uses one
  offset for the whole series, which is wrong across a DST change),
  `models=gfs_global,ecmwf_ifs025,gem_global` (J34; before it
  `gfs_seamless,ecmwf_ifs025,gem_seamless`, see "Seamless overlap (J34)"), `past_days=7`,
  `forecast_days=7`, `temperature_unit=fahrenheit`, `wind_speed_unit=mph`,
  `precipitation_unit=inch`. The same hourly variables are requested at summit
  and base. The raw response keeps every hour; `forecast_hourly` stores hours
  from 6 AM local on the ingest date onward (decisions row 31).
- `wind_direction_10m` (J53) is degrees the wind blows from, stored in
  `forecast_hourly.wd10`; rows from before J53 have NULL. Checked live
  2026-12-06: every model in both calls serves it hourly (AIFS's gusts are
  `undefined`), NBM's gusts and direction run hourly to the end of the
  3-day call.
- Units follow `hourly_units`, which normalize reads per variable: with these
  options `snowfall` and `precipitation` are inches, but `snow_depth` and
  `freezing_level_height` are **feet** (stored as inches and feet).
  `freezing_level_height` is `undefined` for ECMWF and GEM.
- Model run times: `api.open-meteo.com/data/{id}/static/meta.json`, fetched in
  every ingest and stored as `fetch` rows (`source = open_meteo_meta`).
  `last_run_initialisation_time` becomes `forecast_hourly.issued_at`.

  | Model | meta.json id |
  |-------|--------------|
  | `gfs_global` | `ncep_gfs013` |
  | `ecmwf_ifs025` | `ecmwf_ifs025` |
  | `gem_global` | `cmc_gem_gdps_15km` |
  | `ecmwf_ifs` (J29) | `ecmwf_ifs` |
  | `ncep_hrrr_conus` (J29) | `ncep_hrrr_conus` |
  | `gem_hrdps_continental` (J29) | `cmc_gem_hrdps` |
  | `ncep_nbm_conus` (J29) | `ncep_nbm_conus` |
  | `ecmwf_aifs025_single` (J29) | `ecmwf_aifs025_single` |

- GEM global moved to `cmc_gem_gdps_15km` (the Single Runs API names it);
  the old `cmc_gem_gdps/static/meta.json` stopped updating on 2026-05-26 (its
  `data_end_time` is 2026-06-05) while GEM data kept flowing. As a guard
  against the next rename: when a meta.json's `data_end_time` is before the
  fetch, its run time cannot describe the data served, so the run is
  **estimated** from the model's own cycle: the latest initialisation on `update_interval_seconds`
  that is available by the fetch time given the file's last observed delay
  (`last_run_availability_time − last_run_initialisation_time`). The ingest
  summary marks such run times `estimated: true`.
- Raw `fetch` rows: `params` is `{"query": {…}, "meta": {…}}`; for forecasts
  `meta` holds the elevation and the mountain keys in request order (the
  response list follows that order).
- Fixtures: `hazelst record open-meteo` writes each raw response to
  `tests/fixtures/open_meteo/<date>/<label>.json.gz`. With
  `--run MODEL=YYYY-MM-DDTHH:MM` (repeatable) it records one past run per
  model from the Single Runs API (`single-runs-api.open-meteo.com/v1/forecast`,
  `run=`), each response carrying its run time; `tests/fixtures/open_meteo/2026-11-25`
  holds GFS 06Z, ECMWF 06Z, and GEM 00Z, the runs behind the sample run.
  `gfs_seamless` from that API blends its own-cycle HRRR, not the latest HRRR
  the live API served that morning. These fixtures were relabeled
  `gfs_global` / `gem_global` in J34 (`tests/fixtures/open_meteo/README.md`).

### Seamless overlap (J34, measured 2026-11-27)

Open-Meteo's `*_seamless` ids blend models. The docs say the GEM API
combines "global and regional weather models … into a seamless prediction"
(HRDPS 2 days, RDPS 3.5 days, GEM Global 10 days) and the GFS API combines
GFS with high-resolution North American forecasts, without naming a
cut-over hour (open-meteo.com/en/docs/gem-api and gfs-api, read
2026-11-27). The data shows where: `gfs_seamless` serves HRRR for as long
as an HRRR run lasts, then GFS; `gem_seamless` serves HRDPS, then GEM
Regional, then GEM Global. The docs list no pure-global ids;
`gfs_global` and `gem_global` are confirmed by the API itself (below). Until J34 the global set was
`gfs_seamless,ecmwf_ifs025,gem_seamless`, so HRRR and HRDPS were inside the
model mean, `resort_ratio`, and their `snow_ratio` fits, and J29 added them
again as finer candidates. Measured by hourly `snowfall` and
`temperature_2m` equality:

| Where | Series | Identical | Notes |
|-------|--------|-----------|-------|
| Live `forecast_hourly` (fetches 3585 / 3587 and 3619 / 3621, 2026-11-27) | `gfs_seamless` vs `ncep_hrrr_conus`; `gem_seamless` vs `gem_hrdps_continental` | 88 of 91 common hours (53 of 56) at every mountain, through 2026-11-29T15Z (lead up to 51 h from the GFS run); the last three hours of the HRRR / HRDPS call differ | Killington summit day snow: 2.98″ / 7.63″ (Fri 27 / Sat 28) in both GFS series, 0.85″ / 6.34″ in both GEM series |
| Live Forecast API, Killington, 2026-11-27 | `gfs_seamless` vs `gfs_global`; `gem_seamless` vs `gem_global` | from 2026-11-29T19Z (after HRRR) and 2026-12-01T06Z (after HRDPS and GEM Regional) to the end | Day 1 of the seamless ids is never the global model |
| Previous Runs `previous_day1` (stored as the backfilled global models) | `gfs_seamless` vs `ncep_hrrr_conus`; `gem_seamless` vs `gem_hrdps_continental` | GFS = HRRR in 7,830 of 7,830 hours at each mountain (every hour with both, 2024-12-06..2026-04-30; none earlier); GEM = HRDPS in 11,064 of 11,073 at each mountain (2024-01-20..2026-04-30, Nov–Apr). Against the pure global ids: 0.6–1.2 % (GFS) and 0.5–1.4 % (GEM) of hours equal, all zero-snow hours | Hourly `snowfall_previous_day1` and `temperature_2m_previous_day1`, all eight summits, each Nov–Apr month. The backfilled "global" day 1 was HRRR + HRDPS at lead 24–48 h; the stored rows agree (2026-01, frank copy: 744 of 744 hours at every mountain) |
| Previous Runs, leads 2–5 (January 2026) | `gem_seamless` vs `gem_regional` / `gem_global`; `gfs_seamless` vs `gfs_global` | `gfs_seamless` = `gfs_global` at leads 2–5 (5,952 of 5,952 hours, all mountains); `gem_seamless` = `gem_regional` at lead 2 and `gem_global` at leads 3–5 (5,952 of 5,952 each) | |
| Historical Forecast | `gfs_seamless` vs `ncep_hrrr_conus`; `gem_seamless` vs `gem_hrdps_continental` | same totals in every probe window (Killington, Nov 2023 to Dec 2025) | `gfs_global` has no Historical Forecast data before 2024-12 |

`ecmwf_ifs025` and `ecmwf_ifs` (9 km) are the same IFS run on different
grids: 1–8 of 96 live hours are identical, so they are correlated but not one
series.

**Model ids per API** (snowfall at Killington summit, the 10th–12th of each
month 2023-11..2026-04, checked 2026-11-27):

| Model id | Forecast | Previous Runs `snowfall_previous_day1` | Historical Forecast `snowfall` |
|----------|----------|----------------------------------------|--------------------------------|
| `gfs_global` | yes (all ten variables; freezing level) | from 2024-12-06 | from 2024-12 |
| `gem_global` | yes (no freezing level) | from 2024-01-20 | from 2023-11 |
| `ecmwf_ifs025` | yes | never | from 2025-11-20 |
| `ncep_hrrr_conus` | yes (J29) | from 2024-12-06 | from 2023-11 |
| `gem_hrdps_continental` | yes (J29) | from 2024-01-20 | from 2023-11 |
| `ncep_nbm_conus` | yes (J29) | from 2024-12-06 | from 2024-10-08 |
| `ecmwf_ifs` | yes (J29) | from 2025-10 | from 2023-11 |
| `ecmwf_aifs025_single` | yes (J29) | never | from 2025-02-20 |

`gfs025` returns no data on either archive; `gfs013` equals `gfs_global`.
Previous Runs serves the unsuffixed 850 hPa variables and
`temperature_2m_previous_day1` for `gfs_global` and `gem_global` over the
whole backfill.

**Model set (decisions row 35).** The global set is `gfs_global`,
`ecmwf_ifs025`, `gem_global` live and in the backfill (Previous Runs at the
matching lead, as before). HRRR, HRDPS, and NBM are backfilled from Previous
Runs `previous_day1`, the same lead as the global models, instead of the
Historical Forecast's short-lead series; ECMWF 9 km and AIFS keep the
Historical Forecast (no lead archive before 2025-10). GEM at lead day 2
was GEM Regional (10 km) under `gem_seamless`; it is GEM Global now, so
every window uses one GEM. Stored rows of
`gfs_seamless` and `gem_seamless` stay (row 9) but no reader counts them
(`open_meteo.KNOWN_MODELS`).

### Storm track points (J54, verified live 2026-12-12)

One request per `ingest-forecast`, after the precipitation-type fields
(`sources/open_meteo_track.py`, `fetch.source = open_meteo_track`): GFS
(`models=gfs_global`) `hourly=pressure_msl` at five points in one call
(latitudes and longitudes comma-separated, `past_days=1`, `forecast_days=7`,
`timezone=GMT`), stored in `forecast_pressure`. About 26 KB per call. A
failure is recorded in `fetch` and never fails the ingest; the storms then
carry no model track. The Historical Forecast API serves the same variable for
past seasons (the test fixtures in `tests/fixtures/storms`).

| Point | Lat, lon | Stands for |
|-------|----------|------------|
| `benchmark` | 40.0, −70.0 | the coastal track (the 40/70 benchmark) |
| `gulf_of_maine` | 43.5, −68.5 | a coastal low redeveloping or passing east |
| `albany` | 42.65, −73.75 | the Hudson: an inland runner |
| `massena` | 44.93, −74.89 | the St. Lawrence Valley |
| `montreal` | 45.5, −73.57 | the St. Lawrence Valley, north of the border |

### Outlook (J55, verified live 2026-12-12)

Collected by `ingest-forecast` once a day: a source with a successful fetch on
the local date is skipped (`jobs.collect_outlook`). Collection only: a failure
is recorded in `fetch` and never fails the ingest; the outlook then leaves
that input out. Read by `outlook.load` and `outlook.flow` only.

| Input | Request | Kept |
|-------|---------|------|
| CPC 8–14 day outlook (`cpc_outlook`) | NOAA's map service `.../outlooks/cpc_8_14_day_outlk/MapServer/{0,1}/query`, layer 0 temperature and 1 precipitation, `geometry=<lon>,<lat>`, `esriGeometryPoint`, `inSR=4326`, `outFields=fcst_date,start_date,end_date,prob,cat`, `returnGeometry=false`, `f=json`: one request per mountain and layer (16). Updated daily at 3 PM ET | category (`Above` / `Below` / `Normal` / `EC` → `above` / `below` / `near` / `ec`) and probability (%), issue and valid dates (epoch ms, UTC dates) |
| Teleconnections (`cpc_teleconnection`) | `https://ftp.cpc.ncep.noaa.gov/cwlinks/norm.daily.{ao.gefs.z1000,nao.gefs.z500,pna.gefs.z500}.120days.csv`: `lead,member,time,<idx>_index,valid_time`, 120 days of inits × 16 leads × 31 members (~2.7 MB each, ~0.9 MB gzipped). The newest init is a day before the fetch | the newest init's members' mean per valid date (16 rows per index) |
| Ensemble days (`open_meteo_ensemble`) | `https://ensemble-api.open-meteo.com/v1/ensemble`, every mountain's summit in one call, `hourly=precipitation,temperature_2m,temperature_850hPa` at `temporal_resolution=hourly_3` (each value is the sum of the 3 hours before its time, so midnight's belongs to the day before; totals within 0.5% of hourly), `daily=temperature_2m_max`, `models=gfs05,ecmwf_ifs025`, `forecast_days=15`, `timezone=America/New_York`, inches and °F. GEFS 0.25° (`gfs025`) stops at day 10, so the 0.5° GEFS (35 days) is used; ECMWF ENS covers 15 days. Variables are `<name>_<suffix>` (control) and `<name>_memberNN_<suffix>` with suffixes `ncep_gefs05` (31 members) and `ecmwf_ifs025_ensemble` (51) | per model and day: members with a value, and how many bring 3″ or more of snow at any mountain, a lighter snow, rain, or ice (forecast-method.md, Outlook); each member's mean summit high |
| Flow (`open_meteo_flow`) | the same endpoint, `hourly=geopotential_height_500hPa,pressure_msl` at `temporal_resolution=hourly_6`, `models=ecmwf_ifs025_ensemble_mean,ncep_gefs_ensemble_mean_seamless`, at 180 points: 20–75° N every 5°, 180–40° W every 10°. Call weight about 193 of the 600 a minute; a 5° by 5° grid (360) right after other calls returned HTTP 429 | per day, both fields at 18Z, averaged over the models that cover every point |

The API's own ensemble `rain` and `snowfall` are not used. On 2026-12-31, 45% of
GEFS `rain` and 81% of ECMWF `rain` over days 1–15 fell at summits at or below
32 °F, so a snow day could count as rain and a 3″ day as less.

### Precipitation-type fields (J40, verified live 2026-11-28)

Collected at every `ingest-forecast`, at summit and base, into
`forecast_precip`; **nothing reads them** (decisions row 37).
`sources/open_meteo_precip.py`: six requests (`fetch.source =
open_meteo_precip`), one at a time, sent after every other forecast source is
stored. Same options as the forecast call, `past_days=1`.

| Request (summit, base) | Models | Variables | Days | Weight each |
|---|---|---|---|---|
| `global` | `gfs_global`, `ecmwf_ifs025`, `gem_global` | `wet_bulb_temperature_2m`, `temperature_925hPa`, `weather_code`, `precipitation_type` | 7 | 9.6 |
| `fine` | `ecmwf_ifs`, `ncep_hrrr_conus`, `gem_hrdps_continental`, `ecmwf_aifs025_single` | `wet_bulb_temperature_2m`, `temperature_850hPa`, `temperature_925hPa`, `freezing_level_height`, `weather_code` | 3 (as J29) | 16 |
| `nbm` | `ncep_nbm_conus` | `wet_bulb_temperature_2m`, `weather_code`, `snowfall_height`, `snowfall_probability`, `rain_probability`, `freezing_rain_probability`, `ice_pellets_probability`, `snowfall_water_equivalent` | 7 | 8 |

Which model serves which field (hours with a value; `—` is `undefined`, stored
NULL). The same cells are filled at summit and base.

| Model | wet bulb | 850 hPa | 925 hPa | freezing level | `weather_code` | `precipitation_type` | snow level, four probabilities, snow water |
|---|---|---|---|---|---|---|---|
| `gfs_global` | ✓ | `forecast_hourly` | ✓ | `forecast_hourly` | ✓ | — | — |
| `ecmwf_ifs025` | ✓ | `forecast_hourly` | ✓ | — | ✓ | ✓ | — |
| `gem_global` | ✓ | `forecast_hourly` | ✓ | — | ✓ | — | — |
| `ecmwf_ifs` (9 km) | ✓ | — | — | — | ✓ | — (accepted, all null; not requested) | — |
| `ncep_hrrr_conus` | ✓ | ✓ | ✓ | ✓ | ✓ | — | — |
| `gem_hrdps_continental` | ✓ | ✓ | ✓ | — | ✓ | — | — |
| `ncep_nbm_conus` | ✓ | — | — | — | ✓ | — | ✓ |
| `ecmwf_aifs025_single` | ✓ | ✓ | ✓ | — | ✓ | — | — |

- **Failures.** A request that gets no response, or is not sent because the
  step's 60 s budget is spent, is stored as a `fetch` row with
  `http_status = 0` and `params.meta.error`; an HTTP error or an unreadable
  response keeps its status, body, and the same `error`. The step's log line
  and the run summary (`open_meteo_precip`) list every error. A failure never
  fails the ingest, and a success does not count as a forecast source. One
  retry, 15 s timeout.
- **`precipitation_type`** (ECMWF parameter `ptype`) follows
  [GRIB2 code table 4.201](https://codes.ecmwf.int/grib/format/grib2/ctables/4/201/);
  Open-Meteo lists the codes the IFS uses
  ([ECMWF API docs](https://open-meteo.com/en/docs/ecmwf-api), read 2026-11-28):

  | Code | Meaning | Code | Meaning |
  |---|---|---|---|
  | 0 | no precipitation | 6 | wet snow |
  | 1 | rain | 7 | mixture of rain and snow |
  | 3 | freezing rain | 8 | ice pellets |
  | 5 | snow | 12 | freezing drizzle |

  - It describes the **model's grid cell, not the summit**: identical in
    1,344 of 1,344 hours requested at summit and at base elevation (all eight
    mountains, 7 days), and 1 (rain) in 187 wet hours with the summit's
    adjusted 2 m temperature below 0 °C.
  - Only native steps carry a code. ECMWF's steps are 3-hourly to 144 h and
    6-hourly after; Open-Meteo interpolates the hours between with its default
    Hermite curve (`EcmwfVariable.swift`, `interpolation`), so they also hold
    −1, 2, 4, 9, 10, and 11, which are not IFS codes. Through 144 h the
    3-hourly steps held only 0, 1, 3, 5, 6, 7, and 12. Values are stored as
    served; a reader must use native steps only.
- **NBM snow level.** `snowfall_height` is NBM's `SNOWLVL`, metres above mean
  sea level (served in feet with our options); 0 is a value, not a gap.
- **Skipped.** `rain`, `showers`, and `snowfall_water_equivalent` derive from
  stored fields for every model but NBM: `snowfall` (cm) is 0.7 ×
  `snowfall_water_equivalent` (mm) exactly (largest difference 4e-16), and
  `precipitation` = rain + showers + snow water (exactly; within 0.1 mm
  rounding at ECMWF 9 km), so the liquid total derives as precipitation less
  snow water. For NBM, whose `snowfall` is native, the depth-to-water ratio
  ran from 2 to 13 and snow water was 0 in 34 hours with snow: Open-Meteo computes it from NBM's own
  snow-to-liquid ratio (`SNOWLR`, not otherwise served;
  `NbmVariableDownloadable.swift`), so `snowfall_water_equivalent` is
  collected for NBM only.
- **Call weight.** Open-Meteo counts each location as
  max(1, variables × models / 10), times days / 14 above 14 days
  (`ForecastApiResult.swift`, `calculateQueryWeight`). Per run: 72 before
  (2 × 24 global, 2 × 12 finer), 139.2 with these requests (2 × 33.6). Three
  runs a day: 216 before, 417.6 after, of 10,000 (600 a minute, 5,000 an
  hour). J53's wind variables raise the forecast calls to 2 × 26.4 global and
  2 × 20 finer: 160 a run, 480 a day. Requests are sequential because the free API also limits concurrency
  (`RateLimiter.swift`).

**Grid elevation** (`model_grid`, `hazelst elevations model-grid`; reference
data, rerun when a model changes). The forecast response does not carry it:
`elevation` echoes the request, and a multi-model response has one
`latitude`/`longitude`. Two requests per model (16 in all, weight 256, run once)
locate the cell served for each summit and base, then read `elevation=nan`
("the API uses the average grid-cell height") at that cell's own coordinates.
A plain `elevation=nan` request at the mountain's point is not enough: with
`cell_selection=land` Open-Meteo chooses the cell by elevation match within a
small search box and `nan` takes the nearest (`Gridable.swift`), so it named a
different cell from the one served at 8 of 16 HRRR and 12 of 16 NBM points
(eight mountains, summit and base). Read
2026-11-28, all 128 cells:

| Model | Summit cells, ft (Killington) | Same cell at summit and base |
|---|---|---|
| `gfs_global` | 1,260–2,005 (1,831) | 8 of 8 |
| `ecmwf_ifs025`, `ecmwf_aifs025_single` | 577–2,415 (1,837) | 8 of 8 |
| `gem_global` | 955–2,254 (1,742) | 8 of 8 |
| `ecmwf_ifs` | 715–2,244 (1,969) | 6 of 8 |
| `ncep_hrrr_conus` | 1,198–3,409 (3,409) | 0 of 8 |
| `gem_hrdps_continental` | 1,089–2,854 (2,822) | 1 of 8 |
| `ncep_nbm_conus` | 1,585–3,773 (3,773) | 0 of 8 |

Where one cell serves both (GFS, ECMWF 0.25°, GEM global, AIFS),
`precipitation` is identical at summit and base but `snowfall` differs in 1–45
of 1,344 hours, so the requested elevation moves the rain/snow split, not the
amount of precipitation. Recorded, not acted on.

### NWS request details (verified 2026-11-26)

- Every request sends `User-Agent: hazelst-forecast (github.com/jstockdi/hazelst)`.
- Points cache: `/points/{lat},{lon}` runs only for a mountain whose
  `mountain.nws_grid` is empty; the result is stored there as `OFFICE/x,y`
  (for example `BTV/108,19`). Stratton resolves to ALY, Loon / Cranmore /
  Sunday River / Sugarloaf to GYX, the others to BTV.
- Gridpoint layers are stored as given, one `nws_grid` row per interval:
  `valid_start` in UTC, `hours` from the ISO-8601 duration (`PT6H`, `P1D`,
  `P1DT6H`), `value`, and `unit` without the `wmoUnit:` prefix (`mm`,
  `km_h-1`). Proration into the 6 AM windows happens in `derive`.
- Alerts: `/alerts/active?point=…` per mountain → `alert`; `onset` falls back
  to `effective` and `expires` prefers `ends` (the event end) over `expires`
  (the message expiry). A repeated alert keeps its `first_seen_run`.
- AFDs: the office's product list, then its latest product; `discussion.text`
  is the full product text. `discussions.summary()` keeps What Has Changed,
  Key Messages, Synopsis, Discussion, and the Near / Short / Long Term
  sections, whitespace-normalized; `discussions.storm_words()` matches on
  whitespace-normalized text so wrapped phrases match.
- One mountain or office failing is recorded in the ingest summary and does
  not stop the others. WPC products are not fetched yet.
- Fixtures: `hazelst record nws` and `hazelst record discussions`.

## Accumulation and conditions

| Source | Endpoint | Fields used | Feeds |
|--------|----------|-------------|-------|
| **Resort mountain reports** | Four shared presets, one config entry per resort (see [Resort adapters](#resort-adapters)) | New 24 h / 48 h / 7-day snow, base depth, season total, trails and lifts open, lifts on hold | Accumulation chart, per-mountain notes |
| **SnoCountry** | `good-cormorant-17.convex.site/api/resort-data?resortId={id}` (see [SnoCountry](#snocountry)) | Resort-reported new snow by date (2019 onward), daily base depth (2012 onward) | Verification; resort fallback; season backfill |
| **NWS snowfall reports (PNS)** | Live: `api.weather.gov/products/types/PNS/locations/{BTV,ALY,GYX}`; archive: IEM AFOS (see [Observation endpoints](#observation-and-backfill-endpoints)) | `**METADATA**` lines: place, lat/lon, `SNOW_24` or `SNOW` (storm total), inches, provider | Accumulation cross-check; verification; season backfill |
| **NOAA NOHRSC** | National Snowfall Analysis v2 GeoTIFF, `www.nohrsc.noaa.gov/snowfall_v2/data/{YYYYMM}/sfav2_CONUS_24h_{YYYYMMDD}12.tif` | 24 h, 48 h, 72 h, and season-to-date snowfall at each mountain's pixel | Context beside verification and accumulation (never the observation) |
| **Iowa Environmental Mesonet** | LSR GeoJSON `mesonet.agron.iastate.edu/geojson/lsr.php`; PNS text archive `api/1/nws/afos/list.json` + `api/1/nwstext/{product_id}` | Point snowfall reports with coordinates, current and historical | Ground truth; season backfill |
| **Open-Meteo Previous Runs** | `previous-runs-api.open-meteo.com/v1/forecast`, `{var}_previous_day{N}` | Past forecasts at 1–7 day lead for GFS and GEM; ECMWF precipitation and temperature only | Backfill `skill` before the first storm |
| **Open-Meteo Historical Forecast** | `historical-forecast-api.open-meteo.com/v1/forecast` | Short-lead model output stitched from successive runs | The finer models' backfill (J29), standing in for their day-1 forecast; not used for the global models' `skill` (wrong lead time) |
| **NWS station observations** | `api.weather.gov/stations/{id}/observations` | Base-area temp, wind, precip type (e.g. KRUT, KMPV, KBML) | "Right now" context |
| **Mount Washington Observatory** | Higher Summits Forecast (text) | Summit wind and temperature, Presidentials | NH/ME wind context |

Lift status comes from the resort adapters (Liftie is blocked; see Excluded).

Resort report adapters are the fragile part: no resort publishes an official
API. Models see only natural snow, so base depth and open terrain exist only in
resort reports. Each adapter is isolated, has a fixture-based test, and on
failure the report falls back to NOHRSC for accumulation and says so in the
JSON (`sources_unavailable`). Robots and content signals are in the [resort map](#resort-report-map)
(checked 2026-11-26). Loon, Sunday River, and Sugarloaf (Boyne) publish
`Content-Signal: search=yes,ai-train=no,use=reference` with no `ai-input`
signal — their adapters are code-only and their content is never sent to
Claude. All adapters fetch at most 3 times a day with an identifying
`User-Agent`.

## Resort adapters

Mapped 2026-11-26 (job J00). Fixtures and per-resort notes:
`tests/fixtures/resorts/<key>/`. Every resort is covered by one of four
presets; no resort needs its own code.

### Resort report map

| Key | Report page → final URL | robots.txt / content signal | Form | Data URL | Preset |
|-----|------------------------|-----------------------------|------|----------|--------|
| `killington` | `www.killington.com/the-mountain/conditions-weather/current-conditions-weather` → `killington.com/mountain-report` (200) | `/mountain-report` allowed; no signal | `html` | `https://killington.com/mountain-report` | `dor_html` |
| `pico` | `www.picomountain.com/the-mountain/conditions-weather/current-conditions-weather` → `picomountain.com/mountain-report` (200) | allowed (same file as Killington); no signal | `html` | `https://picomountain.com/mountain-report` | `dor_html` |
| `sugarbush` | `www.sugarbush.com/mountain/conditions` (200, no redirect) | allowed; no signal. Feed hosts `v4.mtnfeed.com`, `mtnpowder.com` allow `/resorts/` and `/feed/v3.json`; no signal | `json` | `https://mtnpowder.com/feed/v3.json?bearer_token={token}&resortId[]=70` | `mtnpowder` |
| `stratton` | `www.stratton.com/the-mountain/mountain-report` (200, but the body is an Imperva bot challenge) | unknown: `robots.txt` also returns the challenge. The adapter never fetches `stratton.com`; feed hosts as Sugarbush | `json` | `https://mtnpowder.com/feed/v3.json?bearer_token={token}&resortId[]=1` | `mtnpowder` |
| `loon` | `www.loonmtn.com/mountain-report` (200, no redirect) | `Allow: /`; `Content-Signal: search=yes,ai-train=no,use=reference` | `json` | `https://www.loonmtn.com/api/reportpal?resortName=lm&useReportPal=true` | `boyne_reportpal` |
| `cranmore` | `cranmore.com/snow-report` (`www.` redirects to the bare host; 200) | only `/cpresources/` disallowed; no signal | `html` | `https://cranmore.com/snow-report` | `cranmore_html` |
| `sunday_river` | `www.sundayriver.com/mountain-report` (200, no redirect) | as Loon | `json` | `https://www.sundayriver.com/api/reportpal?resortName=sr&useReportPal=true` | `boyne_reportpal` |
| `sugarloaf` | `www.sugarloaf.com/mountain-report` (200, no redirect) | as Loon | `json` | `https://www.sugarloaf.com/api/reportpal?resortName=sl&useReportPal=true` | `boyne_reportpal` |

How each data URL was found:

- **Boyne** (`boyne_reportpal`): the site JS calls `GET /api/reportpal?resortName=<code>&useReportPal=true`
  on the resort's own host; a plain GET with no extra headers returns JSON.
- **Alterra** (`mtnpowder`): the report page sets
  `liftsAndTrailsConfig.resortPath` and loads the `v4.mtnfeed.com` widget,
  which reads `https://v4.mtnfeed.com/resorts/<resortPath>.json`
  (`bearerToken`, `resortIds`) and then calls the `mtnpowder.com` feed. The
  token is a public client token served to every visitor; the adapter reads it
  from the widget config at run time instead of storing it, so a rotation needs
  no change.
- **Killington and Pico** (`dor_html`): one server-rendered CMS; no JSON
  endpoint (the only script bundle loads autocomplete and event data) and the
  page's `ld+json` is static resort information.
- **Cranmore** (`cranmore_html`): server-rendered; the JS bundle fetches
  nothing and no third-party widget carries the report.

### Field coverage

`✓` = present in the source; `—` = not published.

| Field | `boyne_reportpal` | `mtnpowder` | `dor_html` | `cranmore_html` |
|-------|-------------------|-------------|------------|-----------------|
| `new_24h_in` | ✓ | ✓ | ✓ | ✓ (labelled "Overnight") |
| `new_48h_in` | ✓ (Loon's was `null`) | ✓ | ✓ | — |
| `new_7d_in` | ✓ | ✓ | ✓ | ✓ |
| `base_in` | ✓ | ✓ | — | ✓ (range, e.g. `26-40"`) |
| `season_in` | ✓ | ✓ | ✓ | ✓ |
| `trails_open` / `trails_total` | ✓ | ✓ | ✓ | ✓ |
| `lifts_open` / `lifts_total` | ✓ | ✓ | ✓ | ✓ |
| `lifts_hold` | ✓ (`numLiftsOnHold`) | — | — | — |
| `reported_at` | ✓ UTC | ✓ with offset | ✓ local time | date only |

### Adapter spec

Each mountain's `report_adapter` entry in `mountains.json` names a preset and
its parameters ([mountains.md](../product/mountains.md#report-adapters)):

```json
"report_adapter": { "preset": "boyne_reportpal", "params": { "host": "www.loonmtn.com", "code": "lm" } }
```

A preset is a declarative record with a `kind`, a URL template, and a field
map. Three small shared parsers serve every preset, one per kind:

| Kind | Parser input | Field map entry |
|------|-------------|-----------------|
| `json` | Response JSON | A dotted path with list indices (`a.b[0].c`), or a list of paths where the first non-null wins |
| `embedded_json` | A `<script>` selected by CSS (`script#__NEXT_DATA__`, `script[type="application/ld+json"]`), parsed as JSON, then as `json` | As `json`. No resort uses it today; it stays for a site that moves its data inline |
| `html` | `selectolax` tree, optionally narrowed by `scope` | `{"select": css}` for one element's text, or `{"label": text}` matched against a `labels` block: each element matching `labels.label` whose text equals `text` pairs with its next sibling matching `labels.value` |

A field map entry may add `"parse"` with one shared value parser:

| Parser | Input → output |
|--------|----------------|
| `inches` (default for snow and base fields) | `"4"`, `"4\""`, `"1.5"` → float; `"--"`, `""`, `null` → `null` |
| `range_max` | `"26-40\""` → 40.0 (upper bound; the raw string stays in `observation.raw`); a single value parses as `inches` |
| `ratio` | `"55/62"` → `(55, 62)`, filling the `_open` and `_total` pair |
| `int` | integer or numeric string |
| `datetime` | ISO-8601 (`Z`, `-05:00`, or `-0500`), or `"format"` (strptime) plus `"tz"` for local times; `"regex"` with one group extracts it from surrounding text |

The four presets:

```json
{
  "boyne_reportpal": {
    "kind": "json",
    "url": "https://{host}/api/reportpal?resortName={code}&useReportPal=true",
    "fields": {
      "new_24h_in":   "currentConditions.resortLocations.location[0].snow24Hours.inches",
      "new_48h_in":   "currentConditions.resortLocations.location[0].snow48Hours.inches",
      "new_7d_in":    "currentConditions.resortLocations.location[0].snow7Days.inches",
      "base_in":      "currentConditions.resortLocations.location[0].base.inches",
      "season_in":    "currentConditions.resortLocations.location[0].snowSeasonTotal.inches",
      "trails_open":  "currentConditions.resortwide.numTrailsOpen",
      "trails_total": "currentConditions.resortwide.numTrailsTotal",
      "lifts_open":   "currentConditions.resortwide.numLiftsOpen",
      "lifts_total":  "currentConditions.resortwide.numLiftsTotal",
      "lifts_hold":   "currentConditions.resortwide.numLiftsOnHold",
      "reported_at":  { "path": "updated", "parse": "datetime" }
    }
  },
  "mtnpowder": {
    "kind": "json",
    "prefetch": { "url": "https://v4.mtnfeed.com/resorts/{feed_key}.json", "vars": { "token": "bearerToken" }, "cache_hours": 24 },
    "url": "https://mtnpowder.com/feed/v3.json?bearer_token={token}&resortId[]={resort_id}",
    "fields": {
      "new_24h_in":   "Resorts[0].SnowReport.AllMountain.Last24HoursIn",
      "new_48h_in":   "Resorts[0].SnowReport.AllMountain.Last48HoursIn",
      "new_7d_in":    "Resorts[0].SnowReport.AllMountain.Last7DaysIn",
      "base_in":      { "path": ["Resorts[0].SnowReport.SnowBaseRangeIn", "Resorts[0].SnowReport.BaseArea.BaseIn"], "parse": "range_max" },
      "season_in":    "Resorts[0].SnowReport.SeasonTotalIn",
      "trails_open":  "Resorts[0].SnowReport.TotalOpenTrails",
      "trails_total": "Resorts[0].SnowReport.TotalTrails",
      "lifts_open":   "Resorts[0].SnowReport.TotalOpenLifts",
      "lifts_total":  "Resorts[0].SnowReport.TotalLifts",
      "reported_at":  { "path": "Resorts[0].SnowReport.LastUpdate", "parse": "datetime" }
    }
  },
  "dor_html": {
    "kind": "html",
    "url": "https://{host}/mountain-report",
    "scope": "main#page",
    "labels": { "label": ".dor-snow-label", "value": ".dor-snow-val" },
    "fields": {
      "new_24h_in":  { "label": "24 Hour" },
      "new_48h_in":  { "label": "48 Hour" },
      "new_7d_in":   { "label": "7 Day" },
      "season_in":   { "label": "Season" },
      "trails":      { "select": "a.dor-bar-row[aria-label='Open Trails'] .dor-bar-count", "parse": "ratio" },
      "lifts":       { "select": "a.dor-bar-row[aria-label='Open Lifts'] .dor-bar-count", "parse": "ratio" },
      "reported_at": { "select": ".dor-snow-report > .condition-report-date", "parse": "datetime",
                       "regex": "Updated (.+)", "format": "%B %d, %Y %I:%M %p", "tz": "America/New_York" }
    }
  },
  "cranmore_html": {
    "kind": "html",
    "url": "https://cranmore.com/snow-report",
    "scope": "section.margin",
    "labels": { "label": ".datapoint h3", "value": "span.value" },
    "fields": {
      "new_24h_in":  { "label": "Overnight" },
      "new_7d_in":   { "label": "7 Day Total" },
      "base_in":     { "label": "Base Depth", "parse": "range_max" },
      "season_in":   { "label": "Season Total" },
      "trails":      { "label": "Open Trails", "parse": "ratio" },
      "lifts":       { "label": "Open Lifts", "parse": "ratio" },
      "reported_at": { "select": "section.margin", "parse": "datetime",
                       "regex": "Last Updated:\\s*(\\w{3} \\d{1,2}, \\d{4})", "format": "%b %d, %Y", "tz": "America/New_York" }
    }
  }
}
```

Rules shared by every preset:

- A label that is absent means "not reported" (`null`), never zero. Cranmore
  hides its snow datapoints before opening day.
- `scope` matters on Killington and Pico: the header menu repeats the snow grid
  and status bars. Status bars are picked by `aria-label`, not position, because
  their order differs between the two sites.
- `dor_html` has two dates: `.condition-report-date` inside `.dor-snow-report`
  is the snow-report time; the one inside `section.condition-report` is the
  narrative report and is not used.
- `mtnpowder` top-level `LastUpdate` and `Resorts[0].LastUpdate` are feed refresh
  times; only `SnowReport.LastUpdate` is the report time. Snow values are
  strings and `"--"` means no value.
- `boyne_reportpal` trail counts come from `resortwide`, which counts alpine
  trails only (Loon's per-trail list includes open Nordic trails). Location
  `[0]` is the alpine area on all three sites. The adapter reads numbers only;
  the `comments` text is never stored in a field passed to Claude.
- Staleness: a report whose `reported_at` is more than 36 hours old is stored
  but flagged `stale` in `observation.raw`, and `forecast-verify` ignores its
  new-snow fields. On 2026-11-26 Killington and Pico showed the same snow grid
  stamped 2026-11-15, so the two sites may share one snow record.
- Open state (J42, `open_state.py`): trail counts are live while the snow stamp
  stands still. Every Killington response from 2026-11-26 to 11-28 carries the
  Nov 15 stamp; the count went from 3 to 7 of 155 on 2026-11-27 (SnoCountry
  agrees), and `observation` kept only the first. Pico reads 0 of 58 in every
  response. The state is read from the responses in `fetch` by fetch time,
  72 h back; `observation` and scoring are unchanged. Lifts are not used: they
  read 0 before opening hours. SnoCountry's trail count is empty, not 0, at a
  closed resort, so it fills in only a missing count, and only as open.
- Block detection: a 200 response that does not parse (for example Stratton's
  Imperva challenge page, kept as `stratton/report_blocked.html.gz`) counts as
  an adapter failure, not as zeros.

Fetch budget per run: one data URL per resort; `mtnpowder` adds one widget
config fetch per resort per day. No adapter fetches the Boyne or Alterra report
pages.

### Implementation (J13, verified 2026-11-26)

Code: `src/hazelst/sources/resorts/` — `presets.json`, `adapter.py` (the
three parsers and the value parsers; pure), `source.py` (fetch, budget,
normalize, store). Contract tests: `tests/contract/test_resort_adapters.py`
on the J00 pages.

- Raw rows: the data response is a `fetch` row with `source = 'resort'` and
  `params.meta = {mountain, preset, params, prefetch_fetch_id}`; the
  `mtnpowder` widget config is a `fetch` row with `source = 'resort_config'`.
  The feed token is replaced by `[from prefetch]` in the stored query (the
  config row holds it), so recorded fixtures carry no token in their params.
- Budget: before fetching, `ingest-obs` counts today's (America/New_York)
  `resort` fetch rows for the mountain and skips it once there are 3
  (`skipped_budget`). The widget config is reused from the newest `200`
  config row younger than `cache_hours` (24), so it is fetched at most once a
  day per resort.
- Normalize: one `observation` row per report, `source = 'resort'`.
  `reported_at` is stored in UTC; `obs_date` is its America/New_York date
  (obs_date D means the 24 h ending the morning of D, as for NOHRSC). A row
  for the same `(mountain, source, reported_at)` is not inserted twice, so
  reruns and the three daily fetches of an unchanged report add nothing.
  `lifts_total`, the raw text of every field, the preset, and `stale` are in
  `observation.raw`. `stale` compares `reported_at` with the fetch time, so a
  rerun over history gives the same answer.
- A report parses only if it yields a `reported_at` and at least one value;
  anything else (non-JSON body, missing `scope`, unparseable value) is an
  adapter failure. An unparseable value (for example `"Trace"`) fails the
  whole report rather than being read as zero.
- Live check: `ingest-obs` reports each resort as `ok`, `failed` (with the
  reason), `skipped_budget`, or `disabled` in the job summary, and logs one
  JSON line `{"event": "resort_adapter_failed", "mountain", "preset",
  "fetch_id", "reason"}` per failure. The `resorts` step fails only when
  no adapter succeeds.
- `conditions-extract` runs only for a failed non-Boyne page with HTTP 200 and
  at least 200 characters of visible text (a bot challenge is not sent), at
  most once per resort per day. Its result is a separate `observation` row
  with `source = 'resort_llm'` and `reported_at` = the fetch time; readers
  prefer a `resort` row for the same mountain and date.
- `hazelst record resorts` saves each live response as a fixture
  (`tests/fixtures/resorts/<date>/<mountain>-{report,config}.json.gz`).

First live ingest (2026-11-26 14:49Z): all eight adapters `ok`. Killington,
Pico, and Cranmore reports were flagged `stale` (snow grid dated 2026-11-15;
Cranmore's report dated 2026-11-24, pre-season).

### Gaps and fallbacks

| Gap | Resorts | Handling |
|-----|---------|----------|
| No base depth | Killington, Pico | `base_in` is `null`; the page shows "—" for base |
| No 48 h snow | Cranmore | `new_48h_in` is `null`; 48 h accumulation uses NOHRSC |
| Report date without a time | Cranmore | `reported_at` is midnight local; staleness uses the date |
| "Overnight" instead of 24 h | Cranmore | Stored as `new_24h_in` |
| Report site blocked | Stratton (`stratton.com`) | Not needed: the `mtnpowder` feed carries the data. If the feed fails, the Fallbacks rule applies (adapter disabled; SnoCountry's copy of the resort number, else `NO_OBS`; PNS / LSR / NOHRSC stay context) |
| Off-season values | All | Fixtures are early season: every snow value was `0` or `--`; decimal and range formats beyond Cranmore's archived copy are unconfirmed |

## Observation and backfill endpoints

Confirmed 2026-11-26 with one live request each. Fixtures:
`tests/fixtures/{iem,nws_pns,nohrsc,open_meteo_historical}/`.

### IEM Local Storm Reports

`GET https://mesonet.agron.iastate.edu/geojson/lsr.php?wfos=BTV,ALY,GYX&sts=YYYYMMDDHHMM&ets=YYYYMMDDHHMM`
(UTC). Returns a GeoJSON `FeatureCollection`. Snow reports have
`properties.type == "S"` (`typetext` `SNOW`); fields used: `magf` (float
inches), `valid` (UTC ISO-8601), `lat`, `lon`, `city`, `county`, `st`,
`source`, `remark`, `product_id`. Hours are not given (`snow_report.hours` is
`null`). 2026-02-01 to 2026-02-08: 216 features, 212 of them snow. The window
2026-11-19 to 2026-11-26 returned an empty collection (no reports). Works for
the 2025–26 season, so it serves J22.

### NWS PNS snowfall reports

- Live: `GET https://api.weather.gov/products/types/PNS/locations/{BTV|ALY|GYX}`,
  then `GET https://api.weather.gov/products/{id}` → `productText`. Retention
  is short: on 2026-11-26 BTV and GYX listed nothing and ALY listed one
  non-snow PNS.
- Archive: `GET https://mesonet.agron.iastate.edu/api/1/nws/afos/list.json?pil=PNS{BTV|ALY|GYX}&date=YYYY-MM-DD`
  → `data[].product_id`, then `GET https://mesonet.agron.iastate.edu/api/1/nwstext/{product_id}`
  → the same text. Used by J22 and as the live fallback.
- Parse only the `**METADATA**` block; skip a PNS without one. Each line is
  comma-separated: `:M/DD/YYYY,HHMM AM, ST, County, Place, , , lat, lon, TYPE, value, Inch, Provider, description,`.
  `TYPE` is `SNOW_24` (24 h, `hours` = 24) or `SNOW` (storm total, `hours`
  `null`). Times are local to the office (all three use America/New_York).
  Clean `null` tokens in place and provider (GYX wrote ` null Portland Jetport`).

### Choosing reports near each mountain

For each LSR or PNS point, compute the great-circle distance to every mountain
in `mountains.json`; store `nearest_mountain` and `distance_mi` in
`snow_report`. `forecast-verify` records every report within 20 mi of each
mountain's point (distance computed per mountain, not from
`nearest_mountain`) as context beside the score, never as the observation
(decisions row 24). Reports are mostly valley spotters and
read lower than summits; neither product gives an elevation, so `elev_ft` comes
from the Open-Meteo elevation API ([Report elevation](#report-elevation-j25)). The same
CoCoRaHS observation can appear in both an LSR and a PNS: deduplicate on
`(lat, lon)` rounded to 2 decimals, `ending_at`, and `snow_in`, keeping the PNS
row. LSR coordinates carry only two decimals (PNS carries four), so a
3-decimal key matched 1 of the 38 BTV reports on 2026-02-07 that also appear
in an LSR; 2 decimals matches all 38. The key is the `snow_report.id`
(`44.30,-73.98,2026-02-07T12:00:00+00:00,3`): a PNS row replaces a row with the
same id, and an LSR row never replaces one.

### Report elevation (J25)

`GET https://api.open-meteo.com/v1/elevation?latitude=a,b,…&longitude=a,b,…`
(no key) returns `{"elevation": [metres, …]}` in request order from the
Copernicus 90 m DEM, up to 100 points per call; a bad request returns HTTP 400
with `{"error": true, "reason": …}`. Verified 2026-11-26: Killington's
configured point (43.6045, -72.8201) is 1,257 m (4,124 ft).

- `snow_report.elev_ft` (feet) is filled for every row without one: after each
  `ingest-obs` PNS and LSR step, after each `season-backfill` PNS and LSR step,
  and by `hazelst elevations fill` (one-off for rows stored before J25;
  rerunnable). GHCN rows keep the station elevation.
- Points are keyed by latitude and longitude rounded to 0.001° (about the DEM
  resolution); a key already known from another `snow_report` row is not
  requested again. A PNS row that replaces the LSR copy of the same observation
  keeps the stored elevation.
- Rate limit: Open-Meteo counts each point as one call (600 per minute,
  5,000 per hour, 10,000 per day on the free tier). The first fill on frank
  (2026-11-27, 4,634 points in 47 unpaced requests) left 10,353 of 26,004 rows
  NULL after HTTP 429s. Batches are now sent at least 12 s apart (500 points a
  minute), and a 429 stops the fill; a later run continues where it stopped.
- A failed lookup leaves `elev_ft` NULL, is counted in the step summary
  (`elev_ft.failed`), and is retried by the next fill. Requests are not stored
  in `fetch` (reference data, rebuildable from coordinates).
- NOHRSC: `nohrsc_pixel_elev_ft` in `config/mountains.json` is the elevation of
  the center of the 0.04° pixel that `forecast-verify` reads for each mountain,
  looked up once with `hazelst elevations nohrsc-pixels` (2026-11-26):
  Killington 3,291 ft, Pico 1,926, Sugarbush 1,969, Stratton 2,425, Loon 2,228,
  Cranmore 1,063, Sunday River 2,100, Sugarloaf 2,306. One DEM sample stands
  for a ~4 km cell, so it is an approximate elevation of the analysis value.

### NOHRSC National Snowfall Analysis

`GET https://www.nohrsc.noaa.gov/snowfall_v2/data/{YYYYMM}/sfav2_CONUS_{24h|48h|72h}_{YYYYMMDD}12.tif`
and season to date
`sfav2_CONUS_{SEASON_START}12_to_{YYYYMMDD}12.tif` (`SEASON_START` is
`20260930` for 2026–27, `20250930` for 2025–26). 6 h grids also exist at 00,
06, 12, and 18Z. Format: GeoTIFF, LZW `float32`, 1500 × 850 pixels of 0.04°,
upper-left corner 126° W, 55° N, nodata `-99999`; values are inches (the
2026-02-07 grid gives 1.00 at Cranmore, matching the North Conway PNS report of
1.0). Read the nearest pixel at each mountain's `lat`/`lon`:
`col = floor((lon + 126) / 0.04)`, `row = floor((55 - lat) / 0.04)` (the
origin and pixel size come from the file's `ModelTiepointTag` and
`ModelPixelScaleTag`). The grid is stored one row per strip, so
`sources/geotiff.py` decodes only the strips holding the eight mountains (a
small stdlib LZW decoder, about 10 ms per grid); no `tifffile`, `imagecodecs`,
or `numpy` dependency. The `.nc` versions are NetCDF4/HDF5 and would need
`h5py`.

Latency: the 24 h grid ending 12Z on day D appeared at about 00Z on D+1
(`sfav2_CONUS_24h_2026112512.tif` last-modified 2026-11-26 00:06Z). It feeds
the 9 PM `forecast-verify` context and the next morning's accumulation context, not the
same morning. Files are reprocessed later (the 2026-02-07 file was regenerated
2026-02-12), so verification re-reads a grid once after 7 days.

### SnoCountry

Resort-reported snow history from snocountry.com (checked 2026-11-26: no
robots.txt, terms cover privacy only).

`GET https://good-cormorant-17.convex.site/api/resort-data?resortId={id}`
(fallback `https://snocountry.com/.netlify/functions/snowreport-resort?resortId={id}`)
returns one JSON document per resort. Fields used:

| Field | Shape | Meaning |
|-------|-------|---------|
| `snowarchive` | `[{"date_of_new_snow": "2026-04-07", "snowMin": "3", "snowMax": "0"}]` | Reported new snow by report date, 2019-11 onward; days without snow are left out |
| `jsonBaseDepth` | JSON string: `{"titles": [...], "data": [[{"x": "2025-11-11", "y": "12"}, ...], ...]}` | Base depth (in) on each day the resort reported, one series per season, 2012 onward |

Rows: one `observation` per mountain per report date, `source = 'snocountry'`,
`obs_date` = the report date (the 24 h ending that morning, as for
`resort`), `base_in` from the base-depth series, `raw` the source entries.

- **New snow:** `snowMax` when it is above `snowMin` (a range; resorts quote
  the summit as the max), else `snowMin`.
- **Zero days:** a date in the base-depth series with no `snowarchive` entry
  is stored as `new_24h_in = 0` with `raw.inferred_zero = true`, but only in
  a season (July–June) with at least one `snowarchive` entry. Base-depth
  dates before 2019-20, and in a season the archive is missing (Sugarbush
  2020-21, Sunday River 2020-21 to 2024-25), are stored with `new_24h_in`
  NULL. A date in neither series stays absent, so a missing report is never
  scored as zero.
- **Current report:** the document's own report (`reportDateTime` in the
  resort's `timezone`, `newSnowMin` / `newSnowMax`, `avgBaseDepthMax`,
  `seasonTotal`, `openDownHillTrails`, `maxOpenDownHillTrails`,
  `openDownHillLifts`) becomes the row for its local date when it has new
  snow or a base depth and the history has no reported value for that date;
  `reported_at` is the report time and `raw.current` holds the fields. An
  empty new-snow field stays NULL, not zero. On 2026-11-26 neither history
  series held the 2026-27 season yet (Killington open since mid-November), so
  in-season the current report is what `ingest-obs` adds.
- **Writes:** migration 0003 adds a unique index on
  `observation (mountain, source, obs_date)` for `source = 'snocountry'`;
  writes upsert, so a refetch replaces values without adding rows. An
  inferred zero never replaces a reported value.
- **Fetch:** one request per mountain returns the whole history (~200 KB,
  ~20 KB gzip). The fallback URL is tried when the primary fails or returns
  a document without `snowarchive`. `ingest-obs` fetches all eight on every
  run (step `snocountry`, ~0.5 MB a day stored); a failed mountain is
  reported, and the step fails only when all eight fail.
- Fixtures: `tests/fixtures/snocountry/2026-11-26/` (one per mountain,
  `hazelst record snocountry`). Row counts from them: 15,689 rows, 4,879
  inferred zeros.
- **Coverage** (new-snow days per season, 2019-20 to 2025-26): Killington
  41–62, Sugarbush 43–70 (2020-21 missing), Pico 27–55, Loon 21–44,
  Sugarloaf 17–43, Stratton 14–40, Cranmore 14–24, Sunday River 21–23 in
  2019-20 and 2025-26 only.
- Season sums can differ from other aggregators (Killington 2023-24: 223″
  here, 157″ on OnTheSnow); scores use the daily values, not season sums.

#### Report dating (J32, measured 2026-11-27)

Question: does `obs_date` name the right day for every mountain? Each
SnoCountry value was compared with the lead-day-1 model mean (GFS, ECMWF,
GEM; 6 AM → 6 AM local) at three lags over 2023-11-01..2026-04-30. Lag *k*
pairs forecast day X with `obs_date` X + 1 + *k*: lag 0 is the current
mapping, lag −1 means the value is dated one day early (it holds snow that
fell after 6 AM on its own date). Same days at every lag; MAE on days where
the forecast or the report is ≥ 0.5″.

| Mountain | Days | r −1 | r 0 | r +1 | MAE −1 | MAE 0 | MAE +1 |
|----------|-----:|-----:|----:|-----:|-------:|------:|-------:|
| Killington | 332 | 0.47 | **0.62** | 0.08 | 2.49 | **2.13** | 2.77 |
| Pico | 204 | 0.46 | **0.54** | 0.16 | 2.49 | **2.23** | 2.73 |
| Sugarbush | 367 | 0.23 | **0.67** | 0.07 | 2.49 | **2.01** | 2.49 |
| Stratton | 332 | 0.12 | **0.74** | 0.13 | 2.60 | **1.89** | 2.82 |
| Loon | 317 | 0.16 | **0.81** | 0.11 | 2.56 | **2.15** | 2.66 |
| Cranmore | 265 | 0.43 | **0.55** | −0.04 | 2.47 | **2.40** | 2.98 |
| Sunday River | 53 | 0.21 | **0.86** | 0.02 | 4.03 | 2.83 | **2.26** |
| Sugarloaf | 367 | **0.54** | 0.40 | −0.03 | **2.34** | 2.69 | 3.01 |

- **No fixed offset.** Lag 0 has the highest correlation at seven of eight
  mountains over the range, and at Killington and Pico in every season. A
  two-term fit, report(D) ≈ a·forecast(day D − 1) + b·forecast(day D), puts
  about 38% of Killington's and Pico's reported snow on lag −1 (Loon 11%,
  Stratton 0%): a partial lead, consistent with SnoCountry keeping a midday
  or afternoon storm update as the day's value. 2026-01-24 is one such day:
  Killington and Pico's 7″ is dated 2026-01-25, though every model starts
  the storm after 6 AM that day.
  Shifting every Killington or Pico value by a day would misdate the
  majority.
- **Season-specific leads at Sugarloaf and Cranmore.** Lag −1 beats lag 0 at
  Sugarloaf in 2023-24 (r 0.78 vs 0.57, MAE 2.14 vs 3.00) and 2024-25
  (r 0.59 vs 0.22, MAE 2.21 vs 2.89), and at Cranmore in 2024-25 (r 0.47 vs
  0.28, MAE 2.07 vs 2.43); in 2025-26 both are on lag 0 (Sugarloaf r 0.61 vs
  0.11). Month by month the lag −1 share moves between 0 and 1, so the
  dating likely varied with how the reports were entered (assumption), not
  at one date that a shift could key on.
- **The code maps every mountain the same way.** `snocountry.normalize` uses
  `date_of_new_snow` as `obs_date` for all eight mountains; the resort preset
  plays no part in SnoCountry history. Live reports use the local date of
  the page's own update time (`dor_html` "Updated …" ET, `mtnpowder`
  `LastUpdate`, `boyne_reportpal` `updated`, `cranmore_html` date only), and
  `forecast-verify` takes the earliest non-stale report of that date issued
  before noon local; a resort that reported only from noon on scores nothing
  for the day before (decisions row 44). As of
  2026-11-27 the live feed has no snow day to measure (all values 0 or NULL;
  the Killington and Pico pages still read "Updated" 2026-11-15).
- **Not changed.** No code explains the leads, and no one shift fits a
  mountain across seasons. Candidate follow-ups: leave Sugarloaf 2023-24 and
  2024-25 and Cranmore 2024-25 SnoCountry days out of `snow_ratio` fits and
  `method choose` (they are fit seasons for the 2025-26 held-out test), or
  score SnoCountry-backed days on two-day sums; re-measure the live feed
  after 20 verified snow days this season.

### GHCN-Daily stations

Daily snowfall (`SNOW`, in) and snow depth (`SNWD`, in) from co-op, CoCoRaHS,
and first-order stations, via the NCEI Access Data Service (no token):

`GET https://www.ncei.noaa.gov/access/services/data/v1?dataset=daily-summaries&stations={id,id,…}&dataTypes=SNOW,SNWD&startDate={YYYY-MM-DD}&endDate={YYYY-MM-DD}&format=json&units=standard`

Rows: one `snow_report` per station per date with `SNOW` present:
`id = 'ghcn:{station}:{date}'`, `product_id = 'GHCN'`, `place` = station
name, `lat` / `lon` / `elev_ft` from `config/stations.json`, `snow_in`,
`hours = 24`, `nearest_mountain` / `distance_mi` from the station list.
`ending_at` is 7 AM local on the date for co-op and CoCoRaHS stations (their
day ends at the morning observation) and midnight ending the date for
Mount Washington (`USW00014755`, calendar day). The verification context
then treats a co-op report like a 24 h PNS report (J26: context only).

Implementation (J24, verified 2026-11-26):

- **Station list:** `config/stations.json`, generated 2026-11-26 by
  `scripts/make_stations.py` from NCEI `ghcnd-stations.txt` and
  `ghcnd-inventory.txt`: US stations in VT, NH, ME, NY, and MA whose
  inventory shows `SNOW` with a last year of 2024 or later (the inventory
  gives years only), within 20 mi of a mountain, plus `USW00014755` for
  Loon, Cranmore, Sunday River, and Sugarloaf. A station near two mountains
  has one entry per mountain (132 stations, 158 entries: Killington 21,
  Pico 20, Sugarbush 42, Stratton 28, Loon 13, Cranmore 18, Sunday River 9,
  Sugarloaf 7). The `snow_report` row takes the entry with the smallest
  distance. Within 5 mi: Cranmore 4 stations, Stratton 3, Sugarbush 1; the
  other five mountains have none. Since J26 no station is truth; all within
  20 mi are context.
- **Requests:** the service allows at most 100 stations per request
  (HTTP 400 above that); requests carry 50. Values are strings (`"4.2"`); a
  date without `SNOW`, or with a non-numeric value, has no row. `SNWD` is
  fetched and kept in the raw `fetch` body; `snow_report` has no depth
  column.
- **`ending_at`:** 7 AM local for co-op (`USC…`) and CoCoRaHS (`US1…`)
  stations; midnight ending the date for first-order stations (`USW…`:
  Mount Washington and the Rutland, Montpelier, and Berlin airports),
  which keep a calendar day. A calendar-day report never falls in the
  4–10 AM window, so it is context only.
- **Storage:** rows insert or replace (a later, quality-checked value wins);
  GHCN ids never collide with PNS / LSR ids. A CoCoRaHS report can also
  appear in a PNS; both rows are kept, and verification names `ghcn` when
  they tie for the highest value.
- **Runs:** `ingest-obs` step `ghcn` re-reads the last 10 days (report date
  − 9 .. report date) every run; `season-backfill --sources ghcn` reads
  dates start..end + 1 per month. `hazelst stations summary --season Y`
  prints each mountain's stations by elevation with season snowfall (July 1
  Y to June 30 Y + 1) and days reported, next to the SnoCountry season total.

Examples near each mountain (elevation, distance from the configured point):
Lonesome Lake Hut 2,746 ft, 8 mi (Loon); Hermit Lake Snowplot 3,749 ft,
16 mi (Cranmore); Shrewsbury 0.8 W 1,463 ft, 7 mi (Killington); Bondville
1,712 ft (Stratton); Warren 2.8 E 1,821 ft (Sugarbush). Sunday River and
Sugarloaf have valley stations only (Bethel 790 ft, Kingfield 598 ft).

### How `ingest-obs` reads these sources (J12)

Each `ingest-obs` run for report date D:

| Step | Reads | Writes |
|------|-------|--------|
| `pns` | For each office, the api.weather.gov PNS listing (the IEM AFOS listing for D − 1 and D when the live listing fails, or when D is older than yesterday); then each product issued from the start of D − 1 to the end of D (local) that is not stored yet | Text in `discussion` (`kind = 'PNS'`, AFOS product id, so a product is fetched once whichever path found it); reports in `snow_report` |
| `lsr` | IEM LSR GeoJSON for the same window (UTC) | `snow_report` (`hours` null) |
| `ghcn` | NCEI GHCN-Daily for every listed station, dates D − 9..D (J24) | `snow_report` (`hours` 24) |
| `nohrsc` | The 24 h, 48 h, and season grids ending 12Z on the newest published date (D − 1 during the day; D after 00:30Z on D + 1, which covers the 9 PM `forecast-verify`), plus the grids ending D − 8 once more if they were first read before the 7-day reprocessing window | One `observation` row per mountain per end date: `source = 'nohrsc'`, `obs_date` = the end date, `reported_at` = 12Z on it, `new_24h_in`, `new_48h_in`, `season_in`; `fetch_id` is the 24 h grid and `raw` holds the pixel, grid URLs, and every grid's `fetch` id. A re-read replaces the rows |
| `snocountry` (J23) | Each mountain's SnoCountry document ([SnoCountry](#snocountry)) | `observation` rows (`source = 'snocountry'`) upserted per mountain and date: the current report and the history |

The 72 h grid has no `observation` column and is not fetched. A step fails
(and its section shows "source unavailable") when no office listing could be
read (`pns`), the LSR request fails (`lsr`), no GHCN batch succeeds (`ghcn`), or the newest NOHRSC 24 h grid is
neither stored nor fetchable (`nohrsc`); the other steps still run.

`obs_date` convention (all `observation` sources): obs_date D is the 24 h
ending the morning of D. NOHRSC's grid ending 12Z on D (7 AM EST) and a resort
report posted the morning of D both have obs_date D, so the 1d forecast from
report date D (6 AM D to 6 AM D + 1) is verified against obs_date D + 1.

The SNODAS grids named earlier are not used: they are large tar archives, and
the snowfall analysis gives the needed field directly. NOAA's
`mapservices.weather.noaa.gov` NOHRSC service has snow depth and SWE layers
only, no snowfall.

### Open-Meteo historical models

Both APIs take the forecast API's parameters (`latitude`, `longitude`,
`elevation`, `hourly`, `models`, `precipitation_unit=inch`, `timezone`) plus
`start_date` / `end_date`. With `precipitation_unit=inch`, `snowfall` is
inches. Checked at Killington summit for 2025-11-01 to 2026-04-30:

| API | Model | Available | Gaps |
|-----|-------|-----------|------|
| Previous Runs `previous-runs-api.open-meteo.com/v1/forecast` | `gfs_seamless`, `gem_seamless` (`gfs_global`, `gem_global` since J34) | `snowfall_previous_day{1..7}`, `precipitation_previous_day{N}`, `temperature_2m_previous_day{N}`, full season | GEM `precipitation_previous_day5`: 39 of 4,344 hours null |
| Previous Runs | `ecmwf_ifs025` | `precipitation_previous_day{N}`, `temperature_2m_previous_day{N}` | `snowfall_previous_day{N}` null for the whole season; `precipitation_previous_day5`: 129 hours null |
| Historical Forecast `historical-forecast-api.open-meteo.com/v1/forecast` | all three | `snowfall`, `precipitation`, `temperature_2m`, 10 m wind and gusts, 850 hPa wind, temperature, humidity | ECMWF `snowfall` null before 2025-11-20T08:00 local; `freezing_level_height` null for ECMWF and GEM |
| Historical Forecast (J29) | `ecmwf_ifs`, `ncep_hrrr_conus`, `gem_hrdps_continental`, `ncep_nbm_conus`, `ecmwf_aifs025_single` | `snowfall`, `precipitation`, `temperature_2m`, all eight mountains, January 2026 complete (768 hours each) | Each model only from its first archived day ("Finer models (J29)"); checked at Killington: NBM and AIFS empty on 2024-01-10, all five present on 2025-03-01 and 2026-04-20 |

The Historical Forecast API stitches the first hours of successive runs, so it
measures short-lead output, not the 1d / 3d / 5d forecasts the report scores.
J22 backfills `skill` from Previous Runs at the matching lead
(`previous_day1` for 1d, and so on). ECMWF snowfall at lead is not available,
so the Fallbacks rule applies ("backfill the models and dates it has"): J22
backfills GFS and GEM, and ECMWF `skill` rows start from live verification.
J29 backfilled the finer models from the Historical Forecast API instead,
for day 1 only, and accepted its short lead (decisions row 30); since J34,
HRRR, HRDPS, and NBM come from Previous Runs `previous_day1` and only ECMWF
9 km and AIFS keep the Historical Forecast (decisions row 35).

### Finer models (J29)

Five finer models are collected at every `ingest-forecast` run, at summit
and base, in one extra call per elevation (`models=` the five ids,
`hourly=snowfall,precipitation,temperature_2m,wind_gusts_10m,wind_direction_10m`
(the wind from J53, for NBM's hours on the page), `past_days=1`,
`forecast_days=3`); a failure of that call is reported in the ingest summary
(`fine_errors`) and does not fail the run. Ids checked 2026-11-27 against
each model's `meta.json` and a forecast request at Killington; the docs list
display names, and their map links use `ncep_hrrr_conus`, `ncep_nbm_conus`,
and `cmc_gem_hrdps`.

| Model (`models=`) | Grid | Forecast length | Update cycle (`meta.json`) | Historical Forecast from | Notes |
|---|---|---|---|---|---|
| ECMWF IFS HRES 9 km (`ecmwf_ifs`) | 9 km (O1280) | 15 days (hourly to 90 h) | 6 h | 2017-01-01 | No 850 hPa variables in this call |
| NCEP HRRR CONUS (`ncep_hrrr_conus`) | 3 km | 18 h; 48 h at 00, 06, 12, 18Z | 1 h | 2018-01-01 | Docs: to be replaced by RRFS |
| GEM HRDPS Continental (`gem_hrdps_continental`, meta `cmc_gem_hrdps`) | 2.5 km | 48 h | 6 h | 2023-03-03 | |
| NCEP NBM CONUS (`ncep_nbm_conus`) | 2.5 km | 11 days (hourly to 36 h) | 1 h | 2024-10-08 | `snowfall` is NBM's native snowfall, not 7:1 snow water |
| ECMWF AIFS (`ecmwf_aifs025_single`) | 0.25° | 15 days, 6-hourly | 6 h | 2025-02-20 | |

- NAM CONUS is skipped: Open-Meteo lists it as discontinued on 2026-11-01.
- `snowfall` for every other model is snow water at 0.7 cm per mm (7:1), so
  `snowfall_in / 7` is snow water. For NBM that quotient is a scaled native
  snowfall; its `snow_ratio` is fitted on the same quantity, so it is a scale
  factor on NBM's own snow (forecast-method.md, "Finer models for day 1").
- **Backfill (J34).** HRRR, HRDPS, and NBM are backfilled from Previous Runs
  `previous_day1`, the same lead (24–48 h) as the global models: HRDPS from
  2024-01-20, HRRR and NBM from 2024-12-06 ("Seamless overlap (J34)"). J29
  judged that too short from probes on 2024-01-10 (before the archive's
  2024-01-20 start) and 2025-03-01, and used the Historical Forecast for all
  five; HRRR and NBM have one winter before the held-out season, as GFS
  already had. ECMWF 9 km (`previous_day1` only from
  2025-10) and AIFS (none) keep the Historical Forecast, which stitches the
  first hours of successive runs, so their day is short-lead output, not a
  forecast issued the morning before (decisions row 30); the backtest
  favors those two by lead time. The six-model average (`six_mean`, J45)
  uses neither, and its archive score has no ECMWF 0.25° (no snowfall at lead).
  Live finer-model days, scored by `forecast-verify`, carry the true lead.
- **Rate limit.** Open-Meteo's free tier allows 600 calls a minute, 5,000 an
  hour, and 10,000 a day; a request over 10 variables or two weeks of data
  per location counts as several calls. A backfill request is one model ×
  8 mountains × about 32 days × 3 variables, so requests are sent 10 s apart
  (about 110 calls a minute), and the first HTTP 429 stops the command (J25
  hit 429s at one call per point).

### GFS and HRRR snowfall unit (J41)

Open-Meteo's `snowfall` is snow water × 0.7 cm per mm. For GFS and HRRR the
stored snow water was itself precipitation × frozen percent × 0.7 until
open-meteo commit `a8d928976` (2026-02-26), so `snowfall` was 0.7 of the unit
every other 7:1 model has. The change reached the data with the 2026-03-28 18Z
runs, and the archive was not rewritten. Ratios fitted on the older days and
applied to live GFS and HRRR were about 1 ÷ 0.7 = 1.43 times too high.

**First hour in today's unit** (checked 2026-11-28, hour by hour, at up to 141
cold points per model where every hour of one unit equals 0.7 × precipitation
and no hour of the other does):

| Series | GFS (`gfs_global`) | HRRR (`ncep_hrrr_conus`) |
|---|---|---|
| Previous Runs `previous_day1` (`lead_h` 0) | 2026-03-29 18Z | 2026-03-29 18Z |
| `previous_day2` (24) | 2026-03-30 18Z | not stored |
| `previous_day3` (48) | 2026-03-31 18Z | not stored |
| `previous_day4` (72) | 2026-04-01 18Z | not stored |
| `previous_day5` (96) | 2026-04-02 18Z | not stored |
| Unsuffixed, Previous Runs and Historical Forecast | 2026-03-28 19Z | 2026-03-28 17Z |

`gfs_seamless` (kept, not read) is HRRR at lead 1 and `gfs_global` at leads
2–5, so it follows the same Previous Runs dates. The last old `previous_day1`
hour seen for HRRR is 2026-03-29 17Z. Nothing else is affected: before the
change, deep-cold snowfall ÷ 7 ÷ precipitation in the stored rows (summit
≤ 14 °F, sum over hours) is 0.63–0.67 for `gfs_global` by lead and 0.70 for
HRRR, against 0.93–0.98 for `gem_global`, `gem_seamless`, and HRDPS; the
per-hour median is 0.98–1.01 for those, ECMWF 9 km, and AIFS in every month
with 10 or more such hours. NBM's snowfall is native. ECMWF 0.25° has no archived
snowfall. Live: `gfs_global`, `gfs_seamless`, HRRR, ECMWF 0.25° and 9 km,
AIFS, GEM, and HRDPS are all 1.00 (2026-11-25..30), so the rows collected
since launch are in today's unit. The 0.7 reaches back at least to January
2022 in the Historical Forecast.

**Correction** (`sources/snow_unit.py`, decisions row 38): the backfill
normalizers divide those hours by 0.7 as they read a response, and migration
0009 did the same once for the rows already stored. `fetch.body` keeps the
served values. Precipitation and temperature are unchanged. Hourly values
carry the archive's 0.1 mm step, so one corrected hour can differ from the
same forecast served today by up to one step; sums do not drift.

### Season backfill (J22)

`hazelst season-backfill --from D --to D [--sources a,b]` loads report days
D..D into the live tables (all steps, or the listed ones), one `season-backfill` job per calendar month, then runs
`skill-learn` (`backfill.py`, `sources/previous_runs.py`):

| Step | Request | Writes |
|------|---------|--------|
| `historical_forecast` | Historical Forecast (J29), one request per model for ECMWF 9 km and AIFS (J34; HRRR, HRDPS, and NBM before it): all eight mountains (summit elevation), `snowfall,precipitation,temperature_2m`, `timezone=GMT`, UTC dates D..end + 1 clipped to the model's first archived day; requests 10 s apart; an HTTP 429 stops the step and the command (`rate_limited`), and a rerun resumes from the stored requests | `forecast_hourly` at summit, `issued_at` NULL, nominal `lead_h` 0 (lead day 1 only) |
| `previous_runs` | Previous Runs, one request per lead day N = 1–5 for `gfs_global,gem_global` (J34; `gfs_seamless,gem_seamless` before it), plus one lead-day-1 request for `ncep_hrrr_conus,gem_hrdps_continental,ncep_nbm_conus` (J34): all eight mountains (summit elevation), `snowfall_previous_dayN`, `precipitation_previous_dayN`, `temperature_2m_previous_dayN`, `timezone=GMT`, UTC dates D..end + 1; the global lead-day-1 request also asks for the unsuffixed `temperature_850hPa`, `relative_humidity_850hPa`, `wind_speed_850hPa`, `wind_direction_850hPa` with `wind_speed_unit=mph` (J27); requests 25 s apart (a month is about 170 of Open-Meteo's fractional calls, so a three-season run stays near 4,000 an hour), an HTTP 429 stops the step | `forecast_hourly` at summit, `issued_at` NULL (a stitched series has no single run), nominal `lead_h` = 24 × (N − 1) so `skill-learn` places the day at lead day N. A new fetch replaces the rows of earlier fetches for the same models, lead, mountains, and dates (Previous Runs after a query change; Historical Forecast for HRRR, HRDPS, and NBM), so no day is stored twice or at two leads |
| `lsr` | IEM LSR GeoJSON from midnight before D to midnight after the morning of end + 1 | `snow_report` |
| `pns` | IEM AFOS listing per office per day (D..end + 1), then each new product's text | `discussion` (`PNS`), `snow_report` |
| `nohrsc` | The 24 h grid ending 12Z on each obs_date (D + 1..end + 1) | `observation` (`nohrsc`) |
| `snocountry` | One document per mountain, the whole history whatever the range (J23) | `observation` (`snocountry`), upserted |
| `ghcn` | NCEI Access Data Service, `SNOW,SNWD` for dates D..end + 1, one request per 50 stations in `config/stations.json` (J24) | `snow_report` (`product_id` `GHCN`) |

`--sources` (alias `--steps`) selects steps, e.g. `--sources snocountry`;
with only whole-history steps the command is a single job run, not one per
month.

Idempotent: a request already stored with HTTP 200 (same source, URL, and
query) is not sent again (for SnoCountry, either URL); PNS products are fetched once (`discussion` ids); a
PNS listing is stored only when all its products were fetched, so a failed
product is retried; NOHRSC dates with stored rows are skipped. Previous
**GFS lead-day-1 snowfall before 2024-12-06 (J28).** Previous Runs
`gfs_seamless` `snowfall_previous_day1` is empty before 2024-12-06 (it is
HRRR's series, J34; `gfs_global` starts the same day): on frank
(checked 2026-11-27) the first lead-day-1 GFS summit hour with snowfall is
2024-12-06T18:00Z, while GEM's is 2024-01-20T00:00Z, the backfill start. So
backfilled lead-day-1 days 2024-01-20..2024-12-05 carry GEM only, and the
`raw_mean` forecast and `snow_ratio` fit for those days are GEM's. The
held-out test season (2025-26) has both models.

Runs `previous_day1` is the run from the day before each hour, so backfilled
lead day 1 is up to a day older than a live 7 AM forecast's day 1 (decisions
row 17 accepted this to keep one lead convention).

**850 hPa at lead (J27).** Previous Runs has no `_previous_dayN` form of the
pressure-level variables: `temperature_850hPa_previous_day1` is rejected
("Cannot initialize … from invalid String value", checked 2026-11-26 for
`gfs_seamless` and `gem_seamless`). The unsuffixed `temperature_850hPa`,
`relative_humidity_850hPa`, `wind_speed_850hPa`, and `wind_direction_850hPa`
are served for both models over 2024-01-20..2026-04-30 (and for
`gfs_global` and `gem_global`, checked 2026-11-27); each hour comes from
the newest run before it (lead under 24 h, the API's day 0). The backfill
stores them on the lead-day-1 rows, and `nw_upslope` for a backfilled day is
tagged from that short-lead series (decisions row 27). The Fallbacks row
("fit J27 ratios on summit temperature only for that model") is therefore
not needed: both models have 850 hPa values for every backfilled day, only
not at lead day N. Summit temperature for the bands is each model's own
`temperature_2m_previous_day1`.

Proof on 2026-11-26 (local DB, 2026-02-01 to 2026-02-14): 5 + 1 + 77 + 14
requests in 64 s; 28,800 `forecast_hourly` rows, 850 `snow_report` rows, 32
PNS products, 112 NOHRSC observations; `skill-learn` built 48 cells (8
mountains × GFS, GEM × `1d`, `2-3d`, `4-5d`). A rerun sent no requests and
changed no row counts. A full month (2026-01) took 67 s and added 30 MB:
about 7 minutes and 180 MB for Nov 1 – Apr 30.

## Excluded

| Source | Why |
|--------|-----|
| OpenSnow, SnowBrains, Powderchasers, OnTheSnow | No free API; terms restrict reuse → would be link-only |
| AmericanWx forums | Unstructured; link-only |
| r/icecoast (incl. its regular forecaster) | Reddit API needs a registered app; posts are copyrighted and irregular. Revisit only with the author's permission |
| Synoptic / MesoWest | Needs a token |
| Liftie (liftie.info API) | Returns 403 behind a Cloudflare bot challenge (2026-11-25). Option: self-host the open-source Liftie on frank |
| NRCS SNOTEL | Too few Northeast sites |
