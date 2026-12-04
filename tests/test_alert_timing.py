"""alert_timing.py: crossing detection and minute-level move timing."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import alert_timing as at  # noqa: E402
import scorer  # noqa: E402


def db():
    conn = sqlite3.connect(":memory:")
    conn.execute(scorer.SCHEMA)
    conn.executescript(at.SCHEMA)
    return conn


def test_crossings_only_from_below():
    conn = db()
    for ts, s in [(1, 50), (2, 95), (3, 99), (4, 99.5), (5, 80), (6, 98)]:
        conn.execute("INSERT INTO signals VALUES (?, ?, '{}')", (ts, s))
    at.record_crossings(conn)
    at.record_crossings(conn)  # idempotent
    got = conn.execute("SELECT kind, alert_ts FROM alert_timing ORDER BY kind, alert_ts").fetchall()
    assert got == [("alert", 3), ("alert", 6), ("elevated", 2), ("elevated", 6)]


def test_time_move_first_and_largest():
    alert = 10 * at.DAY
    bars = [(t, 100.0) for t in range(alert - at.WINDOW - at.DAY, alert, 60)]
    bars += [(alert + 600, 101.0), (alert + 1200, 102.5), (alert + 1800, 106.0), (alert + 2400, 100.0)]
    m = at.time_move(bars, alert)
    assert m["first"][0] == alert + 1200 and abs(m["first"][1] - 0.025) < 1e-9
    assert m["largest"][0] == alert + 1800 and abs(m["largest"][1] - 0.06) < 1e-9


def test_time_move_before_alert_gives_negative_lead():
    alert = 10 * at.DAY
    bars = [(t, 100.0) for t in range(alert - at.WINDOW - at.DAY, alert - 7200, 60)] + [(alert - 3600, 97.0)]
    m = at.time_move(bars, alert)
    assert m["first"][0] == alert - 3600 and (m["first"][0] - alert) // 60 == -60
