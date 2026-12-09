# trading-signals

[![tests](https://github.com/exploiter112571-hash/trading-signals/actions/workflows/tests.yml/badge.svg)](https://github.com/exploiter112571-hash/trading-signals/actions/workflows/tests.yml)

Monitor-and-alert pipeline for Gulf/Hormuz geopolitical risk. **This does not place trades.** It scores current conditions on a 0-100 scale and sends a Telegram alert when the score crosses a threshold; a human decides whether and how to act.

## Components

- **`poller.py`** — runs every 15 minutes via cron. Fetches:
  - Polymarket (Iran/Hormuz/oil/OPEC/Israel/nuclear-related markets, whole-word keyword match over the top 500 open markets by 24h volume, fetched as 5 pages of 100 — ~50 tracked markets) → `odds` table
  - A local [Osiris](https://github.com/aiacos/osiris) instance's `/api/flights` (Gulf/Hormuz bounding box aircraft count) → `jets` table
  - Osiris `/api/gdelt` (conflict-related events in the same bounding box) → `gdelt` table
  - Osiris fetches are best-effort: if Osiris is down, the failure is logged and skipped without affecting the Polymarket fetch.

- **`scorer.py`** — runs immediately after `poller.py` in the same cron invocation. Computes the 0-100 **escalation score** (version `pm-pctl-v1`, since 2026-12-04): a percentile, showing where today's live signed 3-day Polymarket escalation index (`pm3_z`, the index behind the frozen `pm3-v1` rule) stands against every daily value since Sep 2024. A score of 98 means higher than 98% of past days. Bands: calm < 90 ≤ elevated < 98 ≤ high. The alert fires at 98, the top 2% of days, which on history is pm3_z ≈ 3.0 and caught the Oct 2024, Jun 2025 and Feb 2026 escalations. The live reading feeds each open market's current price in as if the day closed now. That intraday use is not backtested; the once-a-day value is. If live prices fail, the latest daily value is used.
  - Jets, GDELT conflict events and VIX are still logged as **context with no points**. The research found that jets and GDELT do not predict ([research/FINDINGS.md](research/FINDINGS.md), [research/JETS_RESULTS.md](research/JETS_RESULTS.md)), and VIX only predicts general volatility. Under the old points score (VIX 66% of the points on average, the Polymarket part 4%), the alert level of 60 was never reached. Old-scale rows are kept in table `signals_v0`.

  Every run is logged to the `signals` table (`ts`, `score`, `components` as JSON). If score >= 98, sends a Telegram message with the breakdown.

- **`alert_timing.py`** — hourly (:48). Archives Brent 1-minute bars (free data only reaches back 7 days) into `brent_1m`. For every score crossing of 90 or 98, once 72 h have passed it records in `alert_timing` how many minutes the crossing came before (+) or after (−) the Brent move, using the first ≥2% 24h move and the largest move in the ±72 h window. `--report` prints them. Past events can only be timed to the hour: see [research/EVENT_TIMING.md](research/EVENT_TIMING.md).
- **`news.py`** — every 15 minutes (:05/:20/:35/:50). Pulls headlines from Google News (one Hormuz/Gulf/Iran/Brent query), BBC Middle East, Al Jazeera and OilPrice.com RSS, scores each title by weighted keywords (Hormuz, tanker, IRGC, missile, Brent, …) and keeps relevant ones in the `news` table (30 days). Context only; not part of the score.

- **`stock_picks.py`** — hourly (:25). A rule-based screen, **not investment advice and never places orders**. Combines the score regime (calm < 90 ≤ elevated < 98 ≤ high; rising/falling = ±20 points in 24h) and its 24h trend with each ticker's momentum (5d/20d return, close vs 50-day SMA, via yfinance) over a fixed watchlist:
  - *beneficiaries* of Gulf risk (XLE, XOM, CVX, OXY, tankers FRO/DHT/INSW/STNG, defense LMT/RTX/NOC/LHX, GLD) → `LONG-WATCH` when risk is elevated or rising and momentum confirms
  - *exposed* names (JETS, DAL, UAL, CCL, RCL) → `AVOID` while risk is elevated or rising, `HEDGE-WATCH` if also below the 50-day SMA
  - everything else `NEUTRAL`. Each run is written to `stock_picks` with a one-line rationale; edit `UNIVERSE` to change the watchlist.

- **`dashboard/`** — web UI (standard library only) on `127.0.0.1:8050`: score and components, score history with the alert line, stock picks, Polymarket odds with 24h change, news, data freshness, plus the product-layer cards below (forward record, weekly brief, Gulf-risk lens, portfolio exposure, Ask). Works on a phone; reach it remotely through Tailscale, see [docs/PHONE_ACCESS.md](docs/PHONE_ACCESS.md).

## Product layer: brief, lens, exposure, ask

Built around the frozen signal, not into it: nothing here changes `pm3-v1` or its forward record.

- **`brief.py`** — weekly brief. Cron runs it hourly; once per ISO week (first run from Monday 08:00 local) it writes `briefs/brief-<week>.md` (gitignored) and sends a short version to Telegram. It covers score level and range, time above the alert line, the `pm3-v1` record (every logged day), stock-pick changes, the biggest prediction-market moves, deduplicated top headlines, portfolio exposure, and **data coverage**: the hours with no score because the PC was off. `--force --no-send --stdout` to preview.
- **`lens.py TICKER ...`** — the Gulf-risk lens for any ticker: same-day return per 1σ move of the Polymarket escalation index (with t-stat), Brent beta, and what the ticker did in the 5 days after past `pm3_z ≥ 1.5` signals compared with any 5-day window. Uses `research/research.db` and yfinance; cached 24 h in `signals.db` `lens_cache`. In-sample, a handful of events: a description, not a forecast.
- **`portfolio.py`** — applies the lens to holdings from `portfolio.csv` (`ticker,shares`, gitignored) or `--ibkr` (IB Gateway paper positions, read-only; LSE/Euronext symbols mapped to Yahoo and converted to USD). Reports the book's move per 1σ escalation day, its Brent beta and the biggest drivers.
- **`ask.py "question"`** — answers questions about the pipeline's own data with Claude (`claude-opus-5-5`). The context is built locally (score, components, coverage, forward record, picks, markets, headlines, lens for tickers named in the question, portfolio). The prompt tells the model to use only that data and cite the section for every figure; it has no web access. **Backend** (`CLAUDE_BACKEND`, used by ask, explain and filings): `auto` (default) runs Claude Code headless (`claude -p` with no tools, no MCP servers, no saved session, from an empty directory) on the logged-in Claude subscription, so it uses the plan's usage instead of API credit, and falls back to the Anthropic API (`ANTHROPIC_API_KEY` in the environment or `.env`) if that fails; `cli` or `api` forces one. API-key variables are removed from Claude Code's environment so it never bills the API account. `--context-only` shows exactly what would be sent. In the dashboard, Ask is capped at 20 questions an hour (`ASK_PER_HOUR`).
- **`factcheck.py`** — after every Claude answer (Ask, alert explanations), checks in code that each figure in it appears in the data it was given, allowing unit changes (0.073 → 7.3%) and rounding, and appends "all N figures found" or lists the ones that weren't. Compares magnitudes, so it won't catch a flipped sign; it catches invented and mistyped numbers.
- **`explain.py`** — alerts that explain themselves. When the score crosses 98 from below (`scorer.py`) or `pm3-v1` fires for a new day (`pm_daily_signal.py`), a background job sends a follow-up Telegram message: what triggered it, which components and markets moved, the likely headlines, and what the lens and your IBKR paper positions (`EXPLAIN_IBKR=1`, default) suggest, with the fact-check note. The alert itself never waits for it. One explanation per crossing within 6 h and per signal day (`alert_explain` table); if Claude is unavailable it says so in one line. `explain.py score --dry-run` to preview.
- **`filings.py TICKER ...`** — Gulf exposure from the latest annual report (10-K / 20-F / 40-F) on SEC EDGAR: keeps the passages about the Gulf, Iran, shipping routes, fuel and oil prices, and has Claude classify exposure (none/low/medium/high), direction (escalation helps / hurts / mixed) and the channels, each with a verbatim quote that is then checked against the report in code. Cached per filing (`filing_exposure`), so one API call per company per annual report; Ask and the explanations use cached results. SEC requires a contact in the request: set `SEC_USER_AGENT="Your Name your@email"` in `.env`. Dashboard: "annual report" button in the lens card. `--quarterly` (dashboard: "latest earnings") reads the latest earnings release instead: the 8-K item 2.02 press-release exhibit, or for foreign filers the newest results-sized 6-K, for what the company said this quarter about the Gulf, fuel, freight and rerouting (cached in `earnings_exposure`).
- **Macro lens** — `lens.py --macro` (dashboard: "Macro") runs the lens on Brent, WTI, US gas, gold, OVX, VIX, the dollar index, USD/ILS, USD/NOK and the US 10-year yield. Futures are continuous front-month series, so 5-day returns include roll effects. Ask adds it when a question is about oil, gold, the dollar, currencies, volatility or yields.
- **`insiders.py`** — open-market insider purchases and sales (SEC Form 4, codes P/S only) at the stock-picks watchlist companies, with pre-scheduled 10b5-1 plan sales shown separately and each trade tagged if it came within 7 days after a `pm3-v1` signal. Daily (hourly cron with a once-a-day guard, `--quiet`); in the brief, the Ask context and a dashboard card. ETFs file no Form 4. Context, not a signal.
- **`upcoming.py`** — "coming up" calendar for the next 14 days: EIA weekly petroleum report and Baker Hughes rig count (usual slots, in UTC), end dates of the tracked Polymarket markets (dated series like "ceasefire continues through December N" folded into one line), watchlist earnings from Yahoo (cached daily), and hand-maintained dates in **`events.json`** (OPEC+ meetings and anything else; edit it). Shown in the brief, the dashboard and the Ask context.
- **Installable app** — the dashboard is a PWA (`dashboard/manifest.webmanifest`, `sw.js`, `icons/`): open the Tailscale HTTPS address on the phone and choose "Add to Home Screen" / "Install app". It opens full screen with its own icon; offline it shows the last loaded score, calendar and brief, marked as offline. Ask, lens, filings and exposure always need the connection.

## Data

`signals.db` (SQLite, gitignored — not checked in) holds the core tables `odds`, `jets`, `gdelt`, `signals`, plus `gdelt_v2`, `mil_jets`, `gnss` (shadow sources), `news` and `stock_picks`.

## Setup

Dead-man's switch (in use): `scorer.py` writes `{ts, score}` to a secret gist (`HEARTBEAT_GIST_ID` in `.env`) through the `gh` CLI after every run, and the scheduled **deadman** GitHub Action checks it every 30 minutes, sending one Telegram message when it goes stale for 75 minutes. Repo secrets used: `HEARTBEAT_GIST_ID`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL`. The next run after such a gap sends "back online". Test it from the Actions tab: deadman → Run workflow → test.

Alternative dead-man's switch: create a free check at healthchecks.io (period 15 min, grace 45 min, notify via its Telegram or email integration) and put its ping URL in `.env` as `HEALTHCHECK_URL=...`. `scorer.py` pings it after every run, so you hear about it when the PC stops collecting.

Requires a `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHANNEL` in a `.env` file (path configurable via `EWS_ENV_PATH` in `scorer.py`) for alert delivery. Neither script has any credentials hardcoded.

## Cron

```
*/15 * * * * python3 poller.py >> poller.log 2>&1 && python3 scorer.py >> scorer.log 2>&1
5,20,35,50 * * * * python3 news.py >> news.log 2>&1
25 * * * * python3 stock_picks.py >> stock_picks.log 2>&1
55 * * * * python3 brief.py >> brief.log 2>&1
```

## ibkr/ — manual paper trading execution

Scripts that touch the IB Gateway paper trading API directly. Every trade in `trade_log.md` was placed manually via `place_order.py`, in response to an explicit decision each time, usually informed by (but never auto-triggered by) the score above. The one automated path is **`pm_paper_trader.py`**, which trades fired pm3-v1 signals on the **paper** account only (see below); nothing places orders on a live account.

- **`balance.py`** — connects to IB Gateway (port 4002, paper) and prints net liquidation value.
- **`place_order.py`** — places a market order and *requires* a `--stop PERCENT` argument; refuses to run without it. On fill, automatically attaches a GTC (good-til-canceled) protective stop at that percentage from the fill price. There is no code path to an unprotected position through this script. It also refuses (exit 2) to place outside the exchange's regular session, read from IB's `liquidHours` (override with `--allow-outside-rth`), so a delayed or woken scheduler can't fill pre-market.
- **`trade_log.md`** — running journal of every paper trade, including entry price, stop price/order ID, and the live score/component breakdown that motivated it at the time. Also documents two real incidents transparently: a testing mistake that briefly left orphaned stop orders (caught and fixed same-session), and an unexplained IBKR paper-environment anomaly where two positions (COP, OXY) vanished with zero trace despite being independently verified present shortly after being filled.

## scripts/ — standalone data collectors and one-off analysis

Independent scripts, most running on their own cron/systemd schedule, that either feed data other pipeline components read or were used for ad-hoc analysis:

- **`macro_fetch.py`** — hourly cron (incremental: re-fetches from the last stored day, so missed runs while the PC sleeps are backfilled on the next waking hour). Pulls VIX/S&P/gold/Treasury yields via yfinance, plus 2Y Treasury yield and ICE BofA High Yield credit spread via the FRED API (key read from `~/.fred_api_key`, never hardcoded) into `macro.db`.
- **`polymarket_odds.py`** — 15-min cron. Separate, older Polymarket keyword tracker (Iran/oil/Hormuz) into `polymarket_odds.db`, paired with `alerts.py`.
- **`alerts.py`** — runs after `polymarket_odds.py` in the same cron line; simple threshold-based console/log alert (not Telegram) over the odds it just fetched.
- **`opensky_poller.py`**, **`kalshi_poller.py`**, **`polymarket_poller.py`** — continuous background pollers (run as systemd user services, not cron) building long-running historical datasets of global aircraft state vectors, Kalshi markets, and the full Polymarket market catalog respectively. Independent of the Gulf/Hormuz-specific `poller.py`/`scorer.py` above.
- **`geo_risk_score.py`** — earlier, standalone version of the composite scoring idea (global OpenSky airborne count + Polymarket delta + VIX), superseded by `scorer.py`'s more targeted Gulf/Hormuz-bbox + Osiris-based approach but kept for reference.

## Data sources and what uses them

Snapshot as of 2026-11-11. Only the first group feeds the score; several collectors store data that nothing reads yet.

| Source | Collector | Store | Size / coverage | Used by |
|---|---|---|---|---|
| Polymarket — Gulf/oil/Iran/Israel markets | `poller.py` (15 min) | `signals.db` `odds` | ~50 markets | `scorer.py` (market-delta component) |
| Osiris `/api/flights` (adsb.lol) | `poller.py` | `signals.db` `jets` | Gulf bbox aircraft count | `scorer.py` (jets) |
| Osiris `/api/gdelt` (news RSS) | `poller.py` | `signals.db` `gdelt` | Gulf conflict headlines | `scorer.py` (gdelt) |
| VIX (yfinance, live) | `scorer.py` | — | — | `scorer.py` (vix) |
| Polymarket keyword search (iran/oil/hormuz) | `scripts/polymarket_odds.py` (15 min) | `~/polymarket_odds.db` | ~270 open markets | `scripts/alerts.py` (log-only alerts) |
| Polymarket full catalog | `scripts/polymarket_poller.py` (hourly, systemd) | `~/polymarket_markets.db` | ~195k markets/snapshot, 2.7 GB | nothing yet |
| Kalshi full catalog | `scripts/kalshi_poller.py` (systemd) | `~/kalshi_markets.db` | ~173k markets/snapshot, 8.2 GB; mostly elections/sports, little Gulf/oil coverage | nothing yet |
| OpenSky global state vectors | `scripts/opensky_poller.py` (systemd) | `~/opensky_states.db` | global aircraft | `geo_risk_score.py` (legacy) only |
| yfinance: VIX, S&P 500, gold, 10Y/30Y yields | `scripts/macro_fetch.py` (hourly) | `~/macro.db` `prices` | daily bars | nothing yet |
| FRED: `DGS2` (2Y Treasury), `BAMLH0A0HYM2` (HY credit spread) | `scripts/macro_fetch.py` (hourly; key in `~/.fred_api_key`, 0600) | `~/macro.db` `fred_series` | DGS2 since 1976, HY OAS since 2023; ~1–2 day publication lag | nothing yet |

**IBKR is not connected to any of these.** Three things talk to IB Gateway (paper, port 4002): `ibkr/place_order.py` and `ibkr/balance.py`, which are run by hand only (executions from `place_order.py` show `clientId=4`), and `pm_paper_trader.py`, which cron runs every 15 min to trade fired pm3-v1 signals on the paper account (`clientId=7`; it refuses non-paper accounts). The live score never triggers a trade.

Known gaps / candidate improvements: the Israel next-PM markets match the "israel" keyword but are domestic politics, diluting the market-delta component; Kalshi and FRED (e.g. the HY credit spread as a second stress gauge beside VIX) are collected but unused; collection pauses whenever the host PC sleeps (GTC stops live at IBKR and are unaffected).

## research/ — does the score predict anything?

Multi-year validation of the score components that have history, kept apart from the live pipeline:

- **`backfill_gdelt_daily.py`** — downloads GDELT 1.0 daily event files (2018 onwards by default) and stores daily Gulf/Hormuz event, material-conflict and violence counts, plus the worldwide total for normalisation, in `research/research.db` (gitignored). Uses the same Gulf definition as `poller.py`. Resumable; ~3 GB/year downloaded and discarded.
- **`validate_signal.py`** — tests the GDELT component (as scored live, and as a 30-day z-score) and GDELT+VIX against forward returns and move sizes of Brent, XLE, FRO and JETS, and OVX changes, with no lookahead (day-t signal vs returns from close t+1). Includes a spike-day comparison and an event study of 16 Gulf escalations from 2019 to 2025. Writes `research/VALIDATION_RESULTS.md`.

- **`backfill_polymarket_history.py`** / **`pm_signal.py`** — the same test for Polymarket: 2,250 Gulf/Iran markets since 2024, each signed by whether YES means escalation or de-escalation, turned into a daily index and backtested as a strategy (tuned in-sample, judged out-of-sample, with costs and a random-entry baseline). Results: `research/PM_SIGNAL_RESULTS.md`; summary: `research/FINDINGS.md`.

The 3-day Polymarket index is frozen as the rule **pm3-v1** ([docs/SIGNAL_RULE.md](docs/SIGNAL_RULE.md)). **`pm_daily_signal.py`** (once per UTC day; cron calls it hourly so a sleeping PC catches up, and days missed entirely are logged late) refreshes the markets, logs each day's signal to `signals.db` `pm_signal` (first computation only, never overwritten) and sends a Telegram message when it fires. It never places orders. It also runs daily on GitHub Actions in a private repo, so the record keeps going while the PC sleeps; **`cloud_sync.py`** imports those days (`CLOUD_RECORD_REPO` in `.env`). **`pm_paper_trader.py`** (every 15 min, idle unless a signal or trade needs it) trades each fired signal on the IBKR paper account: market-on-close entry with a 12% GTC catastrophe stop, market-on-close exit after 5 sessions, every leg logged to `pm_paper_trades` and listed by `track_record.py`. Paper only: it refuses non-paper accounts. `--dry-run` shows what it would do, `--status` prints the ledger. The jets component still has only weeks of history.

## data/ — CSV snapshot of collected data

`./export_data.sh` exports the pipeline's data to `data/` (timestamp in `data/EXPORTED_AT`): the old points-scale scores to 2026-12-04 with full component breakdown (`scores.csv`; the live `pm-pctl-v1` score is not exported because every row carries `pm3_z`, and the pm3-v1 forward record stays local), Gulf jet counts, GDELT event counts, the pipeline's Polymarket odds, the standalone Polymarket odds history, macro prices and FRED series. The live `.db` files stay out of git; the Kalshi (~10 GB) and Polymarket market dumps (~3 GB) are far above GitHub's 100 MB file limit and are not exported. `deploy/refresh_snapshot.sh` refreshes it weekly: cron calls it hourly, and once the snapshot on `main` is 7 days old it exports into a separate worktree (`~/pipeline-snapshot`) and pushes a data-only commit to `main` (`--force` to run now).

**God's Eye View + direct OSINT sources:** the God's Eye View app runs locally as a service (http://localhost:4173, `deploy/systemd/gods-eye-view.service`) for a live visual of the Gulf. The poller reads its GPS-integrity data (`gnss`) and also stores real GDELT 2.0 events (`gdelt_v2`) and adsb.lol military aircraft (`mil_jets`); the scorer logs all three as shadow components that don't count toward the score yet. In a fresh clone run `python3 poller.py --backfill-gdelt 7` for the GDELT baseline. Details and further sources (incl. awesome-osint): [docs/OSINT_SOURCES.md](docs/OSINT_SOURCES.md).

**Fresh clone:** `signals.db` is gitignored, so a new checkout starts empty: the jets/GDELT context readings have no 7-day baseline. Run `python3 import_data.py` once to seed `signals.db` from `data/` (pure Python, no `sqlite3` CLI needed; safe to re-run). The baselines then work right away. The score itself needs `research/research.db` (built by `research/backfill_polymarket_history.py`), not the snapshot.

See [`docs/CODE_WALKTHROUGH.md`](docs/CODE_WALKTHROUGH.md) for a function-by-function explanation of `poller.py` and `scorer.py`.
See [`docs/DEVELOPMENT_HISTORY.md`](docs/DEVELOPMENT_HISTORY.md) for how the repo evolved commit by commit.
See [`docs/KNOWN_RISKS.md`](docs/KNOWN_RISKS.md) for the system's known flaws and risks.

## deploy/ — machine setup (cron, services, log rotation, Osiris patch)

Templates for the configuration that lives outside the repo, so the whole setup can be rebuilt on any Linux/WSL machine. Nothing in the repo names a specific user or home directory.

### Running on another machine

```bash
git clone https://github.com/exploiter112571-hash/trading-signals.git && cd trading-signals
python3 -m venv ~/.venv && ~/.venv/bin/pip install -r requirements.txt
python3 import_data.py                 # seed signals.db from the data/ snapshot
~/.venv/bin/python poller.py --backfill-gdelt 7
cp .env.example .env                   # optional: Telegram bot token + channel
deploy/install.sh                      # fill in this machine's paths into deploy/build/ (review)
deploy/install.sh --apply              # install crontab, logrotate, systemd units
```

Paths are resolved at run time, so the repo can live anywhere:

- `poller.py`, `scorer.py`: `signals.db` next to the code, or `$SIGNALS_DB`.
- `scripts/*` collectors: `.db`/`.log` files in `$PIPELINE_DATA_DIR` (default: your home directory).
- Telegram: `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHANNEL` from the environment, else this repo's `.env`, else `~/ews/.env`.
- `deploy/install.sh` fills `@PIPELINE_DIR@`, `@DATA_DIR@`, `@PYTHON@` (default `~/.venv/bin/python`), `@NODE@` (the `node` on PATH; Node 24) and `@HOME@` into the templates. Override any with env vars, e.g. `PYTHON=/usr/bin/python3 deploy/install.sh`.

Optional services need their own setup first: Osiris (`~/osiris-src`, see the patch below), God's Eye View (`~/gods-eye-view`, see [docs/OSINT_SOURCES.md](docs/OSINT_SOURCES.md)) and IB Gateway (`~/ibc`).

### Files

- **`install.sh`** — renders the templates below for this machine into `deploy/build/` (gitignored); `--apply` installs them (backs up the current crontab first). Services are installed but not enabled.
- **`systemd/ibgateway.service`** — runs IB Gateway headless via IBC (`~/ibc`, not in git: its config holds broker login).
- **`crontab.txt`** — crontab template: 15-min `poller.py`→`scorer.py` and `polymarket_odds.py`→`alerts.py`, 15-min `news.py` (:05/:20/:35/:50), hourly `stock_picks.py` (:25), hourly `macro_fetch.py` (:17), hourly logrotate (:40).
- **`systemd/*.service`** — user services for Osiris (`next start -p 3000`, Node 24), God's Eye View (Vite, port 4173), the dashboard (`dashboard.service`, 127.0.0.1:8050) and the three continuous pollers. After `install.sh --apply`: `systemctl --user enable --now <name>`.
- **`logrotate/pipeline.conf`** — weekly or >10 MB rotation (8 kept, compressed, copytruncate) for the collector and pipeline logs; run by the crontab line above with a user state file.
- **`start-wsl-ibgateway.vbs`** — Windows login launcher (copy into `shell:startup`). Starts the Ubuntu WSL distro hidden and holds it open with `sleep infinity`, so systemd (linger on) brings up cron, IB Gateway, Osiris and the pollers without a terminal open and WSL never idle-shuts-down. It cannot prevent Windows itself from sleeping.
- **`osiris/osiris-local.patch`** — local changes to the [Osiris](https://github.com/aiacos/osiris) checkout: Gulf/Hormuz place names in the `/api/gdelt` geo-dictionary (without these, Gulf stories never reach the poller) and, on `/api/flights`, a User-Agent plus a 250 NM radius cap (adsb.lol's limit; larger radii now return 403 and the feed silently went to 0 aircraft on 2026-11-10) and four Gulf/Hormuz tiles covering the jets bounding box. Tile requests start 250 ms apart, Gulf tiles first, and a 429 or timeout is retried once (firing all tiles at once drew 429s on the Gulf tiles). Apply with `git -C ~/osiris-src apply deploy/osiris/osiris-local.patch`, then `npx next build` and restart `osiris.service`.

Not included on purpose: databases and logs (local data), `.env`/API keys, and the IBC/IB Gateway config (contains broker credentials).

The templates run the collectors straight from `scripts/`. On the original machine, cron/systemd still run older copies from `~/`; there, keep them in sync when editing, or switch over with `deploy/install.sh --apply`.
