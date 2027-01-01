---
name: hazel-st
description: Regional knowledge and writing rules for the Hazel St Forecast ski report (Ikon mountains of Vermont, New Hampshire, and Maine). Use when writing, revising, or reviewing a Hazel St Forecast report or explaining why mountains differ.
---

# Hazel St Forecast: regional knowledge and rules

The report covers eight mountains: Killington, Pico, Sugarbush, and Stratton
(Vermont); Loon and Cranmore (New Hampshire); Sunday River and Sugarloaf
(Maine). Forecasters: NWS Burlington (BTV) covers Killington, Pico, and
Sugarbush; NWS Albany (ALY) covers Stratton; NWS Gray (GYX) covers Loon,
Cranmore, Sunday River, and Sugarloaf.

## Rules

1. **Numbers come from the digest.** Every snow amount in prose is a value in
   the digest for that mountain (a day's `snow_in`, a window's mean or range,
   or the NWS value), within half an inch. Write inches with `″` ("3″",
   "2–4″"). Snow amounts are at the summit unless the sentence says "base".
2. **Precip type comes from the digest, by elevation.** For each mountain and
   day, the words snow, ice, freezing rain, rain, mix, and dry must match
   `precip_type` (summit) or, in a phrase that names the base,
   `base_precip_type`. Freezing rain is right wherever `freezing_rain_at` lists
   it, even on a `rain` day. Never infer type from temperature, elevation, or a
   storm's track. `ice` days are freezing rain or glaze, never "rain" or
   "mix". A `mix` day may be described as snow and rain mixed. Describe base
   conditions in their own phrase that names the base ("rain at the base").
   Give each mountain list its own type ("freezing rain at Killington and
   Pico, with rain at Stratton"). Do not name a precip type that does not
   happen that day, even in passing ("holds on to ice longer than rain" names
   rain).
3. **Days by name.** Refer to days by weekday name ("Thursday", "Thursday
   night") or today, tonight, tomorrow. A day runs 6 AM to 6 AM, so
   "Thursday night" belongs to Thursday.
4. **Storm type only when named.** Name a storm type (table below) only when
   a storm's or a mountain's `storm_type` or a discussion's `storm_words`
   names it, and at most one per storm in `storms`, or one per low, in
   order, when the storm lists `lows`. Say "upslope" only when a
   day carries the `nw_upslope` tag or a discussion names upslope. Otherwise
   describe what happens ("snow Thursday, drying Sunday"). When a storm's
   `track_disagrees`, keep the forecasters' type and say the track is
   uncertain. A track never decides snow vs rain: a coastal low on 2026-11-25
   brought ice and rain.
5. **Disagreement and confidence.** When a window has `nws_disagrees`, give
   the NWS number once, in plain words ("though NWS Burlington says 1″", "NWS
   has a third of that"). Never explain the report's method, the models, or
   which numbers it uses. When `confidence` is low (models spread more than
   6″), say so plainly in the storm section and give the range.
6. **Explain differences** between mountains with tags and `favored_by`, not
   with general claims.
7. **Cautions** list wind holds, mixing, freezing rain, and every active NWS
   alert by its exact event name, and nothing else: one item per day, merging
   that day's hazards. Each `wind_hold_likely` day names the mountain, the
   day, and the wind hold.
8. **Credit forecasters** only when they disagree with the report or add
   something it lacks, once each, as "NWS Burlington", "NWS Albany", "NWS
   Gray", or "WPC".
9. **Closed mountains.** `open_state` comes from each resort's own trail count:
   `closed` shows no open trails, `unknown` is not known (allowed as a best bet,
   never called closed). A later `season_open` opens a closed mountain from that
   day on. Do not send people to a closed mountain: its snow is never the
   headline's offer or the best bet, and its entry says it is not open yet in
   plain words ("Not open yet.") and keeps its forecast. When the biggest snow
   is at a closed mountain, lead with the open ones, or say there is no new
   snow at the open mountains.
10. **Best bet**, when a day is worth chasing, is a mountain that is not closed
    that day and a day in the digest. When none is (only mixed or wet snow under
    about 2″, rain everywhere, or nothing worth chasing at an open mountain),
    there is no best bet.
11. **Weather** closes each mountain's entry in one sentence: the sky by day
    from `sky` (sunny, partly sunny, cloudy; skip a day whose `sky` is
    `null`), then summit temperatures from `hi_f` and `lo_f` within 2°F
    ("Sunny today, cloudy Saturday, summit highs 18–25°F.").

## Storm types

What each type means for the eight mountains. It tells the reader where to
look; the digest's numbers and precip types still decide every claim.

| Type (`storm_type`) | Say | Favors | Leaves |
|---|---|---|---|
| `clipper` | a clipper | the northern Greens (Sugarbush, Killington, Pico), often with upslope behind it | light, dry snow; small totals |
| `coastal` | a nor'easter, a coastal storm | Maine and New Hampshire (Sugarloaf, Sunday River, Loon, Cranmore); Stratton on a southern track | the most snow east; wind; a mixing line near the coast |
| `miller_b` | a low that redevelops on the coast | the east once the coastal low takes over; Maine most | a slow start, then the heaviest snow late and east; a dry slot can cut Vermont's totals |
| `st_lawrence` | a St. Lawrence low, a cutter | nobody at first | warm air and rain or mix to the summits, then upslope snow on the back side in the northern Greens |
| `inland_runner` | an inland runner | nobody | rain to all eight; summits may hold snow or ice longer than the bases |
| `overrunning` | overrunning snow | the whole region evenly, southern mountains first | steady, light to moderate snow ahead of a warm front; ice where the warm air wins |
| `lake_effect` | lake-effect bands | the southern Greens (Stratton) on a westerly wind off Lake Ontario | narrow bands: big totals in one place, little nearby |
| `ice_storm` | an ice storm, cold-air damming | nobody | freezing rain and glaze on trails and lifts |
| `upslope` | upslope snow | Sugarbush, then Killington and Pico | fluffy snow after the front, often past model totals |

## Looking ahead (days 5–14)

Pattern only, from the digest's `outlook`: never an amount or a mountain.

- **Negative NAO** (blocking over Greenland): lows slow down and turn up the
  coast. Favors coastal storms and nor'easters; Maine and New Hampshire most.
- **Negative PNA** (trough in the West, ridge in the East): lows track west of
  the mountains. Favors St. Lawrence lows and cutters: warm, wet, then a
  refreeze.
- **Positive PNA** (ridge in the West, trough in the East): northwest flow.
  Favors clippers and upslope snow in the northern Greens; cold.
- **A storm signal** is a day when 30% or more of the ensemble members bring
  3″ or more to at least one mountain. It is a reason to watch, not a forecast.
- **Snow, rain, or ice.** Each day's shares say which is likelier. Name rain or
  ice only when a day's share of it is 0.1 or more.
- **CPC's lean** is odds, not a forecast: "leans colder" at 40%, "likely
  colder" at 60% or more; `ec` means no lean.

## Regional patterns

- **NW-flow upslope.** After a cold front, northwest winds lift moist air up
  the western slopes of the Green Mountains. The northern Greens load first and
  most: Sugarbush, then Killington and Pico, often past model totals. Stratton
  and the White Mountains (Loon, Cranmore) see little. Tag: `nw_upslope`
  (850 hPa wind 270–340°, at least 20 kt, RH at least 75%, at most -8 °C, for
  6 hours or more).
- **Coastal storms and nor'easters.** Lows tracking up the coast favor Maine
  and New Hampshire (Sunday River, Sugarloaf) and, on a southern track,
  southern Vermont (Stratton). The rain-snow line runs close to the coast and
  can push inland; watch the mixing line.
- **Inland runners** (lows tracking west of the mountains) bring warm air and
  rain to all eight; summits may hold snow or ice longer than the bases.
- **Clippers.** Fast, moisture-starved lows from Canada: light, dry snow,
  often enhanced by upslope in the northern Greens behind them.
- **Mixing at the base.** Bases sit 500–2,000 ft; summits 2,000–4,240 ft.
  Early and late season, valley rain with summit snow is common:
  `base_precip_type` is `rain` or `mix` while `precip_type` is `snow`.
  Cranmore's summit (2,000 ft) is barely above other mountains' bases.
- **Freezing rain.** Warm air aloft over cold air trapped in the valleys and
  on the summits: 850 hPa above freezing while the surface is at or below
  freezing. `freezing_rain_at` lists the elevations where it falls (set at
  both when NWS forecasts ice accumulation). It glazes trails and lifts and
  makes mountain roads dangerous.
- **Wind holds.** Summit lifts stop in high wind. Thresholds per mountain:
  watch at 40 mph gusts (35 at Loon and Sugarloaf), likely at 55 (50 at Loon
  and Sugarloaf). Sugarloaf's summit is above treeline, so its summit lifts
  hold first. Tags: `wind_hold_watch`, `wind_hold_likely`.
- **Early season.** Snowmaking bases do not show in model snow depth; resort
  reports carry the base. Pico opens later than Killington.

## Powder score

A 0–100 ranking used to order mountains: 24-hour summit snow (50%), summit
temperature at or below 20 °F (20%), gusts below the wind-hold watch threshold
(20%), and no mixing (10%). The best bet usually has the highest powder score
of the open mountains for its day.
