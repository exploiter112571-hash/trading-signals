# Going live with pm3-v1: the decision rule

**Written 2026-12-09, before the forward record had a single fire.** The git
commit that adds this file is its timestamp. It fixes in advance what the
forward record must show before any real money trades pm3-v1, so a few lucky
trades cannot be read as proof after the fact. Changing the criteria later
counts as a new test, and its clock starts at that change.

## Why the bar is where it is

The evidence at freezing (docs/SIGNAL_RULE.md) is 7 out-of-sample trades in a
year when Brent roughly doubled. Long BNO averaged +4.7% net against +1.4%
for random entry, but p = 0.11, and no row of the backtest passed. The same
rule on three other themes did not generalise (research/CROSS_THEME_RESULTS.md,
pooled p 0.52). So today there is no shown edge, only a candidate.

## 1. Evidence gate (all must hold)

`go_live_check.py` scores the record against every gate below and writes
`go_live.md` (local, not published). Cron runs it weekly and sends a
Telegram line with counts only.

**When:** evaluate once, when the forward record (pm_signal, from 2026-12-01)
has **25 traded signals**, or on **2028-12-31**, whichever is first. A
traded signal is a fire that is not skipped by the one-position rule. Looks
before then are for information only and cannot start live trading early.

Each trade's return is the rule's own: long BNO and XLE, equal weight, at the
next US close, held 5 sessions, 5 bp per side (track_record.py).

1. **Average net return per trade > 0.**
2. **It beats random entry:** p < 0.05 against random-entry trades with the
   same hold over the same period (method as `research/pm_signal.py`,
   `random_baseline`).
3. **It does not rest on one trade:** the average is still > 0 with the best
   single trade removed.
4. **Not just the oil trend:** average net return beats the average 5-day
   return of an equal-weight BNO/XLE hold over the same period.

If the gate fails, pm3-v1 does not go live. A new or re-tuned rule gets a new
version and a new forward record from zero.

## 2. Execution gate (all must hold)

5. **Paper fills match the rule:** over the paper trades, the average gap
   between the paper fill return and the rule's return is within 0.3% per
   trade, after commissions.
6. **Fires are actually traded:** at least 90% of traded signals have paper
   entries (not `missed`) on the cloud Alpaca account, which does not need
   the PC.
7. **No unexplained errors:** no `error` row in pm_paper_trades that was not
   understood and fixed, and no position-mismatch alert left unexplained.
8. **The controls have been seen working:** the kill switch was switched on
   and off once on paper (`--halt` / `--resume`), and a test trade
   (`deploy/paper_test.sh`) went through entry, stop and exit.

## 3. Risk limits (already enforced on paper)

`pm_paper_trader.py` checks these before every entry. Exits are never
blocked, because they reduce risk.

| Limit | Default | Setting |
|---|---|---|
| Kill switch | off | `pm_paper_trader.py --halt why` / `--resume`; `PM_TRADING_HALTED=1` in the cloud |
| Realised loss limit (halts new entries) | 15% of capital: 3,000 USD on 2 × 10,000 | `PM_LOSS_LIMIT` |
| Largest leg | 105% of the leg size | `PM_MAX_LEG_NOTIONAL` |
| Gross exposure | 110% of both legs | `PM_MAX_GROSS` |
| Catastrophe stop | 12% below entry, GTC | `STOP_PCT` |
| Duplicate orders | never a second entry or exit for the same leg | always on |
| Position check | every held leg's shares must be in the account; alert once a day if not | always on |
| Gateway down while needed | alert after 45 min | always on |

## 4. If both gates pass

- Live orders run from the cloud runner (Alpaca), not from the PC.
- Start small: at most 25% of the paper size for the first 10 live trades,
  with the same limits scaled to that size. The amount is the owner's call.
- Keep the paper accounts running next to live, so the two can be compared.
- Live trading stops (kill switch) at the first of: the loss limit, a
  position mismatch, or any live fill more than 1% away from the rule's
  price.

## Not covered here

The stock screen (LONG-WATCH / HEDGE-WATCH / AVOID) stays personal. Offering
per-ticker calls to other people is regulated investment advice.
