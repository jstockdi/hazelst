# Hosting on frank

frank runs each project as a digest-pinned Compose stack behind Cloudflare
Tunnel → Caddy (frank repo: `docs/02-stack-and-architecture.md`,
`docs/03-release-and-operations.md`, `projects/README.md`). Hazel St Forecast
follows the same contract as `mixtape` and `bcl`.

## Release

1. `image.yml` in this repo builds on push to `main` and pushes
   `ghcr.io/jstockdi/hazelst:<git-sha>` — `amd64` only, no `latest` tag.
2. The deploy pins the **digest** of that SHA in the frank repo's
   `projects/hazelst/compose.yml`, in a PR against frank.
3. On frank: `make deploy STACK=hazelst` (pull the pinned digest, `up -d`).
4. Rollback: revert the digest in `compose.yml`, deploy again. The SQLite file
   is forward-compatible across one release (migrations are additive only).

## Changes in the frank repo

| File | Change |
|------|--------|
| `projects/hazelst/compose.yml` | New stack (below) |
| `projects/hazelst/secrets.enc.env` | SOPS-encrypted `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) and, since J51, `HAZELST_CLAUDE_FALLBACK_TOKEN` (a second token or an API key, used after a usage limit or an auth failure); decrypted at deploy to git-ignored `hazelst.env` (mode 600) |
| `platform/Caddyfile` | `http://hazelst.thmxtp.com { reverse_proxy hazelst:8080 }` |
| `platform/cloudflared/config.yml` | Ingress rule `hostname: hazelst.thmxtp.com` → `http://caddy:80`, above the catch-all |
| `systemd/frank-hazelst.service` | Boot supervision, same shape as the other stacks |
| `scripts/hazelst-storage.sh` | Idempotent `lv-hazelst` carve, fstab mount, owner and mode |
| `projects/monitoring/prometheus/prometheus.yml` | Scrape job `hazelst` → `hazelst:8080/metrics` over `edge` |
| `projects/monitoring/prometheus/rules/hazelst.rules.yml` | Report-age, backup-age, and scrape-down alerts |

Merged as frank !68 (stack), !69 (ingress), and !70 (monitoring and the
J20 digest).

## Compose sketch

```yaml
name: frank-hazelst

networks:
  edge:
    external: true

services:
  hazelst:
    image: ghcr.io/jstockdi/hazelst@sha256:<digest> # <git-sha>
    container_name: hazelst
    restart: unless-stopped
    networks: [edge]          # Caddy reaches hazelst:8080; outbound HTTPS for data sources
    env_file: [hazelst.env]   # CLAUDE_CODE_OAUTH_TOKEN (decrypted from secrets.enc.env)
    environment:
      TZ: America/New_York
      NWS_USER_AGENT: hazelst-forecast (github.com/jstockdi/hazelst)
      HOME: /tmp/home         # writable HOME on the tmpfs for the Claude CLI
      HAZELST_SCHEDULER: "true"  # run the job schedule in the serving process
      HAZELST_ENABLE_AGENTS: "true"  # Claude calls, bounded by the daily cap (10)
    volumes:
      - /srv/hazelst:/data:rw # SQLite; host dir pre-chowned 65532:65532, 0750
    user: "65532:65532"
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    healthcheck:
      start_period: 30s       # image ships HEALTHCHECK -> GET /health
    deploy:
      resources:
        limits: { cpus: "1.0", memory: 512M }
```

The stack also runs the Signal sidecar, below ([Signal sidecar](#signal-sidecar)):
hazelst joins a second, internal network and sets `HAZELST_SIGNAL_ENABLED`.

```yaml
networks:
  signal-private: { internal: true }   # hazelst and hazelst-signal only
  signal-egress: {}                    # hazelst-signal only: outbound to Signal

volumes:
  signal-store: {}                     # the linked account; mounted only in hazelst-signal

services:
  hazelst-signal:
    image: ghcr.io/jstockdi/hazelst-signal@sha256:<digest>
    container_name: hazelst-signal
    restart: unless-stopped
    networks: [signal-private, signal-egress]
    environment:
      SIGNAL_GROUP_TITLE: HazelSt Forecast
    volumes: ["signal-store:/store:rw"]
    user: "65533:65533"
    read_only: true
    tmpfs: ["/tmp:exec,mode=1777,size=512m"]   # signal-cli unpacks libsignal (194 MB) into /tmp
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
```

`ANTHROPIC_API_KEY` must not appear in `hazelst.env` or `environment`: the
Claude CLI prefers it over the token. An API key used as the fallback goes in
`HAZELST_CLAUDE_FALLBACK_TOKEN`; the app passes it to the fallback call only.

**Rotate or add a Claude credential.** In the frank repo,
`sops projects/hazelst/secrets.enc.env` and set `CLAUDE_CODE_OAUTH_TOKEN` or
`HAZELST_CLAUDE_FALLBACK_TOKEN`; merge the change as a frank PR; on frank,
`git pull --ff-only`, re-decrypt to `hazelst.env` (the `sops -d` line under
First deploy), and `make deploy STACK=hazelst`. `hazelst config` shows each as
`set` or `unset`, never the value. The Claude CLI writes ~32 KB of config
files under `HOME` per call; `/tmp` is a tmpfs, so nothing persists and the root
filesystem stays read-only (verified in the J01 spike).

No published ports, no host network, plain HTTP on `edge` (TLS terminates at
Cloudflare, like `bcl-gateway`).

## Outbound traffic

The container needs HTTPS egress to: `api.open-meteo.com`,
`previous-runs-api.open-meteo.com` (`season-backfill` only), `api.weather.gov`,
`mesonet.agron.iastate.edu`, the NOHRSC data host, `good-cormorant-17.convex.site`
and `snocountry.com` (SnoCountry), `www.ncei.noaa.gov` (GHCN-Daily), each enabled
resort report site, and
`api.anthropic.com` (Claude Agent SDK; nonessential CLI traffic such as
telemetry and update checks is disabled). frank is dual-stack with no per-container egress filter
today; if one is added, this is the allowlist.

The sidecar needs HTTPS egress to Signal's hosts only (`chat.signal.org`,
`storage.signal.org`, and the other `*.signal.org` service hosts).

## Operations

- **Logs:** stdout, one line per job step with source timings and failures
  (picked up by the Phase 5 log pipeline when it lands).
- **Backups:** `/srv/hazelst/hazelst.db` is the product's memory (all raw data,
  verification, learned skill, knowledge). The `backup` job runs weekly, Sunday
  4:00 AM, in the in-process schedule: Python's `sqlite3` online backup API (frank
  has no `sqlite3` CLI) writes `/srv/hazelst/backups/hazelst-<date>.db` through a
  `.partial` file and a rename, then keeps the newest 4 (decisions row 31). Run
  one by hand with `docker exec hazelst hazelst run backup` (it prunes the same
  way). The copies share the 40 GB LV with the live database; an off-host copy
  belongs to the frank backup set (frank doc 03 §7), not yet built. Growth was
  about 20 MB/day on 2026-12-01 (data-model.md, Size), when the database was
  1.09 GB; at that rate the volume fills around September 2027.
  List the copies inside the container (`docker exec hazelst ls -l
  /data/backups`); the host path needs `sudo`.
- **Alerts:** `/metrics` exports `hazelst_report_published_timestamp_seconds`,
  `hazelst_backup_last_success_timestamp_seconds`, and
  `hazelst_report_job_failed`, `hazelst_signal_post_failed`, and
  `hazelst_signal_post_missed` (only while Signal posting is on), read from the
  database at scrape time. frank's Prometheus (frank-monitoring, on `edge`) scrapes
  `hazelst:8080` and evaluates `rules/hazelst.rules.yml`:
  `HazelstReportStale` (newest report older than 26 h for 15 min),
  `HazelstBackupStale` (newest backup older than 8 days for 30 min; backups are weekly),
  `HazelstReportFailed` (`hazelst_report_job_failed == 1`: the newest report
  job published nothing; J33),
  `HazelstSignalPostFailed` (`hazelst_signal_post_failed == 1`: the newest
  finished Signal post was given up or may not have arrived; J50),
  `HazelstSignalPostMissed` (`hazelst_signal_post_missed == 1`: from 11:00 AM,
  today's morning post was never queued or is still unsent; J50), and
  `HazelstScrapeDown` (`up == 0` for 10 min). Like frank's other rules they
  surface in Prometheus `/alerts` and Grafana; no Alertmanager pages yet.
- **Season backfill** (manual, once after the first deploy): loads the
  2025–26 season and rebuilds `skill`:

  ```bash
  docker exec hazelst hazelst season-backfill --from 2025-11-01 --to 2026-04-30
  ```

  It runs one `season-backfill` job per month (the job lock is released between
  months, so scheduled jobs wait at most one month's run), then `skill-learn`,
  and prints one JSON line per month and a final summary (`seconds`,
  `db_bytes`, the `skill-learn` summary). Measured locally on 2026-11-26: a
  full month took 67 s (Previous Runs 32 s, PNS 22 s, NOHRSC 12 s, LSR 1 s)
  and added 30 MB, so the season takes about 7 minutes and about 180 MB
  (NOHRSC grids are half of it). Run it outside the 6:45–9:00 AM and
  2:30–2:45 PM slots. It is idempotent: a rerun sends only the requests that
  failed before, so after an error the same command fills the gaps.

  **SnoCountry history** (J23, once after its deploy): one request per
  mountain loads the whole resort history, then the stored editions are
  re-scored and `skill` is rebuilt:

  ```bash
  docker exec hazelst hazelst season-backfill --from 2019-11-01 --to 2026-04-30 --sources snocountry --no-learn
  docker exec hazelst hazelst forecast-verify --from 2024-01-20 --to 2026-04-30
  docker exec hazelst hazelst run skill-learn
  ```

  `--sources` takes any subset of `previous_runs,lsr,pns,nohrsc,snocountry,ghcn`.
  With `snocountry` alone it is one job run (about 2 s, 15,700 rows); a rerun
  sends no requests.

  **GHCN-Daily station history** (J24, once after its deploy):

  ```bash
  docker exec hazelst hazelst season-backfill --from 2024-01-20 --to 2026-04-30 --sources ghcn --no-learn
  docker exec hazelst hazelst forecast-verify --from 2024-01-20 --to 2026-04-30
  docker exec hazelst hazelst run skill-learn
  docker exec hazelst hazelst stations summary --season 2025
  ```

  Measured locally on 2026-11-26: 3 requests and about 2 s per month (132
  stations in batches of 50), about 2,200 `snow_report` rows per winter month.
- **Model grid cells** (J40, manual, once after its deploy and when a model
  changes): `docker exec hazelst hazelst elevations model-grid` stores each
  model's grid cell and elevation per mountain in `model_grid` (16 requests,
  about 35 s).
- **Report elevations** (J25, manual, once after the J25 deploy): fill
  `snow_report.elev_ft` for rows stored before J25, re-score the backfilled
  range, and read the scores by observation elevation:

  ```bash
  docker exec hazelst hazelst elevations fill
  docker exec hazelst hazelst forecast-verify --from 2024-01-20 --to 2026-04-30
  docker exec hazelst hazelst verify summary --by elevation
  ```

  `elevations fill` prints the rows filled and the rows still without
  `elev_ft` (failed lookups; a rerun retries them). Days with no stored report
  are scored as edition `backfill` from the stored Previous Runs forecasts.
  `verify summary` takes `--from`, `--to`, `--edition`, `--method`, and
  `--all-days` (default: snow days only, earliest edition per day). Since
  J26, `--by elevation` prints the resort score (group `resort`) and then the
  same forecast against the highest context report in each elevation band
  (context, not a score); `observed_elev_ft` is NULL on rows scored since J26.
- **Resort truth** (J26, manual, once after the J26 deploy): re-score the
  backfilled range so every row is scored against the resort's own report
  (or `NO_OBS`) and carries `context`, then rebuild `skill`:

  ```bash
  docker exec hazelst hazelst forecast-verify --from 2024-01-20 --to 2026-04-30
  docker exec hazelst hazelst run skill-learn
  ```
- **Failure behavior:** a failed source degrades that section (listed in the
  JSON's `sources_unavailable`). A report job that cannot publish a checked narrative (a failed
  Claude call, or `report-check` still failing after three revisions) fails:
  nothing is published, the previous edition stays, `/health` returns 503, and
  `hazelst_report_job_failed` is 1, which fires `HazelstReportFailed`. The
  7:15–9:00 rebuild slot retries a failed morning edition every 15 minutes.
  Read the reason and the last check errors in `docker logs hazelst` (the
  `narrative` step) or `run.error`; after fixing, publish by hand with
  `docker exec hazelst hazelst run report-refresh --edition <0815|1440> --now`.

## Signal sidecar

`hazelst-signal` holds the linked device of the owner's Signal account and posts
the headline to one group (J46; rules in
[agent-runs.md](../design/agent-runs.md#signal-post)). Its named volume
`frank-hazelst_signal-store` is the registration: whoever reads it has the
account. Nothing else mounts it, the weekly backup copies only `hazelst.db`, and
no copy of it is to be made. `docker compose down` keeps it; `down -v` destroys it.

**What the store keeps.** No pictures: `/store/avatars` is empty and read-only (0500;
[why](../design/agent-runs.md#signal-post)). Check with
`docker exec hazelst-signal sh -c 'ls -A /store/avatars | wc -l'` (0); never delete
anything else there. Beyond what posting to one group needs, signal-cli keeps the
account's synced records, which it fetches again from Signal after any removal:
contacts' numbers, names, nicknames, and profile keys, every group the account is in
with its members, installed sticker packs, the number-lookup cache, and the content
of sent messages (the resend log). They stay.

**Log lines**, words and counts only:

| `event` | Fields |
|---------|--------|
| `state` | `linked`, `group` |
| `post`, `note_to_self` | `outcome`, `reason`; `reached`, `failed`, `unreported` when signal-cli gave results |
| `avatars_removed` | `count` of pictures deleted |
| `avatars_error`, `tick_error` | `type` of the error |

**signal-cli** is the official Linux native build (x86-64-v3), pinned in
`sidecar/signal/Dockerfile` by version and SHA-256. To move to a new version,
download the archive and its `.asc`, check the signature, and pin the new hash:

```bash
curl -s https://github.com/AsamK.gpg | gpg --import    # FA10826A74907F9EC6BBB7FC2BA2CD21B5B09570
gpg --verify signal-cli-<version>-Linux-native.tar.gz.asc
shasum -a 256 signal-cli-<version>-Linux-native.tar.gz
```

0.14.10 verified 2026-11-30 against that key. Signal stops accepting old clients
after some months, so update it when a post fails with `unauthorized` or the
sidecar reports `account did not load`.

**Status:**

```bash
docker exec hazelst hazelst signal status          # switch, linked, group, last posts, next editions
docker exec hazelst-signal python /app/shim.py status
```

| `state` | Meaning |
|---------|---------|
| `not linked` | no account in the store, or the phone removed the device |
| `linking`, `starting` | wait a minute |
| `linked` | ready; `group` is `found`, `missing`, or `ambiguous` |
| `account did not load`, `several accounts` | unhealthy; unlink and link again |

**Link** (from the Mac, Tailscale on `battlecreek.work`, `brew install qrencode`):

```bash
python3 scripts/signal_link.py
```

It runs `signal-cli link -n "Hazel St"` inside the sidecar over SSH and opens a
page with the QR code. On the phone: Signal > Settings > Linked devices > +, and
scan it. A new code replaces one that expires (about 2 minutes), for 45 minutes;
then it stops, and the same command starts again. Leave it running until the phone
finishes. The code is a credential: it stays in a private temporary folder that is
removed at the end, and is never printed. At the end it prints only whether the
device is linked and the group was found.

If the group is `missing`, post in it once from the phone and check the status
again; the group must be titled exactly `HazelSt Forecast`.

**Test** (a fixed text to Note to Self, nowhere else):

```bash
docker exec hazelst-signal python /app/shim.py note-to-self
```

**Post by hand**, today's newest edition, once (does nothing when that date's
morning or afternoon post exists):

```bash
docker exec hazelst hazelst signal post
```

**Switch off:** `HAZELST_SIGNAL_ENABLED: "false"` in the frank compose file, then
`make deploy STACK=hazelst`.

**Unlink:** on the phone, Signal > Settings > Linked devices > Hazel St > Unlink.
The phone's list is what revokes access; deleting the store alone leaves the
device authorized. If the store may have been exposed, unlink first.

**Link again** (after an unlink): remove the old store, then link as above.

```bash
docker rm -f hazelst-signal
docker volume rm frank-hazelst_signal-store
make deploy STACK=hazelst
```

The group is looked up again after a re-link. To move to another group, change
`SIGNAL_GROUP_TITLE` and deploy.

## Defaults

Repo, image, hostname, exposure, storage (`lv-hazelst`, 40 GB at
`/srv/hazelst`), and the host-action bundle are in
[technical-design.md §17](../design/technical-design.md).

## Runbook

All commands run on frank in `/opt/frank` (branch `main`).

**First deploy** (done 2026-11-26, J18):

```bash
sudo scripts/hazelst-storage.sh                    # lv-hazelst at /srv/hazelst (10 GB then; 40 GB since J49), 65532:65532, 0750
(umask 077; sops -d projects/hazelst/secrets.enc.env > projects/hazelst/hazelst.env)
make deploy STACK=hazelst
sudo cp systemd/frank-hazelst.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now frank-hazelst.service
docker exec frank-caddy wget -qO- http://hazelst:8080/health   # {"status":"ok",...}
```

**Ingress** (frank !69): after `git pull`, `docker compose -f platform/compose.yml
restart caddy cloudflared` re-reads the Caddyfile and tunnel config (single-file
mounts; Caddy's admin API is off). `play.` and `bcl.` blip for a few seconds.
The DNS record is a proxied CNAME `hazelst` →
`a2ee0885-c89b-457e-a27b-2f80d3348eba.cfargotunnel.com` in the `thmxtp.com`
zone. Neither frank nor the Mac holds a Cloudflare login, so the record is
added in the Cloudflare dashboard (as for `bcl.`). Until it exists, Cloudflare
answers the hostname with 530.

**Prometheus config change** without restarting the monitoring stack:
`prometheus.yml` is a single-file bind mount, and `git pull` replaces the file
with a new inode that the running container never sees. Write the new content
into the existing file first, stage it, then pull and hot-reload:

```bash
git fetch
git show origin/main:projects/monitoring/prometheus/prometheus.yml > projects/monitoring/prometheus/prometheus.yml
git add projects/monitoring/prometheus/prometheus.yml
git pull --ff-only
curl -s -X POST http://127.0.0.1:9090/-/reload
```

New rule files appear through the `rules/` directory mount, so the reload
picks them up.

**Upgrade:** a frank PR bumps the digest in `projects/hazelst/compose.yml`
(the trailing comment names the git SHA and the rollback digest); merge,
`git pull`, `make deploy STACK=hazelst`. The scheduler catches up at startup:
when the container starts after an edition time and that edition is missing,
it ingests and publishes it.

**Rollback:** pin the previous digest and deploy. In an incident, edit the
digest on frank, `make deploy STACK=hazelst`, and follow with a frank PR (or
`git restore` the file once fixed forward).

Rehearsed 2026-11-26 from `a4e825c` to the previous digest `f5e5dd8` and back:
each deploy reached `healthy` in about 20 s and `/health` returned 200. The
rolled-back page returned 500, because `f5e5dd8` rejects the payload fields
that `a4e825c` added (`extra_forbidden`). Since J20 the page reads stored
payloads with unknown fields dropped, so a rollback to a J20-or-later image
renders rows written by a newer one. The database needs nothing: migrations
are additive.
