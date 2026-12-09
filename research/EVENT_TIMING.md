# How early does the score fire? Lead over the Brent move

Generated 2026-12-04 13:52 UTC by `research/event_timing.py` (definitions in its docstring, fixed before the first run).

Score rebuilt hour by hour as scorer.py computes it live (pm-pctl-v1), using only data available at each hour. Brent move = first hourly close in D-3..D+3 at least 2% away from the close 24 h earlier. Lead = Brent move minus detector time: **positive = the detector fired first**. Resolution 1 hour (free Brent data is hourly for past events). Times UTC.

| Event | Day | Brent move (24h change) | Alert (≥98) | Lead | Elevated (≥90) | Lead | pm3_z ≥ 1.5 | Lead | Peak score in window |
|---|---|---|---|---|---|---|---|---|---|
| Iran missile attack on Israel | 2024-10-01 | Tue 01 Oct 2024 09:00 (-2.4%) | Sat 28 Sep 2024 02:00 | +4,740 min (Brent closed) | Sat 28 Sep 2024 01:00 | +4,800 min (already on at window start, Brent closed) | Sat 28 Sep 2024 01:00 | +4,800 min (already on at window start, Brent closed) | 100 (history 24 d) |
| Israel strikes Iran | 2024-10-26 | Wed 23 Oct 2024 01:00 (+2.3%) | — | never fired | — | never fired | — | never fired | 80 (history 49 d) |
| Israel strikes Iran | 2025-06-13 | Tue 10 Jun 2025 08:00 (+2.2%) | Wed 11 Jun 2025 22:00 | -2,280 min | Tue 10 Jun 2025 19:00 | -660 min | Tue 10 Jun 2025 23:00 | -900 min | 100 (history 213 d) |
| US strikes Fordow | 2025-06-22 | Thu 19 Jun 2025 15:00 (+4.2%) | — | never fired | Mon 23 Jun 2025 18:00 | -5,940 min | — | never fired | 91 (history 222 d) |
| Iran strikes Al Udeid | 2025-06-23 | Fri 20 Jun 2025 14:00 (-2.2%) | — | never fired | Mon 23 Jun 2025 18:00 | -4,560 min | — | never fired | 91 (history 223 d) |
| US and Israel strike Iran | 2026-02-28 | Thu 26 Feb 2026 13:00 (-2.3%) | — | never fired | Sat 28 Feb 2026 07:00 | -2,520 min (Brent closed) | Sat 28 Feb 2026 08:00 | -2,580 min (Brent closed) | 97 (history 473 d) |
| US forces enter Iran | 2026-04-09 | Tue 07 Apr 2026 08:00 (+3.3%) | — | never fired | Sun 12 Apr 2026 08:00 | -7,200 min (Brent closed) | Sun 12 Apr 2026 08:00 | -7,200 min (Brent closed) | 93 (history 511 d) |
| Iran closes its airspace | 2026-06-07 | Thu 04 Jun 2026 10:00 (-2.8%) | — | never fired | — | never fired | — | never fired | 85 (history 564 d) |

- **Alert (≥98):** fired with a Brent move in 2 of 8 events; median lead +1,230 min; ahead of Brent in 1 of 2.
- **Elevated (≥90):** fired with a Brent move in 6 of 8 events; median lead -3,540 min; ahead of Brent in 1 of 6.
- **pm3_z ≥ 1.5:** fired with a Brent move in 4 of 8 events; median lead -1,740 min; ahead of Brent in 1 of 4.

Caveats: 8 events. The 2024 events have only 30-55 days of score history behind them. Hourly data puts ±60 min on every lead. A lead while Brent is closed (weekends) could not be acted on in Brent until the reopen. The live alert also needs the PC to be awake.
