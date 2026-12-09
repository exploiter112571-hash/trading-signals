# Cross-theme test of the pm3-v1 method

Generated 2026-12-04 12:58 UTC by `research/cross_theme.py`. Pre-registration: `research/themes.py` at commit e3e590c 2026-12-04T20:57:54+08:00.

Method unchanged from pm3-v1: pm3_z >= 1.5, hold 5 trading days, 5 bp a side, no tuning per theme. Gulf row is for reference only: the method was tuned there and it does not count toward the verdict.

| Theme | Trade | Role | Trades | Avg net | Hit rate | Total | Random-entry avg | p (random ≥ avg) | Signal period |
|---|---|---|---|---|---|---|---|---|---|
| gulf (reference) | long BNO | reference | 14 | 4.54% | 79% | 63.6% | 0.74% | 0.009 | 2024-09-01 to 2026-12-03 |
| gulf (reference) | long XLE | reference | 14 | 1.98% | 71% | 27.8% | 0.36% | 0.032 | 2024-09-01 to 2026-12-03 |
| russia_ukraine | short EZU | primary | 17 | -0.06% | 53% | -1.0% | -0.46% | 0.247 | 2024-12-03 to 2026-12-02 |
| russia_ukraine | long WEAT | secondary | 17 | 0.22% | 53% | 3.7% | -0.17% | 0.296 | 2024-12-03 to 2026-12-02 |
| russia_ukraine | long ITA | secondary | 17 | 0.63% | 59% | 10.7% | 0.33% | 0.341 | 2024-12-03 to 2026-12-02 |
| china_taiwan | short FXI | primary | 14 | -0.39% | 21% | -5.4% | -0.04% | 0.660 | 2025-02-24 to 2026-12-02 |
| china_taiwan | short EWT | secondary | 14 | 0.96% | 57% | 13.5% | -0.92% | 0.075 | 2025-02-24 to 2026-12-02 |
| fed | long TLT | primary | 26 | -0.29% | 50% | -7.4% | -0.16% | 0.624 | 2023-03-31 to 2026-12-02 |
| fed | long IWM | secondary | 26 | 0.44% | 54% | 11.4% | 0.21% | 0.319 | 2023-03-31 to 2026-12-02 |

**Pooled primary trades (excluding Gulf):** 57 trades, avg net -0.24% vs random entry -0.23%, p = 0.521. Themes beating their own random entry: 1 of 3.

**Verdict (rules fixed in themes.py): does not generalise.**

Caveats: themes can share risk-off days, so they are not fully independent; p-values come from random-entry bootstraps on the same assets and periods.
