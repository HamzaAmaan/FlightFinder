# FlightFinder

A free, configurable tool that scans for cheap and mistake-fare flights from Birmingham, Manchester
and London for 2 travellers (configurable), and emails you through Gmail. It runs on GitHub
Actions, started every hour by a free cron service, so it costs nothing to host.

```
cron-job.org (hourly) -> GitHub Actions
  -> Travelpayouts cached fares for every origin and month
  -> filter (dates, nights, stops, destinations)
  -> detect deals: % below the route's median price, and fixed price ceilings
  -> verify candidates on Google Flights (fails soft: "not verified")
  -> dedupe against alerts already sent
  -> big deals: instant email   |   the rest: one daily digest email
  -> database saved to a `data` branch for the next run
```

## Contents
- [How it works, and what it can't do](#how-it-works-and-what-it-cant-do)
- [Setup](#setup)
  1. [Get a Travelpayouts token (free)](#1-get-a-travelpayouts-token-free)
  2. [Create a Gmail app password](#2-create-a-gmail-app-password)
  3. [Run it locally first](#3-run-it-locally-first)
     1. [Corporate laptops (Zscaler or other HTTPS inspection)](#31-corporate-laptops-zscaler-or-other-https-inspection)
  4. [Deploy on GitHub Actions](#4-deploy-on-github-actions)
     1. [Hourly scans with cron-job.org](#41-hourly-scans-with-cron-joborg)
     2. [Resetting the database](#42-resetting-the-database)
     3. [Free-minutes budget](#43-free-minutes-budget)
- [Configuration (`config.yaml`)](#configuration-configyaml)
  - [CI/CD Variables](#cicd-variables)
  - [Destination and country codes](#destination-and-country-codes)
  - [Trip length per destination (`route_nights`)](#trip-length-per-destination-route_nights)
  - [Price ceilings by distance (`distance_bands`)](#price-ceilings-by-distance-distance_bands)
  - [Monthly re-send (`resend_day`)](#monthly-re-send-resend_day)
  - [Google Flights checks](#google-flights-checks)
- [Alerts on your phone](#alerts-on-your-phone)
- [Project layout](#project-layout)
- [Previewing email changes](#previewing-email-changes)
- [Tests and lint](#tests-and-lint)
- [Troubleshooting](#troubleshooting)

## How it works, and what it can't do

- **Data source:** the Travelpayouts (Aviasales) Data API returns prices from recent user searches,
  not live fares. A mistake fare may show up late or not at all. Google Flights (via the free,
  unofficial [`fli`](https://github.com/punitarani/fli) library, PyPI package `flights`)
  double-checks each candidate before you're alerted. See [Google Flights checks](#google-flights-checks).
- **Prices are per person.** The total for your party is `price x travellers`. Google Flights is
  queried for one adult so it matches the cached per-person price. Seat availability for 2 isn't
  checked, so confirm on the booking page.
- **Cold start:** the "% below usual" rule needs history. A route needs `min_samples` (default 10)
  distinct trips seen before it applies. Until then only the price ceilings fire. Expect the best
  results after a few days of running.
- **The median is built from the cheapest fares each query returns** (sorted by price), so it is a
  "cheap-end" median. Tune `min_saving_pct` if you get too many or too few alerts.
- **Mistake fares get cancelled.** Book quickly, but don't pay for non-refundable extras until the
  airline confirms the ticket.
- No booking happens automatically. Alerts contain links to Aviasales and Google Flights.

## Setup

### 1. Get a Travelpayouts token (free)
1. Join the free Travelpayouts affiliate programme at travelpayouts.com.
2. Copy your API token from your profile (API token section).
3. Optional: copy your partner "marker" and set `TRAVELPAYOUTS_MARKER` so Aviasales links carry it.

### 2. Create a Gmail app password
1. Turn on 2-Step Verification for the Gmail account that will **send** alerts
   (Google Account > Security).
2. Google Account > Security > 2-Step Verification > **App passwords**. Create one called
   "FlightFinder". You get 16 characters (spaces are ignored).
3. Use a dedicated Gmail account if you can. The app password gives SMTP access to that mailbox.

### 3. Run it locally first
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # fill in the values
python -m flightfinder check-config
python scripts/spike.py         # confirms the real API response shapes (see below)
python -m flightfinder test-notify          # sends a sample alert to ALERT_RECIPIENTS
python -m flightfinder scan --dry-run       # lists deals, sends and writes nothing
python -m flightfinder scan --force         # a real run
python -m flightfinder stats                # tracked routes and medians
python -m flightfinder preview --open      # sample instant + digest emails in previews/ (sends nothing)
python scripts/time_checks.py              # time the Travelpayouts step and Google checks; suggests max_per_run
```

> **Verify the API once.** The Travelpayouts parser was built from its published documentation but
> never run against a live token during development. `scripts/spike.py` calls it once, prints the
> record shape and saves it to `tests/fixtures/live_prices_for_dates.json`. If a field name differs
> from `flightfinder/providers/travelpayouts.py::parse_item`, adjust it there.
> Also check the printed rate-limit headers against the number of calls per scan
> (`len(origins) x (months_ahead + 1)`, 80 with the defaults).

#### 3.1 Corporate laptops (Zscaler or other HTTPS inspection)
If you see `CERTIFICATE_VERIFY_FAILED` (for example `Basic Constraints of CA cert not marked critical`),
your network is re-signing HTTPS traffic. Point FlightFinder at your corporate root CA in `.env`:

```bash
CORPORATE_CA_CERT="/path/to/Zscaler Root CA.pem"
```

When it is set, FlightFinder trusts that CA on top of the normal public roots, and turns off only
Python 3.13+'s extra-strict X.509 check (many corporate CAs fail it). Hostname and chain checks stay
on. When it is unset (the default, and what GitHub Actions uses), TLS is unchanged.
`python scripts/spike.py` prints which bundle is in use.

Corporate networks often block outgoing SMTP (ports 465/587). If `test-notify` times out on your
work network, test email from another network or from a manual GitHub Actions run.

### 4. Deploy on GitHub Actions
1. Create a **private** GitHub repository and push this project to it.
2. Settings > Secrets and variables > Actions > New repository secret. Add:
   `TRAVELPAYOUTS_TOKEN`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `ALERT_RECIPIENTS`
   (comma-separated), and optionally `TRAVELPAYOUTS_MARKER`.
   `ALERT_RECIPIENTS` can be a repository **variable** instead of a secret, since it isn't sensitive.
3. Actions tab > **scan** > **Run workflow**. Check the log to make sure the scan works.
4. Set up the hourly trigger. See [4.1 Hourly scans with cron-job.org](#41-hourly-scans-with-cron-joborg).
   The workflow has no GitHub schedule of its own, so without this it only runs when you start it.

How it persists data: each run restores `flightfinder.db` from the `data` branch and force-pushes
it back as a single commit, so the repo doesn't grow. Don't delete that branch unless you want to
reset history. A failed run emails you (if email is working). GitHub can also email you about
failed runs, depending on your GitHub notification settings.

#### 4.1 Hourly scans with cron-job.org
GitHub's own `schedule:` trigger is unreliable: GitHub delays scheduled runs and drops some
without warning when it's busy (in testing, only about 3 of 12 hourly runs happened). So the
workflow has no schedule. Instead, the free service [cron-job.org](https://cron-job.org) calls
GitHub's "run workflow" API every hour. Runs started that way aren't dropped.

**1. Create a GitHub token** that can only start this workflow:
1. GitHub > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** >
   Generate new token.
2. Name it, e.g. `flightfinder-cron`. Set an expiry and add a calendar reminder to renew it before
   then.
3. **Repository access:** Only select repositories > `FlightFinder`.
4. **Permissions:** Repository permissions > **Actions: Read and write**. Leave everything else
   at "No access".
5. Generate, and copy the token (it's shown once).

**2. Create the job on cron-job.org** (free account):
1. Create cronjob, and give it a title, e.g. `FlightFinder scan`.
2. **URL:**
   ```
   https://api.github.com/repos/HamzaAmaan/FlightFinder/actions/workflows/scan.yml/dispatches
   ```
   (Replace `HamzaAmaan/FlightFinder` if your repo has another owner or name.)
3. **Schedule:** every hour, at minute 17. Avoid :00, the busiest time.
4. In the job's advanced settings:
   - **Request method:** `POST`
   - **Headers:**
     ```
     Authorization: Bearer <your token>
     Accept: application/vnd.github+json
     X-GitHub-Api-Version: 2022-11-28
     ```
   - **Request body:**
     ```json
     {"ref":"master","inputs":{"force":"false"}}
     ```
     `ref` is your default branch. `force: false` lets `schedule.scan_interval_minutes` skip a
     scan that comes too soon after the last one.
5. Save, then use **Test run** (or wait for the next :17). A working call returns HTTP **204** with
   an empty body, and a new **scan** run appears in the Actions tab marked "Manually run".

**If it doesn't work,** cron-job.org's history shows the HTTP status:

| Status | Meaning |
| --- | --- |
| 204 | Working |
| 401 | Token wrong, expired or revoked |
| 403 | Token lacks **Actions: Read and write** |
| 404 | Wrong URL (owner, repo or `scan.yml`), or the token wasn't given access to this repo |
| 422 | `ref` isn't a branch that has the workflow, or the body isn't valid JSON |

**Security:** the token sits on a third-party site, but it can only run, cancel or re-run this
repo's workflows. It can't read your secrets or code. If it leaks, the worst case is extra runs
using your free minutes. Revoke it in GitHub at any time.

**Running a scan by hand** still works: Actions > **scan** > **Run workflow**. Leave **force**
ticked to scan straight away even if the last scan was recent.

#### 4.2 Resetting the database
The database holds price history, which alerts were already sent, and deals waiting for the digest
(see `flightfinder/store.py`). To start from scratch:

- **On GitHub:** delete the `data` branch, either from the repo's **Branches** page (bin icon) or
  with `git push origin --delete data`. The next run starts with an empty database. Make sure no
  scan is running first (check the Actions tab), or that run will push its copy back when it ends.
- **Locally:** delete `data/flightfinder.db`. The local and GitHub databases are separate.
- **Alerts only, keeping price history (local):**
  `sqlite3 data/flightfinder.db "DELETE FROM alerts; DELETE FROM meta WHERE key IN ('last_digest_date','last_scan_at');"`

If you only want old deals emailed again, you don't need to reset: the monthly re-send does that on
`resend_day` (see [Monthly re-send](#monthly-re-send-resend_day)).

After a full reset you'll get alerts again for deals you've already seen, and the "% below usual"
rule needs a few days of scans to rebuild history. Until then only the price ceilings fire.

#### 4.3 Free-minutes budget
Private repos get 2,000 free Actions minutes a month. Hourly scans are about 720 runs a month.
GitHub rounds each run **up to the next whole minute**, so runs need to stay at 2 minutes or
under (720 x 2 = 1,440 minutes). At 3 minutes each (2,160) you'd run out before the month ends.
Check a run's total time at the top of its page in the Actions tab.

`schedule.max_runtime_seconds` (default 100) stops scanning early to stay inside this. If runs take
too long:
- lower `max_runtime_seconds`
- reduce `origins` or `trip.months_ahead` (fewer Travelpayouts calls)
- change the cron-job.org schedule to every 2 hours
Public repos have unlimited minutes, but your config and the database branch would be public, so
prefer private.

## Configuration (`config.yaml`)

| Setting | Default | Meaning |
| --- | --- | --- |
| `travellers` | 2 | People travelling. Totals are `price x travellers`. |
| `origins` | BHX, MAN, LHR, LGW, STN, LTN, LCY, SEN | Airports to fly from. |
| `destinations.include` / `exclude` | `[]` / `[GB]` | Destinations to scan or skip. See [Destination and country codes](#destination-and-country-codes). Empty include = anywhere. |
| `trip.months_ahead` | 9 | How far ahead to search (1-11). |
| `trip.min_nights` / `max_nights` | 3 / 14 | Trip length in nights, for destinations not in `route_nights`. |
| `trip.route_nights` | `{}` | Trip length per destination or route. See [Trip length per destination](#trip-length-per-destination-route_nights). |
| `preferences.cabin`, `max_stops`, `currency`, `market` | economy, 1, GBP, gb | Fare preferences. |
| `detection.min_saving_pct` | 40 | Flag fares this far below the route median. |
| `detection.instant_saving_pct` | 60 | Email immediately at or above this saving. |
| `detection.min_samples` | 10 | History needed per route for the % rule. |
| `detection.ceiling_pp` | 50 | Flag any fare at or under this price per person, when the distance is unknown or bands are off. |
| `detection.instant_ceiling_pp` | 25 | Email immediately at or under this price per person, when the distance is unknown or bands are off. |
| `detection.distance_bands` | on, 4 bands | Price ceilings by flight distance. See [Price ceilings by distance](#price-ceilings-by-distance-distance_bands). |
| `detection.route_ceilings` | `{}` | Price per person ceilings per destination, route or country, e.g. `{JFK: 250, JP: 400, MAN-BKK: 300}`. Keys work like `route_nights` keys (see [Destination and country codes](#destination-and-country-codes)). |
| `detection.realert_drop` | 10 | Re-send the same trip only if it falls by this much per person (or on the monthly re-send day). |
| `verification.*` | on, 8 per run (15 in `config.yaml`) | Google Flights check settings. See [Google Flights checks](#google-flights-checks). |
| `email.resend_day` | 1 | Day of the month (1-28) when every deal still being found is emailed again. `null` = off. See [Monthly re-send](#monthly-re-send-resend_day). |
| `email.max_options_per_route` | 10 | Deals to the same destination (any of your airports) are grouped under one heading, with a dates/price summary and then full details. Shows at most this many options per destination. |
| `email.max_digest_deals` | unset | Set this to cap how many deals the daily digest includes (best savings kept). Unset means no cap. |
| `email.max_instant_per_run` | unset | Each scan sends at most one instant email. Set this to cap how many destinations it includes (the rest go to the digest). Unset means no cap. |
| `schedule.scan_interval_minutes` | 60 | Scans closer together than about 75% of this are skipped. |
| `schedule.digest_time`, `timezone` | 08:00, Europe/London | Daily digest is sent by the first scan after this time. |

### CI/CD Variables
GitHub Actions repository variables can override some `config.yaml` settings without a commit. Set
them under Settings > Secrets and variables > Actions > **Variables** (not Secrets):

| Variable | Example | Replaces |
| --- | --- | --- |
| `DESTINATIONS_INCLUDE` | `JP,KR,CMB` | `destinations.include` (only these destinations) |
| `DESTINATIONS_EXCLUDE` | `GB,DUB` | `destinations.exclude`. Include `GB` to keep skipping domestic flights. |
| `ROUTE_CEILINGS` | `JFK=250,JP=400,MAN-BKK=300` | `detection.route_ceilings` (the whole mapping) |
| `ROUTE_NIGHTS` | `CMB=6,5-8;PKR=14,13-16` | `trip.route_nights` (the whole mapping) |
| `DISTANCE_CEILINGS` | `1500=50/25;4000=120/60;8000=250/150;max=400/250` or `off` | `detection.distance_bands` |
| `RESEND_DAY` | `1`, `15` or `off` | `email.resend_day` |

Use comma-separated codes: 3 letters for an airport or city, 2 letters for a country. For
`ROUTE_CEILINGS`, each item is `KEY=PRICE` (keys as in
[Destination and country codes](#destination-and-country-codes)), with the price per person in your
currency. For `ROUTE_NIGHTS`, separate routes with `;` and give `PREFERRED,MIN-MAX` nights (see
[Trip length per destination](#trip-length-per-destination-route_nights)).
A variable that is set replaces that setting from
`config.yaml`. One that is unset or empty leaves `config.yaml` in charge. Changes apply on the next
run, with no commit needed. Invalid codes fail the run with a clear error. The same names work in
`.env` locally, and `python -m flightfinder check-config` shows which overrides are active.

`ALERT_RECIPIENTS` can also be a variable instead of a secret. The other credentials
(`TRAVELPAYOUTS_TOKEN`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`) must stay secrets. See
[4. Deploy on GitHub Actions](#4-deploy-on-github-actions).

### Destination and country codes
Destination lists and route keys use two kinds of code:
- **3 letters: an airport or city** (IATA code), e.g. `HND` (Tokyo Haneda), `TYO` (all Tokyo
  airports), `CMB`. Look codes up with [IATA's airport code search](https://www.iata.org/en/publications/directories/code-search/).
- **2 letters: a country** (ISO 3166-1 alpha-2), e.g. `JP` (Japan), `GB` (United Kingdom), `LK`
  (Sri Lanka). Look codes up in the [IBAN.com country code list](https://www.iban.com/country-codes)
  (the "Alpha-2 code" column). Note it's `GB`, not `UK`, and `JP`, not `JPN`.

**How codes are checked.** FlightFinder only checks a code's format (3 letters, or 2 letters). It
doesn't check that the code exists, so a typo such as `JX` is accepted and simply matches nothing.
Matching uses the Travelpayouts reference data, the same files `flightfinder/places.py` downloads.
If a code doesn't seem to work, check that it appears there:
- Airports: [airports.json](https://api.travelpayouts.com/data/en/airports.json) (`code` and `country_code`)
- Cities: [cities.json](https://api.travelpayouts.com/data/en/cities.json) (`code` and `country_code`)
- Countries: [countries.json](https://api.travelpayouts.com/data/en/countries.json) (`code`)

**`destinations.include` / `exclude`** (or `DESTINATIONS_INCLUDE` / `DESTINATIONS_EXCLUDE`) can mix
both types. Airport/city rules beat country rules. At the same level, exclude beats include.

| include | exclude | Result |
| --- | --- | --- |
| *(empty)* | `GB` | Anywhere except the UK (the default) |
| `JP,KR` | | Only Japan and South Korea |
| `JP` | `NRT` | Japan, except Narita |
| `HND` | `JP` | Only Haneda. The airport include beats the country exclude. |
| `KR,HND` | `JP` | South Korea plus Haneda, and no other Japanese airports |
| *(empty)* | `JP` | Anywhere except Japan |

`include` lists only what to scan. Once it has any entry, nothing else is scanned.

**Keys for `route_nights` and `route_ceilings`** (and `ROUTE_NIGHTS` / `ROUTE_CEILINGS`). The most
specific match wins:

| Order | Key | Applies to |
| --- | --- | --- |
| 1 | `MAN-CMB` | That origin to that airport/city |
| 2 | `CMB` | Any of your origins to that airport/city |
| 3 | `MAN-LK` | That origin to anywhere in that country |
| 4 | `LK` | Any of your origins to anywhere in that country |
| 5 | | The global setting (`min_nights`/`max_nights`, or `ceiling_pp`) |

Origins are always airport codes (`STN`, not `LON`). Keys are case-insensitive.

A destination's country comes from the airport and city reference data, which is downloaded and
cached for 30 days. If it can't be found, country rules don't apply to that trip. A country
`include` won't match it, a country `exclude` won't block it, and it uses the global nights and
ceiling.

### Trip length per destination (`route_nights`)
Sets the allowed trip length, in nights, for specific destinations or routes. It can also set a
preferred length. Everything not listed uses `trip.min_nights` / `max_nights`.

**Values.** Every form below is accepted in `config.yaml`. The string forms also work in the
`ROUTE_NIGHTS` variable.

| Value | Allowed nights | Preferred (★) | Notes |
| --- | --- | --- | --- |
| `"6,5-8"` | 5 to 8 | 6 | Preferred, then range |
| `"5-8,6"` | 5 to 8 | 6 | Same, either order |
| `"5-8"` | 5 to 8 | none | Range only |
| `"6"` or `6` | exactly 6 | 6 | A single number means *exactly* that many nights. For "prefer 6, allow the global range", write the range, e.g. `"6,3-14"` |
| `{min: 5, max: 8, preferred: 6}` | 5 to 8 | 6 | Long form (YAML only) |
| `{min: 5, max: 8}` | 5 to 8 | none | Long form without a preference |

Spaces are ignored (`" 6 , 5 - 8 "` works). Nights are counted as return date minus departure date,
so a Monday to Saturday trip is 5 nights.

**Keys.**

Keys are the same as for `route_ceilings`. See [Destination and country codes](#destination-and-country-codes).

For example, with `{LK: "10,8-14", CMB: "6,5-8", MAN-CMB: "10-12"}`:
- Manchester to Colombo uses 10 to 12 nights.
- Every other airport to Colombo uses 5 to 8.
- Anywhere else in Sri Lanka uses 8 to 14.

**In `config.yaml`:**
```yaml
trip:
  min_nights: 3
  max_nights: 14
  route_nights:
    CMB: "6,5-8"        # Colombo: 5-8 nights, prefer 6
    JP: "10,7-14"       # anywhere in Japan: 7-14 nights, prefer 10
    PKR: "14,13-16"     # Pokhara: 13-16 nights (beyond the global 14), prefer 14
    MAN-BKK: "10-12"    # Manchester to Bangkok only: 10-12 nights, no preference
    DXB: 4              # Dubai: exactly 4 nights
```

**As a GitHub variable** (`ROUTE_NIGHTS`): separate routes with `;` and use `=` (or `:`) between
key and value. A trailing `;` is fine.
```
CMB=6,5-8;JP=10,7-14;PKR=14,13-16;MAN-BKK=10-12;DXB=4
```
When the variable is set (not empty), it replaces the whole `route_nights` mapping from
`config.yaml` instead of merging with it. Leave it empty to use `config.yaml`.

**How it behaves:**
- A listed destination uses only its own range, even outside the global one (PKR above allows 15 and
  16 nights while the global maximum is 14).
- Trips at the preferred length are listed first within their destination, and are marked ★ in the
  summary lines and details. The heading's "from £X" still shows the cheapest option.
- `route_nights` doesn't add destinations. If `destinations.include` / `DESTINATIONS_INCLUDE` is set
  and doesn't include a destination, its `route_nights` entry is ignored. `exclude` lists still apply.
- Invalid values stop the run with an error, including:
  - a preferred length outside its range (`9,5-8`)
  - a range that runs backwards (`8-5`)
  - two single numbers (`6,7`)
  - zero nights (`0-3`)
  - a key that isn't `DST`, `ORG-DST`, `CC` or `ORG-CC` (`COLOMBO`, `LK-CMB`)

  `python -m flightfinder check-config` shows the resolved ranges.

### Price ceilings by distance (`distance_bands`)
A flat £50 ceiling suits Europe but never catches a cheap flight to Japan. Distance bands give each
trip a ceiling based on how far it flies. Distance is the great-circle distance between the departure
airport and the destination, from the airport coordinates in the Travelpayouts reference data.

Default bands (prices per person, return):

| Band | Distance | Examples from the UK | Ceiling | Instant |
| --- | --- | --- | --- | --- |
| short-haul | under 1,500 km | Spain, France, Italy (north) | £50 | £25 |
| medium-haul | 1,500 to 4,000 km | Rome, Lisbon, Greece, Cyprus, Egypt | £120 | £60 |
| long-haul | 4,000 to 8,000 km | New York, Dubai, India | £250 | £150 |
| ultra long-haul | over 8,000 km | Japan, Thailand, Australia | £400 | £250 |

**Which ceiling applies.** The most specific rule wins:
1. A `route_ceilings` / `ROUTE_CEILINGS` entry for the trip (see
   [Destination and country codes](#destination-and-country-codes)). It replaces the band's ceiling,
   while the band's instant ceiling still applies.
2. The distance band.
3. `ceiling_pp` / `instant_ceiling_pp`, when the distance is unknown (missing coordinates or the
   reference data couldn't be downloaded) or bands are turned off.

Each option in an email shows its band and distance, e.g. `Direct · JL · Ultra long-haul · 9,574 km`.
"Why flagged" names the band, e.g. `at or under the long-haul (5,550 km) GBP 250 pp ceiling`.

**In `config.yaml`:**
```yaml
detection:
  distance_bands:
    enabled: true
    bands:                 # max_km: trips shorter than this. The last band has no max_km.
      - {max_km: 1500, ceiling_pp: 50,  instant_ceiling_pp: 25,  name: short-haul}
      - {max_km: 4000, ceiling_pp: 120, instant_ceiling_pp: 60,  name: medium-haul}
      - {max_km: 8000, ceiling_pp: 250, instant_ceiling_pp: 150, name: long-haul}
      - {ceiling_pp: 400, instant_ceiling_pp: 250, name: ultra long-haul}
```
You can use any number of bands. `instant_ceiling_pp` and `name` are optional: a band without
`instant_ceiling_pp` never triggers an instant email by price alone, and one without `name` is
labelled by its range, e.g. `1,500-4,000 km`.

**As a GitHub variable** (`DISTANCE_CEILINGS`): `KM=CEILING/INSTANT` per band, separated by `;`, and
`max` for the last band. `/INSTANT` is optional. It replaces all the bands from `config.yaml`.
```
1500=50/25;4000=120/60;8000=250/150;max=400/250
```
Set it to `off` to turn distance bands off. Every trip then uses `ceiling_pp` and
`instant_ceiling_pp`, except trips with a `route_ceilings` entry. Leave it empty to use
`config.yaml`.

**Rules,** checked when the config loads:
- `max_km` values must increase, and only the last band has no `max_km`.
- Prices must be above 0.
- A band's instant ceiling can't be higher than its ceiling.

A trip exactly on an edge (e.g. 1,500 km) falls in the band above.

### Monthly re-send (`resend_day`)
Normally a deal is emailed once and not again unless it gets at least `realert_drop` (£10) per
person cheaper. Once a month, FlightFinder forgets which deals it has sent, so every deal still being
found is emailed again. That's useful for deals you skipped but might book now.

**How it works:**
- It happens on the first scan on or after `email.resend_day` (default the 1st), in your
  `schedule.timezone`. It runs only once per month. If a scan is missed, the next scan that day or
  later does it.
- Only the "already sent" list is cleared. Price history stays, so the "% below usual" rule keeps
  working, and deals already waiting for the digest stay queued.
- Re-sent deals arrive as normal: big ones in the instant email, the rest in that day's digest. Expect
  a bigger instant email that day.
- Only deals found in that scan are re-sent. Fares that have gone up or disappeared aren't, and trips
  that have already departed are never included.
- Days 29 to 31 aren't allowed because not every month has them.
- The first scan after this feature is deployed (or after a database reset) only records the current
  month. It doesn't re-send everything straight away. The first re-send is on `resend_day` next month.
- `python -m flightfinder scan --dry-run` on a re-send day lists the deals that would be re-sent,
  without changing anything. The summary line shows `monthly_resend=yes`.

**Changing or turning it off:** set `resend_day` in `config.yaml` (e.g. `15`, or `null` for off),
or set the `RESEND_DAY` GitHub variable (`15`, or `off`). An empty variable uses `config.yaml`.

### Google Flights checks
Before alerting you, FlightFinder checks each deal on Google Flights for free, using the
unofficial [`fli`](https://github.com/punitarani/fli) library (PyPI `flights`). `fli` calls Google
Flights' own data service rather than scraping the web page, so it isn't stopped by Google's
"Verifying..." bot check. Google has no official flights API.

**How a check works:**
1. Deals are checked instant ones first, then by biggest saving. Checking stops after
   `verification.max_per_run` checks, or when the scan's time limit (`schedule.max_runtime_seconds`)
   runs out. Deals it doesn't reach are sent marked "not verified".
2. Each check searches that exact trip: return, same airports and dates, your cabin, at most your
   `max_stops`, for 1 adult in your currency. It's about 2 seconds and 2 requests per check, and it
   gives up after `timeout_seconds`.
3. The cheapest Google price decides the result:

   | Google's cheapest | Result |
   | --- | --- |
   | No more than `tolerance_pct` (25%) above the cached price | **Verified**. Sent with both prices, and the headline uses Google's. |
   | More than 25% above | **Rejected**. Dropped as a stale fare, no email. |
   | Error, timeout, blocked, or no results | **Not verified**. Sent, with the reason. |

4. A verified deal is re-scored at Google's price, and dropped if it no longer qualifies.

Every deal gets a Google Flights link that searches for all your travellers, whether it was checked
or not.

**Settings** (`verification` in `config.yaml`):

| Setting | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` turns checks off. Links are then left out too. |
| `max_per_run` | 8 (15 in `config.yaml`) | Most checks per scan. `0` keeps the links but skips the checks. |
| `timeout_seconds` | 25 | Give up on one check after this long. |
| `tolerance_pct` | 25 | How much dearer Google may be before a deal is rejected. |

To pick `max_per_run`, run `python scripts/time_checks.py`. It times the Travelpayouts step and some
real checks, then suggests a value that fits your time limit. Because `fli` is unofficial, Google may
break it at any point. Checks then come back "not verified" and the scan keeps working.
`pip install -U flights` usually picks up the fix. The version is pinned below 0.12 in
`pyproject.toml` so an update can't break things unexpectedly.

**Changing the schedule:** the cron-job.org job controls how often a scan starts (see
[4.1](#41-hourly-scans-with-cron-joborg)). `scan_interval_minutes` stops scans running more often
than you want. To scan every 30 minutes, set the cron-job.org job to every 30 minutes and
`scan_interval_minutes: 30`. That doubles the runs, so it won't fit in the free minutes on a
private repo (see [4.3](#43-free-minutes-budget)).

**Tuning thresholds:** run `python -m flightfinder stats` to see route medians. Too many alerts:
raise `min_saving_pct`, lower `ceiling_pp`. Too few: lower `min_saving_pct` to about 30, or raise
`min_samples` patience by letting history build.

## Alerts on your phone
Gmail has no free SMS, but its app can push-notify you:
1. Every email subject starts with `FlightFinder:`. Create a Gmail filter with
   `subject:"FlightFinder:"` and apply a label such as `Flights`. Instant alerts also contain `🚨`.
2. In the Gmail mobile app: Settings > your account > Notifications > **High priority only** or
   **All**, then Manage notifications for the `Flights` label and set sound/alerts.
3. Mark the sender as a VIP (iOS Mail) or add a priority filter so instant alerts break through.

## Project layout
```
flightfinder/
  config.py        validated config and env secrets
  models.py        Offer, Deal, Verification
  providers/       base interfaces, Travelpayouts provider, Google Flights verifier
  filters.py       trip window / stops / destination filtering
  store.py         SQLite: price history, alerts, metadata
  detector.py      % below median + ceilings + re-alert rule
  scanner.py       the pipeline and daily digest
  notifiers/       Gmail SMTP and message formatting
  cli.py           python -m flightfinder <command>
scripts/spike.py   one-off live API check
tests/             pytest suite (offline)
```

Swap in a different data source (for example a paid API) by implementing `Provider` or `Verifier`
in `flightfinder/providers/base.py` and using it in `cli.py`.

## Previewing email changes
`python -m flightfinder preview` renders a sample instant alert and a sample digest with made-up
fares, using the real email code and your `config.yaml` settings. It writes `previews/instant.*` and
`previews/digest.*` as `.html` (open in a browser), `.txt` (the plain-text part) and `.eml`
(double-click to open in Apple Mail or Outlook as a real email). Add `--open` to open the HTML
straight away. Nothing is sent, and `previews/` is gitignored.

## Tests and lint
```bash
pytest
ruff check .
```

## Troubleshooting
- Scans aren't running every hour: check the cron-job.org job's history for the HTTP status (see the
  table in [4.1](#41-hourly-scans-with-cron-joborg)). A 401 usually means the token expired. The
  workflow has no GitHub schedule of its own, so if cron-job.org stops, scans stop.
- `CERTIFICATE_VERIFY_FAILED`: set `CORPORATE_CA_CERT` (see [3.1 Corporate laptops](#31-corporate-laptops-zscaler-or-other-https-inspection)).
- `TRAVELPAYOUTS_TOKEN is not set` / `rejected the token`: check the secret or `.env`.
- Gmail `Username and Password not accepted`: use the 16-character **app password**, not your normal
  password, and make sure 2-Step Verification is on.
- Not sure what `verification.max_per_run` to use: run `python scripts/time_checks.py` on a normal
  (non-corporate) network. It times the Travelpayouts step and some Google checks, then suggests a value.
- Many "not verified" labels: Google blocked the checks or changed its site, or `max_per_run` ran
  out. The scan still works. Run `python scripts/time_checks.py` to see whether checks succeed. If
  `fli` has stopped working, `pip install -U flights` may fix it. Verification can be turned off
  with `verification.enabled: false`.
- "Google Flights doesn't know airport XXX" in a deal: the trip only had a city code that `fli`
  doesn't recognise (e.g. `TYO`). The deal is still sent, marked not verified, with a text-search
  Google Flights link.
- No deals for days: check `stats` for tracked routes. If it's empty, the API returned nothing;
  rerun `scripts/spike.py`.
- A deal you've already been emailed isn't sent again. It only re-sends after a drop of
  `realert_drop` per person, or on the monthly re-send day (see
  [Monthly re-send](#monthly-re-send-resend_day)). To get everything again now, or to start over
  after changing settings, reset the
  database. See [4.2 Resetting the database](#42-resetting-the-database). On GitHub that means
  deleting the `data` branch while no scan is running.
- Getting repeat alerts for deals you've already seen, or the "% below usual" rule never applies:
  the database probably isn't being kept between runs. Check that the "Save database to the data
  branch" step passes and the `data` branch exists.
