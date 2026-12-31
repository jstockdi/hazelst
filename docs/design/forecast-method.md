# Forecast Method

## Windows (forecast)

The **1d / 3d / 5d** values are **new snow expected to fall**, never past
accumulation. Windows start at **6 AM local on the report day**:

| Window | Span |
|--------|------|
| 1d | next 24 h |
| 3d | next 72 h |
| 5d | next 120 h |

Daily buckets (6 AM → 6 AM) feed the forecast chart.

## Snow amount

- Sum Open-Meteo hourly `snowfall` at **summit elevation**, per model
  (GFS global `gfs_global`, ECMWF IFS 0.25° `ecmwf_ifs025`, GEM global
  `gem_global`). These are the pure global models (J34, decisions row 35):
  the `*_seamless` ids serve HRRR and HRDPS for day 1, which would count
  those models in the mean and again as finer day-1 candidates.
- **Headline value** = **mean** of the three models. The mean is additive, so
  the daily buckets in the chart sum exactly to the window totals in the table
  (a median does not). **Range** = min–max of the per-model window totals.
- **Confidence** from the range width: ≤ 3″ high, 3–6″ medium, > 6″ low.
- **NWS cross-check** (1d and 3d only — NWS snow and ice grids end after ~3
  days): gridpoint values are mm over ISO-8601 intervals (`…/PT6H`); prorate
  each interval into the window and convert to inches. If NWS and the model
  mean differ by more than 50% (and either is ≥ 1″), set `nws_disagrees: true`;
  the narrative must address it.
- **Freezing level** comes from GFS only (ECMWF and GEM do not provide it in
  Open-Meteo); the day value is the GFS maximum. The 850 hPa wind direction
  used by `nw_upslope` is GFS too (directions do not average); every other
  hourly input is the mean of the models in use.
- **Stale models**: a model whose run (`forecast_hourly.issued_at`) is more
  than 18 h old when the report is built is listed in `by_model` and flagged,
  but left out of the mean, the range, and the hourly means. If every model is
  stale, all are used and all are flagged.
- **Rounding**: window and daily snow to 0.1″, liquid to 0.01″, temperatures
  and gusts to whole numbers. The 1d window equals day 1 exactly; the 3d and
  5d windows equal the sum of the rounded days to within rounding
  (≤ 0.05″ per day).
- Base-elevation snowfall is computed the same way and shown when the rain/snow
  line falls between base and summit.

### Resort-fitted (`resort_ratio`, J27)

The method is called "resort-fitted" in text; older decision rows call it
"resort ratio". The stored key is `resort_ratio` in both cases.

Open-Meteo's `snowfall` is the model's snow water converted at a fixed 7:1
(0.7 cm per mm). Resort-reported snow runs 9–15 in per inch of forecast snow
water depending on the mountain (decisions row 26), so `resort_ratio`
replaces the fixed 7:1 with a ratio fitted to each resort's own reports
(`ratio.py`):

- **Snow water** per model-hour = `snowfall_in / 7`, which keeps each model's
  rain / snow split (`precip_in` is not used).
  The archive held GFS and HRRR at 0.7 of that unit for model runs before
  2026-03-28 18Z; those hours are converted before they are stored, so fits,
  the method choice, scores, and live forecasts read one unit
  (data-sources.md, "GFS and HRRR snowfall unit (J41)"; decisions row 38).
- **Cells**: per mountain, per model (and `raw_mean`, the fit of the models'
  mean), per summit 2 m temperature band of the hour (≤ 15 °F, 15–25 °F,
  25–32 °F, > 32 °F; upper bounds inclusive; each model's own temperature),
  and per `nw_upslope` side of the day. Stored in `snow_ratio` with `n`.
- **Fit** (`skill-learn`, nightly, days up to D − 2): ratio of sums over
  lead-day-1 snow days (resort report or the model's forecast ≥ 0.5″). A
  day's resort-reported 6 AM → 6 AM snow is shared among its bands in
  proportion to their forecast snow water; a cell's ratio = its share of
  resort snow ÷ its forecast snow water, clamped to 4–25. A day with no
  forecast snow water is left out; a day counts toward a band's `n` with at
  least 0.01″ of snow water in it.
- **Fallbacks**: the upslope split is used only where the mountain has ≥ 15
  snow days on each side; a split cell with < 15 days uses the mountain's
  own band value; a band with < 15 days uses the all-mountain value for that
  band, then the mountain's all-band value, then the all-mountain all-band
  value. A model with no fit of its own (ECMWF: Previous Runs has no ECMWF
  snowfall) uses the `raw_mean` cells.
- **Forecast**: each model's hourly snow water × its ratio, summed into days
  and windows like the mean: headline = mean of the models in use (stale
  models left out), range = min–max of the per-model `resort_ratio` totals,
  confidence from that range. The days sum to the windows as for the mean.
- **Where it shows**: `report-build` always stores `resort_ratio` windows
  (`forecast_window`) and days (`forecast_day.resort_ratio_in`), and
  `forecast-verify` scores them. At a mountain where `method_gate` chose
  `resort_ratio` ([Method choice](#method-choice-j28)), the headline,
  range, chart, and table use it; elsewhere the mean stays. `nws_disagrees` compares NWS
  with the value shown.
- **Backfill edition**: a backfilled day's `resort_ratio` is computed with
  ratios fitted on every other season (leave one season out), so a
  backfilled score never reads a ratio fitted on its own day.
- **Backtest**: `hazelst ratio backtest --fit-to D --test-from D [--test-to D]`
  fits on lead-day-1 days through `--fit-to` only and prints, per mountain
  and for all, n, bias ratio, MAE, and hit rate for `raw_mean`, flat 10:1
  (`flat_10`), `resort_ratio` on temperature only (`ratio_temp`), with the
  upslope split (`ratio_upslope`), and `corrected` (skill cells learned
  through `--fit-to`; the raw mean on a day without cells). A test day is a
  mountain-day with a resort report where the report or any method is
  ≥ 0.5″, so every method is scored on the same days. `hazelst ratio show`
  prints the fitted cells and the ratio each one resolves to.

### Method choice (J28)

Each mountain's headline method is chosen on held-out evidence (decisions
rows 28–29; `method.py`), stored in `method_gate`, and read by `report-build`:

- **Candidates**: `raw_mean` and each method `report-build` stores in
  `forecast_window` that the held-out test scores (`resort_ratio` and
  `corrected`), plus the day-1 candidates (J29 and J45, below) whether or not a
  report has stored them yet; a day-1 candidate with fewer than 15 fit days at a
  mountain is not scored there.
- **Held-out season**: seasons run Nov 1 – Apr 30. The test season is the
  newest one that ended before the decision date; the fit uses every day
  through the Apr 30 before it. Scoring is `ratio backtest`'s: the same
  lead-day-1 snow days with a resort report for every method, and the same
  values (`resort_ratio` is the backtest's `ratio_upslope`). On
  2026-11-27 the test season is 2025-26, fitted through 2025-04-30.
- **Live days**: once the current season has ≥ 20 live verified snow days
  at a mountain (1d `verification` rows of editions other than `backfill`;
  a day counts when every global candidate scored at the mountain this season
  has a row and the report or a forecast is ≥ 0.5″; a day's error is the mean
  over its editions), that mountain is decided on those days only. A day-1
  candidate is scored on the live days that have it, against `raw_mean` on the
  same days, so a day stored before the candidate existed (or without one of its
  models) still counts (J45).
- **Rule**: a headline method is chosen when its 1d MAE is at least 0.05″
  below `raw_mean`'s and lowest among the headline candidates; a tie for
  lowest keeps `raw_mean`. `corrected` never becomes the headline (see
  [Corrected value](#corrected-value-learned)); its row is chosen when its
  MAE is at least 0.05″ below `raw_mean`'s. The rule runs over the global
  candidates alone; a day-1 candidate is never chosen on its score.
- **Day 1** (J45, decisions row 41): the six-model average (`six_mean`, below) at
  all eight mountains (`method.DAY1_METHOD`); its row is chosen beside the global
  method's, whatever it scores, with `n` 0 where it has no score (Sunday River on
  2026-11-29: no finer model had 15 fit days there by 2025-04-30). It is an owner
  judgment, not a held-out win: no method tested in J44 clearly beat resort-fitted
  on MAE, and the six-model average ties it (1.457 vs 1.467; J44's 514 test days,
  ECMWF 0.25° not in the archive) with fewer misses (60 vs 70), more false alarms
  (19 vs 13), and a lower MAE on 6″+ days (4.82 vs 5.04). Another candidate is an
  owner decision; every other candidate keeps its row and its scores, with
  `chosen` 0. `ifs9_ratio`, `aifs_ratio`, and `fine_ratio` (which contains them)
  are scored on short-lead data and may not be set for day 1.
- **When**: `hazelst method choose [--date D] [--dry-run]` prints the
  table (column `role`: `headline` for the windows and days, `beneath` for
  `corrected` under the headline, `day1` for day 1's candidate; blank
  when not chosen) and writes `method_gate`; `skill-learn` re-runs the choice nightly
  after refitting `snow_ratio`. Without a `method_gate` row a mountain
  uses `raw_mean` and shows no corrected value.

### Finer models for day 1 (J29)

The global models (13–25 km) leave `resort_ratio` about 25% low against
resort reports (held-out 2025-26: bias 0.75). Five finer models are collected
and scored for day 1 (decisions rows 30 and 41; data-sources.md, "Finer models (J29)"):
ECMWF IFS HRES 9 km (`ecmwf_ifs`), HRRR CONUS 3 km (`ncep_hrrr_conus`), HRDPS
Continental 2.5 km (`gem_hrdps_continental`), NBM CONUS (`ncep_nbm_conus`,
native snowfall), and AIFS (`ecmwf_aifs025_single`).

- **Collected** every `ingest-forecast` run at summit and base. Backfilled
  at summit: HRRR, HRDPS, and NBM from Previous Runs `previous_day1`, the
  global models' lead (J34); ECMWF 9 km and AIFS from the Historical
  Forecast API. They never enter the model mean, its range, the tags, or
  `resort_ratio`; those stay on the three global models, which since J34
  contain no finer model (data-sources.md, "Seamless overlap (J34)").
- **Ratios**: each finer model gets its own `snow_ratio` cells, fitted as
  `resort_ratio`'s (same bands, upslope split, fallbacks). Snow water is
  `snowfall_in / 7` for every model; for NBM, whose `snowfall` is native
  rather than 7:1, that quantity is a scaled snowfall and its ratio a scale
  factor on it, which works the same way.
- **Day-1 candidates** (`ratio.fine_values`), all lead day 1:
  - `ifs9_ratio`, `hrrr_ratio`, `hrdps_ratio`, `nbm_ratio`, `aifs_ratio`:
    one model's snow water by band × its own resolved ratio;
  - `fine_ratio`: the mean of those over the models with ≥ 15 fit days at the
    mountain (all of them when none has);
  - `nbm_raw`: NBM's native snowfall, as is;
  - `six_mean`, the six-model average: the plain mean of the resort-fitted day-1
    values of GFS, ECMWF 0.25°, and GEM (the global models in use) and HRRR,
    HRDPS, and NBM, each counted once (`ratio.six_members`). One of HRRR, HRDPS,
    and NBM that is stale, does not cover day 1, or has fewer than 15 fit days
    at the mountain is left out; with none of the three there is no `six_mean`.
    ECMWF 9 km and AIFS are not in it.

  A candidate whose model has fewer than 15 fit days at a mountain (its own
  all-band cell) is reported and left out of `method choose` for that
  mountain (`nbm_raw` with NBM; `fine_ratio` unless at least two finer
  models have enough fit days, since a mean of one model repeats it; `six_mean`
  unless one of HRRR, HRDPS, and NBM has, though it stays set for day 1).
- **Live**: a model counts when its run is at most 18 h old and it covers at
  least 23 hours of day 1. `report-build` stores each candidate as a 1d
  `forecast_window` row (method = the candidate name), and `forecast-verify`
  scores it. `six_mean` averages the values as printed (0.1″), so day 1 can be
  checked against the drawer.
- **Where it shows** (J45): at all eight mountains, day 1 and the 1d window take
  `six_mean` ([Method choice](#method-choice-j28)), and the 3d and 5d windows
  shift by the same difference, so the chart and the table still agree. Days
  2–5 stay on the mountain's global method (HRRR and HRDPS end 18–48 h after
  their run). With none of HRRR, HRDPS, and NBM usable at a mountain, day 1 is
  its global method's too (`day1_method` null). The day-1 cell's `title` names
  the day-1 method ("day 1: six-model average"). Pico's global method is the
  model mean, and its day 1 is the average of resort-fitted values like the
  others'.
- **Range** (J45, decisions row 41): the 1d range is the min–max of the values
  `six_mean` averages, and confidence is that range's, with the thresholds above.
  ECMWF 9 km and AIFS do not widen it. `windows.1d.by_model` holds the same
  values. The 3d and 5d ranges are the min–max of those models' window totals: a
  global model's day-1 value plus its own later days, HRRR's, HRDPS's, and NBM's
  (day 1 only) plus the mean's later days. Any other candidate's stored 1d
  `forecast_window` row carries the same spread with its own value added. On
  2026-11-28 2:40 PM Sugarbush's `ifs9_ratio` 4.0″ was published as 4.0–4.0,
  high; its six-model day 1 is 2.5″, 0.6–5.5, medium (decisions rows 36 and 41).
- **Drawer** (J45): where `day1_method` is set, day 1's `days[].by_model` holds
  each model's resort-fitted day-1 value, so the six are the values averaged.
  ECMWF 9 km and AIFS, and a model left out as stale or thin, keep their rows
  with their own resort-fitted value, outside the average and the range. Days
  2–5 stay as Open-Meteo reports them.
- **Backtest**: `ratio backtest` prints every candidate beside the global
  methods on the same days, the fit days per finer model and mountain, and
  the thin candidates. A test day without a candidate's value scores the raw
  mean for it; the fallback count is printed. HRRR, HRDPS, and NBM are scored
  at the global models' lead (Previous Runs `previous_day1`, 24–48 h); ECMWF
  9 km and AIFS are the Historical Forecast's stitched short-lead output, so
  the backtest favors `ifs9_ratio` and `aifs_ratio` by lead time (decisions
  rows 30, 35, and 40). `six_mean` is scored at the global models' lead over the
  models that have it: Previous Runs holds no ECMWF 0.25° snowfall at lead, so
  the archive's average is GFS, GEM, HRRR, HRDPS, and NBM (fewer before an
  archive starts), and only the live one has all six. The finer three are
  therefore 3/5 of the archive's average and 1/2 of the live one; J44's 1.457,
  60, 19, and 4.82 weigh the two groups equally, and its mean of the five, which
  is what this backtest scores, had 1.457, 58, 20, and 4.78.

## Corrected value (learned)

Once `skill` has at least 10 verified snow days for a mountain and model at
a lead, `report-build` also stores a `corrected` window (bias-scaled models
blended by 1 / MAE; [data-model.md](data-model.md#how-the-data-compounds),
step 4). The window table shows it as "Corrected N″" under the headline, and
only for a mountain where `method_gate` chose it: the same held-out test
and 0.05″ margin as the headline methods ([Method choice](#method-choice-j28)).
It never becomes the headline, so the chart and the table still agree. `corrected` is computed from the raw models, not from
`resort_ratio`.

## Accumulation (observed)

Per mountain: the new snow the resort reported on each of the 7 days before
the report date, season total, and base depth (`verify.accumulation`), with
the other sources beside each day (decisions row 24).

- Each day (6 AM to 6 AM) takes the resort-reported value the verification
  uses: resort 24 h (non-stale; `resort_llm` only without an adapter value),
  else SnoCountry for the same date, else none (`null`, shown as "no report").
  A day D reads `observation.obs_date` D + 1 (the 24 h ending the morning
  after). `last7_in` holds these values; `days[]` holds each day's value,
  `source`, and `context`: the NOHRSC 24 h value at the pixel and each PNS /
  LSR / GHCN report within 20 mi (`source`, `place`, `snow_in`, `elev_ft`,
  `distance_mi`, `hours`, `ending_at`), the same list `verification.context`
  stores. Context is never summed into the resort value.
- Season total and base depth come from the newest non-stale resort report of
  the last 3 days; without one they are `null` (no NOHRSC fallback).
  `sources` lists every resort-reported source used; the JSON carries them
  and the context sources (the page footer is one line, J35).
- A mountain with neither a resort value nor any context has no accumulation;
  the chart shows only mountains with a resort value, and the section shows
  its empty state when no mountain has 0.5″ or more of resort-reported snow
  in the 7 days.

## Pattern tags

Computed by `tags.py` from the numbers, before Claude sees anything. Tags ground
the narrative: Claude may name a pattern only when a tag or an NWS/WPC discussion
supports it.

| Tag | Rule (per mountain, per day) |
|-----|------------------------------|
| `nw_upslope` | 850 hPa wind 270–340°, ≥ 20 kt, RH ≥ 75%, T ≤ -8 °C, for ≥ 6 h |
| `mixing_base` | Precip ≥ 0.01″/h while base-elevation 2 m T > 33 °F |
| `rain_summit` | Precip ≥ 0.01″/h while summit 2 m T > 33 °F |
| `freezing_rain` | 850 hPa T > 32 °F while summit or base 2 m T ≤ 32 °F during precip, or NWS `iceAccumulation` prorated into the day ≥ 0.01″ |
| `wind_hold_watch` / `wind_hold_likely` | Summit gust ≥ `wind_hold_mph.watch` / `.likely` |
| `storm_type` | The storm type the mountain's NWS office AFD names most (J54; see [Storm types](#storm-types-j54)), or `none`. It never decides snow vs rain — a "coastal low" on 2026-11-25 brought ice and rain |

Thresholds are starting points; tune them with the verification scores
([agent-runs.md](agent-runs.md): `knowledge-propose` → `config_change`).

Implementation: `derive.py` (windows, days, NWS proration, stale models),
`tags.py` (tags, precip type per day and per hour), `storms.py` (storms and
their types), `ratio.py`
(`resort_ratio`), `method.py` (method choice), and `hourly.py` (the
hour-by-hour sheet).

**Check against the 2026-11-25 sample run** (`tests/unit/test_derive.py`):
rebuilt from the same model runs (GFS 06Z, ECMWF 06Z, GEM 00Z) through the
Single Runs API, derive reproduces the sample's precip type and tags on 39 of
40 mountain-days and the ECMWF window totals exactly. The differences come
from the inputs, not the method: `gfs_seamless` (the global id before J34) from the Single Runs API
blends the 06Z HRRR rather than the later HRRR the live API served at 10:44
AM, which moves GFS snow totals in the first two days and turns Sugarbush on
Fri 27 from rain to ice; GEM totals match to 0.1″ in 19 of 24 windows. NWS
grids from that morning were not saved, so NWS values are not compared.

## Storm types (J54)

`storms.py`, from `derive`. A **storm** is a run of consecutive report days on
which any mountain is wet (`precip_in` ≥ 0.10″ or `snow_in` ≥ 1″). Each storm
carries its days, its type, and a model track check
(`forecast.storms`, `payload.storms`, `digest.storms`).

| Type | Kind | Discussion wording (`sources/discussions.py`, `STORM_WORDS`) |
|------|------|---------------------------------------------------------------|
| `clipper` | track | "clipper" |
| `coastal` | track | "nor'easter", "coastal low / storm / system", "offshore low", "benchmark" |
| `miller_b` | track | "Miller B", "energy transfers", "transfers to a secondary / coastal low", a redeveloping or secondary low with "coast", "Gulf of Maine", or "offshore" in the same sentence |
| `st_lawrence` | track | a low that tracks, passes, or rides into the St. Lawrence Valley; a low that tracks (just, well) to our west or northwest, west of New England, or north of the area or the border; "cutter", "Great Lakes low" |
| `inland_runner` | track | "inland runner", "Appalachian runner", tracking up the Hudson, Connecticut, or Appalachians, "through the eastern" U.S. |
| `overrunning` | process | "overrunning", "isentropic lift / ascent" |
| `lake_effect` | process | "lake effect", "lake enhanced" |
| `ice_storm` | process | "ice storm", "cold-air damming" |
| `upslope` | tag | no type named, and `nw_upslope` on any mountain's storm day |

A place is not a type: "the St. Lawrence Valley" alone is a forecast zone, and
"snow showers redevelop" is not a Miller B. Neither is a negation.

- **Type.** Every storm-type match in the forecasters' sections of the three
  offices' newest AFDs (Key Messages, Synopsis, Discussion, What has changed,
  near, short, and long term; never aviation or marine), sentence by sentence.
  A sentence is about the report days it names (weekdays, "weekend", "today",
  "tonight", "tomorrow"); one that names none is about the days its paragraph
  named last, or before any, its section's days (near term: day 1; short term:
  days 2–3; long term: day 4 on; none in a summary section). A weekday is its
  first in the report; "next Monday" its first from day 3 on; "next weekend"
  the first weekend whose Saturday is day 3 or later. A sentence about days
  past the report (GYX on a Saturday: "late in the week or early next
  weekend"), and the paragraph's undated sentences after it, count for no
  storm. A negated mention
  ("the lack of cold air damming", "no clipper") does not count. A storm counts the sentences about its days; with no such sentence
  and one storm in the report, the sentences about no day. The type is
  `miller_b` when a transfer is named beside another track; else the
  most-named track; else the most-named process; ties go to table order; else
  `upslope` from the tag; else `none`. A mountain's own `storm_type` applies
  the same rule to its office's whole AFD.
- **Two lows.** One run of wet days can hold two: a St. Lawrence low with rain,
  then a coastal low behind it (Dec 14–16, 2026). `lows` lists them in order,
  each with its track and days, when the discussions name a track that starts
  after the last day of the one before it. Tracks named for the same days are
  offices naming one low; a `miller_b` already names both. Else it is empty.
- **Model track.** GFS `pressure_msl` at five points
  (`sources/open_meteo_track.py`): the 40°N 70°W benchmark and the Gulf of
  Maine (coastal), Albany (the Hudson), Massena and Montreal (the St.
  Lawrence Valley). Each point's dip is its lowest pressure during the storm's
  hours below the straight line between its pressure 12 hours before and 12
  hours after them. With the deepest coastal dip C and the deepest inland dip
  I: both shallower than −5 hPa: `none`; both −6 hPa or deeper and C at least
  6 hours after I: `miller_b`; C at least 3 hPa deeper: `coastal`; I at least
  3 hPa deeper: `inland_runner` at Albany, else `st_lawrence`. A broad, deep
  low dips every point about alike; then the same 3 hPa rule runs on each
  group's lowest pressure in the storm's hours (Dec 15, 2026: dips all −23 to
  −29 hPa, but Massena 992 hPa against the Gulf of Maine's 999: `st_lawrence`).
  Neither group clear: `none`. No pressure rows: `null`. A clipper is a weak St. Lawrence-track low
  and usually dips too little to show.
- **Disagreement.** `track_disagrees` when the type and the model track are
  both tracks and differ (`clipper` and `st_lawrence` agree, as do `coastal`
  and `miller_b`, which ends on the coast). With two lows the model track may
  agree with either. The writer then
  keeps the forecasters' type and says the track is uncertain. The model track
  never replaces the type.

Checked on four 2025-26 storms (`tests/unit/test_storms.py`, the three
offices' AFDs from the IEM archive and GFS pressure from the Historical
Forecast API): the 2026-01-05 clipper (`clipper`, track `none`), the
2026-01-09 low north of the area (`st_lawrence` / `st_lawrence`), the
2026-02-10 transfer (`miller_b` / `miller_b`), and the 2026-02-22 nor'easter
(`coastal` / `coastal`, 971 hPa near the benchmark).

## Outlook (J55)

`outlook.py`, at report time, from the newest inputs `ingest-forecast` stored
within two days before the edition (`sources/outlook.py`; data-sources.md,
Outlook). It covers days 5–14 (the report day is day 1; the grid shows days
1–4) and carries no amounts.

- **CPC 8–14 day outlook**: the temperature and precipitation category most
  mountains have (`above`, `near`, `below`, `ec`; ties go to a lean), the mean
  probability of the mountains with it, and CPC's valid dates.
- **Teleconnections**: the GEFS members' mean AO, NAO, and PNA, averaged over
  days 8–14. **The pattern favors** `coastal` when the NAO ≤ −0.5 (blocking),
  else `st_lawrence` when the PNA ≤ −0.5 (trough West, ridge East), else
  `clipper` when the PNA ≥ 0.5 (ridge West, northwest flow), else nothing.
- **Storm signal**: for each day, the share of ensemble members (GEFS 0.5°,
  31; ECMWF ENS 0.25°, 51) with 3″ or more at any mountain's summit, each
  model counted once (the mean of the two shares). A day at 0.3 or more is a
  `storm_day`. Starting point; tune it with the scores.
- **What a member brings**: each 3-hour step's liquid at a summit is typed by
  the precip rules' temperatures (below): rain above 33 °F, ice at or below it
  with 850 hPa above 32 °F, else snow at 10″ per inch of liquid (resorts report
  9–15). By the mountain with the most of each, a member's day is 3″ or more of
  snow, a lighter snow (1″ up to 3″), rain (0.1″ or more), or ice (0.05″ or
  more): the first that fits, so a member counts once. Before this rule the
  storm signal used the API's `snowfall`, which counts much cold precipitation
  as rain and ran low (2026-12-31, for 01-08: 0.12, now 0.24).
- **Summit highs**: the 10th, 50th, and 90th percentile of the members' mean
  high over the eight summits, members pooled.
- **Flow** (`outlook.flow`, for the page's maps only; the digest leaves it out):
  the ensemble-mean 500 hPa height and sea-level pressure at 18Z. The jet is the
  5,460 m line, closed around its mild side (`contour.py`); lows are local
  pressure minima at or below 1006 hPa and highs maxima at or above 1026 hPa;
  the wind over Vermont follows the height lines.
- **Scoring (later)**: the payload keeps `storm_days` and `temp` so a later
  job can score them against the resorts' reports and observed temperatures.

The writer turns it into "Looking ahead" (narrative.md), and `report-check`
rejects an amount, a mountain name or group, a temperature word CPC's
category does not support ("colder" needs `below`, "milder" `above`; a cold
front is not a temperature claim), and a storm type neither the pattern nor
the digest names.

## Precip type (per mountain per day, at the summit and at the base)

Computed in code (`tags.day_precip`); the page and the narrative read it,
neither infers it. The same rules run at each elevation with that elevation's
2 m temperature and snow (the liquid and the wet hours are the summit
series'; the two points share a latitude and longitude):

| Order | Rule | Type |
|-------|------|------|
| 1 | liquid < 0.05″ and snow < 0.2″ | `dry` |
| 2 | snow ≥ 5 × liquid (half or more fell as ~10:1 snow) | `snow` |
| 3 | a wet hour above 33 °F at that elevation | `rain` |
| 4 | a wet hour at or below 32 °F there with 850 hPa above 32 °F, or NWS ice ≥ 0.01″ | `ice` |
| 5 | otherwise | `mix` |

- `precip_type` is the summit's (stored in `forecast_day.precip_type`; the
  page's snow grid), `base_precip_type` the base's.
- **Settled for the amount shown.** The snow methods (resort ratio, day 1)
  change a day's amount after it is typed. A `rain` or `ice` summit day that
  then shows 0.5″ or more is `mix` in the report (`derive.settle_types`):
  2026-12-16 at Loon was rain turning to snow, and the grid showed 3.2″ while
  the text said only rain. `freezing_rain_at` still places the ice.
  `report-check` (`mixed_snow`) fails a mountain's entry that leaves out 1″ or
  more on a `mix` day. `forecast_day` keeps the type of the raw model mean.
- `freezing_rain_at` lists each elevation that has a freezing-rain hour (rule
  4) on a day that is not `dry` there, so a `rain` day can still carry
  freezing rain at the summit. NWS ice counts at both elevations.
- These three fields are the single source of precip type for a mountain-day
  in the digest (J33, decisions row 33). The tags `mixing_base`,
  `rain_summit`, and `freezing_rain` stay in `forecast_day.tags` and the page
  JSON (skill cells read them) but are not passed to the writer, since a
  mountain-wide `freezing_rain` tag beside a summit `rain` type read as a
  contradiction (2026-11-27, Sugarloaf Monday).
- Before J33 the summit's rule 4 used the colder of the summit and base
  temperatures; re-deriving every production run of 2026-11-26/27 with the
  summit-only rule reproduced every stored `precip_type`.

## Hour by hour (J53)

The page's hour-by-hour sheet (report-page.md) shows 48 summit hours per
mountain from the first whole hour after the edition is issued. `report-build`
computes them from the ingest the day cells use (`hourly.py`) and stores them in
the payload as `mountains[].hourly`.

- **Model:** temperature, gust, 10 m wind direction, liquid, snowfall, and
  850 hPa temperature are NBM's (`ncep_nbm_conus`), GFS's (`gfs_global`) in an
  hour where NBM has no value, one value at a time. Values are never averaged
  across models, so neither are directions. NBM has no 850 hPa temperature, so
  that one is GFS's. Each hour is Open-Meteo's: precipitation is the hour
  ending at the time shown.
- **Type:** the day rules (above) on the hour (`tags.hour_precip`): the hour is
  dry when its liquid is under 0.01″ and neither its snow nor its NWS ice
  reaches 0.005″; otherwise rules 2–5 (`tags.wet_type`, which the day rules
  also use) with the hour's snowfall, its liquid (or its NWS ice, when
  larger), its summit temperature, and its 850 hPa temperature. NWS ice in the
  hour counts as freezing, as NWS ice in the day does for the day.
- **Snow** adds up to each of the grid's four day cells (6 AM to 6 AM): the
  cell's amount as shown (`page.shown_snow`: 3.4″ is 3″, 0.6″ is .6″) is
  split into hundredths over the day's 24 hours (largest remainder, so the
  hours sum to it exactly), weighted by NBM's hourly snowfall in the hours
  whose type is snow; by NBM's snowfall in all hours when none is; by the mean
  hourly snowfall of the models behind the cell (the global models in use, and
  on day 1 the finer models `six_mean` averages where it sets day 1) when NBM
  has no snow that day; else evenly. An hour holding snow shows it, whatever
  its type. Hours after the fourth day cell keep NBM's own snowfall in snow
  hours. The sheet starts after 6 AM, so its first day shows only the rest of
  that day's amount.
- **Ice** is the NWS `iceAccumulation` grid prorated into the hour (the
  proration the windows use), or the hour's liquid where NWS has none (beyond
  the grid's three days, or no ice where the model has freezing rain).
- **Rain** (a rain or mix hour without snow) is the hour's liquid.
- An amount under 0.005″ shows as dry.

## Powder score

0–100, for ranking only: 24 h summit snow (50%), summit temp ≤ 20 °F (20%),
gust below the watch threshold (20%), no mixing (10%). Documented in `SKILL.md`
so the ranking and the narrative agree.

## JSON shape (per mountain; stored in `report`, served at `/api/report/<date>.json`)

```json
{
  "key": "killington",
  "forecast": {
    "method": "raw_mean",
    "day1_method": "six_mean",
    "windows": {
      "1d": { "snow_in": 4, "range": [3, 6], "confidence": "high", "nws_in": 5, "nws_disagrees": false,
              "by_model": { "gfs_global": 3, "ecmwf_ifs025": 4, "gem_global": 6 } },
      "3d": { "snow_in": 10, "range": [7, 14], "confidence": "medium", "nws_in": 9 },
      "5d": { "snow_in": 13, "range": [8, 19], "confidence": "low", "nws_in": null }
    },
    "days": [
      { "date": "2026-11-26", "snow_in": 4, "range": [3, 6], "hi_f": 26, "lo_f": 14,
        "gust_mph": 32, "freezing_level_ft": 1800, "precip_in": 0.4,
        "precip_type": "snow", "sky": "cloudy", "tags": ["nw_upslope"],
        "by_model": { "gfs_seamless": 3.2, "ecmwf_ifs025": 4.1, "gem_seamless": 5.8,
                      "ecmwf_ifs": 4.4, "ncep_hrrr_conus": 3.9 } }
    ],
    "storm_type": "clipper"
  },
  "accumulation": {
    "source": "resort",
    "last7_in": [0, 2, 3, 1, 0, 0, 2],
    "season_in": 25,
    "base_in": 18
  },
  "conditions": { "trails": [22, 155], "lifts": { "open": 6, "hold": 0, "closed": 15 } },
  "alerts": ["Winter Weather Advisory"],
  "powder_score": 71,
  "hourly": [
    { "at": "2026-11-26T14:00:00Z", "temp_f": 24, "gust_mph": 28, "wind_from": 135,
      "precip": "snow", "amount_in": 0.4 }
  ]
}
```

`hourly` (J53) holds the 48 hours of the page's hour-by-hour sheet ([Hour by
hour](#hour-by-hour-j53)): `precip` is `snow`, `ice`, `rain`, or `dry`;
`amount_in` is the snow or ice accumulation, the rain's liquid, or 0;
`wind_from` is degrees, `null` for hours ingested before J53. Payloads stored
before J53 have `[]`.

`days[].by_model` (J35) is each model's summit snowfall for the day as
Open-Meteo reports it, before any ratio: the global models and the finer
models, each only where its run covers at least 23 hours of the day. Where
`day1_method` is set, day 1's holds each model's resort-fitted value instead
(J45). It feeds
the page's model drawer; the mean, the windows,
and the digest do not read it. Payloads stored before J35 have `{}`.

`days[].range` (J38) is the min–max of the models behind that day's `snow_in`
(the raw models, or each times its ratio where `resort_ratio` is the method;
day 1's is the 1d window's), so it always holds `snow_in`. The page's in-cell
range reads it. Payloads stored before J38 have `null`.

Run-level fields: `issued`, `discussions` (`{ "BTV": "...", "ALY": "...",
"GYX": "...", "WPC": "..." }`, Key Messages + Discussion only).
