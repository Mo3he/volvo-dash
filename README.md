# Volvo Dash

A self-hosted log for a Volvo EV (built for the EX40): battery and status at a
glance, plus a record of every trip and charging session with distance,
energy, cost and consumption.

It uses Volvo's official developer API, with your own API application and your
Volvo ID. No reverse-engineered libraries.

> **Status:** early. Production has run against a real 2027 EX40 since October
> 2026; connection, status, charging, MQTT and trip detection have all been
> exercised with real-car data. Automated end-to-end tests use the built-in
> simulator, which models the car's reporting patterns; they do not replace
> continued real-car testing. See
> [How a real EX40 reports](#how-a-real-ex40-reports).

## What it does

- **Overview**: battery, range, charge limit, plug and lock state, position,
  door/window/tyre/service checks, and how old the car's last report is.
- **Trips**: distance, duration, energy, consumption, outside temperature,
  start and end address, map, notes, CSV export.
- **Charging**: energy, AC/DC, battery level before and after, power curve,
  cost from per-place prices (editable per session), CSV export, and the
  driving after each charge: distance, energy, consumption, battery used and
  the range that works out to on a full charge.
- **Stats**: distance, energy charged (AC vs DC), cost, and consumption by
  outside temperature, over any period.
- **Monthly** (under Stats): one row per calendar month since logging began:
  trips, distance, driving time, energy used, consumption, energy charged (AC
  vs DC), sessions, cost, cost per 100 km, odometer and average outside
  temperature, with the change from the month before and from a year earlier
  (the month so far is compared with the same days of those months),
  a chart across months and CSV export. A trip or charge counts in the month it
  started in, in your timezone. Also as JSON at `/api/months` (metric units).
- **Controls**: lock, start climate, stop climate.
- **Notifications**: a webhook (ntfy, Discord, Slack) for trip and charging
  events; when logging has a problem (the Volvo sign-in lapses, nothing has come
  from Volvo for 3 hours, the daily backup fails); and when the
  manual trip meter needs a reset. Choose which in Settings. If the dashboard itself
  is stopped it cannot send anything, but Home Assistant shows its entities as
  unavailable.
- **On your phone**: use "Add to Home Screen" in the browser to open it like an
  app.

What it deliberately does not do:

- **Vampire drain.** The car does not report while it sleeps, so there is
  nothing to measure it with.
- **Start or stop charging.** Volvo's API has no command for it.

## Home Assistant (MQTT)

Settings → **MQTT and Home Assistant**: enter your broker (for example the
Mosquitto add-on in Home Assistant, with a Home Assistant user's login). The
car then appears in Home Assistant by itself through MQTT discovery, as one
device with battery, range, charging, odometer, lock/door/window state,
lock-status update time, last trip and charge, a map tracker, and buttons for
lock, climate start/stop and "check now". Units are metric; Home Assistant
converts to yours.

Topics, with `<id>` = `volvodash_` + the last six characters of the VIN:

| Topic | Content |
|---|---|
| `volvodash/<id>/state` | JSON with every value (retained) |
| `volvodash/<id>/location` | `latitude`, `longitude` for the tracker (retained) |
| `volvodash/<id>/event` | one JSON message per trip, charge, plug or lock event |
| `volvodash/<id>/status` | `online` / `offline` (retained; offline is the last will) |
| `volvodash/<id>/command` | publish `lock`, `climatization-start`, `climatization-stop` or `refresh` |

Unlock is deliberately not available over MQTT.

For the Energy dashboard, add **Total energy charged** as an individual device.
It counts what the car measured and only ever goes up; charging losses and
energy you typed from a receipt are not in it.

## Run it

With Docker, using the published image (`ghcr.io/mo3he/volvo-dash`, amd64 and arm64):

```sh
mkdir volvo-dash && cd volvo-dash
curl -O https://raw.githubusercontent.com/Mo3he/volvo-dash/main/docker-compose.yml
docker compose up -d
```

Then open https://localhost:8000 (or `https://<server address>:8000`). The
dashboard serves https with a certificate it makes for itself, because Volvo's
sign-in only returns to https addresses. Your browser warns about it the first
time; accept it. Put the addresses you open the dashboard by in
`VOLVODASH_TLS_HOSTS` (in a `.env` file next to `docker-compose.yml`, for
example `VOLVODASH_TLS_HOSTS=192.168.1.20,volvo.home.example`) so the
certificate names them. On first visit you choose a dashboard
password. To update: `docker compose pull && docker compose up -d`.

`latest` is the newest release. `edge` is built from every change on the main
branch, for trying things out before a release.

To build the image from this repository instead:

```sh
git clone https://github.com/Mo3he/volvo-dash.git && cd volvo-dash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

From source (Python 3.11+ and Node 20.19+ or 22.13+):

```sh
./dev.sh sim    # simulated EX40 with over a year of history, no account needed
./dev.sh        # the real thing
```

To deploy a checkout to another machine over SSH, put `DEPLOY_HOST=user@host`
in a `deploy.env` file (git-ignored) and run `./deploy.sh`. It copies the code
and builds there; the data folder on that machine is never touched.

The dashboard does not run as root. The container starts as root only to give
the data folder to the user it then runs as: the owner of that folder, or user
1000 if root owns it. Set `VOLVODASH_UID` and `VOLVODASH_GID` to choose another
one, or `VOLVODASH_UID=0` to keep root (also the better choice with rootless
Docker or Podman). If that user could not use the data folder, your own
certificate or the port, it stays root and says so in the log.

All data lives in one SQLite file, `data/volvodash.db`. Back that up and you
have everything. It contains your API credentials and location history.

If you put this on the internet, put it behind HTTPS (Caddy, Tailscale, a
Cloudflare tunnel). The dashboard password is the only thing in front of it.

## Connect the car

1. Sign in at <https://developer.volvocars.com/account/> with your Volvo ID
   and create an API application. Copy its **VCC API key (primary)**.
2. **Publish** the application. Tick all the scopes listed on the Settings
   page, and set the redirect URI to the one Settings shows you
   (`https://your-host/api/volvo/callback`). Copy the **client ID** and
   **client secret**. New applications get a client ID starting `vid-`;
   older `dc-` ones stop working after 31 January 2027 and need replacing
   with a new application. The new service will not publish an application
   whose redirect URI is plain `http` (the portal answers with an error 500),
   so use the https address Settings shows.
3. In Volvo Dash, open **Settings**, paste the three values, and choose
   **Save and sign in with Volvo ID**.

Two things to know:

- **The redirect URI.** It must match what you registered exactly. If Volvo
  will not accept your dashboard's address, register any https address it does accept, enter the same one in
  Settings, sign in, and paste the address you land on into the box under
  "Signed in, but landed on a page that would not load?".
- **The sign-in lasts up to six months.** Volvo's documentation says a grant
  that keeps being refreshed lives for at most six months; after that, or if
  it is revoked, the dashboard shows a banner, the webhook fires, and signing
  in again takes a few seconds. Nothing is logged in between.
- **Run one copy only.** Volvo's refresh tokens are single-use, so two copies
  of the dashboard on the same sign-in will break each other.

## How it works

Volvo's API is not live. The car reports when it drives, charges or wakes,
and every value carries the time the car measured it. The design follows
from that:

- **Adaptive polling.** Four cheap calls every 5 minutes while parked, every
  minute while driving or charging, every 2 minutes while plugged in and
  waiting. Doors are checked every minute for 10 minutes after a trip ends,
  then every 30 minutes while parked. Tyres and warnings are on slower timers.
  A typical day uses about 2,000 of Volvo's 10,000 daily calls; polling slows
  down at 85% and stops at 97%.
- **A raw log first.** Every answer from Volvo's API is kept in
  `raw_responses` (compressed, and only when it differs from the previous
  answer for that endpoint: about 100 KB a day). Everything else is derived
  from it: `observations` (the readings detection uses), then trips and
  charging sessions (`backend/volvodash/detect.py`).
- **Rebuildable.** **Settings → Rebuild** re-derives readings, trips and
  charges from the raw log. When detection improves, or the app learns to
  use a field it ignored before, old data improves too. Notes, prices, places
  and costs you entered are carried over. **Settings → Download raw log** exports it all.
- **Backed up.** A copy of the database goes into `data/backups` daily (last
  14 kept) and before every Rebuild. They sit on the same disk, so copy that
  folder elsewhere if you want protection from losing the disk itself.
- **Car time over poll time.** A trip's end is the moment the car says it
  stopped, not the moment the poller noticed.

Each place keeps a list of prices with start dates, and a charge gets the price
that was valid when it started. A price typed on a charge is never replaced.

Before an update changes the database, a copy goes into `data/backups` as
`volvodash-before-update-from-<number>-<date>.db`; the number is the database
version. To go back to an older release, set its number as the image tag in
`docker-compose.yml` (`ghcr.io/mo3he/volvo-dash:0.1.4`, without a `v`):

- **From 0.1.5 to 0.1.4**: that is all. Both use the same database, so keep it.
- **To 0.1.3 or older** (database version 5), or to restore a daily copy: stop
  the container, put the copy in place of `data/volvodash.db`, delete
  `volvodash.db-wal` and `volvodash.db-shm`, and start. Everything logged after
  the copy was made is gone, so keep the newer file too. You probably have to
  sign in to Volvo again, because each renewal of the sign-in works only once.

Charging energy is the car's reported power added up over the session when
there are enough readings, otherwise battery-level rise times battery size.
Both are stored and shown.

Trip energy comes from the car's own counter: average consumption
(`averageEnergyConsumption`) times the manual trip meter it is averaged over,
taken before and after the trip. That is accurate to a few hundredths of a
kWh even on a 1 km trip, and includes climate use. The average is rounded to
0.1 kWh/100 km, so precision drops as the manual trip meter grows; past about
800 km it is worse than battery percent (whole percent, about 0.8 kWh a step),
and trips fall back to that and say so. **Reset the manual trip meter in the
car now and then** to keep trip energy exact; the dashboard reminds you at
about 600 km (it depends on the battery size). A reset mid-trip also falls back
for that one trip.

## How a real EX40 reports

Seen on a 2027 EX40 in October 2026:

- **Driving.** "Car on" (engine running, car in use) and the battery level
  update about once a minute. Odometer, trip meters and **position stay
  frozen until the car is switched off**, then jump to the new values. Trips
  get exact start and end times, but maps show only start and end, never a
  route.
- **Charging.** Status, battery level and power arrive every few minutes,
  sometimes 10 to 20 minutes apart. Power held within 10% is added up across
  such gaps, which measured an overnight 2.7 kW session at the full 51 kWh.
- **Preconditioning** is not visible: the engine stays "stopped".
- **Fuel endpoint.** Also reports battery level, with its own timestamps.
- **Sign-in.** Access tokens last 5 minutes; refresh tokens are single-use.

The simulator's default `ex40` mode reproduces this; `live` and `sparse`
cover cars that report more or less often. If something looks wrong, the raw
log still has everything: fix the rule in `detect.py`, add a test, Rebuild.

## Development

```sh
cd backend && .venv/bin/pytest     # simulated car end to end, both reporting modes
cd frontend && npm run dev         # hot reload on :5173, proxies /api to :8000
cd frontend && npm run check:pages # phone layout in Safari's engine, needs the simulator on :8000
```

The image installs the exact versions in `backend/requirements.txt`. After a
change to `pyproject.toml`, run the command at the top of that file again.

| Variable | Meaning |
|---|---|
| `VOLVODASH_DATA` | Data directory (default `./data`) |
| `VOLVODASH_SIM` | `ex40`, `live` or `sparse`: run against the simulator, in a separate `sim.db` |
| `VOLVODASH_SIM_DAYS` | Days of history to simulate at startup, polled like a real car (default 30) |
| `VOLVODASH_SIM_HISTORY_DAYS` | Days before those, filled in as trips and charges without polling (default 400; `0` for none). Rebuild drops them |
| `VOLVODASH_SIM_SPEED` | How much faster than real time the simulator runs (default 20) |
| `VOLVODASH_TLS` | `off` serves plain http, for running behind a proxy that does https (default: https with its own certificate) |
| `VOLVODASH_TLS_HOSTS` | Comma-separated addresses the dashboard's own certificate should cover |
| `VOLVODASH_TLS_CERT`, `VOLVODASH_TLS_KEY` | A certificate and key of your own to serve instead |
| `VOLVODASH_NO_AUTH` | `1` disables the dashboard password. Local use only |
| `VOLVODASH_UID`, `VOLVODASH_GID` | The user the container runs as (default: the owner of the data folder) |
| `PORT`, `HOST` | Where to listen (default `0.0.0.0:8000`) |

Layout:

```
backend/volvodash/
  volvo.py      Volvo API client and OAuth
  collector.py  adaptive polling
  detect.py     observations -> trips and charges, and rebuild
  enrich.py     addresses, temperature, webhooks
  watch.py      messages: no data, trip meter
  unroot.py     run as an ordinary user in the container
  sim.py        simulated car and fake Volvo API
  app.py        HTTP API and static files
  months.py     totals, and month by month
  prices.py     prices per place, with start dates
  db.py         SQLite schema and migrations
frontend/src/   React app (Vite, Recharts, Leaflet)
```
