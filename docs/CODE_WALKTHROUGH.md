# Code walkthrough

Plain-language explanation of what each part does and *why* it is written
that way. Many of the "why" answers are real bugs that were hit and fixed
(see git history). Functions are named rather than given line numbers, which
went stale as the files grew.

Contents: the big picture · `poller.py` · `scorer.py` · the frozen rule
pm3-v1 · the track record · the fact-check · not yet covered.

## The big picture

Every 15 minutes cron runs `poller.py` then `scorer.py`.

- **`poller.py` collects.** It saves Polymarket odds, a count of aircraft over
  the Gulf, and a count of Gulf conflict news into `signals.db`.
- **`scorer.py` judges.** Since 2026-12-04 (score `pm-pctl-v1`) the 0–100
  score is one number: where today's Polymarket escalation index stands
  against every past day, as a percentile. At 98 (top 2% of days) it sends a
  Telegram alert. Jets, GDELT and VIX are still logged as context, with no
  points.
- **Once a day, `pm_daily_signal.py` runs the frozen rule pm3-v1** and logs
  whether it fired. That log is the forward record; `track_record.py` grades
  it. Since PR #6, `pm_paper_trader.py` also trades each fire on the IBKR
  *paper* account. No real money is traded anywhere.

---

## poller.py

### `KEYWORDS_RE` and `matches_keywords()`

- A regular expression with `\b` word boundaries, so "oil" matches *oil* but
  not *Oilers*. The earlier substring check was catching hockey markets.
- `re.I` makes it case-insensitive.
- `question or ""` guards against a market with no question text (`None`).

### `fetch_markets()`

- Polymarket's Gamma API returns at most 100 markets per request no matter
  what `limit` says, so this asks for 5 pages using `offset` (0, 100, 200…),
  covering the top 500 markets by 24-hour volume.
- `seen` is a set of market IDs. Rankings can shift between page requests, so
  the same market could appear on two pages; the set skips duplicates.
- `raise_for_status()` turns an HTTP error into an exception, so failures show
  up in the log instead of passing silently.
- If a page returns fewer than 100 markets there are no more pages, so the
  loop stops early.

### `extract_yes_probability()`

- Polymarket sends `outcomePrices` as a JSON *string* such as
  `'["0.23","0.77"]'`, so the code parses it and takes element 0, the "Yes"
  price, which is the market's probability.
- Any malformed data returns `None` instead of crashing the whole run.

### `in_bbox()`

- True if a latitude/longitude falls inside the Gulf/Hormuz box
  (lat 22–30, lon 48–58).
- A missing coordinate (`None`) raises `TypeError` in the comparison; that is
  caught and treated as "not in the box".

### `fetch_jets_in_bbox()`

- Calls the local Osiris server's `/api/flights` and counts every aircraft
  (commercial, private, private jets, military) whose position is inside the
  Gulf box.

### `fetch_gdelt_events_in_bbox()`

- Gets news events from Osiris and counts one if *either*:
  - its coordinates are inside the Gulf box, or
  - its headline names a Gulf place (`GULF_TERMS`).
- **Why both:** Osiris pins every "Iran" story to one point in central Iran,
  outside the box. With the box test alone the count was always 0.
- The count is a live snapshot of what Osiris currently shows, not a strict
  6-hour window (Osiris gives no per-event timestamp; see the docstring).

### `main()`

- The timestamp header (`--- 2026-…`) makes failures in the cron log datable.
- `CREATE TABLE IF NOT EXISTS` means the first run builds the database.
- One `ts` is shared by every row written in the same run.
- **Order matters:** Polymarket runs first and commits on its own.
- The jets and GDELT blocks are each wrapped in `try/except`, so if Osiris is
  down they are skipped with a message and the odds are still saved
  ("best-effort").

---

## scorer.py

**Two scores have lived in this file.** Until 2026-12-04 the score was
market delta (max 35) + jets (25) + GDELT (20) + VIX (20) = 100, alerting at
60. The research showed jets and GDELT predicted nothing and VIX supplied
~66% of the points, so the score was rebuilt as `pm-pctl-v1` (below, "the
score now"). Old rows were moved to table `signals_v0` by
`archive_old_scale()`, so charts never mix the two scales. The component
functions below survive because their readings are still logged as
context. `compute_market_delta_component()` is no longer called by `main()`
at all: it is kept only for its tests and could be removed.

### `clamp()`

- Keeps a value between `lo` and `hi`. Used so each component stays inside its
  points range: never negative, never above its cap.

### `compute_market_delta_component()`

- For each market, takes the newest probability and the probability from about
  24 hours ago.
- The "24 hours ago" reading must fall between 24 and 30 hours ago
  (`DELTA_MAX_SLACK_SECONDS`). Otherwise, after the PC sleeps for days, it
  would silently compare against weeks-old odds.
- Averages the changes across markets. An average rise of +20 percentage
  points gives the full 35 points; falling odds give 0, not negative points.

### `compute_vs_baseline_component()`

Used for both jets and GDELT: is the latest reading unusually high compared
with the last 7 days?

1. **Newest row.** No data → 0 points.
2. **Staleness check.** Newest row more than 45 minutes old → 0 points, so
   stale data is never scored when Osiris is down.
3. **Baseline.** All rows from the last 7 days, *excluding* the latest one, so
   the reading isn't compared with itself.
4. **Too little history.** Fewer than 16 baseline rows (about 4 hours) → 0
   points, because the average isn't trustworthy yet.
5. **Compare.** `pct_above = (latest − avg) / avg`. The average is floored at
   1.0 (`BASELINE_AVG_FLOOR`), so a zero average can't break the division.
6. **Points.** `clamp(pct_above / 1.0, 0, 1) × max_points`: double the average
   or more → full points; at or below the average → 0.

*Example (2026-11-12 21:30):* 97 jets vs a 7-day average of 97.84 → −0.9% →
0 points.

### `compute_vix_component()`

- Fetches VIX live through yfinance and scales it linearly: VIX ≤ 12 → 0,
  VIX ≥ 32 → full 20 points.
- *Example:* VIX 19.1 → (19.1 − 12) / 20 × 20 = 7.1 points.
- A failed fetch scores 0 with a note instead of crashing the run.

### The score now: `compute_pm_component()`

1. **Which markets.** The open, signed (escalation or de-escalation)
   Polymarket markets from `research.db`, built by the frozen rule's market
   search (see "The frozen rule" below).
2. **A live point for today.** `fetch_live_prices()` takes each market's
   newest hourly CLOB price (no older than 2 h) and pretends the day closed
   now, by stamping it at the next 00:00 UTC.
3. **Same maths as the rule.** `build_index(extra)` builds the index
   with those live points added, so today's `pm3_z` is computed exactly like
   the rule's daily one.
4. **Percentile.** Score = share of all earlier days (since 2024-09) whose
   `pm3_z` is lower. 98 means today is higher than 98% of past days. If no
   live reading works, it falls back to the latest daily value and says so in
   `basis`.

### `check_feed_health()`

Each feed's newest row must be younger than its limit (45 min; 60 min for
GDELT 2.0). A feed that is late is "down", but the alert goes out only once it
has been down for an hour, and only once (`feed_status.alerted`). Then one
"RECOVERED" message when it comes back. A missing VIX counts as a down feed.
Why: a dead feed used to look like a quiet one, and alerting every 15
minutes would be noise.

### `main()`

- Archives any old-scale rows, computes the pm percentile (the score) and the
  context readings (stripped of points), and saves one row in `signals`
  with the breakdown as JSON.
- Feed health, then the dead-man's switch: a ping to `HEALTHCHECK_URL` and a
  heartbeat gist that a GitHub Action watches. After a gap long enough for
  that watcher to have warned you, it sends a "back online" message.
- At 98 or more it sends the alert. Only on the run that *crosses* 98 does it
  start `explain.py` in the background, so a long spell above 98 gets one
  explanation, not one every 15 minutes.
- It assumes `poller.py` has created its tables. It always has (same cron
  line, runs first), but on a brand-new database `scorer.py` on its own
  would fail.

---

## The frozen rule: pm3-v1

Files: `research/backfill_polymarket_history.py` (which markets),
`research/pm_signal.py: build_index()` (the number), `pm_daily_signal.py`
(runs it once a day and keeps the record), `docs/SIGNAL_RULE.md` (the rule in
words). "Frozen" means these are fixed as of 2026-12-01: changing any
constant starts a new rule version and a new record, and the old record is
kept as it is.

### Which markets: `classify()`

`search_markets()` searches Polymarket for Gulf/Iran terms and keeps YES/NO
markets with at least $50k volume. `classify()` then gives each question a
direction, using regular expressions checked in order:

- **Excluded (0)** first: price, election, leader, sports and "who/where/
  which date" questions. Their probability moves between options or for
  reasons unrelated to escalation.
- **+1 escalation:** "ceasefire ends", "resumes strikes". This is checked
  before the de-escalation rule because "ceasefire" alone would match that.
- **−1 de-escalation:** ceasefire, deal, talks, reopen, sanctions relief.
- **+1 escalation:** strike, attack, blockade, seize, missile, and so on.

*Example:* "Will the US strike Iran by March 31?" → +1. "Iran–US nuclear deal
in 2026?" → −1. "Will Khamenei remain Supreme Leader?" → 0 (leader
excluded).

Daily price history for each signed market goes into `research.db`
(`pm_daily`). Closed markets are fetched once, open ones every day.

### The number: `build_index()`

For each day:

1. **Daily points only.** Keep prices stamped within 15 min after 00:00 UTC.
   An open market also returns a "now" point; dropping it makes the live run
   identical to the backtest.
2. **1-day change per market.** Today's YES price minus yesterday's, for
   consecutive days only.
3. **Ignore non-news moves.** The change is skipped if either price is
   below 0.02 or above 0.98, or the market ends within 2 days. Expiring
   "by date X" markets drift to 0 and resolving ones snap to 0 or 1; neither
   is news.
4. **Sign and weight.** change × direction × √volume. A de-escalation
   market falling counts as escalation. The square root stops one huge market
   from drowning out the rest.
5. **Index** (`pm_raw`) = weighted sum ÷ sum of weights, on days with at
   least 3 active markets.
6. **Shift a day.** A point stamped 00:00 UTC on D is known after the US
   close of D−1, so it is filed as the signal for D−1. This is what makes
   "enter at the next close" free of lookahead.
7. **pm3_z.** The 3-day sum of the index, minus the mean of the previous 60
   days' 3-day sums, divided by their standard deviation (at least 30 days
   needed). "How unusual is this 3-day escalation move compared with the
   last two months?"

*Example:* two markets with equal volume. "US strikes Iran by June" (+1) goes
0.30 → 0.36: +0.06. "Ceasefire holds through June" (−1) goes 0.70 → 0.64:
(−0.06) × (−1) = +0.06. Index = +0.06 for the day. Three such days, against
a history whose 3-day sums average 0.00 with standard deviation 0.08, give
pm3_z = 0.18 / 0.08 = 2.25.

### The rule

If `pm3_z ≥ 1.5`: long BNO and long XLE at the next US close, exit after 5
trading days, with no new entry while a position is open. Backtest evidence
is in `docs/SIGNAL_RULE.md`: 7 out-of-sample trades, p ≈ 0.1, so suggestive
and not proven.

### Running it forward: `pm_daily_signal.py`

- **Once per UTC day.** Cron calls it every hour. `already_ran_today()`
  makes all but the first call that day do nothing, so a laptop asleep at
  00:30 UTC catches up when it wakes.
- **Refresh, repair, compute.** It refreshes markets and prices
  (`backfill.main()`). `fill_daily_gaps_from_hourly()` patches days where
  Polymarket's daily series skipped a point (3.6% of steps), rebuilding the
  00:00 price from the hourly series using only prices up to 15 min after
  midnight, so nothing from later leaks in. Then `build_index()` runs.
- **The record cannot be rewritten.** Each signal day is written with
  `INSERT OR IGNORE`: the first computation stands, even if prices are
  corrected later. Days missed while the PC was off (up to 7) are filled in
  late, and `computed_at` shows they were late.
- **Alert.** A newly fired day sends a Telegram message, plus an explanation
  in the background.

---

## The track record: `track_record.py`

It grades the forward record exactly as `docs/SIGNAL_RULE.md` says, so the
grading can't be bent after the fact.

- **`evaluate_trades()`** walks the fired days in order. Each becomes a trade
  entering at the first trading day's close *after* the signal day and
  exiting `HOLD_DAYS` (5) trading days later, minus 10 bp round trip. A fired
  day that falls before the current trade's exit is listed as "skipped
  (position open)", not dropped. Trades still running are shown as
  "open (k/5 days)" with mark-to-market returns. Every fired signal appears.
- **`random_entry_avg()`** is the yardstick: the average 5-day net return of
  entering on *any* trading day since the record began. Beating zero isn't
  enough in a rising oil market; the rule must beat random timing.
- **`coverage()`** is what a sceptical buyer checks first. It counts days
  logged on time (within 24 h of the 00:00 UTC point), days logged late (the
  PC was off and caught up, which is honest but worth showing), and US
  trading days with no row at all.
- **Paper fills** (from PR #6) add the IBKR paper account's actual fills and
  commissions next to the theoretical returns.
- **Small samples.** With under 10 closed trades it says outright that it
  is far too early to judge.

The output, `track_record.md`, is gitignored: the record stays local.

---

## The fact-check: `factcheck.py`

`ask.py`, `explain.py` and the dashboard send Claude a block of data and ask
for an answer that uses only figures from it. `factcheck.check()` verifies
that in code rather than trusting the prompt.

1. **Find numbers** (`numbers()`), after removing dates, times and citation
   tags like `[odds]`, so "2026-12-04" isn't read as three numbers. Each
   number keeps its precision: "7.3%" has one decimal.
2. **Skip the trivial.** Whole numbers up to 10 ("5 trading days") and years
   aren't checked; they're too common to police.
3. **Match** (`_matches()`). The figure is fine if some number in the data
   (or the question), times 1, 100, 0.01, 1,000, 0.001, 1e6 or 1e-6, equals
   it within the answer's own rounding. Only magnitudes are compared, because
   prose carries the sign in words ("falls 0.36%").
4. **Report** (`note()`): "all 7 figures found in the data", or the list
   of figures not found, appended to the answer.

*Example:* the data says `pct_above_avg: 0.0734`. "Up 7.3%" → 0.0734 × 100 =
7.34, within ±0.05 of 7.3 → passes. "Up 7.5%" → flagged. "Up 7%" → a small
whole number, not checked.

**What it cannot catch:** a real number used for the wrong thing ("jets
up 7.3%" when 7.3% was GDELT), a flipped sign, or a made-up figure that
happens to equal some data value after scaling. It catches invented and
mistyped numbers, nothing more.

---

## Not yet covered

Newer parts still to walk through: `pm_paper_trader.py` (PR #6), `explain.py`
and `ask.py` (Claude calls via `claude -p`), `brief.py`, `lens.py` and
`portfolio.py`, `stock_picks.py`, `filings.py`, `insiders.py`,
`alert_timing.py`, `deploy/` (cron, boot start, the dead-man's switch), and
the research studies in `research/`.
