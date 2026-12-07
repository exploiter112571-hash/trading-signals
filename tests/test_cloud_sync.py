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
