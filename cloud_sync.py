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
runner already sent it. A fired day imported within EXPLAIN_WITHIN_DAYS
gets its plain-English explanation now (explain.py; Claude runs here only).

It also imports record/collect/*.csv (odds, jets, GPS integrity and military
aircraft sampled by cloud_collect.py while this PC is off) into the poller's
own tables, and record/scores.csv, the live score the cloud computes every
2 hours while this PC is off, into table signals (components marked
"source": "cloud", no context readings), skipping any cloud row within
OVERLAP_SECONDS of a score this machine computed itself.

Cron runs it hourly just before pm_daily_signal.py. With no repo set it
does nothing. Reads the file through the gh CLI (already logged in for the
dead-man's switch), so no extra token is needed.
"""

import csv
import io
import json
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
SCORES_PATH = "record/scores.csv"
# Feeds the cloud samples while this PC is off (cloud_collect.py): same tables
# and columns as poller.py.
COLLECT = {"odds": ["ts", "slug", "question", "yes_probability"], "jets": ["ts", "aircraft_count"],
           "gnss": ["ts", "aircraft", "degraded", "degraded_pct"], "mil_jets": ["ts", "gulf_count", "global_count"]}
OVERLAP_SECONDS = 10 * 60
EXPLAIN_WITHIN_DAYS = 3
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


def fetch_record(repo, path=RECORD_PATH):
    gh = shutil.which("gh") or str(Path.home() / ".local" / "bin" / "gh")  # cron's PATH lacks ~/.local/bin
    p = subprocess.run([gh, "api", f"repos/{repo}/contents/{path}",
                        "-H", "Accept: application/vnd.github.raw"],
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        if "404" in p.stderr or "Not Found" in p.stderr:
            return []  # file not written yet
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


def merge_scores(conn, rows, version):
    """Insert cloud score rows into signals, except near a local score."""
    conn.execute("CREATE TABLE IF NOT EXISTS signals (ts INTEGER NOT NULL, score REAL NOT NULL, components TEXT NOT NULL)")
    n = 0
    for r in rows:
        ts = int(r["ts"])
        near = conn.execute("SELECT 1 FROM signals WHERE ts BETWEEN ? AND ? LIMIT 1",
                            (ts - OVERLAP_SECONDS, ts + OVERLAP_SECONDS)).fetchone()
        if near:
            continue
        comps = {"version": version, "pm_index": json.loads(r["pm_index"]), "context": {}, "source": "cloud"}
        conn.execute("INSERT INTO signals (ts, score, components) VALUES (?, ?, ?)",
                     (ts, float(r["score"]), json.dumps(comps)))
        n += 1
    conn.commit()
    return n


def merge_collected(conn, table, rows):
    """Insert a cloud sample (all rows of one ts) unless this machine has a
    row in that table within OVERLAP_SECONDS. Returns samples imported."""
    import poller  # its schemas, so a fresh database gets the same tables
    for schema in (poller.SCHEMA, poller.JETS_SCHEMA, poller.GNSS_SCHEMA, poller.MIL_JETS_SCHEMA):
        conn.execute(schema)
    cols = COLLECT[table]
    by_ts = {}
    for r in rows:
        by_ts.setdefault(int(r["ts"]), []).append(r)
    n = 0
    for ts, group in sorted(by_ts.items()):
        if conn.execute(f"SELECT 1 FROM {table} WHERE ts BETWEEN ? AND ? LIMIT 1",
                        (ts - OVERLAP_SECONDS, ts + OVERLAP_SECONDS)).fetchone():
            continue
        conn.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [[(r[c] if r[c] != "" else None) for c in cols] for r in group])
        n += 1
    conn.commit()
    return n


def mirror_ledger(conn, rows, table="pm_paper_trades_alpaca"):
    """Replace the local copy of the cloud's Alpaca paper ledger. The cloud
    file is the record; this copy only lets track_record.py list it."""
    if not rows:
        return 0
    cols = list(rows[0])
    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    conn.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})",
                     [[_value(r[c]) for c in cols] for r in rows])
    conn.commit()
    return len(rows)


def _value(v):
    """CSV text back to what SQLite stored: empty -> NULL, numbers as numbers."""
    if v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return v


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
    try:
        score_rows = fetch_record(repo, SCORES_PATH)
    except Exception as exc:
        print(f"{datetime.now().isoformat(timespec='seconds')} cloud scores unavailable: {exc}")
        score_rows = []
    import scorer
    SCORE_VERSION = getattr(scorer, "SCORE_VERSION", "pm-pctl-v1")  # score-v2 (PR #5) defines it
    conn = sqlite3.connect(DB_PATH)
    imported, mismatched = merge(conn, rows)
    n_scores = merge_scores(conn, score_rows, SCORE_VERSION)
    try:
        mirror_ledger(conn, fetch_record(repo, "record/paper_alpaca.csv"))
    except Exception as exc:
        print(f"{datetime.now().isoformat(timespec='seconds')} cloud paper ledger unavailable: {exc}")
    collected = {}
    for table in COLLECT:
        try:
            collected[table] = merge_collected(conn, table, fetch_record(repo, f"record/collect/{table}.csv"))
        except Exception as exc:
            print(f"{datetime.now().isoformat(timespec='seconds')} cloud {table} unavailable: {exc}")
    conn.close()
    if imported or mismatched or n_scores or any(collected.values()):
        print(f"--- {datetime.now().isoformat(timespec='seconds')}")
    if any(collected.values()):
        print("imported cloud samples: " + ", ".join(f"{t} {n}" for t, n in collected.items() if n))
    if n_scores:
        print(f"imported {n_scores} score(s) the cloud computed while this PC was off")
    today = datetime.now(timezone.utc).date()
    for day, fired in imported:
        print(f"imported signal day {day} from the cloud record (fired={fired})")
        if fired and (today - datetime.strptime(day, "%Y-%m-%d").date()).days <= EXPLAIN_WITHIN_DAYS:
            from explain import spawn  # dedups per signal day itself
            spawn("signal", "--day", day)
            print(f"  explanation for {day} started in the background (explain.log)")
    if mismatched:
        from scorer import send_telegram_message
        text = ("pm3-v1: the laptop and cloud records DISAGREE on whether the rule fired for "
                + ", ".join(mismatched) + ". Both rows are kept as computed; check before trading on it.")
        print(text)
        send_telegram_message(text)


if __name__ == "__main__":
    main()
