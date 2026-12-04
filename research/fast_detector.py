#!/usr/bin/env python3
"""Is a faster Polymarket detector earlier than the current score?

The event timing study (EVENT_TIMING*.md) found the score (pm-pctl-v1),
built on a 3-day sum, often fires after Brent moves. This tests two faster
versions of the same signed index. Definitions and the verdict rule were
fixed on 2026-12-04, before any result was computed.

Candidates (hourly, UTC, on the hour):
* fast6 and fast24: the signed sqrt(volume)-weighted average change in YES
  price over the last W = 6 or 24 hours, across the Gulf markets in
  research.db (pm_markets, direction != 0). A market counts at hour h if it
  has a price at h and at h-W (newest hourly CLOB point no more than 2 h old
  at each), both within [0.02, 0.98], and its end date is more than 2 days
  after h (the pm3-v1 filters). At least 3 markets are needed.
* Fires at hour h when the index is >= the 99th percentile of all its
  earlier hourly values (top 1% of hours; needs 30 days of earlier values).
  Only past data is used.

Comparison: the current score's elevated band (>= 90), rebuilt hour by hour
by research/event_timing.py:score_series, on the same 8 events and windows
(D-3 to D+3), with the same three Brent move definitions (first, largest,
from_d-1; see event_timing.py).

False alarms: the share of UTC days outside every event window (D-3..D+3)
on which the candidate fires, over the days it can fire.

Verdict per candidate, fixed in advance. It is FASTER only if ALL hold:
  1. under both 'largest' and 'from_d-1', it is ahead of Brent in more
     events than the score's elevated band, and its median lead is higher;
  2. it fires in at least 5 of the 8 event windows;
  3. it fires on at most 5% of non-event days.
Otherwise NOT FASTER. If both pass, the one with fewer false alarms is
preferred. 8 events is a small sample: a pass is grounds for a forward test
alongside the score, not for replacing it.

Usage: python3 research/fast_detector.py   (writes research/FAST_DETECTOR.md;
hourly prices cached in research/event_timing.db)
"""

import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import event_timing as et  # noqa: E402
import pm_signal  # noqa: E402

OUT = HERE / "FAST_DETECTOR.md"
HOUR, DAY = 3600, 86400
CHUNK = 14 * DAY            # CLOB refuses longer hourly ranges
MAX_AGE = 2 * HOUR
WINDOWS = {"fast6": 6, "fast24": 24}
PCTL = 0.99
MIN_PRIOR_HOURS = 30 * 24
MIN_MARKETS = 3
WORKERS = 4


def fetch_chunk(token, start):
    for attempt in range(5):
        try:
            r = requests.get(et.HISTORY_URL, params={"market": token, "startTs": start,
                                                     "endTs": start + CHUNK, "fidelity": 60}, timeout=30)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            return token, start, [(int(h["t"]), float(h["p"])) for h in r.json().get("history") or []]
        except (requests.RequestException, ValueError, KeyError):
            time.sleep(3 * (attempt + 1))
    return token, start, None


def load_hourly(markets, cache):
    cache.execute("CREATE TABLE IF NOT EXISTS chunks (token TEXT, start INTEGER, PRIMARY KEY (token, start))")
    now = int(time.time())
    todo = []
    for tok, first, last in markets[["token", "first", "last"]].itertuples(index=False):
        for start in range(int(first) - DAY, min(int(last) + DAY, now), CHUNK):
            todo.append((tok, start))
    have = set(cache.execute("SELECT token, start FROM chunks").fetchall())
    todo = [x for x in todo if x not in have]
    print(f"hourly history: {len(todo)} chunks to fetch ({len(have)} cached)", flush=True)
    failed = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for i, (tok, start, hist) in enumerate(pool.map(lambda a: fetch_chunk(*a), todo), 1):
            if hist is None:
                failed += 1
                continue
            cache.executemany("INSERT OR IGNORE INTO hourly VALUES (?, ?, ?)", [(tok, t, p) for t, p in hist])
            cache.execute("INSERT OR IGNORE INTO chunks VALUES (?, ?)", (tok, start))
            if i % 200 == 0:
                cache.commit()
                print(f"  {i}/{len(todo)}", flush=True)
    cache.commit()
    if failed:
        print(f"  {failed} chunks failed (left out; rerun to retry)")
    return failed


def build_indexes(markets, cache):
    t0 = int(markets["first"].min()) // HOUR * HOUR
    t1 = int(time.time()) // HOUR * HOUR
    grid = np.arange(t0, t1 + 1, HOUR)
    acc = {k: [np.zeros(len(grid)), np.zeros(len(grid)), np.zeros(len(grid))] for k in WINDOWS}
    for m in markets.itertuples(index=False):
        pts = cache.execute("SELECT t, p FROM hourly WHERE token = ? ORDER BY t", (m.token,)).fetchall()
        if len(pts) < 2:
            continue
        ts = np.array([t for t, _ in pts])
        ps = np.array([p for _, p in pts])
        j = np.searchsorted(ts, grid, side="right") - 1
        ok = (j >= 0)
        jj = np.clip(j, 0, None)
        price = np.where(ok & (grid - ts[jj] < MAX_AGE), ps[jj], np.nan)
        end = pd.to_datetime(m.end_date, errors="coerce")
        live = np.ones(len(grid), bool) if pd.isna(end) else grid < int(end.timestamp()) - 2 * DAY
        w = np.sqrt(max(float(m.volume or 0), 1.0))
        for k, hours in WINDOWS.items():
            prev = np.full(len(grid), np.nan)
            prev[hours:] = price[:-hours]
            valid = (live & ~np.isnan(price) & ~np.isnan(prev)
                     & (price >= pm_signal.P_MIN) & (price <= 1 - pm_signal.P_MIN)
                     & (prev >= pm_signal.P_MIN) & (prev <= 1 - pm_signal.P_MIN))
            acc[k][0][valid] += m.direction * (price[valid] - prev[valid]) * w
            acc[k][1][valid] += w
            acc[k][2][valid] += 1
    out = pd.DataFrame(index=grid)
    for k, (num, den, cnt) in acc.items():
        idx = np.where(cnt >= MIN_MARKETS, num / np.where(den > 0, den, 1), np.nan)
        s = pd.Series(idx, index=grid)
        thr = s.expanding(min_periods=MIN_PRIOR_HOURS).quantile(PCTL).shift(1)
        out[k] = s
        out[k + "_fire"] = (s >= thr) & thr.notna()
        out[k + "_ready"] = thr.notna()
    return out


def first_fire(fire, start, end):
    w = fire[(fire.index >= start) & (fire.index < end)]
    hit = w.index[w.values]
    return int(hit[0]) if len(hit) else None


def lead_stats(rows, det):
    v = [(onset - t) / 60 for t, onset in rows[det] if t is not None and onset is not None]
    return len(v), (sum(x > 0 for x in v)), (float(np.median(v)) if v else float("nan"))


def main():
    src = sqlite3.connect(f"file:{et.RESEARCH_DB}?mode=ro", uri=True)
    markets = pd.read_sql("SELECT m.token, m.direction, m.volume, m.end_date, MIN(d.ts) AS first, MAX(d.ts) AS last "
                          "FROM pm_markets m JOIN pm_daily d USING (token) WHERE m.direction != 0 "
                          "GROUP BY m.token", src)
    src.close()
    cache = sqlite3.connect(et.CACHE_DB)
    cache.executescript("CREATE TABLE IF NOT EXISTS hourly (token TEXT, t INTEGER, p REAL, PRIMARY KEY (token, t));"
                        "CREATE TABLE IF NOT EXISTS fetched (token TEXT, start INTEGER, end INTEGER);")
    failed = load_hourly(markets, cache)
    idx = build_indexes(markets, cache)
    brent = et.brent_hourly()

    # The current score's elevated band, rebuilt as in event_timing.py.
    score_fire = {}
    with tempfile.TemporaryDirectory() as tmpdir:
        for day, name in et.EVENTS:
            print(f"score: {day} {name}", flush=True)
            s = et.score_series(day, cache, tmpdir)
            score_fire[day] = s.score >= et.ELEVATED

    dets = ["score_elevated"] + list(WINDOWS)
    results = {}
    for defn, (desc, find_move) in et.BRENT_DEFS.items():
        rows = {d: [] for d in dets}
        table = []
        for day, name in et.EVENTS:
            d0 = int(pd.Timestamp(day).timestamp())
            start, end = d0 - et.DAYS_BEFORE * DAY, d0 + (et.DAYS_AFTER + 1) * DAY
            onset, ch = find_move(brent, d0)
            cells = []
            for d in dets:
                if d == "score_elevated":
                    sf = score_fire[day]
                    hit = sf.index[sf.values]
                    t = int(hit[0]) if len(hit) else None
                else:
                    t = first_fire(idx[d + "_fire"], start, end)
                rows[d].append((t, onset))
                cells.append(et.lead_text(onset, t, False, brent))
            table.append((name, day, onset, ch, cells))
        results[defn] = (desc, rows, table)

    # False alarms: days outside every event window on which a candidate fires.
    in_window = set()
    for day, _ in et.EVENTS:
        d0 = pd.Timestamp(day)
        in_window |= {(d0 + pd.Timedelta(days=k)).date() for k in range(-et.DAYS_BEFORE, et.DAYS_AFTER + 1)}
    fa = {}
    for k in WINDOWS:
        ready = idx[idx[k + "_ready"]]
        days = pd.to_datetime(ready.index, unit="s").date
        df = pd.DataFrame({"day": days, "fire": ready[k + "_fire"].values})
        per_day = df.groupby("day").fire.any()
        outside = per_day[[d not in in_window for d in per_day.index]]
        fa[k] = (int(outside.sum()), len(outside), float(outside.mean()) if len(outside) else float("nan"))

    verdicts = {}
    for k in WINDOWS:
        ok1 = True
        for defn in ("largest", "from_d-1"):
            rows = results[defn][1]
            _, ahead_k, med_k = lead_stats(rows, k)
            _, ahead_s, med_s = lead_stats(rows, "score_elevated")
            if not (ahead_k > ahead_s and (np.isnan(med_s) or med_k > med_s)):
                ok1 = False
        fired = sum(1 for t, _ in results["first"][1][k] if t is not None)
        ok2 = fired >= 5
        ok3 = fa[k][2] <= 0.05
        verdicts[k] = ("FASTER" if ok1 and ok2 and ok3 else "NOT FASTER", ok1, fired, ok3)

    L = ["# Faster detector test: fast6 / fast24 vs the score's elevated band\n",
         f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/fast_detector.py` "
         "(definitions and verdict rule fixed in its docstring before the first run).\n",
         "Lead = Brent move minus first firing in D-3..D+3; **positive = fired first**. Hourly resolution. "
         f"Candidates fire in the top 1% of their own past hourly values.{' ' + str(failed) + ' price chunks failed to download and are left out.' if failed else ''}\n"]
    for defn, (desc, rows, table) in results.items():
        L += [f"## Brent move = {defn}: {desc}\n",
              "| Event | Day | Brent move | Score ≥ 90 | fast6 | fast24 |", "|---|---|---|---|---|---|"]
        for name, day, onset, ch, cells in table:
            bm = "none found" if onset is None else f"{et.fmt_t(onset)} ({ch:+.1%})"
            L.append(f"| {name} | {day} | {bm} | " + " | ".join(cells) + " |")
        L.append("")
        for d in dets:
            n, ahead, med = lead_stats(rows, d)
            L.append(f"- {d}: fired with a Brent move in {n} of {len(et.EVENTS)}; ahead in {ahead}; "
                     f"median lead {med:+,.0f} min." if n else f"- {d}: never fired with a Brent move.")
        L.append("")
    L.append("## False alarms (days outside all event windows)\n")
    for k, (n, tot, r) in fa.items():
        L.append(f"- {k}: fires on {n} of {tot} days ({r:.1%}).")
    L.append("- Score elevated band (reference): about 10% of days by construction (top 10% of daily pm3_z).\n")
    L.append("## Verdict (rule fixed in advance)\n")
    for k, (v, ok1, fired, ok3) in verdicts.items():
        L.append(f"- **{k}: {v}.** Ahead more often and earlier than the score under both 'largest' and "
                 f"'from_d-1': {'yes' if ok1 else 'no'}; fired in {fired} of 8 windows (need 5); "
                 f"false alarms {fa[k][2]:.1%} (limit 5%): {'ok' if ok3 else 'too many'}.")
    L.append("\n8 events: a pass justifies a forward test next to the score, not replacing it.")
    text = "\n".join(L)
    OUT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
