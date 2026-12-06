# Mountains

Ikon access for 2026-27 in VT / NH / ME, plus Killington (on Ikon via the
Killington–Pico day allowance; listed explicitly so it is never dropped).

| Key | Mountain | State | Summit ft | Base ft | Lat, Lon | NWS office | Ikon access | Notes |
|-----|----------|-------|-----------|---------|----------|------------|-------------|-------|
| `killington` | Killington | VT | 4,241 | 1,165 | 43.604, -72.820 | BTV | Ikon / Base, days shared with Pico | Always included |
| `pico` | Pico | VT | 3,967 | 2,000 | 43.662, -72.842 | BTV | Shared Killington–Pico days | |
| `sugarbush` | Sugarbush | VT | 3,975 | 1,483 | 44.136, -72.903 | BTV | Full Ikon (Alterra) | NW-flow upslope favored |
| `stratton` | Stratton | VT | 3,875 | 1,872 | 43.113, -72.908 | ALY | Full Ikon (Alterra) | Southern-track storms favored |
| `loon` | Loon | NH | 3,065 | 950 | 44.036, -71.621 | GYX | Ikon (Boyne) | |
| `cranmore` | Cranmore | NH | 2,000 | 500 | 44.056, -71.112 | GYX | 2 days, full Ikon only | Verify 2026-27 status |
| `sunday_river` | Sunday River | ME | 3,140 | 800 | 44.473, -70.857 | GYX | Ikon (Boyne) | |
| `sugarloaf` | Sugarloaf | ME | 4,237 | 1,417 | 45.031, -70.313 | GYX | Ikon (Boyne) | Summit lifts wind-hold often |

Open: confirm whether Pleasant Mountain (ME) or Saddleback (ME) carry Ikon
access for 2026-27. Coordinates and elevations are approximate; confirm before
build.

## mountains.json entry

```json
{
  "key": "killington",
  "name": "Killington",
  "state": "VT",
  "lat": 43.604, "lon": -72.820,
  "summit_ft": 4241, "base_ft": 1165,
  "nws": { "office": "BTV", "grid": "BTV/XX,YY" },
  "report_adapter": { "preset": "dor_html", "params": { "host": "killington.com" } },
  "wind_hold_mph": { "watch": 40, "likely": 55 },
  "season_open": "2026-11-22",
  "favored_by": ["nw_upslope", "clipper"],
  "webcams": [
    { "name": "Summit", "youtube": "<11-character video id>" },
    { "name": "Base", "youtube_channel": "UC<22 characters>" }
  ]
}
```

`nws.grid` is resolved once from `api.weather.gov/points/{lat},{lon}` and cached.
`favored_by` lists the pattern tags that historically favor this mountain; the
narrative uses it to explain why totals differ (see narrative.md).

`webcams` (J53, optional) lists the mountain's live YouTube streams for the
page's cams sheet, in the order shown: a `name` (the caption, at most 40
characters) and exactly one of `youtube` (a video id) or `youtube_channel` (a
channel id; the embed plays that channel's current live stream). The roster is
read when the server starts, so a change shows after a restart on every page,
old ones included. An empty or missing list means no camera button.

The roster uses video ids, not channel embeds: each resort channel runs several
streams at once and a channel embed plays only one. At most four cams per
mountain, winter views first; golf-course cams are left out. Sources (verified
2026-12-06 through YouTube oEmbed): Sugarbush, Stratton, Loon, Sunday River and
Sugarloaf from their official channels' streams; Cranmore's Meister Cam from
the Mount Washington Observatory channel, as embedded on cranmore.com/cams.
Killington and Pico stream only on HDRelay and Roundshot, so they have no
cams.

## Report adapters

`report_adapter` for each mountain. Presets and field paths are in
[data-sources.md → Resort adapters](../design/data-sources.md#resort-adapters).

```json
{
  "killington":   { "preset": "dor_html",        "params": { "host": "killington.com" } },
  "pico":         { "preset": "dor_html",        "params": { "host": "picomountain.com" } },
  "sugarbush":    { "preset": "mtnpowder",       "params": { "feed_key": "sugarbush", "resort_id": 70 } },
  "stratton":     { "preset": "mtnpowder",       "params": { "feed_key": "stratton", "resort_id": 1 } },
  "loon":         { "preset": "boyne_reportpal", "params": { "host": "www.loonmtn.com", "code": "lm" } },
  "cranmore":     { "preset": "cranmore_html",   "params": {} },
  "sunday_river": { "preset": "boyne_reportpal", "params": { "host": "www.sundayriver.com", "code": "sr" } },
  "sugarloaf":    { "preset": "boyne_reportpal", "params": { "host": "www.sugarloaf.com", "code": "sl" } }
}
```

Set `"report_adapter": null` to disable a mountain's adapter (build-plan
Fallbacks); its accumulation and verification then use SnoCountry's copy of
the resort number, else show "no report"; PNS, LSR, GHCN, and NOHRSC stay
beside it as context.
