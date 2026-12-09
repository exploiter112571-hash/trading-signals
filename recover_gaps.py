#!/usr/bin/env python3
"""Rebuild collector rows for times this PC was off, from public history.

odds   Polymarket's own price history (CLOB prices-history, 15-min points)
       refills the `odds` table on the poller's 15-minute grid for every
       gap longer than 45 minutes, for the markets the poller was tracking
       on either side of the gap. Each slot takes the latest price at or
       before it (no lookahead), no older than STALE_SECONDS.
       Like poller.py, yes_probability is the first outcome's price.

jets, mil_jets  adsb.lol's public daily archive (github.com/adsblol/
       globe_history_YYYY, the heatmap part: every tracked aircraft's
       position every 10 s). For each missing 15-minute slot: distinct
       aircraft with a position in the minute before it (adsb.lol's live API
       also lists aircraft seen in the last minute) inside GULF_BBOX -> jets;
       those flagged military in the tar1090 aircraft database -> mil_jets
       gulf_count. Validated on 2026-12-03 against 14 live polls: military
       Gulf counts match (0-3 either way, one slot off by 1); jets run ~8%
       above Osiris when Osiris got all its tiles, and well above it when
       adsb.lol rate-limited Osiris (73 live vs 116 rebuilt). The worldwide
       military count is left NULL: the public tar1090 database flags only
       ~60% of the aircraft adsb.lol's /v2/mil lists. Only the heatmap files
       are read from each day's archive (0.7-2 GB streamed, rate-capped at
       DOWNLOAD_MBPS so the live collectors keep their bandwidth).

Every rebuilt slot is logged in table `recovered` (tbl, ts, source), so
rebuilt rows can always be told apart from live polls. Safe to re-run: slots
already rebuilt, or with a live poll within half a slot, are skipped.

    python3 recover_gaps.py odds [--validate]
    python3 recover_gaps.py aircraft [--validate YYYY-MM-DD] [--max-days N]
      --validate: rebuild slots the poller DID record and compare, writing nothing
"""

import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
GAMMA = "https://gamma-api.polymarket.com/markets"
CLOB_HISTORY = "https://clob.polymarket.com/prices-history"
SLOT = 15 * 60
GAP = 45 * 60
STALE_SECONDS = 2 * 3600
CHUNK = 7 * 86400
WORKERS = 4

RECOVERED_SCHEMA = """
CREATE TABLE IF NOT EXISTS recovered (
    tbl TEXT NOT NULL,
    ts INTEGER NOT NULL,
    source TEXT NOT NULL,      -- where the rebuilt values came from
    recovered_at INTEGER NOT NULL,
    PRIMARY KEY (tbl, ts)
)
"""


def first_outcome_token(slug, cache):
    """CLOB token of the first outcome (the price poller.py stores), via Gamma."""
    if slug in cache:
        return cache[slug]
    tok = None
    for closed in ("false", "true"):
        try:
            rows = requests.get(GAMMA, params={"slug": slug, "closed": closed}, timeout=20).json()
        except (requests.RequestException, ValueError):
            rows = []
        if rows:
            ids = rows[0].get("clobTokenIds")
            ids = json.loads(ids) if isinstance(ids, str) else ids
            tok = str(ids[0]) if ids else None
            break
    cache[slug] = tok
    return tok


def history(token, start, end):
    points = []
    for a in range(start, end, CHUNK):
        try:
            r = requests.get(CLOB_HISTORY, params={"market": token, "startTs": a - STALE_SECONDS,
                                                   "endTs": min(a + CHUNK, end), "fidelity": 15}, timeout=30)
            r.raise_for_status()
            points += [(int(h["t"]), float(h["p"])) for h in r.json().get("history") or []]
        except (requests.RequestException, ValueError, KeyError):
            return None
    return sorted(set(points))


def value_at(points, t):
    """Latest price at or before t, if no older than STALE_SECONDS."""
    best = None
    for pt, p in points:
        if pt > t:
            break
        best = (pt, p)
    return best[1] if best and t - best[0] <= STALE_SECONDS else None


def odds_gaps(conn):
    polls = [r[0] for r in conn.execute("SELECT DISTINCT ts FROM odds ORDER BY ts")]
    return [(a, b) for a, b in zip(polls, polls[1:]) if b - a > GAP]


def tracked(conn, a, b):
    return dict(conn.execute("SELECT slug, question FROM odds WHERE ts IN (?, ?)", (a, b)).fetchall())


def rebuild(conn, a, b, slots, cache):
    """{slot: [(slug, question, p)]} for the given slots between polls a and b."""
    markets = tracked(conn, a, b)
    out = {t: [] for t in slots}

    def one(item):
        slug, q = item
        tok = first_outcome_token(slug, cache)
        return slug, q, (history(tok, min(slots), max(slots) + 1) if tok else None)

    with ThreadPoolExecutor(WORKERS) as pool:
        for slug, q, pts in pool.map(one, markets.items()):
            if not pts:
                continue
            for t in slots:
                p = value_at(pts, t)
                if p is not None:
                    out[t].append((slug, q, p))
    return out


def recover_odds(conn):
    conn.execute(RECOVERED_SCHEMA)
    done = {r[0] for r in conn.execute("SELECT ts FROM recovered WHERE tbl = 'odds'")}
    cache = {}  # poller stores the YES token; odds hold the first outcome's price: look up properly
    gaps = odds_gaps(conn)
    print(f"{len(gaps)} odds gaps, {sum((b - a) for a, b in gaps) / 86400:.1f} days")
    total = 0
    for a, b in gaps:
        slots = [t for t in range(a + SLOT, b - SLOT // 2, SLOT) if t not in done]
        if not slots:
            continue
        rows = rebuild(conn, a, b, slots, cache)
        now = int(time.time())
        n = 0
        for t, vals in rows.items():
            if not vals:
                continue
            conn.executemany("INSERT INTO odds (ts, slug, question, yes_probability) VALUES (?, ?, ?, ?)",
                             [(t, s, q, p) for s, q, p in vals])
            conn.execute("INSERT OR IGNORE INTO recovered VALUES ('odds', ?, 'polymarket clob prices-history', ?)",
                         (t, now))
            n += 1
        conn.commit()
        total += n
        print(f"  gap {time.strftime('%Y-%m-%d %H:%M', time.gmtime(a))} +{(b - a) / 3600:.0f} h: {n} slots rebuilt")
    print(f"odds: {total} slots rebuilt")


def validate_odds(conn, n_polls=40):
    """Rebuild polls the poller really made (writing nothing) and compare."""
    polls = [r[0] for r in conn.execute("SELECT DISTINCT ts FROM odds ORDER BY ts DESC LIMIT ?", (n_polls + 2,))][::-1]
    a, b = polls[0], polls[-1]
    rows = rebuild(conn, a, b, polls[1:-1], {})
    errs = []
    for t, vals in rows.items():
        real = dict(conn.execute("SELECT slug, yes_probability FROM odds WHERE ts = ?", (t,)).fetchall())
        errs += [abs(p - real[s]) for s, _, p in vals if real.get(s) is not None]
    errs.sort()
    if errs:
        print(f"validated {len(errs)} prices over {len(polls) - 2} real polls: median error "
              f"{errs[len(errs) // 2] * 100:.2f} pp, 90th pct {errs[int(len(errs) * 0.9)] * 100:.2f} pp, "
              f"max {errs[-1] * 100:.2f} pp")


# --- aircraft (adsb.lol daily archive heatmaps) -------------------------------

ARCHIVE = "https://github.com/adsblol/globe_history_{y}/releases/download/v{d}-planes-readsb-prod-0/" \
          "v{d}-planes-readsb-prod-0.tar.aa"
TAR1090_DB = "https://raw.githubusercontent.com/wiedehopf/tar1090-db/csv/aircraft.csv.gz"
HEATMAP_MAGIC = 0x0E7F7C9D
DOWNLOAD_MBPS = 4  # MB/s cap on archive streaming
LIVE_WINDOW = 60  # seconds of positions that count as "currently listed"
GULF = {"lat_min": 22, "lat_max": 30, "lon_min": 48, "lon_max": 58}  # poller.GULF_BBOX


def military_hexes():
    """24-bit addresses with the military flag (dbFlags bit 1) in the tar1090 DB."""
    import csv
    import gzip
    import io
    raw = gzip.decompress(requests.get(TAR1090_DB, timeout=120).content).decode("utf-8", "replace")
    mil = set()
    for row in csv.reader(io.StringIO(raw), delimiter=";"):
        if len(row) > 3 and row[3][:1] == "1":
            try:
                mil.add(int(row[0], 16))
            except ValueError:
                pass
    return mil


def decode_heatmap(raw):
    """[(slice unix time, hexes ndarray, lat ndarray, lon ndarray)] from one
    gzipped readsb heatmap file: int32 quads; a slice starts with
    [MAGIC, ms_hi, ms_lo, interval]; info entries carry no position."""
    import gzip
    import numpy as np
    a = np.frombuffer(gzip.decompress(raw), dtype="<i4")
    a = a[: len(a) // 4 * 4].reshape(-1, 4)
    starts = np.where(a[:, 0] == HEATMAP_MAGIC)[0]
    out = []
    for i, s0 in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(a)
        t = (int(a[s0, 1]) * 4294967296 + (int(a[s0, 2]) & 0xFFFFFFFF)) / 1000
        e = a[s0 + 1:end]
        lat, lon = e[:, 1] / 1e6, e[:, 2] / 1e6
        ok = (np.abs(lat) <= 90) & (np.abs(lon) <= 180)
        out.append((t, e[ok, 0] & 0xFFFFFF, lat[ok], lon[ok]))
    return out


class _Parts:
    """Read a day's split archive (.tar.aa, .tar.ab, ...) as one stream. A
    dropped or stalled connection is resumed where it stopped (HTTP Range),
    up to RETRIES times per part, instead of ending the run."""

    RETRIES = 5

    def __init__(self, urls, get=None):
        self.urls, self.resp = list(urls), None
        self.url, self.offset, self.tries = None, 0, 0
        self.get = get or (lambda url, headers: requests.get(url, stream=True, timeout=60, headers=headers))
        self.t0, self.bytes = time.time(), 0

    def _open(self):
        headers = {"Range": f"bytes={self.offset}-"} if self.offset else {}
        self.resp = self.get(self.url, headers)
        if self.resp.status_code not in (200, 206) or (self.offset and self.resp.status_code != 206):
            self.resp.close()
            self.resp = None
            return False
        self.resp.raw.decode_content = True
        return True

    def read(self, n=-1):
        while True:
            if self.resp is None:
                if self.url is None:
                    if not self.urls:
                        return b""
                    self.url, self.offset, self.tries = self.urls.pop(0), 0, 0
                if not self._open():
                    if self.offset:  # a resume the server refused: give up loudly
                        raise IOError(f"cannot resume {self.url} at byte {self.offset}")
                    self.url, self.urls = None, []  # no such part: the archive ends here
                    return b""
            try:
                chunk = self.resp.raw.read(n if n and n > 0 else 1 << 20)
            except (requests.exceptions.RequestException, OSError,
                    __import__("urllib3").exceptions.HTTPError) as exc:
                self.resp.close()
                self.resp = None
                self.tries += 1
                if self.tries > self.RETRIES:
                    raise
                print(f"    {exc.__class__.__name__} at byte {self.offset} of {self.url.rsplit('/', 1)[-1]}; "
                      f"resuming (try {self.tries} of {self.RETRIES})", flush=True)
                time.sleep(min(60, 5 * 2 ** self.tries))
                continue
            if chunk:
                self.offset += len(chunk)
                self.bytes += len(chunk)
                ahead = self.bytes / (DOWNLOAD_MBPS * 1e6) - (time.time() - self.t0)
                if ahead > 0:
                    time.sleep(ahead)  # stay under the bandwidth cap
                return chunk
            self.resp.close()
            self.resp, self.url = None, None

    def close(self):
        if self.resp is not None:
            self.resp.close()


def day_heatmaps(day):
    """Stream one day's archive, keeping only the heatmap files; stops at the
    first file after them, so the rest is not downloaded when it can be helped."""
    import tarfile
    first = ARCHIVE.format(y=day[:4], d=day.replace("-", "."))
    parts = _Parts([first] + [first[:-2] + s for s in ("ab", "ac", "ad")])
    slices, seen_heatmap = [], False
    try:
        with tarfile.open(fileobj=parts, mode="r|") as tar:
            for m in tar:
                if "/heatmap/" in m.name and m.isfile():
                    seen_heatmap = True
                    slices += decode_heatmap(tar.extractfile(m).read())
                elif seen_heatmap and m.isfile() and "/heatmap/" not in m.name and len(slices) >= 48 * 170:
                    break
    except tarfile.ReadError as exc:
        print(f"  {day}: archive read stopped ({exc}); using the {len(slices)} snapshots read")
    finally:
        parts.close()
    return sorted(slices, key=lambda x: x[0]) or None


def aircraft_at(slices, t, mil):
    """(gulf aircraft, gulf military, military worldwide) listed at time t."""
    import numpy as np
    win = [s for s in slices if t - LIVE_WINDOW < s[0] <= t]
    if not win:
        return None
    hexes = np.concatenate([s[1] for s in win])
    lat = np.concatenate([s[2] for s in win])
    lon = np.concatenate([s[3] for s in win])
    gulf = (lat >= GULF["lat_min"]) & (lat <= GULF["lat_max"]) & (lon >= GULF["lon_min"]) & (lon <= GULF["lon_max"])
    g = set(hexes[gulf].tolist())
    allh = set(hexes.tolist())
    return len(g), len(g & mil), len(allh & mil)


def table_gap_slots(conn, table):
    tss = [r[0] for r in conn.execute(f"SELECT DISTINCT ts FROM {table} ORDER BY ts")]
    done = {r[0] for r in conn.execute("SELECT ts FROM recovered WHERE tbl = ?", (table,))}
    slots = []
    for a, b in zip(tss, tss[1:]):
        if b - a > GAP:
            slots += [t for t in range(a + SLOT, b - SLOT // 2, SLOT) if t not in done]
    return slots


def recover_aircraft(conn, max_days=None):
    conn.execute(RECOVERED_SCHEMA)
    want = {"jets": set(table_gap_slots(conn, "jets")), "mil_jets": set(table_gap_slots(conn, "mil_jets"))}
    days = sorted({time.strftime("%Y-%m-%d", time.gmtime(t)) for v in want.values() for t in v})
    today = time.strftime("%Y-%m-%d", time.gmtime())
    days = [d for d in days if d < today][: max_days or None]  # an archive appears the day after
    print(f"aircraft: {len(want['jets'])} jets and {len(want['mil_jets'])} mil_jets slots over {len(days)} days")
    mil = military_hexes()
    print(f"tar1090 db: {len(mil)} military addresses")
    for day in days:
        t0 = time.time()
        slices = day_heatmaps(day)
        if not slices:
            print(f"  {day}: no archive")
            continue
        now = int(time.time())
        n = {"jets": 0, "mil_jets": 0}
        for t in sorted(want["jets"] | want["mil_jets"]):
            if time.strftime("%Y-%m-%d", time.gmtime(t)) != day:
                continue
            got = aircraft_at(slices, t, mil)
            if not got or got[0] == 0:
                continue
            if t in want["jets"]:
                conn.execute("INSERT INTO jets (ts, aircraft_count) VALUES (?, ?)", (t, got[0]))
                conn.execute("INSERT OR IGNORE INTO recovered VALUES ('jets', ?, 'adsb.lol globe_history heatmap', ?)",
                             (t, now))
                n["jets"] += 1
            if t in want["mil_jets"]:
                conn.execute("INSERT INTO mil_jets (ts, gulf_count, global_count) VALUES (?, ?, NULL)", (t, got[1]))
                conn.execute("INSERT OR IGNORE INTO recovered VALUES ('mil_jets', ?, "
                             "'adsb.lol globe_history heatmap + tar1090-db', ?)", (t, now))
                n["mil_jets"] += 1
        conn.commit()
        print(f"  {day}: {n['jets']} jets, {n['mil_jets']} mil_jets slots ({time.time() - t0:.0f} s)", flush=True)


def validate_aircraft(conn, day):
    slices = day_heatmaps(day)
    mil = military_hexes()
    for table, cols in (("jets", "aircraft_count"), ("mil_jets", "gulf_count, global_count")):
        real = conn.execute(f"SELECT ts, {cols} FROM {table} WHERE date(ts, 'unixepoch') = ? ORDER BY ts",
                            (day,)).fetchall()
        for row in real:
            got = aircraft_at(slices, row[0], mil)
            print(f"{table} {time.strftime('%H:%M', time.gmtime(row[0]))} live {row[1:]}  rebuilt "
                  f"{got[:1] if table == 'jets' else got[1:]}")


def main():
    conn = sqlite3.connect(DB_PATH, timeout=60)
    if sys.argv[1:2] == ["odds"]:
        (validate_odds if "--validate" in sys.argv else recover_odds)(conn)
    elif sys.argv[1:2] == ["aircraft"]:
        if "--validate" in sys.argv:
            validate_aircraft(conn, sys.argv[sys.argv.index("--validate") + 1])
        else:
            m = int(sys.argv[sys.argv.index("--max-days") + 1]) if "--max-days" in sys.argv else None
            recover_aircraft(conn, m)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
