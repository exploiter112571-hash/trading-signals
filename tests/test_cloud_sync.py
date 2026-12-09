"""cloud_sync.py: merging the cloud runner's record into signals.db."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cloud_sync  # noqa: E402


def row(day, computed_at=1000, fired=0, z=0.5):
    return {"signal_day": day, "computed_at": str(computed_at), "rule_version": "pm3-v1",
            "pm_raw": "0.001", "pm3_z": str(z), "n_active": "40", "fired": str(fired)}


def test_imports_missing_days_keeps_cloud_time_and_never_overwrites():
    conn = sqlite3.connect(":memory:")
    conn.execute(cloud_sync.PM_SIGNAL_SCHEMA)
    conn.execute("INSERT INTO pm_signal VALUES ('2027-01-04', 5, 'pm3-v1', 0.0, 0.40, 40, 0)")
    imported, mismatched = cloud_sync.merge(conn, [row("2027-01-04", z=0.41), row("2027-01-05", 777, fired=1)])
    assert imported == [("2027-01-05", 1)] and mismatched == []
    assert conn.execute("SELECT pm3_z, computed_at FROM pm_signal WHERE signal_day = '2027-01-04'").fetchone() == (0.40, 5)
    assert conn.execute("SELECT computed_at, fired FROM pm_signal WHERE signal_day = '2027-01-05'").fetchone() == (777, 1)
    assert conn.execute("SELECT source FROM pm_signal_origin").fetchall() == [("cloud",)]
    assert cloud_sync.merge(conn, [row("2027-01-05", 777, fired=1)]) == ([], [])  # idempotent


def test_reports_days_where_the_copies_disagree_on_firing():
    conn = sqlite3.connect(":memory:")
    conn.execute(cloud_sync.PM_SIGNAL_SCHEMA)
    conn.execute("INSERT INTO pm_signal VALUES ('2027-01-04', 5, 'pm3-v1', 0.0, 1.49, 40, 0)")
    assert cloud_sync.merge(conn, [row("2027-01-04", fired=1, z=1.51)]) == ([], ["2027-01-04"])


def test_cloud_scores_fill_gaps_but_not_next_to_local_scores():
    import json
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE signals (ts INTEGER NOT NULL, score REAL NOT NULL, components TEXT NOT NULL)")
    conn.execute("INSERT INTO signals VALUES (10000, 50.0, '{}')")
    pm = json.dumps({"pm3_z": 0.2, "points": 55.0})
    rows = [{"ts": "10300", "score": "55.0", "pm_index": pm},   # laptop scored 5 min earlier: skip
            {"ts": "20000", "score": "60.0", "pm_index": pm}]   # laptop off: import
    assert cloud_sync.merge_scores(conn, rows, "pm-pctl-v1") == 1
    assert cloud_sync.merge_scores(conn, rows, "pm-pctl-v1") == 0  # idempotent
    (comps,) = conn.execute("SELECT components FROM signals WHERE ts = 20000").fetchone()
    c = json.loads(comps)
    assert c["source"] == "cloud" and c["context"] == {} and c["pm_index"]["pm3_z"] == 0.2
    assert '"version": "pm-pctl-v1"' in comps  # survives scorer.archive_old_scale


def test_cloud_samples_join_the_poller_tables_only_where_the_laptop_was_off():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE jets (ts INTEGER NOT NULL, aircraft_count INTEGER)")
    conn.execute("INSERT INTO jets VALUES (10000, 60)")
    rows = [{"ts": "10200", "aircraft_count": "61"}, {"ts": "50000", "aircraft_count": "64"}]
    assert cloud_sync.merge_collected(conn, "jets", rows) == 1
    assert conn.execute("SELECT ts, aircraft_count FROM jets ORDER BY ts").fetchall() == [(10000, 60), (50000, 64)]
    odds = [{"ts": "50000", "slug": "a", "question": "Iran?", "yes_probability": "0.2"},
            {"ts": "50000", "slug": "b", "question": "Hormuz?", "yes_probability": ""}]
    assert cloud_sync.merge_collected(conn, "odds", odds) == 1
    assert conn.execute("SELECT slug, yes_probability FROM odds ORDER BY slug").fetchall() == [("a", 0.2), ("b", None)]
    assert cloud_sync.merge_collected(conn, "odds", odds) == 0  # idempotent


def test_alpaca_ledger_mirror_replaces_and_ignores_empty():
    conn = sqlite3.connect(":memory:")
    rows = [{"signal_day": "2027-01-04", "symbol": "BNO", "status": "open", "entry_price": "60.5", "note": ""}]
    assert cloud_sync.mirror_ledger(conn, rows) == 1
    assert cloud_sync.mirror_ledger(conn, []) == 0  # no file yet: keep what we have
    assert conn.execute("SELECT status, entry_price, note FROM pm_paper_trades_alpaca").fetchall() == [("open", 60.5, None)]
