#!/usr/bin/env python3
"""Minute-level lead of each live score alert over the move in Brent.

Free minute data for Brent (BZ=F via yfinance) only reaches back 7 days, so
past events can only be timed to the hour (research/event_timing.py). This
job keeps the minute data from now on and times every future alert.

Each run (hourly from cron; anything missed while the PC slept is caught up,
up to 7 days back):
1. Archives the last 7 days of BZ=F 1-minute bars into signals.db table
   brent_1m (ts = bar END, epoch seconds UTC; never overwritten).
2. Records each crossing in the `signals` table: the first score at or
   above ELEVATED_AT (90) or ALERT_THRESHOLD (98) after a score below it.
3. Once 72 h have passed since a crossing, times the Brent move in the
   window from 72 h before to 72 h after it (fixed 2026-12-04, matching the
   hourly study):
     - first:   the first 1-minute close >= 2% away from the close 24 h
                earlier;
     - largest: the 1-minute close with the largest change from 24 h earlier.
   lead_min = Brent move - alert, in minutes: positive = the alert came
   first. brent_open says whether Brent traded within 5 minutes of the alert.
   coverage = archived minutes / minutes Brent traded in the window, judged
   against the hourly series. Below 0.5 the result is stored as
   'insufficient data', not as a lead.

Results: table alert_timing; `python3 alert_timing.py --report` prints them.
"""

import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
sys.path.insert(0, str(HERE))
from scorer import ALERT_THRESHOLD, ELEVATED_AT  # noqa: E402

WINDOW = 72 * 3600
DAY = 86400
MOVE = 0.02
MIN_COVERAGE = 0.5
KINDS = {"alert": ALERT_THRESHOLD, "elevated": ELEVATED_AT}

SCHEMA = """
CREATE TABLE IF NOT EXISTS brent_1m (ts INTEGER PRIMARY KEY, close REAL NOT NULL);
CREATE TABLE IF NOT EXISTS alert_timing (
    kind TEXT NOT NULL,            -- alert (>= 98) or elevated (>= 90)
    alert_ts INTEGER NOT NULL,     -- scorer run that crossed
    score REAL,
    status TEXT NOT NULL,          -- waiting | done | insufficient data
    coverage REAL,
    brent_open INTEGER,
    first_ts INTEGER, first_change REAL, first_lead_min INTEGER,
    largest_ts INTEGER, largest_change REAL, largest_lead_min INTEGER,
    computed_at INTEGER,
    PRIMARY KEY (kind, alert_ts)
);
"""


def archive_brent(conn):
    import yfinance as yf

    df = yf.download("BZ=F", period="7d", interval="1m", progress=False, auto_adjust=True)
    if df is None or df.empty:
        print("brent_1m: no data from yfinance")
        return 0
    close = df["Close"]
    close = (close.iloc[:, 0] if close.ndim == 2 else close).dropna()
    rows = [(int(t.timestamp()) + 60, float(p)) for t, p in close.items()]
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO brent_1m VALUES (?, ?)", rows)
    conn.commit()
    added = conn.total_changes - before
    print(f"brent_1m: {added} new bars ({len(rows)} fetched)")
    return added


def record_crossings(conn):
    rows = conn.execute("SELECT ts, score FROM signals ORDER BY ts").fetchall()
    n = 0
    for kind, thr in KINDS.items():
        prev = None
        for ts, score in rows:
            if score >= thr and (prev is None or prev < thr):
                n += conn.execute("INSERT OR IGNORE INTO alert_timing (kind, alert_ts, score, status) "
                                  "VALUES (?, ?, ?, 'waiting')", (kind, ts, score)).rowcount
            prev = score
    conn.commit()
    return n


def trading_minutes_expected(start, end):
    """Minutes Brent traded in (start, end], from the hourly series."""
    import yfinance as yf

    df = yf.download("BZ=F", start=time.strftime("%Y-%m-%d", time.gmtime(start - DAY)),
                     end=time.strftime("%Y-%m-%d", time.gmtime(end + 2 * DAY)), interval="1h",
                     progress=False, auto_adjust=True)
    if df is None or df.empty:
        return None
    ends = [int(t.timestamp()) + 3600 for t in df.index]
    return 60 * sum(1 for t in ends if start < t <= end)


def time_move(bars, alert_ts):
    """bars: [(ts, close)] sorted. Returns dict of first/largest onsets."""
    import bisect

    ts_list = [t for t, _ in bars]
    out = {"first": (None, None), "largest": (None, None)}
    for t, p in bars:
        if not (alert_ts - WINDOW < t <= alert_ts + WINDOW):
            continue
        i = bisect.bisect_right(ts_list, t - DAY) - 1
        if i < 0:
            continue
        ch = p / bars[i][1] - 1
        if out["first"][0] is None and abs(ch) >= MOVE:
            out["first"] = (t, ch)
        if out["largest"][1] is None or abs(ch) > abs(out["largest"][1]):
            out["largest"] = (t, ch)
    return out


def compute_due(conn, now):
    due = conn.execute("SELECT kind, alert_ts FROM alert_timing WHERE status = 'waiting' AND alert_ts <= ?",
                       (now - WINDOW,)).fetchall()
    for kind, alert_ts in due:
        bars = conn.execute("SELECT ts, close FROM brent_1m WHERE ts > ? AND ts <= ? ORDER BY ts",
                            (alert_ts - WINDOW - DAY, alert_ts + WINDOW)).fetchall()
        in_window = sum(1 for t, _ in bars if alert_ts - WINDOW < t <= alert_ts + WINDOW)
        expected = trading_minutes_expected(alert_ts - WINDOW, alert_ts + WINDOW)
        coverage = in_window / expected if expected else 0.0
        if coverage < MIN_COVERAGE:
            conn.execute("UPDATE alert_timing SET status = 'insufficient data', coverage = ?, computed_at = ? "
                         "WHERE kind = ? AND alert_ts = ?", (round(coverage, 3), now, kind, alert_ts))
            print(f"{kind} at {alert_ts}: insufficient Brent minute data (coverage {coverage:.0%})")
            continue
        m = time_move(bars, alert_ts)
        brent_open = int(any(abs(t - alert_ts) <= 300 for t, _ in bars))

        def lead(t):
            return None if t is None else (t - alert_ts) // 60
        (ft, fc), (lt, lc) = m["first"], m["largest"]
        conn.execute(
            "UPDATE alert_timing SET status = 'done', coverage = ?, brent_open = ?, first_ts = ?, first_change = ?, "
            "first_lead_min = ?, largest_ts = ?, largest_change = ?, largest_lead_min = ?, computed_at = ? "
            "WHERE kind = ? AND alert_ts = ?",
            (round(min(coverage, 1.0), 3), brent_open, ft, fc, lead(ft), lt, lc, lead(lt), now, kind, alert_ts))
        print(f"{kind} at {alert_ts}: first move lead {lead(ft)} min, largest move lead {lead(lt)} min "
              f"(coverage {coverage:.0%}, Brent {'open' if brent_open else 'closed'} at the alert)")
    conn.commit()


def report(conn):
    rows = conn.execute("SELECT kind, alert_ts, score, status, coverage, brent_open, first_change, first_lead_min, "
                        "largest_change, largest_lead_min FROM alert_timing ORDER BY alert_ts").fetchall()
    if not rows:
        print("No score crossings recorded yet.")
    for kind, ts, score, status, cov, bo, fc, fl, lc, ll in rows:
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))
        if status != "done":
            print(f"{when}  {kind:8s} score {score:.1f}: {status}" + (f" (coverage {cov:.0%})" if cov else ""))
            continue
        f = "no 2% move" if fl is None else f"{fl:+,} min ({fc:+.1%})"
        print(f"{when}  {kind:8s} score {score:.1f}: first move {f}; largest move {ll:+,} min ({lc:+.1%}); "
              f"Brent {'open' if bo else 'closed'}; coverage {cov:.0%}")


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    if "--report" in sys.argv:
        report(conn)
        return
    print(f"--- {time.strftime('%Y-%m-%dT%H:%M:%S')}", flush=True)
    try:
        archive_brent(conn)
    except Exception as exc:  # keep timing what is archived even if the fetch fails
        print(f"brent_1m: fetch failed: {exc}")
    print(f"crossings recorded: {record_crossings(conn)} new")
    compute_due(conn, int(time.time()))
    conn.close()


if __name__ == "__main__":
    main()
