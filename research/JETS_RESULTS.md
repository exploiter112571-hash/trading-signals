# Gulf air activity around escalation events

Generated 2026-12-03 10:13 UTC by `research/jets_event_study.py` from 151 archive days (adsb.lol, heatmap snapshots; GULF_BBOX 22–30°N, 48–58°E).

z = (day − mean of days −14..−4) / std of those days, per event. Day 0 = event date (UTC). Early warning = z ≥ 2.0 on a day from −3 to −1.


## Military aircraft present (avg per half hour)

| Event | Date | Baseline mean | z(-3) | z(-2) | z(-1) | z(+0) | z(+1) | z(+2) | z(+3) |
|---|---|---|---|---|---|---|---|---|---|
| Advantage Sweet seized | 2023-04-27 | not enough baseline days (11) | | | | | | | |
| MSC Aries seized; Iran strikes Israel | 2024-04-13 | 0.1 | +2.4 | +0.6 | +0.6 | -1.0 | +0.8 | +0.6 | +0.6 |
| Iran missile attack on Israel | 2024-10-01 | 0.1 | -0.5 | -0.5 | -0.3 | -0.7 | +0.4 | +0.4 | -0.5 |
| Israel strikes Iran | 2024-10-26 | 1.6 | +1.2 | +0.9 | +0.1 | -1.2 | -1.0 | -0.9 | — |
| Israel strikes Iran | 2025-06-13 | 1.7 | +1.9 | — | +1.5 | +1.1 | -1.1 | -1.3 | +1.2 |
| US strikes Fordow | 2025-06-22 | 2.2 | +1.4 | +0.3 | -1.2 | -1.2 | +0.6 | +1.2 | +1.5 |
| US and Israel strike Iran | 2026-02-28 | 2.7 | +1.3 | +0.3 | -1.0 | -2.4 | -2.1 | -2.2 | -2.2 |
| US forces enter Iran | 2026-04-09 | 0.4 | +11.0 | +0.5 | +1.6 | +8.0 | -1.5 | -2.6 | +6.7 |
| Iran closes its airspace | 2026-06-07 | 0.9 | +3.2 | -0.0 | -0.4 | -0.4 | +1.2 | +1.6 | +0.6 |

Early warning on **3 of 8 events** (38%); false-alarm rate on baseline 3-day stretches **11%** (8/71).


## Distinct military aircraft per day

| Event | Date | Baseline mean | z(-3) | z(-2) | z(-1) | z(+0) | z(+1) | z(+2) | z(+3) |
|---|---|---|---|---|---|---|---|---|---|
| Advantage Sweet seized | 2023-04-27 | not enough baseline days (11) | | | | | | | |
| MSC Aries seized; Iran strikes Israel | 2024-04-13 | 2.3 | +2.3 | +0.3 | +0.3 | -0.9 | +0.3 | +0.7 | +0.7 |
| Iran missile attack on Israel | 2024-10-01 | 4.4 | -0.2 | -0.6 | -0.2 | -1.1 | +0.8 | +0.3 | -0.2 |
| Israel strikes Iran | 2024-10-26 | 22.5 | +1.2 | +0.8 | +0.6 | -1.0 | -0.6 | -0.6 | — |
| Israel strikes Iran | 2025-06-13 | 26.2 | +0.9 | — | +1.0 | +0.6 | -0.8 | -1.0 | +0.4 |
| US strikes Fordow | 2025-06-22 | 27.6 | +1.1 | +0.7 | -1.0 | -1.3 | +0.4 | +0.6 | +2.2 |
| US and Israel strike Iran | 2026-02-28 | 35.1 | +0.4 | +0.3 | -1.0 | -2.6 | -2.3 | -2.3 | -2.0 |
| US forces enter Iran | 2026-04-09 | 9.3 | +4.7 | +2.0 | +2.0 | +3.7 | -0.8 | -2.1 | +3.0 |
| Iran closes its airspace | 2026-06-07 | 15.4 | +2.7 | +0.1 | -0.4 | -0.6 | +1.8 | +1.8 | +0.7 |

Early warning on **3 of 8 events** (38%); false-alarm rate on baseline 3-day stretches **14%** (10/71).


## All aircraft present (avg per half hour)

| Event | Date | Baseline mean | z(-3) | z(-2) | z(-1) | z(+0) | z(+1) | z(+2) | z(+3) |
|---|---|---|---|---|---|---|---|---|---|
| Advantage Sweet seized | 2023-04-27 | not enough baseline days (11) | | | | | | | |
| MSC Aries seized; Iran strikes Israel | 2024-04-13 | 13.5 | +0.9 | +0.9 | +1.0 | +1.0 | +0.8 | +0.6 | +0.2 |
| Iran missile attack on Israel | 2024-10-01 | 17.0 | -0.6 | +5.0 | +4.7 | +1.7 | +1.9 | +1.0 | -0.4 |
| Israel strikes Iran | 2024-10-26 | 103.6 | +0.4 | +0.5 | +0.5 | +0.2 | +0.4 | +0.4 | — |
| Israel strikes Iran | 2025-06-13 | 142.9 | -1.0 | — | -1.1 | -3.5 | -5.6 | -5.4 | -3.1 |
| US strikes Fordow | 2025-06-22 | 131.3 | -1.0 | -1.5 | -2.6 | -2.0 | -3.6 | -3.3 | -0.1 |
| US and Israel strike Iran | 2026-02-28 | 213.3 | -0.6 | -0.5 | -0.8 | -14.7 | -24.9 | -23.8 | -25.1 |
| US forces enter Iran | 2026-04-09 | 53.7 | +1.2 | -0.5 | -0.5 | +1.3 | +0.1 | -0.1 | +2.3 |
| Iran closes its airspace | 2026-06-07 | 36.3 | +2.9 | +1.4 | +0.8 | +0.1 | +0.8 | +1.0 | +0.4 |

Early warning on **2 of 8 events** (25%); false-alarm rate on baseline 3-day stretches **3%** (2/71).


## Summary

| Metric | Early warnings | Hit rate | False-alarm rate |
|---|---|---|---|
| Military aircraft present (avg per half hour) | 3/8 | 38% | 11% |
| Distinct military aircraft per day | 3/8 | 38% | 14% |
| All aircraft present (avg per half hour) | 2/8 | 25% | 3% |
