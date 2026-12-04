#!/usr/bin/env python3
"""Does Gulf air activity (military and all aircraft) change BEFORE
escalation events? Event study over adsb_gulf_daily (backfill_adsb_gulf.py).

For each event, each day's value is turned into a z-score against that
event's own baseline (days -14..-4), so differences between years (adsb.lol
coverage grew a lot since 2023) cancel out. Reported per event for days
-3..+3, then:

  lead-up hit rate  = share of events with z >= Z_ALERT on any of days -3..-1
  false-alarm rate  = share of 3-day baseline stretches with z >= Z_ALERT
                      on any day, each baseline day z-scored leave-one-out
                      against the other baseline days

A useful early-warning signal needs the hit rate clearly above the
false-alarm rate. Writes research/JETS_RESULTS.md.
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_adsb_gulf import EVENTS  # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
OUT = HERE / "JETS_RESULTS.md"
BASELINE = range(-14, -3)
LEAD = (-3, -2, -1)
SHOW = range(-3, 4)
Z_ALERT = 2.0
METRICS = [("mil_avg_halfhour", "Military aircraft present (avg per half hour)"),
           ("mil_distinct", "Distinct military aircraft per day"),
           ("all_avg_halfhour", "All aircraft present (avg per half hour)")]


def fmt(x):
    return "—" if x is None or not np.isfinite(x) else f"{x:+.1f}"


def main():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    df = pd.read_sql("SELECT * FROM adsb_gulf_daily WHERE heatmaps >= 40", conn, index_col="day",
                     parse_dates=["day"])
    conn.close()
    L = []
    say = L.append
    say("# Gulf air activity around escalation events\n")
    say(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/jets_event_study.py` from "
        f"{len(df)} archive days (adsb.lol, heatmap snapshots; GULF_BBOX 22–30°N, 48–58°E).\n")
    say("z = (day − mean of days −14..−4) / std of those days, per event. Day 0 = event date (UTC). "
        f"Early warning = z ≥ {Z_ALERT} on a day from −3 to −1.\n")

    summary = []
    for col, label in METRICS:
        say(f"\n## {label}\n")
        say("| Event | Date | Baseline mean | " + " | ".join(f"z({k:+d})" for k in SHOW) + " |")
        say("|---|---|---|" + "---|" * len(SHOW))
        hits = tested = 0
        fa_hits = fa_tested = 0
        for d, name in EVENTS:
            day0 = pd.Timestamp(d)
            base = df[col].reindex([day0 + pd.Timedelta(days=k) for k in BASELINE]).dropna()
            if len(base) < 7 or base.std() == 0:
                say(f"| {name} | {d} | not enough baseline days ({len(base)}) |" + " |" * len(SHOW))
                continue
            mu, sd = base.mean(), base.std()
            z = {k: (df[col].get(day0 + pd.Timedelta(days=k), np.nan) - mu) / sd for k in SHOW}
            lead = [z[k] for k in LEAD if np.isfinite(z[k])]
            if lead:
                tested += 1
                hits += any(v >= Z_ALERT for v in lead)
            say(f"| {name} | {d} | {mu:.1f} | " + " | ".join(fmt(z[k]) for k in SHOW) + " |")
            # False alarms: leave-one-out z of each baseline day, then any
            # alert within each 3-day stretch of baseline days.
            loo = []
            for day in base.index:
                rest = base.drop(day)
                loo.append((base[day] - rest.mean()) / rest.std() if rest.std() > 0 else 0.0)
            for i in range(len(loo) - 2):
                fa_tested += 1
                fa_hits += any(v >= Z_ALERT for v in loo[i:i + 3])
        hit = hits / tested if tested else float("nan")
        fa = fa_hits / fa_tested if fa_tested else float("nan")
        say(f"\nEarly warning on **{hits} of {tested} events** ({hit:.0%}); "
            f"false-alarm rate on baseline 3-day stretches **{fa:.0%}** ({fa_hits}/{fa_tested}).\n")
        summary.append((label, hits, tested, hit, fa))

    say("\n## Summary\n")
    say("| Metric | Early warnings | Hit rate | False-alarm rate |")
    say("|---|---|---|---|")
    for label, h, t, hr, fa in summary:
        say(f"| {label} | {h}/{t} | {hr:.0%} | {fa:.0%} |")
    text = "\n".join(L)
    OUT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
