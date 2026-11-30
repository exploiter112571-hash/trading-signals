#!/usr/bin/env python3
"""Backfill daily Gulf/Hormuz conflict counts from GDELT 1.0 daily event
files (http://data.gdeltproject.org/events/YYYYMMDD.export.CSV.zip) into
research.db, so the score's GDELT component can be tested over years of
history instead of the ~20 days the live pipeline has recorded.

Uses the same Gulf definition as poller.py's gdelt_v2 (GULF_BBOX on the
action geo, or action country in GULF_FIPS) and the same counts, plus the
day's total event count so values can be normalised: GDELT's overall
volume drifts a lot from year to year.

Each daily file is ~3-13 MB zipped; it is downloaded, counted in memory and
discarded. Resumable: days already in the table are skipped.

Usage: python3 research/backfill_gdelt_daily.py [START YYYY-MM-DD] [END YYYY-MM-DD]
"""

import io
import os
import sqlite3
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from poller import GULF_BBOX, GULF_FIPS, in_bbox  # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
URL = "https://data.gdeltproject.org/events/{:%Y%m%d}.export.CSV.zip"
# Processes, not threads: parsing a ~150k-line file is CPU-bound and
# threads serialise on the GIL (4 threads ran at ~1 day/s).
WORKERS = int(os.environ.get("BACKFILL_WORKERS", min(12, os.cpu_count() or 4)))
TIMEOUT_SECONDS = 120

# GDELT 1.0 daily export, 58 columns (differs from 2.0's 61).
COL_ROOT_CODE = 28
COL_QUAD_CLASS = 29
COL_COUNTRY = 51
COL_LAT = 53
COL_LON = 54
N_COLS = 58

SCHEMA = """
CREATE TABLE IF NOT EXISTS gdelt_daily (
    day TEXT PRIMARY KEY,            -- YYYY-MM-DD (file date = DATEADDED)
    total_events INTEGER,            -- all events in the file, worldwide
    gulf_events INTEGER,
    gulf_material_conflict INTEGER,  -- QuadClass 4
    gulf_violence INTEGER            -- CAMEO roots 18-20
)
"""


def count_day(day):
    resp = requests.get(URL.format(day), timeout=TIMEOUT_SECONDS)
    if resp.status_code == 404:
        return day, None
    resp.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        raw = zf.read(zf.namelist()[0]).decode("utf-8", "replace")
    total = events = conflict = violence = 0
    for line in raw.splitlines():
        f = line.split("\t")
        if len(f) < N_COLS:
            continue
        total += 1
        gulf = f[COL_COUNTRY] in GULF_FIPS
        if not gulf:
            try:
                gulf = in_bbox(float(f[COL_LAT]), float(f[COL_LON]), GULF_BBOX)
            except ValueError:
                gulf = False
        if not gulf:
            continue
        events += 1
        if f[COL_QUAD_CLASS] == "4":
            conflict += 1
        if f[COL_ROOT_CODE] in ("18", "19", "20"):
            violence += 1
    return day, (total, events, conflict, violence)


def main():
    start = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date(2018, 1, 1)
    end = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else datetime.now(timezone.utc).date() - timedelta(days=1)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    have = {r[0] for r in conn.execute("SELECT day FROM gdelt_daily")}
    todo = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    todo = [d for d in todo if d.isoformat() not in have]
    print(f"{len(todo)} day(s) to fetch ({start} .. {end}), {len(have)} already stored", flush=True)

    t0 = time.time()
    done = failed = 0
    with ProcessPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(count_day, d): d for d in todo}
        for fut in as_completed(futures):
            d = futures[fut]
            try:
                _, counts = fut.result()
            except Exception as exc:
                failed += 1
                print(f"{d}: FAILED {exc}", flush=True)
                continue
            done += 1
            if counts is None:
                print(f"{d}: no file (404)", flush=True)
                continue
            conn.execute("INSERT OR REPLACE INTO gdelt_daily VALUES (?, ?, ?, ?, ?)", (d.isoformat(), *counts))
            if done % 25 == 0:
                conn.commit()
                rate = done / (time.time() - t0)
                print(f"{done}/{len(todo)} days, {rate:.2f}/s, ETA {(len(todo) - done) / rate / 60:.0f} min", flush=True)
    conn.commit()
    print(f"done: {done} fetched, {failed} failed (re-run to retry failures)")


if __name__ == "__main__":
    main()
