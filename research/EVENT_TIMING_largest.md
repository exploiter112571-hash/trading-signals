# How early does the score fire? Follow-up: Brent move = largest

Generated 2026-12-04 14:02 UTC by `research/event_timing.py` Follow-up definition chosen AFTER seeing the first results (EVENT_TIMING.md) and fixed before this run; see the docstring.

Score rebuilt hour by hour as scorer.py computes it live (pm-pctl-v1), using only data available at each hour. Brent move = the hourly close in D-3..D+3 with the largest change from the close 24 h earlier. Lead = Brent move minus detector time: **positive = the detector fired first**. Resolution 1 hour (free Brent data is hourly for past events). Times UTC.

| Event | Day | Brent move (24h change) | Alert (≥98) | Lead | Elevated (≥90) | Lead | pm3_z ≥ 1.5 | Lead | Peak score in window |
|---|---|---|---|---|---|---|---|---|---|
| Iran missile attack on Israel | 2024-10-01 | Wed 02 Oct 2024 09:00 (+7.0%) | Sat 28 Sep 2024 02:00 | +6,180 min (Brent closed) | Sat 28 Sep 2024 01:00 | +6,240 min (already on at window start, Brent closed) | Sat 28 Sep 2024 01:00 | +6,240 min (already on at window start, Brent closed) | 100 (history 24 d) |
| Israel strikes Iran | 2024-10-26 | Mon 28 Oct 2024 13:00 (-5.9%) | — | never fired | — | never fired | — | never fired | 80 (history 49 d) |
| Israel strikes Iran | 2025-06-13 | Fri 13 Jun 2025 11:00 (+9.0%) | Wed 11 Jun 2025 22:00 | +2,220 min | Tue 10 Jun 2025 19:00 | +3,840 min | Tue 10 Jun 2025 23:00 | +3,600 min | 100 (history 213 d) |
| US strikes Fordow | 2025-06-22 | Tue 24 Jun 2025 00:00 (-13.1%) | — | never fired | Mon 23 Jun 2025 18:00 | +360 min | — | never fired | 91 (history 222 d) |
| Iran strikes Al Udeid | 2025-06-23 | Tue 24 Jun 2025 00:00 (-13.1%) | — | never fired | Mon 23 Jun 2025 18:00 | +360 min | — | never fired | 91 (history 223 d) |
| US and Israel strike Iran | 2026-02-28 | Mon 02 Mar 2026 08:00 (+9.5%) | — | never fired | Sat 28 Feb 2026 07:00 | +2,940 min (Brent closed) | Sat 28 Feb 2026 08:00 | +2,880 min (Brent closed) | 97 (history 473 d) |
| US forces enter Iran | 2026-04-09 | Wed 08 Apr 2026 13:00 (-17.6%) | — | never fired | Sun 12 Apr 2026 08:00 | -5,460 min (Brent closed) | Sun 12 Apr 2026 08:00 | -5,460 min (Brent closed) | 93 (history 511 d) |
| Iran closes its airspace | 2026-06-07 | Tue 09 Jun 2026 09:00 (-5.0%) | — | never fired | — | never fired | — | never fired | 85 (history 564 d) |

- **Alert (≥98):** fired with a Brent move in 2 of 8 events; median lead +4,200 min; ahead of Brent in 2 of 2.
- **Elevated (≥90):** fired with a Brent move in 6 of 8 events; median lead +1,650 min; ahead of Brent in 5 of 6.
- **pm3_z ≥ 1.5:** fired with a Brent move in 4 of 8 events; median lead +3,240 min; ahead of Brent in 3 of 4.

Caveats: 8 events. The 2024 events have only 30-55 days of score history behind them. Hourly data puts ±60 min on every lead. A lead while Brent is closed (weekends) could not be acted on in Brent until the reopen. The live alert also needs the PC to be awake.
