#!/usr/bin/env python3
"""Backfill daily price history of Gulf/Iran escalation markets on
Polymarket (open and resolved, 2023 onwards) into research.db, so the
market component can be tested over the 2024-2026 Iran conflicts rather
than the weeks the live poller has recorded.

1. Find events via Gamma /public-search (events_status=all) for several
   queries, keep markets whose question is Gulf/Iran-relevant and has
   >= MIN_VOLUME traded.
2. Give each market a direction: +1 if YES means escalation (strikes,
   attacks, closures, ceasefire ending), -1 if YES means de-escalation
   (ceasefire, deal, talks), 0 = unclear (excluded from the index, e.g.
   leadership questions or oil-price markets, which just mirror oil).
   The live scorer averages raw deltas of every keyword match, so a rising
   ceasefire market and a rising strike market cancel out; signing fixes it.
3. Fetch the YES token's daily price history from the CLOB
   (/prices-history, interval=max, fidelity=1440 -- resolved markets only
   serve daily points, stamped 00:00 UTC).

Tables: pm_markets, pm_daily. Resumable: markets with history are skipped.
Usage: python3 research/backfill_polymarket_history.py
"""

import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import sys

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # polymarket_history at the repo root
import polymarket_history  # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
SEARCH_URL = "https://gamma-api.polymarket.com/public-search"
HISTORY_URL = polymarket_history.URL  # was clob.polymarket.com/prices-history, retired ~2026-12-10
QUERIES = ["iran", "hormuz", "khamenei", "houthi", "red sea", "tanker", "strait",
           "saudi", "qatar", "uae", "oman", "kuwait", "bahrain", "yemen", "irgc", "gulf"]
MAX_PAGES = 60
MIN_VOLUME = 50_000
WORKERS = 6
TIMEOUT = 30

RELEVANT = re.compile(
    r"\b(iran\w*|hormuz|khamenei|irgc|houthi\w*|red sea|tanker\w*|persian gulf|gulf of oman|"
    r"saudi|qatar|uae|united arab emirates|oman|kuwait|bahrain|yemen\w*|tehran|fordow|natanz)\b", re.I)
# Checked in order; first match wins.
DIRECTION_RULES = [
    (+1, r"ceasefire (ends|broken|collapse)|(ceasefire|truce)\b.*\bends? before|resumes? (strikes|attacks|war)"),
    (-1, r"ceasefire|truce|peace|deal|agreement|accord|talks|negotiat|diplomatic|meeting|sanctions? relief|returns? to normal|"
         r"lifted|reopen|conflict ends|end of military|ends military|normali[sz]|withdraw(s|al)? (troops|forces)"),
    (+1, r"strike|attack|war\b|invade|invasion|enter|ground operation|target|bomb|missile|drone|close[sd]? |"
         r"closure|blockade|airspace|military action|declare war|nuke|nuclear weapon|seize|mines?\b|"
         r"fees|test|withdraw from the npt|withdraw.*npt|kill|assassinat|hostage|cyberattack|blackout|cables"),
]
# "Which date / where / who" markets are mutually exclusive options:
# probability moves between options, not up or down with escalation.
MULTI_OPTION = re.compile(r"\bnext\b.*\b(be|on|in)\b|\bon (january|february|march|april|may|june|july|"
                          r"august|september|october|november|december|monday|tuesday|wednesday|thursday|"
                          r"friday|saturday|sunday)\b|\battend\b|\bwho will\b|\bwhere will\b", re.I)
EXCLUDE = re.compile(r"\b(price|\$\d|above|below|hit \$|close at|largest company|election|elected|"
                     r"president of|prime minister|world cup|fifa|match|vs\.|out as|leader|supreme leader|"
                     r"pahlavi|mojtaba|minister|visit|say|tweet|mention)\b", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS pm_markets (
    token TEXT PRIMARY KEY,      -- YES outcome CLOB token id
    market_id TEXT, question TEXT, event_title TEXT,
    direction INTEGER,           -- +1 escalation, -1 de-escalation, 0 unclear
    volume REAL, start_date TEXT, end_date TEXT, closed INTEGER,
    n_days INTEGER               -- history points fetched (NULL = not yet)
);
CREATE TABLE IF NOT EXISTS pm_daily (
    token TEXT NOT NULL, ts INTEGER NOT NULL, p REAL NOT NULL,
    PRIMARY KEY (token, ts)
);
"""


def classify(question):
    if EXCLUDE.search(question) or MULTI_OPTION.search(question):
        return 0
    for direction, pattern in DIRECTION_RULES:
        if re.search(pattern, question, re.I):
            return direction
    return 0


def search_markets(session):
    found = {}
    for q in QUERIES:
        for page in range(1, MAX_PAGES + 1):
            for attempt in range(3):
                try:
                    r = session.get(SEARCH_URL, params={"q": q, "limit_per_type": 50, "events_status": "all",
                                                        "page": page}, timeout=TIMEOUT)
                    r.raise_for_status()
                    data = r.json()
                    break
                except (requests.RequestException, ValueError):
                    time.sleep(3 * (attempt + 1))
            else:
                print(f"search '{q}' page {page}: giving up")
                break
            for ev in data.get("events") or []:
                for m in ev.get("markets") or []:
                    question = m.get("question") or ""
                    if float(m.get("volumeNum") or m.get("volume") or 0) < MIN_VOLUME:
                        continue
                    if not RELEVANT.search(question) and not RELEVANT.search(ev.get("title") or ""):
                        continue
                    try:
                        outcomes = json.loads(m.get("outcomes") or "[]")
                        tokens = json.loads(m.get("clobTokenIds") or "[]")
                    except ValueError:
                        continue
                    if outcomes[:1] != ["Yes"] or not tokens:
                        continue
                    found[tokens[0]] = (
                        tokens[0], str(m.get("id")), question, ev.get("title"), classify(question),
                        float(m.get("volumeNum") or m.get("volume") or 0),
                        (m.get("startDate") or "")[:10], (m.get("endDate") or "")[:10], int(bool(m.get("closed"))),
                    )
            if not (data.get("pagination") or {}).get("hasMore"):
                break
        print(f"query '{q}': {len(found)} relevant markets so far", flush=True)
    return found


def fetch_history(token):
    """(token, [(ts, price, resolution_seconds)]): daily buckets for the whole
    history plus the latest tick, as interval=max&fidelity=1440 gave before."""
    try:
        return token, polymarket_history.history(token, interval="max", bucket_seconds=86400, timeout=TIMEOUT)
    except polymarket_history.HistoryError as exc:
        raise RuntimeError(str(exc)) from exc


MIDNIGHT_SLACK = 15 * 60  # the old endpoint stamped daily points a few seconds after 00:00


def store_history(conn, token, hist):
    """Write one market's history, keeping ONE daily point per day: the old
    endpoint stamped them at 00:00:xx, the new one at 00:00:00, so a day that
    already has a point has that row's price replaced (as the old code
    replaced it on every run) instead of gaining a second point. Intraday
    ticks are stored as before. Returns the number of daily points."""
    have = {ts // 86400: ts for (ts,) in conn.execute(
        "SELECT ts FROM pm_daily WHERE token = ? AND ts % 86400 < ?", (token, MIDNIGHT_SLACK))}
    daily = 0
    for ts, p, res in hist:
        if ts % 86400 < MIDNIGHT_SLACK:
            if res == 0 and ts // 86400 in have:
                continue  # a tick just after midnight: the day's daily point is already there
            conn.execute("INSERT OR REPLACE INTO pm_daily VALUES (?,?,?)", (token, have.get(ts // 86400, ts), p))
            have.setdefault(ts // 86400, ts)
            daily += res == 86400
        else:
            conn.execute("INSERT OR REPLACE INTO pm_daily VALUES (?,?,?)", (token, ts, p))
    return daily


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    session = requests.Session()
    found = search_markets(session)
    for row in found.values():
        # Keep n_days for already-fetched markets; refresh metadata.
        conn.execute(
            "INSERT INTO pm_markets (token, market_id, question, event_title, direction, volume, start_date, "
            "end_date, closed) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET "
            "question=excluded.question, event_title=excluded.event_title, direction=excluded.direction, "
            "volume=excluded.volume, end_date=excluded.end_date, closed=excluded.closed", row)
    conn.commit()
    counts = dict(conn.execute("SELECT direction, COUNT(*) FROM pm_markets GROUP BY direction").fetchall())
    print(f"{len(found)} markets: escalation {counts.get(1, 0)}, de-escalation {counts.get(-1, 0)}, "
          f"unclear/excluded {counts.get(0, 0)}", flush=True)

    # Open markets are always refreshed; closed ones only once.
    todo = [r[0] for r in conn.execute(
        "SELECT token FROM pm_markets WHERE direction != 0 AND (n_days IS NULL OR closed = 0)")]
    print(f"fetching daily history for {len(todo)} markets", flush=True)
    done = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for fut in as_completed([pool.submit(fetch_history, t) for t in todo]):
            try:
                token, hist = fut.result()
            except Exception as exc:
                print(f"history failed: {exc}")
                continue
            n = store_history(conn, token, hist)
            conn.execute("UPDATE pm_markets SET n_days = ? WHERE token = ?", (n, token))
            done += 1
            if done % 50 == 0:
                conn.commit()
                print(f"{done}/{len(todo)} histories", flush=True)
    conn.commit()
    print(f"done at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC: {done} histories stored")
    return done, len(todo)


if __name__ == "__main__":
    main()
