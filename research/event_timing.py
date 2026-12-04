#!/usr/bin/env python3
"""How early does the escalation score fire, relative to the move in Brent?

For each past Gulf escalation event, this rebuilds the live score
(scorer.py, pm-pctl-v1) hour by hour, using only data available at each
hour. It then records how many minutes the alert came before (+) or after (-)
Brent's move.

Definitions, fixed before the first run:

* Events: the 8 in EVENTS below (the jets study's events since 2024-09-01,
  when pm3_z history starts, plus 2025-06-23 Al Udeid from
  validate_signal.py). Window: day D-3 00:00 UTC to D+3 24:00 UTC.
* Score at hour h: every signed market's daily 00:00 UTC points up to day(h)
  (nothing later), plus each market's newest hourly CLOB price in (h-2h, h],
  fed in as if day(h) closed at h. That is exactly what scorer.py does live.
  Score = percentile of that pm3_z among daily pm3_z values before day(h).
* Detector times: the first hour in the window with score >= 98 (alert),
  >= 90 (elevated), and pm3_z >= 1.5 (the pm3-v1 level, read intraday). If
  the condition already holds at the window start, it is flagged.
* Brent move: hourly BZ=F (yfinance; minute data only covers the last 7
  days). Onset = the end of the first hourly bar in the window whose close is
  >= 2% above or below the close 24 h earlier; the sign is recorded.
* Lead = Brent onset - detector time, in minutes. Positive means the
  detector fired first. Resolution is 1 hour on both sides. A "Brent closed"
  flag marks detectors that fired while Brent was not trading (weekends):
  that lead is real, but no one could act on it in Brent until the reopen.

Caveats: 8 events; the 2024 events have only 30-55 days of score history
behind them, so their percentiles are rough.

Follow-up definitions (added 2026-12-04 AFTER seeing the first results, and
fixed before they were run; labelled as follow-ups in their output): the
first definition often picked a Brent wobble days before the event, sometimes
in the other direction. Two alternatives, nothing else changed:
* largest: the hourly bar in the same window with the largest absolute
  change vs the close 24 h earlier (any size).
* from_d-1: the first hourly close >= 2% from 24 h earlier, searching only
  from D-1 00:00 UTC to the window end.
The score, detectors and lead are computed exactly as above.

Usage: python3 research/event_timing.py [first|largest|from_d-1]
  first (default) writes research/EVENT_TIMING.md; the follow-ups write
  research/EVENT_TIMING_<definition>.md. Hourly prices are cached in
  research/event_timing.db.
"""

import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pm_signal  # noqa: E402

RESEARCH_DB = pm_signal.DB_PATH
CACHE_DB = HERE / "event_timing.db"
OUT = HERE / "EVENT_TIMING.md"
HISTORY_URL = "https://clob.polymarket.com/prices-history"

FIRST_DAY = "2024-09-01"
# research/backfill_adsb_gulf.py EVENTS since FIRST_DAY, plus Al Udeid from validate_signal.py.
EVENTS = [
    ("2024-10-01", "Iran missile attack on Israel"),
    ("2024-10-26", "Israel strikes Iran"),
    ("2025-06-13", "Israel strikes Iran"),
    ("2025-06-22", "US strikes Fordow"),
    ("2025-06-23", "Iran strikes Al Udeid"),
    ("2026-02-28", "US and Israel strike Iran"),
    ("2026-04-09", "US forces enter Iran"),
    ("2026-06-07", "Iran closes its airspace"),
]
DAYS_BEFORE, DAYS_AFTER = 3, 3
ALERT, ELEVATED, RULE_Z = 98, 90, 1.5   # scorer.ALERT_THRESHOLD, scorer.ELEVATED_AT, pm3-v1
LIVE_MAX_AGE = 2 * 3600                 # scorer.LIVE_PRICE_MAX_AGE_SECONDS
BRENT_MOVE = 0.02
HOUR = 3600
DAY = 86400


def hourly_prices(token, start, end, cache):
    rows = cache.execute("SELECT t, p FROM hourly WHERE token = ? AND t BETWEEN ? AND ?",
                         (token, start, end)).fetchall()
    if cache.execute("SELECT 1 FROM fetched WHERE token = ? AND start = ? AND end = ?",
                     (token, start, end)).fetchone():
        return rows
    for attempt in range(4):
        try:
            r = requests.get(HISTORY_URL, params={"market": token, "startTs": start, "endTs": end,
                                                  "fidelity": 60}, timeout=30)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            hist = [(int(h["t"]), float(h["p"])) for h in r.json().get("history") or []]
            break
        except (requests.RequestException, ValueError, KeyError):
            time.sleep(3 * (attempt + 1))
    else:
        raise RuntimeError(f"hourly history failed for {token}")
    cache.executemany("INSERT OR IGNORE INTO hourly VALUES (?, ?, ?)", [(token, t, p) for t, p in hist])
    cache.execute("INSERT INTO fetched VALUES (?, ?, ?)", (token, start, end))
    cache.commit()
    return hist


def db_as_of(day_ts, tmpdir):
    """A copy of research.db holding only daily points up to day_ts 00:00 UTC."""
    path = Path(tmpdir) / f"asof_{day_ts}.db"
    if not path.exists():
        conn = sqlite3.connect(path)
        conn.execute(f"ATTACH DATABASE 'file:{RESEARCH_DB}?mode=ro' AS src")
        conn.execute("CREATE TABLE pm_markets AS SELECT * FROM src.pm_markets")
        conn.execute("CREATE TABLE pm_daily AS SELECT * FROM src.pm_daily WHERE ts < ?", (day_ts + 15 * 60,))
        conn.commit()
        conn.close()
    return str(path)


def score_series(event_day, cache, tmpdir):
    d0 = int(pd.Timestamp(event_day).timestamp())
    start, end = d0 - DAYS_BEFORE * DAY, d0 + (DAYS_AFTER + 1) * DAY
    src = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    tokens = [r[0] for r in src.execute(
        "SELECT DISTINCT m.token FROM pm_markets m JOIN pm_daily d ON d.token = m.token "
        "WHERE m.direction != 0 AND d.ts BETWEEN ? AND ?", (start - DAY, end + DAY))]
    src.close()
    prices = {t: hourly_prices(t, start - LIVE_MAX_AGE, end, cache) for t in tokens}
    out = []
    for day_ts in range(start, end, DAY):
        pm_signal.DB_PATH = db_as_of(day_ts, tmpdir)
        base = pm_signal.build_index()
        today = pd.Timestamp(day_ts, unit="s")
        hist = base.pm3_z[base.index < today].dropna()
        for h in range(day_ts + HOUR, day_ts + DAY + 1, HOUR):
            extra = []
            for t, pts in prices.items():
                fresh = [(ts, p) for ts, p in pts if h - LIVE_MAX_AGE < ts <= h]
                if fresh:
                    extra.append((t, day_ts + DAY, max(fresh)[1]))
            idx = pm_signal.build_index(pd.DataFrame(extra, columns=["token", "ts", "p"]))
            z = idx.pm3_z.get(today, np.nan)
            score = 100.0 * float((hist < z).mean()) if pd.notna(z) and len(hist) else np.nan
            out.append((h, z, score, len(extra), len(hist)))
    pm_signal.DB_PATH = RESEARCH_DB
    return pd.DataFrame(out, columns=["t", "z", "score", "n_live", "n_hist"]).set_index("t")


def brent_hourly():
    import yfinance as yf
    px = yf.download("BZ=F", period="730d", interval="1h", progress=False, auto_adjust=True)["Close"]
    s = (px.iloc[:, 0] if isinstance(px, pd.DataFrame) else px).dropna()
    s.index = s.index.tz_convert("UTC")
    # yfinance stamps the bar start; the close is known at the bar end.
    # Epoch seconds whatever the index's unit (pandas 3 may store seconds, not ns).
    s.index = ((s.index + pd.Timedelta(hours=1)) - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)
    return s


def brent_onset(brent, start, end):
    w = brent[(brent.index > start) & (brent.index <= end)]
    for t, p in w.items():
        prior = brent[brent.index <= t - DAY]
        if prior.empty:
            continue
        ch = p / prior.iloc[-1] - 1
        if abs(ch) >= BRENT_MOVE:
            return t, ch
    return None, None


def brent_largest(brent, start, end):
    w = brent[(brent.index > start) & (brent.index <= end)]
    best = (None, None)
    for t, p in w.items():
        prior = brent[brent.index <= t - DAY]
        if prior.empty:
            continue
        ch = p / prior.iloc[-1] - 1
        if best[1] is None or abs(ch) > abs(best[1]):
            best = (t, ch)
    return best


BRENT_DEFS = {
    "first": ("first hourly close in D-3..D+3 at least 2% away from the close 24 h earlier",
              lambda b, d0: brent_onset(b, d0 - DAYS_BEFORE * DAY, d0 + (DAYS_AFTER + 1) * DAY)),
    "largest": ("the hourly close in D-3..D+3 with the largest change from the close 24 h earlier",
                lambda b, d0: brent_largest(b, d0 - DAYS_BEFORE * DAY, d0 + (DAYS_AFTER + 1) * DAY)),
    "from_d-1": ("first hourly close in D-1..D+3 at least 2% away from the close 24 h earlier",
                 lambda b, d0: brent_onset(b, d0 - DAY, d0 + (DAYS_AFTER + 1) * DAY)),
}


def first_time(series, cond):
    hit = series.index[cond.values]
    if not len(hit):
        return None, False
    return int(hit[0]), bool(cond.iloc[0])


def brent_open(brent, t):
    return bool(((brent.index > t - HOUR) & (brent.index <= t + HOUR)).any())


def fmt_t(t):
    return "—" if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%a %d %b %Y %H:%M")


def lead_text(onset, t, at_start, brent):
    if t is None:
        return "never fired"
    if onset is None:
        return "fired; no Brent move"
    mins = (onset - t) // 60
    note = []
    if at_start:
        note.append("already on at window start")
    if not brent_open(brent, t):
        note.append("Brent closed")
    return f"{'+' if mins >= 0 else ''}{mins:,} min" + (f" ({', '.join(note)})" if note else "")


def main(defn="first"):
    desc, find_move = BRENT_DEFS[defn]
    out_path = OUT if defn == "first" else HERE / f"EVENT_TIMING_{defn}.md"
    cache = sqlite3.connect(CACHE_DB)
    cache.executescript("CREATE TABLE IF NOT EXISTS hourly (token TEXT, t INTEGER, p REAL, PRIMARY KEY (token, t));"
                        "CREATE TABLE IF NOT EXISTS fetched (token TEXT, start INTEGER, end INTEGER);")
    brent = brent_hourly()
    rows, leads = [], {"alert": [], "elevated": [], "rule": []}
    with tempfile.TemporaryDirectory() as tmpdir:
        for day, name in EVENTS:
            print(f"{day} {name}", flush=True)
            s = score_series(day, cache, tmpdir)
            d0 = int(pd.Timestamp(day).timestamp())
            onset, ch = find_move(brent, d0)
            times = {k: first_time(s, c) for k, c in (("alert", s.score >= ALERT), ("elevated", s.score >= ELEVATED),
                                                      ("rule", s.z >= RULE_Z))}
            for k, (t, _) in times.items():
                if t is not None and onset is not None:
                    leads[k].append((onset - t) / 60)
            rows.append((day, name, onset, ch, times, s))
    title = "# How early does the score fire? Lead over the Brent move\n" if defn == "first" else \
        f"# How early does the score fire? Follow-up: Brent move = {defn}\n"
    L = [title,
         f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/event_timing.py` "
         + ("(definitions in its docstring, fixed before the first run).\n" if defn == "first" else
          "Follow-up definition chosen AFTER seeing the first results (EVENT_TIMING.md) and fixed before "
          "this run; see the docstring.\n"),
         f"Score rebuilt hour by hour as scorer.py computes it live (pm-pctl-v1), using only data available "
         f"at each hour. Brent move = {desc}. Lead = Brent move minus detector time: **positive = the detector fired "
         "first**. Resolution 1 hour (free Brent data is hourly for past events). Times UTC.\n",
         "| Event | Day | Brent move (24h change) | Alert (≥98) | Lead | Elevated (≥90) | Lead | pm3_z ≥ 1.5 | Lead | Peak score in window |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for day, name, onset, ch, times, s in rows:
        cells = []
        for k in ("alert", "elevated", "rule"):
            t, at_start = times[k]
            cells += [fmt_t(t), lead_text(onset, t, at_start, brent)]
        peak = s.score.max()
        brent_cell = "none found" if onset is None else f"{fmt_t(onset)} ({ch:+.1%})"
        L.append(f"| {name} | {day} | {brent_cell} | " + " | ".join(cells) +
                 f" | {peak:.0f} (history {int(s.n_hist.min())} d) |")
    L.append("")
    for k, label in (("alert", "Alert (≥98)"), ("elevated", "Elevated (≥90)"), ("rule", "pm3_z ≥ 1.5")):
        v = np.array(leads[k])
        if len(v):
            L.append(f"- **{label}:** fired with a Brent move in {len(v)} of {len(rows)} events; median lead "
                     f"{np.median(v):+,.0f} min; ahead of Brent in {int((v > 0).sum())} of {len(v)}.")
        else:
            L.append(f"- **{label}:** never fired alongside a Brent move.")
    L += ["", "Caveats: 8 events. The 2024 events have only 30-55 days of score history behind them. Hourly "
          "data puts ±60 min on every lead. A lead while Brent is closed (weekends) could not be acted on "
          "in Brent until the reopen. The live alert also needs the PC to be awake."]
    text = "\n".join(L)
    out_path.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "first"
    if arg not in BRENT_DEFS:
        sys.exit(f"definition must be one of: {', '.join(BRENT_DEFS)}")
    main(arg)
