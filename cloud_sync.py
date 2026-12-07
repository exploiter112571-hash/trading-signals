#!/usr/bin/env python3
"""Import the cloud runner's pm3-v1 record into this machine's signals.db.

The frozen rule also runs once a day on GitHub Actions in a private repo
(CLOUD_RECORD_REPO, e.g. "owner/pm3-cloud-runner"), so the forward record
keeps going while this PC sleeps. This pulls that repo's
record/pm_signal.csv and:

  - inserts every signal day this machine has no row for, keeping the cloud
    row's computed_at, so a day computed on time in the cloud counts as on
    time here; each one is noted in table pm_signal_origin (source 'cloud');
  - never changes a row this machine already has (first computation wins,
    as in pm_daily_signal.py), but reports any day where the two copies
    disagree on whether the rule fired.

The paper trader and track_record.py read pm_signal, so they see days the
laptop slept through. No new alert is sent for an imported day: the cloud
runner already sent it.

Cron runs it hourly just before pm_daily_signal.py. With no repo set it
does nothing. Reads the file through the gh CLI (already logged in for the
dead-man's switch), so no extra token is needed.
"""

import csv
import io
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
RECORD_PATH = "record/pm_signal.csv"
COLUMNS = ["signal_day", "computed_at", "rule_version", "pm_raw", "pm3_z", "n_active", "fired"]

PM_SIGNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_signal (
    signal_day TEXT PRIMARY KEY, computed_at INTEGER NOT NULL, rule_version TEXT NOT NULL,
    pm_raw REAL, pm3_z REAL, n_active INTEGER, fired INTEGER NOT NULL
)
"""
ORIGIN_SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_signal_origin (
    signal_day TEXT PRIMARY KEY,
    source TEXT NOT NULL,        -- 'cloud': imported from the cloud runner's record
    imported_at INTEGER NOT NULL
)
"""


def fetch_record(repo):
    gh = shutil.which("gh") or str(Path.home() / ".local" / "bin" / "gh")  # cron's PATH lacks ~/.local/bin
    p = subprocess.run([gh, "api", f"repos/{repo}/contents/{RECORD_PATH}",
                        "-H", "Accept: application/vnd.github.raw"],
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[:300])
    return list(csv.DictReader(io.StringIO(p.stdout)))


def merge(conn, rows):
    """Insert cloud rows this DB lacks. Returns (imported days, fired-mismatch days)."""
    conn.execute(PM_SIGNAL_SCHEMA)
    conn.execute(ORIGIN_SCHEMA)
    have = {r[0]: r[1] for r in conn.execute("SELECT signal_day, fired FROM pm_signal")}
    now = int(datetime.now(timezone.utc).timestamp())
    imported, mismatched = [], []
    for r in rows:
        day = r["signal_day"]
        if day in have:
            if int(have[day]) != int(r["fired"]):
                mismatched.append(day)
            continue
        conn.execute("INSERT INTO pm_signal VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (day, int(r["computed_at"]), r["rule_version"], float(r["pm_raw"]),
                      float(r["pm3_z"]), int(r["n_active"]), int(r["fired"])))
        conn.execute("INSERT OR REPLACE INTO pm_signal_origin VALUES (?, 'cloud', ?)", (day, now))
        imported.append((day, int(r["fired"])))
    conn.commit()
    return imported, mismatched


def main():
    from scorer import env_value
    repo = env_value("CLOUD_RECORD_REPO")
    if not repo:
        return
    try:
        rows = fetch_record(repo)
    except Exception as exc:
        print(f"{datetime.now().isoformat(timespec='seconds')} cloud record unavailable: {exc}")
        sys.exit(1)
    conn = sqlite3.connect(DB_PATH)
    imported, mismatched = merge(conn, rows)
    conn.close()
    if imported or mismatched:
        print(f"--- {datetime.now().isoformat(timespec='seconds')}")
    for day, fired in imported:
        print(f"imported signal day {day} from the cloud record (fired={fired})")
    if mismatched:
        from scorer import send_telegram_message
        text = ("pm3-v1: the laptop and cloud records DISAGREE on whether the rule fired for "
                + ", ".join(mismatched) + ". Both rows are kept as computed; check before trading on it.")
        print(text)
        send_telegram_message(text)


if __name__ == "__main__":
    main()
