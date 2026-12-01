#!/usr/bin/env python3
"""Daily Polymarket escalation signal -- the frozen rule from
docs/SIGNAL_RULE.md, run forward to build a dated, out-of-sample record.

Once a day after 00:00 UTC (cron 00:30 UTC):
  1. refresh Polymarket Gulf/Iran markets and their daily prices
     (research/backfill_polymarket_history.py: finds new markets, refetches
     open ones; resolved ones are already stored),
  2. rebuild the signed escalation index exactly as research/pm_signal.py
     does and take the newest day's 3-day z-score (pm3_z),
  3. log it to signals.db table pm_signal (one row per signal day, never
     overwritten -- the forward record), and
  4. if pm3_z >= RULE_Z, send a Telegram message with the trade the rule
     calls for. It never places orders.

The rule constants below must match docs/SIGNAL_RULE.md; changing them
restarts the forward record (note the date in that file).
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "research"))
sys.path.insert(0, str(HERE))

import backfill_polymarket_history as backfill  # noqa: E402
import pm_signal  # noqa: E402
from scorer import send_telegram_message  # noqa: E402

DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
RULE_VERSION = "pm3-v1"
RULE_Z = 1.5
RULE_HOLD_DAYS = 5
RULE_TRADES = "long BNO (Brent ETF) and long XLE"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_signal (
    signal_day TEXT PRIMARY KEY,   -- US trading day whose close the signal follows
    computed_at INTEGER NOT NULL,  -- unix time this row was written
    rule_version TEXT NOT NULL,
    pm_raw REAL, pm3_z REAL, n_active INTEGER,
    fired INTEGER NOT NULL         -- 1 if pm3_z >= RULE_Z
)
"""


def fill_daily_gaps_from_hourly():
    """The CLOB daily series sometimes skips a day for every market (e.g.
    2026-11-30; 3.6% of daily steps historically), which drops the index day
    and the next one. For open markets, rebuild each missing 00:00 UTC price
    of the past week from the hourly series (the price as of midnight, so no
    lookahead) and insert it; real daily points are never replaced."""
    import requests
    from concurrent.futures import ThreadPoolExecutor

    conn = sqlite3.connect(backfill.DB_PATH)
    tokens = [r[0] for r in conn.execute("SELECT token FROM pm_markets WHERE direction != 0 AND closed = 0")]

    def hourly(token):
        try:
            r = requests.get(backfill.HISTORY_URL, params={"market": token, "interval": "1w", "fidelity": 60},
                             timeout=backfill.TIMEOUT)
            r.raise_for_status()
            return token, r.json().get("history") or []
        except Exception:
            return token, []

    added = 0
    with ThreadPoolExecutor(backfill.WORKERS) as pool:
        for token, hist in pool.map(hourly, tokens):
            have = {ts // 86400 for (ts,) in conn.execute(
                "SELECT ts FROM pm_daily WHERE token = ? AND ts % 86400 < 900", (token,))}
            points = sorted((int(h["t"]), float(h["p"])) for h in hist)
            if not points:
                continue
            for day in range(points[0][0] // 86400 + 1, points[-1][0] // 86400 + 1):
                if day in have:
                    continue
                midnight = day * 86400
                # Price as of 00:00 UTC: the newest point from 3 h before
                # midnight to 15 min after (the hourly series can skip 00:00
                # too, as on 2026-11-30). Stamped at midnight like daily points.
                window = [p for t, p in points if midnight - 3 * 3600 < t <= midnight + 15 * 60]
                if window:
                    conn.execute("INSERT OR IGNORE INTO pm_daily VALUES (?, ?, ?)", (token, midnight, window[-1]))
                    added += 1
    conn.commit()
    conn.close()
    print(f"filled {added} missing daily point(s) from hourly data ({len(tokens)} open markets)")


def main():
    print(f"--- {datetime.now().isoformat(timespec='seconds')}", flush=True)
    backfill.main()
    fill_daily_gaps_from_hourly()
    idx = pm_signal.build_index().dropna(subset=["pm3_z"])
    if idx.empty:
        print("no usable index day; nothing logged")
        return
    day = idx.index[-1]
    row = idx.iloc[-1]
    fired = int(row.pm3_z >= RULE_Z)

    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    # INSERT OR IGNORE: the first computation of a day is the record; a
    # later re-run (e.g. after late price corrections) cannot rewrite it.
    cur = conn.execute(
        "INSERT OR IGNORE INTO pm_signal VALUES (?, ?, ?, ?, ?, ?, ?)",
        (day.strftime("%Y-%m-%d"), int(datetime.now(timezone.utc).timestamp()), RULE_VERSION,
         float(row.pm_raw), float(row.pm3_z), int(row.n_active), fired),
    )
    conn.commit()
    conn.close()
    new = cur.rowcount == 1
    print(f"signal day {day:%Y-%m-%d}: pm3_z={row.pm3_z:.2f} pm_raw={row.pm_raw:+.4f} "
          f"n_active={int(row.n_active)} fired={fired} ({'logged' if new else 'already logged, unchanged'})")

    if fired and new:
        text = (f"Gulf escalation signal FIRED ({RULE_VERSION})\n"
                f"Signal day {day:%Y-%m-%d}: 3-day Polymarket escalation z = {row.pm3_z:.2f} "
                f"(threshold {RULE_Z}), {int(row.n_active)} active markets.\n"
                f"Rule: {RULE_TRADES} at the next US close, hold {RULE_HOLD_DAYS} trading days.\n"
                f"Research signal, not advice; nothing is traded automatically.")
        print(text if send_telegram_message(text) else text + "\n(Telegram NOT sent)")


if __name__ == "__main__":
    main()
