# Polymarket escalation signal: results

Generated 2026-12-01 09:50 UTC by `research/pm_signal.py`.

Markets (direction: count, with history): -1: 468 (454), +0: 1206 (270), +1: 576 (572)

Index days with ≥3 active markets: 806, 2024-01-30 to 2026-11-28; usable z-score days: 740 (median 21 active markets/day).

## 1. Information coefficients (signal on day t vs returns from close t+1)

5-day rows use non-overlapping samples.

| Signal | Target | h | n | Direction IC | t | Move-size IC | t |
|---|---|---|---|---|---|---|---|
| pm_z | BZ=F | 1 | 514 | 0.040 | 0.9 | 0.011 | 0.2 |
| pm_z | BZ=F | 5 | 102 | -0.012 | -0.1 | 0.021 | 0.2 |
| pm_z | XLE | 1 | 511 | -0.002 | -0.0 | 0.001 | 0.0 |
| pm_z | XLE | 5 | 102 | -0.003 | -0.0 | -0.105 | -1.1 |
| pm_z | FRO | 1 | 511 | 0.026 | 0.6 | -0.036 | -0.8 |
| pm_z | FRO | 5 | 102 | 0.092 | 0.9 | 0.267 | 2.8 |
| pm_z | JETS | 1 | 511 | -0.065 | -1.5 | 0.003 | 0.1 |
| pm_z | JETS | 5 | 102 | -0.060 | -0.6 | -0.116 | -1.2 |
| pm3_z | BZ=F | 1 | 512 | 0.034 | 0.8 | 0.009 | 0.2 |
| pm3_z | BZ=F | 5 | 102 | 0.151 | 1.5 | 0.002 | 0.0 |
| pm3_z | XLE | 1 | 509 | 0.016 | 0.4 | -0.041 | -0.9 |
| pm3_z | XLE | 5 | 102 | 0.092 | 0.9 | 0.040 | 0.4 |
| pm3_z | FRO | 1 | 509 | 0.114 | 2.6 | -0.034 | -0.8 |
| pm3_z | FRO | 5 | 102 | 0.169 | 1.7 | 0.094 | 0.9 |
| pm3_z | JETS | 1 | 509 | -0.015 | -0.3 | -0.001 | -0.0 |
| pm3_z | JETS | 5 | 102 | -0.073 | -0.7 | -0.050 | -0.5 |

## 2. Strategy backtest (costs 5 bp per side)

In-sample 2024-09-03 to 2025-11-12 (used to pick threshold and hold); out-of-sample 2025-11-12 to 2026-11-27 (untouched until the end).

| Trade | Signal | Best in-sample (z ≥, hold d) | IS trades | IS avg net | OOS trades | OOS avg net | OOS hit rate | OOS total | Random-entry avg (OOS) | p (random ≥ OOS) |
|---|---|---|---|---|---|---|---|---|---|---|
| long BNO | pm_z | 2.0, 5d | 6 | +4.41% | 6 | 2.51% | 67% | 15.1% | 1.55% | 0.364 |
| long BNO | pm3_z | 1.5, 5d | 7 | +4.40% | 7 | 4.69% | 86% | 32.8% | 1.43% | 0.112 |
| long XLE | pm_z | 2.0, 5d | 6 | +1.40% | 6 | -0.14% | 33% | -0.9% | 0.61% | 0.704 |
| long XLE | pm3_z | 1.5, 5d | 7 | +1.71% | 7 | 2.26% | 86% | 15.8% | 0.58% | 0.089 |
| long FRO | pm_z | 2.0, 3d | 6 | +3.13% | 6 | -4.98% | 17% | -29.9% | 0.90% | 0.993 |
| long FRO | pm3_z | 2.5, 1d | 5 | +2.89% | 4 | 2.52% | 75% | 10.1% | 0.26% | 0.055 |
| short JETS | pm_z | 2.0, 1d | 8 | +0.68% | 7 | 0.16% | 29% | 1.1% | -0.20% | 0.326 |
| short JETS | pm3_z | 2.5, 1d | 5 | +2.05% | 4 | -0.29% | 50% | -1.2% | -0.19% | 0.545 |

Buy-and-hold over the out-of-sample window: BNO +107.2%, XLE +41.8%, FRO +123.6%, JETS +12.2%.

8 strategy rows are tested, so one p < 0.05 is roughly what chance alone produces; look for several, consistent across instruments.

**Out-of-sample passes (avg net > 0, ≥5 trades, p < 0.05):** none

