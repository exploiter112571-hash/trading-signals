# Known flaws and risks

The main weaknesses of this system, each with the evidence that showed it and
what has been done or would be done about it.

## 1. It only runs while the home PC is awake

The whole pipeline runs in WSL on a Windows desktop. When the PC sleeps,
nothing collects, nothing scores and no alerts go out.

- **Evidence:** the sleep from 22:00 on 2026-11-11 cost about 22 hours of
  data. The scheduled US basket then fired on wake at 07:02 ET and filled
  pre-market instead of at the open (see `ibkr/trade_log.md`).
- **Mitigation so far:** a Windows login launcher that keeps WSL running
  (`deploy/start-wsl-ibgateway.vbs`), a market-hours guard in
  `ibkr/place_order.py`, and GTC stops held on IBKR's servers, so open
  positions stay protected while the PC is off.
- **Added 2026-12-03:**
  - Windows idle hibernate is now off on mains power. It was set to 3 hours on AC and on battery; background cron jobs don't count as activity, so Windows hibernated mid-collection. Battery is unchanged. To restore: `powercfg.exe /setacvalueindex SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE 10800` then `powercfg.exe /setactive SCHEME_CURRENT`.
  - The market-odds component no longer reads 0 after sleep. When there is no locally collected price from 24 h ago, `scorer.py` takes it from Polymarket's own price history (`odds_backfill`, kept apart from `odds`), so the score is complete on the first run after waking. (Retired 2026-12-04 with the old points score; removed from the code 2026-12-07.)
  - Dead-man's switch: `scorer.py` updates a secret heartbeat gist after every run. A scheduled GitHub Action (`deadman.yml`) sends one Telegram message per outage once the heartbeat is 75 min old, and the scorer sends "back online" when it resumes. This covers the "PC is off, nothing runs to send the alert" case below. `HEALTHCHECK_URL` (healthchecks.io) also works as an alternative.
- **Added 2026-12-07: the forward record no longer needs the PC.** The frozen rule pm3-v1 also runs once a day on GitHub Actions in a private repo (free, no card; about 150 of the 2,000 free minutes a month). It keeps its own copy of the record, commits it daily, and sends the Telegram alert when the rule fires. `cloud_sync.py` imports any day the laptop missed into `signals.db`, so the paper trader and `track_record.py` see it. See `docs/SIGNAL_RULE.md`, "Where it runs".
- **Still needs the PC:** the 15-minute collectors (Osiris jets and GDELT, God's Eye View GPS data), the live score, explanations (Claude runs locally), and the paper trader (IB Gateway). The research found jets and GDELT predict nothing, and the Polymarket prices the rule uses can be re-fetched later, so these gaps cost context rather than the record. A paper trade is still missed if the PC is off through the entry close.
- **Full fix, if ever needed:** an always-on server for everything.

- **Added 2026-12-07: past gaps rebuilt from public history** (`recover_gaps.py`; every rebuilt slot is listed in table `recovered`):
  - Polymarket odds: from Polymarket's own 15-minute price history; latest price at or before each slot. Validated on 1,543 real prices: median error 0.00 points, 90% within 0.5.
  - Jets and Gulf military aircraft: from adsb.lol's public daily archive (position snapshots every 10 s) and the tar1090 aircraft database. Validated against 14 live polls on 2026-12-03: military counts match; jets run ~8% above Osiris (more when Osiris was rate-limited). The worldwide military count is left empty for rebuilt rows.
  - GDELT 2.0: re-downloaded (exports stay online); continuous from 2026-11-07.
  - Not rebuilt: Osiris's own news-feed counts (`gdelt` table; no history exists) and GPS integrity (`gnss`).

## 2. It depends on a fragile chain of unofficial data sources

The jets and "GDELT" numbers don't come from official APIs. They come through
Osiris, a third-party app run locally, and Osiris scrapes community feeds.

- **Jets:** when adsb.lol quietly added a 250 NM radius limit (2026-11-10),
  Osiris dropped the 403 errors and reported 0 aircraft, and the pipeline
  didn't notice. Fixed with a local patch using four smaller map tiles
  (`deploy/osiris/osiris-local.patch`).
- **"GDELT" isn't really GDELT:** it is an RSS headline geo-mapper. It pinned
  every Iran story to one point outside the Gulf box, so that component read 0
  for weeks. Fixed by also counting headlines that name Gulf places.
- **No timestamps:** it gives no per-event times, so the count is a snapshot
  of what is live now, not a true 6-hour window.
- **Rate limits:** each run sent ~9 adsb.lol requests within seconds (Osiris
  tiles, `/v2/mil`, four GNSS anchors through God's Eye View), so the
  military-jets and GNSS feeds got HTTP 429 most runs; GNSS stored nothing
  from 2026-11-19 to 2026-11-30. Fixed 2026-11-30: requests are spaced 3 s
  apart and a 429 is retried after a pause.
- **Done (2026-11-30):** a jets reading of 0 is now treated as a broken feed
  and not stored, and `scorer.py` checks every feed's freshness each run.
  A feed stale for over an hour sends one Telegram "DOWN" message, and its
  recovery sends one "RECOVERED" (state in the `feed_status` table).
  If the PC itself is off, nothing runs to send the alert. The external
  dead-man's switch (heartbeat gist + `deadman` GitHub Action, risk 1) covers that.
- **Would do:** move to official sources where possible.

## 3. The score is uncalibrated and partly measures the wrong thing

- **Jets:** it counts *all* aircraft in the box, mostly airliners. Military
  aircraft often switch their transponders off, and ADS-B coverage over Iran
  is thin. So it measures air traffic, not a military build-up.
- **Thresholds were set by hand:** +20 points of odds movement, double the
  7-day average, VIX 12–32. None of them was tuned on data. The backtest
  (`scripts/backtest.py`, removed 2026-12-07 with the old score) was rough, and the jets baseline has existed only
  since 2026-11-12. `research/` now tests the GDELT and VIX components
  against 2018+ market data. Result (`research/FINDINGS.md`): GDELT detects
  events on the day but does not forecast returns or move size; all the
  predictive power comes from VIX, which is public. The Polymarket and jets
  components still have only weeks of history and are untested.
- **Market signal is diluted:** it averages about 50 markets, including
  Israeli domestic-politics ones that the "israel" keyword catches. A real
  spike in one Hormuz market gets washed out.
- **Never tested in a real event:** the score has not come close to the alert
  level of 60.
- **Would do:** count military aircraft only, drop off-topic markets or
  weight by relevance, and calibrate thresholds against past events.

## Smaller risks

- **Delayed data:** VIX is a daily close from yfinance, FRED lags a few days,
  and polling every 15 minutes is slow for a fast-moving event.
- **Data collected but unused:** Kalshi (about 10 GB) and FRED are gathered but
  not used in the score.
- **No automated tests:** every bug above was found by hand during
  diagnostics.
- **Trades too small to judge:** 1-share trades mean commissions wipe out any
  P&L, so the trades can't show whether the signal works.
