# Findings: does the score predict markets? (2026-11-30)

Numbers: `VALIDATION_RESULTS.md` (regenerate with `python3 research/validate_signal.py`).
Data: GDELT 1.0 daily, 2018-01-01 to 2026-11-29 (3,235 days, 20 missing at source,
mostly 2025-06-14..07-01, the Israel-Iran war); ~2,200 trading days.

## Conclusions

1. **The GDELT component has no forecasting power.** Its rank correlation with
   next-day and next-week returns, and with the size of the move, is close to
   zero for Brent, XLE, FRO, JETS and OVX (|IC| < 0.06 for nearly every test).
   The one |t| > 2 result (FRO, 5d, t = −2.5) is what ~60 tests produce by chance.

2. **It is a good event detector, not a predictor.** It spiked (z ≥ 2) on the
   day of, or the day after, 12 of 13 testable events. Before the event (days
   −3 to −1) it spiked for 5 of 16, against ~2 expected by chance. Most of those
   were escalations already under way (Soleimani after the embassy attack;
   October 2024 after Nasrallah's killing), not surprise attacks.

3. **Everything predictive in the score comes from VIX.** GDELT+VIX predicts
   the size of future moves strongly (IC 0.12-0.25, t up to 12), but VIX alone
   does as well or better. That is volatility clustering: well known, and VIX
   is free to anyone. It is not an edge a customer would pay for.

4. **Spike days don't move markets in a usable way.** Five days after GDELT
   spikes, Brent averaged +0.85% vs +0.25% on all days, and moves were *not*
   larger (3.85% vs 4.09% absolute). Brent's direction after the 16 events
   was split roughly half up, half down.

## What this means for selling it

The parts of the score that can be tested over years do not show an edge. The
Polymarket-delta and jets components (60 of 100 points) can't be tested yet
because they have only weeks of history; they are the remaining hope for an
edge. Next steps to test them:

- **Polymarket:** pull price history for long-running Iran/Hormuz/oil markets
  from Polymarket's CLOB `prices-history` endpoint (2020+) and rerun this test.
- **Jets:** adsb.lol publishes daily global history archives; count Gulf
  military aircraft per day for past events.
- **GDELT gap:** fill 2025-06-14..07-01 from GDELT 2.0 15-minute files.

Until one of those shows a forecasting edge after costs, the honest product
is a **real-time Gulf risk monitor / event detector** (dashboard + alerts),
not a trading signal.

## Update 2026-12-01: the Polymarket component

Tested in `pm_signal.py` (`PM_SIGNAL_RESULTS.md`): 2,250 Gulf/Iran markets
since 2024, 1,044 signed by direction (576 escalation, 468 de-escalation).

- The 1-day signed index (`pm_z`) does not forecast reliably.
- The 3-day index (`pm3_z`) does, modestly: long Brent (BNO) for 5 days after
  pm3_z ≥ 1.5 averaged +4.7% net per trade out-of-sample (6 of 7 winners) vs
  +1.4% for random entry; XLE and FRO were similar. Every nearby setting was
  positive out-of-sample. p ≈ 0.06–0.11 vs random entry, so it is promising,
  not proven, and gains come mainly from catching a few big escalations.
- The rule is frozen as **pm3-v1** (`docs/SIGNAL_RULE.md`) and run forward
  daily by `pm_daily_signal.py`, building a dated out-of-sample record.
