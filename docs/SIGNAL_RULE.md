# Frozen signal rule: pm3-v1

**Frozen 2026-12-01.** Every signal logged from this date on is out-of-sample.
The git commit that adds this file is the timestamp; `pm_daily_signal.py` logs
each day's value to `signals.db` table `pm_signal`, first computation only,
never overwritten. Changing anything below starts a new rule version and a
new forward record. Earlier versions' records are kept, not edited.

## Rule

1. **Universe.** Polymarket markets found by `research/backfill_polymarket_history.py`
   (Gulf/Iran keywords, ≥ $50k volume, YES/NO), each signed +1 if YES means
   escalation and −1 if YES means de-escalation; unclear, multi-option,
   leadership and price markets are excluded (`classify()`).
2. **Index.** Each day, using CLOB daily prices stamped 00:00 UTC: the
   √volume-weighted average 1-day change in YES price × direction over markets
   with both prices in [0.02, 0.98] and more than 2 days before their end
   date; at least 3 active markets (`research/pm_signal.py: build_index`).
   The 00:00 UTC point on date D is the signal for US trading day D−1.
   When the CLOB daily series skips a day (3.6% of steps historically), the
   live job rebuilds that open market's 00:00 price from the hourly series:
   the newest point from 3 h before midnight to 15 min after
   (`pm_daily_signal.py: fill_daily_gaps_from_hourly`). The backtest had
   no such fill and simply skipped those days.
3. **Signal.** `pm3_z`: the 3-day sum of the index, z-scored against the
   prior 60 days.
4. **Trade.** If `pm3_z ≥ 1.5`: long BNO and long XLE at the next US close,
   exit after 5 trading days. No new entry while a position is open.

## Evidence at freezing (backtest, not a track record)

From `research/PM_SIGNAL_RESULTS.md` (2024-09 to 2026-11, 1,044 markets),
costs 5 bp per side. Parameters were picked on the first half and checked on
the second:

| | In-sample (2024-09 – 2025-11) | Out-of-sample (2025-11 – 2026-11) |
|---|---|---|
| Long BNO, trades | 7, avg +4.4% net | 7, avg +4.7% net, 6 of 7 positive |
| Random-entry avg, same hold | — | +1.4% |
| Long XLE | 7, avg +1.7% | 7, avg +2.3%, 6 of 7 positive |

Nearby settings (z ≥ 1.0–2.5, holds 3–10 days) were also positive out of
sample. Limits: ~15 trades a year, so p ≈ 0.09–0.11 against random entry,
not significant; gains are concentrated in a few large escalations (entries
on 2024-09-30, 2025-06-12 and 2026-03-05); the out-of-sample year was a strong
oil rally (BNO +105%). The forward record is what will settle it.

## Evaluating the forward record

For every fired signal: BNO and XLE return from the close after the signal
day to 5 trading days later, minus 10 bp round trip, compared with the
random-entry average over the same period. Report all fired signals: none
may be dropped.

`python3 track_record.py` does this and adds record coverage (days logged on
time, late, or missing). It writes `track_record.md`, which stays local and
untracked like `signals.db`. Its trade logic is tested in `tests/`.

## Paper trading (not part of the rule)

From signal day 2026-12-04, `pm_paper_trader.py` trades each fired signal on
the IBKR **paper** account, so the record also has broker fills and costs:
market-on-close BUY of BNO and XLE (about $10,000 each, whole shares) on the
entry session, with a GTC stop 12% below the price when the order goes in
attached as a child order. On the 5th session after entry it cancels the stop
and sells the same shares market-on-close. Legs are logged in `signals.db`
table `pm_paper_trades` (local, like `pm_signal`), including skipped and
missed ones; `track_record.py` lists them under "Paper account fills".

The stop is the one departure from the rule. It is a catastrophe stop: from
2024-09 to 2026-12, 12% below the entry close was touched within 5 sessions
in about 5% of BNO holds and 1% of XLE holds (a 5% stop would have been hit
in 24% of BNO holds and changed the trade). If the PC or Gateway is off
through the entry close, the leg is logged as missed, not entered late; a
missed exit goes in at the next close and is flagged late. The rule's
returns stay the record; the paper fills show it can be traded.

**When the PC is usually on (evenings in Singapore, US pre-market).** An MOC
order placed in pre-market fills at that day's close, so the entry and the
exit go in during the evening and fill at 05:00 Singapore time while the PC
is off. A restarted Gateway reports no executions from earlier days, so the
next run infers what happened from what survives a restart, cross-checked:
an entry filled if its stop (a child order, cancelled by IBKR with an
unfilled entry) is still live and the shares are held, priced at the official
close; a stop was hit if it is gone and so are the shares, priced at the stop
price (a gap through the stop would fill lower); an exit filled if the order
and the shares are gone, priced at the official close. Inferred fills are
flagged in `pm_paper_trades.inferred` and have no commission. Selling the
same symbols by hand would confuse the share checks.

**Second paper account in the cloud (Alpaca).** The same code also trades an
Alpaca *paper* account from the private cloud runner, so a fire is traded
even when the PC stays off (`AlpacaBroker`; free, email only, no card).
Differences: the run happens once a day around 00:35 UTC (evening in New
York), and MOC orders placed after 19:00 ET join the next session's closing
auction, so entries and exits go in the evening before. Alpaca cannot attach
a stop to an MOC order, so the stop goes in on the run after the fill; stops
only trigger in regular hours, so it covers the position from the next
open. Fills come from Alpaca's own order history, so nothing is inferred,
and there are no commissions. Its ledger is `record/paper_alpaca.csv` in
the private repo; `cloud_sync.py` mirrors it into `pm_paper_trades_alpaca`.

## Where it runs

From 2026-12-08 the rule runs in two places, from the same code:

- **Cloud runner (canonical when the laptop is off).** A private GitHub repo
  runs `pm_daily_signal.py` on GitHub Actions once per UTC day (slots 00:35,
  02:35, 05:35 and 11:35 UTC; the first that works does the run, the rest exit at
  once). The pipeline code is pinned to a commit, the record is
  `record/pm_signal.csv` with one commit per day, and rows are never changed.
  `research.db` lives in the Actions cache, with a seed copy for when the
  cache is evicted. Private, so the record is still not published.
- **The laptop**, as before, when it is awake. `cloud_sync.py` (hourly, just
  before `pm_daily_signal.py`) imports every day the laptop has no row for,
  keeping the cloud's `computed_at`, and notes it in `pm_signal_origin`. A
  row the laptop already has is never replaced. If the two copies disagree on
  whether the rule fired, it sends a Telegram message.

Tested 2026-12-07: from the same inputs, the cloud runner reproduced the
laptop's pm3_z for 2026-12-04 to 12-06 to 4 decimal places.
