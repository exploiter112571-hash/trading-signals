# Signal validation results

Generated 2026-11-30 14:11 UTC by `research/validate_signal.py`.

GDELT history: 2018-01-01 to 2026-11-29, 3235 days with data, 20 missing at source. Trading days tested: 2205.

Only the GDELT and VIX components have multi-year history. Polymarket and jets (35 + 25 of the 100 points) cannot be tested this way yet. Signals use data available after day t's close; returns are measured from close(t+1). 5-day statistics use non-overlapping samples. |t| > 2 is roughly significant at 5%, before correcting for the number of tests in these tables (~60).


## GDELT Gulf-conflict z-score (30d)

| Target | Horizon (d) | n | Same-day IC (not tradeable) | Direction IC | t | Move-size IC | t |
|---|---|---|---|---|---|---|---|
| Brent | 1 | 2198 | 0.040 | 0.021 | 1.0 | -0.019 | -0.9 |
| Brent | 5 | 440 | 0.040 | 0.014 | 0.3 | -0.085 | -1.8 |
| XLE energy | 1 | 2193 | 0.043 | 0.025 | 1.2 | -0.042 | -1.9 |
| XLE energy | 5 | 440 | 0.043 | 0.051 | 1.1 | 0.033 | 0.7 |
| FRO tankers | 1 | 2193 | -0.001 | 0.014 | 0.6 | -0.026 | -1.2 |
| FRO tankers | 5 | 440 | -0.001 | -0.078 | -1.6 | -0.043 | -0.9 |
| JETS airlines | 1 | 2193 | -0.058 | -0.007 | -0.3 | -0.008 | -0.4 |
| JETS airlines | 5 | 440 | -0.058 | -0.029 | -0.6 | -0.056 | -1.2 |
| OVX oil volatility change | 1 | 2193 | — | -0.017 | -0.8 | — | — |
| OVX oil volatility change | 5 | 440 | — | -0.043 | -0.9 | — | — |

## GDELT component as scored live (0-20 pts)

| Target | Horizon (d) | n | Same-day IC (not tradeable) | Direction IC | t | Move-size IC | t |
|---|---|---|---|---|---|---|---|
| Brent | 1 | 2219 | 0.027 | -0.008 | -0.4 | -0.014 | -0.6 |
| Brent | 5 | 444 | 0.027 | 0.043 | 0.9 | -0.044 | -0.9 |
| XLE energy | 1 | 2214 | 0.016 | 0.006 | 0.3 | -0.046 | -2.2 |
| XLE energy | 5 | 444 | 0.016 | 0.063 | 1.3 | 0.004 | 0.1 |
| FRO tankers | 1 | 2214 | -0.005 | 0.010 | 0.5 | -0.020 | -0.9 |
| FRO tankers | 5 | 444 | -0.005 | -0.120 | -2.5 | -0.001 | -0.0 |
| JETS airlines | 1 | 2214 | -0.060 | -0.000 | -0.0 | 0.019 | 0.9 |
| JETS airlines | 5 | 444 | -0.060 | -0.034 | -0.7 | -0.035 | -0.7 |
| OVX oil volatility change | 1 | 2214 | — | -0.025 | -1.2 | — | — |
| OVX oil volatility change | 5 | 444 | — | -0.011 | -0.2 | — | — |

## VIX component alone (0-20 pts), for attribution

| Target | Horizon (d) | n | Same-day IC (not tradeable) | Direction IC | t | Move-size IC | t |
|---|---|---|---|---|---|---|---|
| Brent | 1 | 2235 | -0.010 | 0.027 | 1.3 | 0.239 | 11.6 |
| Brent | 5 | 448 | -0.010 | 0.053 | 1.1 | 0.215 | 4.7 |
| XLE energy | 1 | 2228 | -0.038 | 0.047 | 2.2 | 0.297 | 14.7 |
| XLE energy | 5 | 448 | -0.038 | 0.114 | 2.4 | 0.248 | 5.4 |
| FRO tankers | 1 | 2228 | -0.022 | 0.039 | 1.8 | 0.141 | 6.7 |
| FRO tankers | 5 | 448 | -0.022 | 0.055 | 1.2 | 0.157 | 3.4 |
| JETS airlines | 1 | 2228 | -0.098 | 0.033 | 1.5 | 0.279 | 13.7 |
| JETS airlines | 5 | 448 | -0.098 | 0.123 | 2.6 | 0.310 | 6.9 |
| OVX oil volatility change | 1 | 2228 | — | -0.069 | -3.3 | — | — |
| OVX oil volatility change | 5 | 448 | — | -0.099 | -2.1 | — | — |

## GDELT + VIX components (0-40 pts)

| Target | Horizon (d) | n | Same-day IC (not tradeable) | Direction IC | t | Move-size IC | t |
|---|---|---|---|---|---|---|---|
| Brent | 1 | 2217 | 0.017 | 0.020 | 0.9 | 0.212 | 10.2 |
| Brent | 5 | 444 | 0.017 | 0.065 | 1.4 | 0.169 | 3.6 |
| XLE energy | 1 | 2212 | -0.015 | 0.034 | 1.6 | 0.237 | 11.5 |
| XLE energy | 5 | 444 | -0.015 | 0.133 | 2.8 | 0.212 | 4.6 |
| FRO tankers | 1 | 2212 | -0.007 | 0.042 | 2.0 | 0.120 | 5.7 |
| FRO tankers | 5 | 444 | -0.007 | 0.033 | 0.7 | 0.117 | 2.5 |
| JETS airlines | 1 | 2212 | -0.122 | 0.032 | 1.5 | 0.248 | 12.0 |
| JETS airlines | 5 | 444 | -0.122 | 0.104 | 2.2 | 0.246 | 5.3 |
| OVX oil volatility change | 1 | 2212 | — | -0.066 | -3.1 | — | — |
| OVX oil volatility change | 5 | 444 | — | -0.070 | -1.5 | — | — |

## Spike days (GDELT z ≥ 2.0)

104 spike days out of 2205.

| Target | 5d fwd return, spike days | 5d fwd return, all days | 5d abs move, spike | 5d abs move, all |
|---|---|---|---|---|
| Brent | +0.85% | +0.25% | 3.85% | 4.09% |
| XLE energy | +0.58% | +0.28% | 2.98% | 3.09% |
| FRO tankers | +1.05% | +0.92% | 5.19% | 5.74% |
| JETS airlines | +0.04% | +0.10% | 2.95% | 3.59% |
| OVX change (pts) | +0.55 | +0.06 | | |

## Event study: did it warn before the event?

GDELT z-score on calendar days around each event (day 0 = event date), and Brent's return over the 5 trading days from the first close after day 0. A useful early warning would show z ≥ 2 on day −2 or −1.

| Event | Date | z(−3) | z(−2) | z(−1) | z(0) | z(+1) | Brent 5d after |
|---|---|---|---|---|---|---|---|
| Fujairah tanker sabotage | 2019-05-12 | 0.8 | 0.2 | 1.6 | 2.4 | 4.5 | 2.5% |
| Gulf of Oman tanker attacks | 2019-06-13 | -0.9 | -0.7 | -0.2 | 2.2 | 2.6 | 5.1% |
| Iran downs US drone | 2019-06-20 | 1.4 | 0.8 | 0.1 | 3.8 | 4.5 | 2.1% |
| Stena Impero seized | 2019-07-19 | -0.7 | -0.6 | -0.2 | 0.4 | 1.2 | 0.7% |
| Abqaiq-Khurais attack | 2019-09-14 | 0.9 | 0.3 | -0.4 | 5.6 | 5.6 | -6.2% |
| Soleimani killed | 2020-01-03 | 2.8 | 5.7 | 1.5 | 12.0 | 5.3 | -6.8% |
| Iran strikes Al Asad | 2020-01-08 | 3.9 | 1.8 | 1.4 | 3.0 | 1.6 | -1.1% |
| Mercer Street attack | 2021-07-29 | 0.8 | 0.8 | -0.5 | -0.4 | 2.1 | -7.4% |
| Houthi strike on Abu Dhabi | 2022-01-17 | -1.2 | -1.5 | -0.7 | 1.5 | 0.0 | 0.8% |
| Advantage Sweet seized | 2023-04-27 | -0.6 | -0.3 | 2.6 | 0.5 | -0.5 | -5.3% |
| MSC Aries seized; Iran strikes Israel | 2024-04-13 | 0.5 | 1.3 | 1.7 | 5.7 | 12.2 | -3.4% |
| Iran missile attack on Israel | 2024-10-01 | 8.3 | 4.2 | 1.6 | 6.8 | 6.5 | 3.6% |
| Israel strikes Iran | 2024-10-26 | -0.8 | -0.9 | -0.8 | 2.7 | 1.2 | 5.1% |
| Israel strikes Iran | 2025-06-13 | -0.2 | 0.3 | 5.9 | 37.6 | — | -8.3% |
| US strikes Fordow | 2025-06-22 | — | — | — | — | — | -5.4% |
| Iran strikes Al Udeid | 2025-06-23 | — | — | — | — | — | -0.0% |

Early warning (z ≥ 2.0 on day −3 to −1): **5 of 16 events**.

