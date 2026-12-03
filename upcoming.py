#!/usr/bin/env python3
"""Coming up: Gulf- and oil-relevant dates for the next few weeks.

Merged from four sources:
  - computed: EIA Weekly Petroleum Status Report (Wednesdays 10:30 ET) and
    the Baker Hughes rig count (Fridays 13:00 ET); both shift around US
    holidays, so treat them as the usual slot;
  - Polymarket: end dates of the open escalation/de-escalation markets the
    signal tracks (research/research.db pm_markets), largest first: when a
    "ceasefire through X" market resolves, the index can jump;
  - Yahoo Finance: next earnings date for the stock-picks watchlist,
    cached a day in signals.db `earnings_cache`;
  - events.json: hand-maintained dates no free feed provides (OPEC+
    meetings, deadlines). Edit it to add your own.

    python upcoming.py              # next 14 days
    python upcoming.py --days 30 --json
"""

import argparse
import json
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
RESEARCH_DB = os.environ.get("RESEARCH_DB", str(HERE / "research" / "research.db"))
EVENTS_FILE = HERE / "events.json"
ET = ZoneInfo("America/New_York")
EARNINGS_CACHE_HOURS = 24
MIN_MARKET_VOLUME = 50_000
MAX_MARKETS = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS earnings_cache (
    ticker TEXT PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    next_date TEXT               -- YYYY-MM-DD, NULL if Yahoo has none (ETFs)
);
"""


def _utc(d, hh, mm, tz=ET):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz).astimezone(timezone.utc)


def weekly(start, end):
    """EIA petroleum report (Wed 10:30 ET) and Baker Hughes rig count (Fri 13:00 ET)."""
    out, d = [], start
    while d <= end:
        if d.weekday() == 2:
            out.append({"date": d.isoformat(), "time_utc": _utc(d, 10, 30).strftime("%H:%M"), "kind": "data",
                        "title": "EIA weekly petroleum inventories",
                        "detail": "US crude/gasoline stocks; usual slot, moves a day after US holidays",
                        "source": "https://www.eia.gov/petroleum/supply/weekly/"})
        if d.weekday() == 4:
            out.append({"date": d.isoformat(), "time_utc": _utc(d, 13, 0).strftime("%H:%M"), "kind": "data",
                        "title": "Baker Hughes US rig count", "detail": "usual slot, earlier before holidays",
                        "source": "https://rigcount.bakerhughes.com/"})
        d += timedelta(days=1)
    return out


DATED = re.compile(r"\s+(?:through|by|before|on|in)\s+(?:the end of\s+)?[A-Z][a-z]+\.?\s+\d{1,2}(?:,\s*\d{4})?\??$")


def series_stem(question):
    """'Israel x Iran ceasefire continues through December 6?' -> 'Israel x Iran ceasefire continues'."""
    return DATED.sub("", question.strip()).rstrip("?")


def collapse_series(rows):
    """rows: [(question, end_date, volume, direction)] sorted by end date. Keep
    the first market of each dated series and note how many more follow."""
    groups = {}
    for q, e, v, d in rows:
        groups.setdefault(series_stem(q), []).append((q, e, v, d))
    out = []
    for stem, g in groups.items():
        q, e, v, d = g[0]
        extra = f"; {len(g) - 1} more in this series through {g[-1][1][:10]}" if len(g) > 1 else ""
        out.append({"date": e[:10], "kind": "market", "title": f"Polymarket resolves: {q}",
                    "detail": f"${v:,.0f} volume; counts as {'escalation' if d > 0 else 'de-escalation'} "
                              f"in the index{extra}",
                    "source": "polymarket", "_volume": sum(x[2] for x in g)})
    out.sort(key=lambda m: -m["_volume"])
    for m in out:
        del m["_volume"]
    return out[:MAX_MARKETS]


def market_ends(start, end):
    try:
        conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True, timeout=10)
        rows = conn.execute(
            "SELECT question, end_date, volume, direction FROM pm_markets WHERE closed = 0 AND direction != 0 "
            "AND volume >= ? AND substr(end_date, 1, 10) BETWEEN ? AND ? ORDER BY end_date",
            (MIN_MARKET_VOLUME, start.isoformat(), end.isoformat())).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    return collapse_series(rows)


def _watchlist():
    try:
        from stock_picks import UNIVERSE
        return sorted({t for grp in UNIVERSE.values() for t in grp})
    except Exception:
        return []


def earnings(start, end, tickers=None):
    tickers = tickers or _watchlist()
    now = int(time.time())
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.executescript(SCHEMA)
        cached = {t: (f, d) for t, f, d in conn.execute("SELECT ticker, fetched_at, next_date FROM earnings_cache")}
    except sqlite3.Error:
        return []
    stale = [t for t in tickers if t not in cached or now - cached[t][0] > EARNINGS_CACHE_HOURS * 3600]
    if stale:
        import yfinance as yf
        for t in stale:
            nd = None
            try:
                cal = yf.Ticker(t).calendar or {}
                dates = cal.get("Earnings Date") or []
                nd = min(dates).isoformat() if dates else None
            except Exception:
                pass  # ETFs have no calendar; Yahoo hiccups just leave it empty until tomorrow
            cached[t] = (now, nd)
            conn.execute("INSERT OR REPLACE INTO earnings_cache VALUES (?, ?, ?)", (t, now, nd))
        conn.commit()
    conn.close()
    return [{"date": d, "kind": "earnings", "title": f"{t} earnings", "detail": "date from Yahoo Finance; may be estimated",
             "source": "yahoo"} for t in tickers if (d := cached[t][1]) and start.isoformat() <= d <= end.isoformat()]


def manual(start, end):
    try:
        events = json.loads(EVENTS_FILE.read_text()).get("events", [])
    except (OSError, ValueError):
        return []
    return [e for e in events if start.isoformat() <= e.get("date", "") <= end.isoformat()]


def upcoming(days=14, today=None, include_earnings=True):
    start = today or date.today()
    end = start + timedelta(days=days)
    items = weekly(start, end) + market_ends(start, end) + manual(start, end)
    if include_earnings:
        items += earnings(start, end)
    order = {"opec": 0, "market": 1, "earnings": 2, "data": 3}
    return sorted(items, key=lambda e: (e["date"], order.get(e["kind"], 9), e.get("time_utc", "")))


def next_manual(after=None):
    """The next hand-maintained event beyond any window (e.g. the next OPEC+ meeting)."""
    after = (after or date.today()).isoformat()
    try:
        events = json.loads(EVENTS_FILE.read_text()).get("events", [])
    except (OSError, ValueError):
        return None
    later = sorted((e for e in events if e.get("date", "") >= after), key=lambda e: e["date"])
    return later[0] if later else None


def fmt(e):
    d = datetime.strptime(e["date"], "%Y-%m-%d").strftime("%a %d %b")
    t = f" {e['time_utc']} UTC" if e.get("time_utc") else ""
    return f"{d}{t}: {e['title']}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    items = upcoming(a.days)
    if a.json:
        print(json.dumps(items, indent=2))
        return
    for e in items:
        print(fmt(e))
    nxt = next_manual(date.today() + timedelta(days=a.days + 1))
    if nxt:
        print(f"\nLater: {fmt(nxt)}")


if __name__ == "__main__":
    main()
