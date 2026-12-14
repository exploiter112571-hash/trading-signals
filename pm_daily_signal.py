#!/usr/bin/env python3
"""Daily Polymarket escalation signal -- the frozen rule from
docs/SIGNAL_RULE.md, run forward to build a dated, out-of-sample record.

Once a day after 00:00 UTC (cron calls it at :30 every hour; only the
first run of each UTC day does anything, so a PC asleep at 00:30 UTC
catches up when it wakes, and days missed entirely are logged late):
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
import time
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
MAX_CATCHUP_DAYS = 7  # how far back a late run fills days the PC missed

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
            return token, backfill.polymarket_history.points(token, interval="1w", bucket_seconds=3600,
                                                             timeout=backfill.TIMEOUT)
        except Exception:
            return token, []

    added = 0
    with ThreadPoolExecutor(backfill.WORKERS) as pool:
        for token, hist in pool.map(hourly, tokens):
            have = {ts // 86400 for (ts,) in conn.execute(
                "SELECT ts FROM pm_daily WHERE token = ? AND ts % 86400 < 900", (token,))}
            points = sorted(hist)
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


RUNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_daily_runs (
    run_date TEXT PRIMARY KEY,   -- UTC date this machine ran the daily job
    ran_at INTEGER NOT NULL
)
"""


def already_ran_today():
    """Cron calls this every hour so a PC that was asleep at 00:30 UTC still
    gets the day's run once it wakes; only the first run per UTC day works.

    It checks this machine's own runs (pm_daily_runs), not pm_signal: rows
    cloud_sync.py imports carry the cloud's computed_at, and skipping on them
    left research.db without the day's prices, so scorer.py's live reading
    went stale. Local pm_signal rows from before pm_daily_runs existed still
    count."""
    today = datetime.now(timezone.utc).date()
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    conn.execute(RUNS_SCHEMA)
    ran = conn.execute("SELECT 1 FROM pm_daily_runs WHERE run_date = ?", (today.isoformat(),)).fetchone()
    has_origin = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm_signal_origin'").fetchone()
    last = conn.execute(
        "SELECT MAX(computed_at) FROM pm_signal"
        + (" WHERE signal_day NOT IN (SELECT signal_day FROM pm_signal_origin)" if has_origin else "")
    ).fetchone()[0]
    conn.close()
    return bool(ran) or (last is not None and datetime.fromtimestamp(last, timezone.utc).date() == today)


def mark_ran_today():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(RUNS_SCHEMA)
    now = datetime.now(timezone.utc)
    conn.execute("INSERT OR REPLACE INTO pm_daily_runs VALUES (?, ?)", (now.date().isoformat(), int(now.timestamp())))
    conn.commit()
    conn.close()


SOURCE_ALERTS = "CREATE TABLE IF NOT EXISTS pm_source_alerts (day TEXT PRIMARY KEY, sent_at INTEGER NOT NULL)"


def warn_source_down(wanted):
    """Telegram the owner, at most once per UTC day, that no price history
    could be downloaded. Carries no index values."""
    msg = (f"pm3-v1 daily job: price history download failed for all {wanted} markets "
           f"({datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC). The record cannot advance until "
           f"Polymarket's price-history API answers again; retrying hourly. See pm_daily_signal.log.")
    print(msg, flush=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SOURCE_ALERTS)
    day = datetime.now(timezone.utc).date().isoformat()
    if conn.execute("SELECT 1 FROM pm_source_alerts WHERE day = ?", (day,)).fetchone():
        conn.close()
        return
    try:
        sent = send_telegram_message(msg)
    except Exception as exc:
        print(f"(Telegram not sent: {exc})")
        sent = False
    if sent:
        conn.execute("INSERT OR IGNORE INTO pm_source_alerts VALUES (?, ?)", (day, int(time.time())))
        conn.commit()
    conn.close()


def main():
    if already_ran_today() and "--force" not in sys.argv:
        return
    print(f"--- {datetime.now().isoformat(timespec='seconds')}", flush=True)
    done, wanted = backfill.main() or (None, None)
    if wanted and not done:
        # Every price download failed (Polymarket's API down or changed, as on
        # 2026-12-10 when its old endpoint was retired): the record cannot
        # advance. Say so once a day, and do not mark today as run, so the next
        # hourly run tries again instead of waiting until tomorrow.
        warn_source_down(wanted)
        return
    fill_daily_gaps_from_hourly()
    mark_ran_today()  # research.db now has the day's prices, whatever gets logged below
    idx = pm_signal.build_index().dropna(subset=["pm3_z"])
    if idx.empty:
        print("no usable index day; nothing logged")
        return

    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    last_logged = conn.execute("SELECT MAX(signal_day) FROM pm_signal").fetchone()[0]
    # Log the newest day plus any day missed while the PC was off (up to
    # MAX_CATCHUP_DAYS back), so the forward record has no silent holes.
    # computed_at shows which rows were written late.
    pending = idx.iloc[-MAX_CATCHUP_DAYS:]
    if last_logged:
        pending = pending[pending.index > last_logged]
    if pending.empty:
        pending = idx.iloc[-1:]
    now = int(datetime.now(timezone.utc).timestamp())
    newest = idx.index[-1]
    fired_new = []
    for day, row in pending.iterrows():
        fired = int(row.pm3_z >= RULE_Z)
        # INSERT OR IGNORE: the first computation of a day is the record; a
        # later re-run (e.g. after late price corrections) cannot rewrite it.
        cur = conn.execute(
            "INSERT OR IGNORE INTO pm_signal VALUES (?, ?, ?, ?, ?, ?, ?)",
            (day.strftime("%Y-%m-%d"), now, RULE_VERSION,
             float(row.pm_raw), float(row.pm3_z), int(row.n_active), fired),
        )
        new = cur.rowcount == 1
        late = new and day != newest
        print(f"signal day {day:%Y-%m-%d}: pm3_z={row.pm3_z:.2f} pm_raw={row.pm_raw:+.4f} "
              f"n_active={int(row.n_active)} fired={fired} "
              f"({'logged late (missed run)' if late else 'logged' if new else 'already logged, unchanged'})")
        if fired and new:
            fired_new.append((day, row, late))
    conn.commit()
    conn.close()

    for day, row, late in fired_new:
        text = (f"Gulf escalation signal FIRED ({RULE_VERSION})"
                f"{' -- LATE: the PC missed this day' if late else ''}\n"
                f"Signal day {day:%Y-%m-%d}: 3-day Polymarket escalation z = {row.pm3_z:.2f} "
                f"(threshold {RULE_Z}), {int(row.n_active)} active markets.\n"
                f"Rule: {RULE_TRADES} at the next US close, hold {RULE_HOLD_DAYS} trading days.\n"
                f"Research signal, not advice. The paper account trades it automatically "
                f"(pm_paper_trader.py); no real money.")
        print(text if send_telegram_message(text) else text + "\n(Telegram NOT sent)")
        from explain import spawn  # plain-English follow-up, in the background
        spawn("signal", "--day", day.strftime("%Y-%m-%d"))


if __name__ == "__main__":
    main()
