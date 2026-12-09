#!/usr/bin/env python3
"""Daily Gulf aircraft counts (all and military) from adsb.lol's public
history archive (github.com/adsblol/globe_history_YYYY, CC0), around known
escalation events, to test whether the jets component of the score rises
*before* events -- something the live poller can't show with weeks of data.

Each archive day is a ~3.5 GB tar split into parts. Only its 48 heatmap files
are read: half-hourly files of position snapshots every 10 s, gzipped arrays
of 16-byte records (int32 hex, int32 lat*1e6, int32 lon*1e6, int16 alt,
int16 gs); a record whose hex is HEAT_TIME_MARKER carries a timestamp
instead. The tar is streamed and the download stops once all 48 are read,
so the per-aircraft trace files (most of the size) are never fetched when
the heatmaps come first.

Military = ICAO address flagged military in the tar1090 aircraft database
(github.com/wiedehopf/tar1090-db). Military aircraft that switch ADS-B off
are invisible here, as they are to the live feed.

Per day stored in research.db adsb_gulf_daily: distinct aircraft and
military aircraft seen in GULF_BBOX over the day, and the average number
present per half hour.

Usage: python3 research/backfill_adsb_gulf.py   (event windows, resumable)
       python3 research/backfill_adsb_gulf.py 2025-06-13 [2025-06-14 ...]
"""

import gzip
import io
import os
import sqlite3
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from poller import GULF_BBOX  # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
AIRCRAFT_DB_URL = "https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz"
HEAT_TIME_MARKER = 0x0E7F7C9D
NON_ICAO_FLAG = 1 << 24
HEATMAPS_PER_DAY = 48
WORKERS = 3
TIMEOUT = 120

# Escalation events inside the archive (2023-02 onwards). 2026 dates come
# from resolved Polymarket markets (all "strikes Iran by" markets resolved
# YES on 2026-02-28; "US forces enter Iran" on 2026-04-09; "Iran closes its
# airspace" on 2026-06-07).
EVENTS = [
    ("2023-04-27", "Advantage Sweet seized"),
    ("2024-04-13", "MSC Aries seized; Iran strikes Israel"),
    ("2024-10-01", "Iran missile attack on Israel"),
    ("2024-10-26", "Israel strikes Iran"),
    ("2025-06-13", "Israel strikes Iran"),
    ("2025-06-22", "US strikes Fordow"),
    ("2026-02-28", "US and Israel strike Iran"),
    ("2026-04-09", "US forces enter Iran"),
    ("2026-06-07", "Iran closes its airspace"),
]
WINDOW = range(-14, 4)  # days -14..-4 baseline, -3..-1 lead-up, 0..+3 event

SCHEMA = """
CREATE TABLE IF NOT EXISTS adsb_gulf_daily (
    day TEXT PRIMARY KEY,
    release TEXT,
    heatmaps INTEGER,          -- half-hour files read (48 = complete day)
    all_distinct INTEGER,      -- distinct ICAO addresses seen in GULF_BBOX
    mil_distinct INTEGER,      -- of which flagged military
    all_avg_halfhour REAL,     -- mean distinct aircraft present per half hour
    mil_avg_halfhour REAL,
    mb_downloaded REAL
)
"""

REC = np.dtype([("hex", "<u4"), ("lat", "<i4"), ("lon", "<i4"), ("alt", "<i2"), ("gs", "<i2")])


def load_military():
    raw = gzip.decompress(requests.get(AIRCRAFT_DB_URL, timeout=TIMEOUT).content).decode("utf-8", "replace")
    mil = set()
    for line in raw.splitlines():
        f = line.split(";")
        if len(f) > 3 and f[3][:1] == "1":
            try:
                mil.add(int(f[0], 16))
            except ValueError:
                pass
    return np.array(sorted(mil), dtype=np.uint32)


DOWNLOAD_URL = "https://github.com/adsblol/globe_history_{year}/releases/download/{tag}/{tag}.tar.{part}"
PART_SUFFIXES = ["aa", "ab", "ac", "ad", "ae", "af"]


def part_exists(url):
    r = requests.head(url, allow_redirects=True, timeout=TIMEOUT)
    return r.status_code == 200


def find_release(day):
    """Tag and part URLs for a day, probing the download URLs directly
    (GitHub's release-listing API stops at 1,000 releases per repo, fewer
    than a year holds). Prefers prod over staging, -0 over tmp."""
    prefix = f"v{day:%Y.%m.%d}-planes-readsb-"
    for kind in ("prod-0", "staging-0", "prod-0tmp", "staging-0tmp"):
        tag = prefix + kind
        urls = []
        for part in PART_SUFFIXES:
            url = DOWNLOAD_URL.format(year=day.year, tag=tag, part=part)
            if not part_exists(url):
                break
            urls.append(url)
        if not urls:
            # Older days (2023) are one unsplit .tar instead of .tar.aa/.ab.
            url = DOWNLOAD_URL.format(year=day.year, tag=tag, part="").rstrip(".")
            if part_exists(url):
                urls = [url]
        if urls:
            return tag, urls
    return None, None


class ChainedParts(io.RawIOBase):
    """Read the split tar parts (.tar.aa, .tar.ab, ...) as one stream."""

    def __init__(self, urls):
        self.urls = list(urls)
        self.resp = None
        self.bytes = 0

    def readable(self):
        return True

    def readinto(self, buf):
        while True:
            if self.resp is None:
                if not self.urls:
                    return 0
                self.resp = requests.get(self.urls.pop(0), stream=True, timeout=TIMEOUT)
                self.resp.raise_for_status()
            n = self.resp.raw.readinto(buf)
            if n:
                self.bytes += n
                return n
            self.resp.close()
            self.resp = None

    def close(self):
        if self.resp is not None:
            self.resp.close()
        super().close()


def in_gulf(recs):
    lat = recs["lat"] / 1e6
    lon = recs["lon"] / 1e6
    return (
        (recs["hex"] != HEAT_TIME_MARKER) & ((recs["hex"] & NON_ICAO_FLAG) == 0)
        & (lat >= GULF_BBOX["lat_min"]) & (lat <= GULF_BBOX["lat_max"])
        & (lon >= GULF_BBOX["lon_min"]) & (lon <= GULF_BBOX["lon_max"])
    )


def process_day(day, mil_hex):
    tag, urls = find_release(day)
    if not tag:
        return day, None
    stream = ChainedParts(urls)
    all_seen, mil_seen = set(), set()
    per_half_all, per_half_mil = [], []
    heatmaps = 0
    try:
        with tarfile.open(fileobj=io.BufferedReader(stream, 1 << 20), mode="r|") as tar:
            for member in tar:
                if "/heatmap/" not in f"/{member.name.lstrip('./')}" or not member.isfile():
                    continue
                data = gzip.decompress(tar.extractfile(member).read())
                recs = np.frombuffer(data[: len(data) // 16 * 16], dtype=REC)
                hexes = np.unique(recs["hex"][in_gulf(recs)])
                mil = hexes[np.isin(hexes, mil_hex)]
                all_seen.update(hexes.tolist())
                mil_seen.update(mil.tolist())
                per_half_all.append(len(hexes))
                per_half_mil.append(len(mil))
                heatmaps += 1
                if heatmaps == HEATMAPS_PER_DAY:
                    break  # stop downloading: the rest is per-aircraft traces
    finally:
        mb = stream.bytes / 1e6
        stream.close()
    return day, (tag, heatmaps, len(all_seen), len(mil_seen),
                 float(np.mean(per_half_all)) if per_half_all else None,
                 float(np.mean(per_half_mil)) if per_half_mil else None, mb)


def main():
    if len(sys.argv) > 1:
        days = sorted({date.fromisoformat(a) for a in sys.argv[1:]})
    else:
        days = sorted({date.fromisoformat(d) + timedelta(days=k) for d, _ in EVENTS for k in WINDOW})
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    have = {r[0] for r in conn.execute("SELECT day FROM adsb_gulf_daily WHERE heatmaps = ?", (HEATMAPS_PER_DAY,))}
    todo = [d for d in days if d.isoformat() not in have]
    print(f"{len(todo)} day(s) to fetch, {len(days) - len(todo)} already complete", flush=True)
    mil_hex = load_military()
    print(f"{len(mil_hex)} military ICAO addresses in tar1090-db", flush=True)
    t0 = time.time()
    total_mb = 0.0
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(process_day, d, mil_hex): d for d in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            d = futures[fut]
            try:
                _, res = fut.result()
            except Exception as exc:
                print(f"{d}: FAILED {exc}", flush=True)
                continue
            if res is None:
                print(f"{d}: no archive release", flush=True)
                continue
            conn.execute("INSERT OR REPLACE INTO adsb_gulf_daily VALUES (?,?,?,?,?,?,?,?)", (d.isoformat(), *res))
            conn.commit()
            total_mb += res[-1]
            el = time.time() - t0
            print(f"{d} {res[0]}: {res[1]} heatmaps, all={res[2]} mil={res[3]} "
                  f"avg/half-hour all={res[4]:.1f} mil={res[5]:.1f}, {res[6]:.0f} MB | "
                  f"{i}/{len(todo)}, ETA {(len(todo) - i) * el / i / 60:.0f} min", flush=True)
    print(f"done: {total_mb / 1e3:.1f} GB downloaded")


if __name__ == "__main__":
    main()
