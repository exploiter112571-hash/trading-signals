#!/usr/bin/env python3
"""Insider buying and selling in the stock-picks watchlist, from SEC Form 4.

Only open-market purchases (code P) and sales (code S) by officers,
directors and 10% owners are kept: grants, option exercises, tax
withholding and gifts say little about what insiders think. Sales under a
pre-arranged 10b5-1 plan are marked, since they are scheduled in advance.

Each trade is tagged when it falls within POST_SIGNAL_DAYS after a pm3-v1
signal fired, which is the one question this adds to the pipeline: do
insiders at energy, tanker, airline and defense names act after escalation?
With few signals so far, treat it as context, not evidence.

Stored in signals.db (insider_tx, insider_seen); fetched at most once a day.
Uses SEC_USER_AGENT like filings.py. ETFs (XLE, JETS, GLD...) file no Form 4.

    python insiders.py              # update (if due) and show the last 30 days
    python insiders.py --force      # update now
    python insiders.py --days 90 --json
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
LOOKBACK_DAYS = 45          # filings fetched per update
UPDATE_EVERY_HOURS = 20
POST_SIGNAL_DAYS = 7
MAX_FORMS_PER_TICKER = 60   # cap per update so a busy issuer can't stall the run

SCHEMA = """
CREATE TABLE IF NOT EXISTS insider_tx (
    accession TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    owner TEXT, role TEXT,
    tx_date TEXT NOT NULL,
    filed TEXT,
    code TEXT NOT NULL,          -- P purchase, S sale
    shares REAL, price REAL, value REAL,
    plan_10b5_1 INTEGER,         -- 1 if the filing marks it as a 10b5-1 plan trade
    PRIMARY KEY (accession, seq)
);
CREATE INDEX IF NOT EXISTS insider_tx_date ON insider_tx(tx_date);
CREATE TABLE IF NOT EXISTS insider_seen (
    accession TEXT PRIMARY KEY,
    ticker TEXT,
    fetched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS insider_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _t(node, path):
    el = node.find(path)
    if el is None:
        return None
    v = el.find("value")
    return (v.text if v is not None else el.text or "").strip() or None


def parse_form4(xml_text, want_ticker=None):
    """Open-market P/S transactions from a Form 4 XML document."""
    root = ET.fromstring(xml_text)
    sym = (_t(root, "issuer/issuerTradingSymbol") or "").upper()
    if want_ticker and sym and sym != want_ticker.upper():
        return []
    owner = _t(root, "reportingOwner/reportingOwnerId/rptOwnerName")
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    roles = []
    if rel is not None:
        if (_t(rel, "isDirector") or "") in ("1", "true"):
            roles.append("director")
        if (_t(rel, "isOfficer") or "") in ("1", "true"):
            roles.append(_t(rel, "officerTitle") or "officer")
        if (_t(rel, "isTenPercentOwner") or "") in ("1", "true"):
            roles.append("10% owner")
    plan_doc = (_t(root, "aff10b5One") or "") in ("1", "true")
    footnotes = " ".join((f.text or "") for f in root.iter("footnote")).lower()
    out = []
    for i, tx in enumerate(root.iter("nonDerivativeTransaction")):
        code = _t(tx, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        shares = float(_t(tx, "transactionAmounts/transactionShares") or 0)
        price = _t(tx, "transactionAmounts/transactionPricePerShare")
        price = float(price) if price else None
        out.append({
            "seq": i, "ticker": sym or (want_ticker or "").upper(), "owner": owner, "role": ", ".join(roles),
            "tx_date": (_t(tx, "transactionDate") or "")[:10], "code": code, "shares": shares, "price": price,
            "value": shares * price if price else None,
            "plan_10b5_1": int(plan_doc or "10b5-1" in footnotes),
        })
    return out


def _watchlist():
    from stock_picks import UNIVERSE
    return sorted({t for grp in UNIVERSE.values() for t in grp})


def due(conn):
    row = conn.execute("SELECT value FROM insider_meta WHERE key = 'last_update'").fetchone()
    return not row or time.time() - float(row[0]) > UPDATE_EVERY_HOURS * 3600


def update(tickers=None, force=False, log=print):
    import filings
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.executescript(SCHEMA)
    if not force and not due(conn):
        conn.close()
        return 0
    ua = filings.user_agent()
    since = (date.today() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    seen = {r[0] for r in conn.execute("SELECT accession FROM insider_seen")}
    added = 0
    for t in tickers or _watchlist():
        cik = filings.cik_for(t, ua)
        if not cik:
            continue  # ETF or not an SEC filer
        sub = filings.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", ua).json()
        r = sub["filings"]["recent"]
        todo = [i for i, f in enumerate(r["form"]) if f == "4" and r["filingDate"][i] >= since
                and r["accessionNumber"][i] not in seen][:MAX_FORMS_PER_TICKER]
        for i in todo:
            acc = r["accessionNumber"][i]
            doc = r["primaryDocument"][i].split("/")[-1]  # drop the xslF345X0N/ rendering prefix
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
            try:
                txs = parse_form4(filings.get(url, ua).text, t)
            except (ET.ParseError, RuntimeError) as exc:
                log(f"{t} {acc}: skipped ({exc})")
                txs = []
            for x in txs:
                conn.execute("INSERT OR REPLACE INTO insider_tx VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (acc, x["seq"], x["ticker"], x["owner"], x["role"], x["tx_date"],
                              r["filingDate"][i], x["code"], x["shares"], x["price"], x["value"], x["plan_10b5_1"]))
                added += 1
            conn.execute("INSERT OR REPLACE INTO insider_seen VALUES (?, ?, ?)", (acc, t, int(time.time())))
        conn.commit()
        if todo:
            log(f"{datetime.now():%Y-%m-%d %H:%M} {t}: {len(todo)} Form 4 filings read")
    conn.execute("INSERT OR REPLACE INTO insider_meta VALUES ('last_update', ?)", (str(time.time()),))
    conn.commit()
    conn.close()
    return added


def fired_days(conn):
    try:
        return [datetime.strptime(d, "%Y-%m-%d").date() for (d,) in
                conn.execute("SELECT signal_day FROM pm_signal WHERE fired = 1")]
    except sqlite3.OperationalError:
        return []


def recent(days=30):
    """Open-market trades in the last `days`, newest first, each tagged with
    the pm3-v1 signal day it follows (if within POST_SIGNAL_DAYS)."""
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
        rows = conn.execute(
            "SELECT ticker, owner, role, tx_date, filed, code, shares, price, value, plan_10b5_1 FROM insider_tx "
            "WHERE tx_date >= ? ORDER BY tx_date DESC, value DESC",
            ((date.today() - timedelta(days=days)).isoformat(),)).fetchall()
        fired = fired_days(conn)
        last = conn.execute("SELECT value FROM insider_meta WHERE key = 'last_update'").fetchone()
        conn.close()
    except sqlite3.Error:
        return {"trades": [], "updated": None}
    keys = ("ticker", "owner", "role", "tx_date", "filed", "code", "shares", "price", "value", "plan_10b5_1")
    trades = []
    for row in rows:
        x = dict(zip(keys, row))
        d = datetime.strptime(x["tx_date"], "%Y-%m-%d").date()
        after = [f for f in fired if 0 <= (d - f).days <= POST_SIGNAL_DAYS]
        x["after_signal"] = after[-1].isoformat() if after else None
        trades.append(x)
    return {"trades": trades, "updated": float(last[0]) if last else None}


def summary(trades):
    """Per-ticker totals: [(ticker, buys $, discretionary sells $, 10b5-1 plan sells $, n)]."""
    agg = {}
    for x in trades:
        a = agg.setdefault(x["ticker"], [0.0, 0.0, 0.0, 0])
        a[0 if x["code"] == "P" else 2 if x["plan_10b5_1"] else 1] += x["value"] or 0
        a[3] += 1
    return sorted(((t, *v) for t, v in agg.items()), key=lambda r: -(r[1] + r[2] + r[3]))


def grouped(trades):
    """Merge one person's same-day, same-side trades into a single line."""
    out = {}
    for x in trades:
        k = (x["tx_date"], x["ticker"], x["owner"], x["code"], x["plan_10b5_1"])
        g = out.setdefault(k, dict(x, n=0, value=0.0, shares=0.0))
        g["n"] += 1
        g["shares"] += x["shares"] or 0
        g["value"] += x["value"] or 0
    return sorted(out.values(), key=lambda g: (g["tx_date"], g["value"]), reverse=True)


def fmt_trade(x):
    side = "BUY " if x["code"] == "P" else "SELL"
    val = f"${x['value']:,.0f}" if x["value"] else f"{x['shares']:,.0f} sh"
    plan = " (10b5-1 plan)" if x["plan_10b5_1"] else ""
    plan += f" [{x['n']} trades]" if x.get("n", 1) > 1 else ""
    sig = f"  <- {POST_SIGNAL_DAYS}d after signal {x['after_signal']}" if x["after_signal"] else ""
    return f"{x['tx_date']} {x['ticker']:<5} {side} {val:>14}  {x['owner']} ({x['role'] or 'insider'}){plan}{sig}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--force", action="store_true", help="update from SEC now")
    ap.add_argument("--no-update", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="only log updates (for cron)")
    a = ap.parse_args()
    if not a.no_update:
        try:
            n = update(force=a.force)
            if n:
                print(f"{datetime.now():%Y-%m-%d %H:%M} stored {n} open-market trades")
        except RuntimeError as exc:
            print(f"{datetime.now():%Y-%m-%d %H:%M} update failed: {exc}")
    if a.quiet:
        return
    r = recent(a.days)
    if a.json:
        print(json.dumps(r, indent=2))
        return
    if not r["trades"]:
        print(f"No open-market insider trades in the watchlist in the last {a.days} days.")
        return
    print(f"{'':5} {'buys':>14} {'sells':>14} {'plan sells':>14}")
    for t, b, sd, sp, n in summary(r["trades"]):
        print(f"{t:<5} {b:>14,.0f} {sd:>14,.0f} {sp:>14,.0f}  ({n} trades)")
    print()
    for x in grouped(r["trades"]):
        print(fmt_trade(x))


if __name__ == "__main__":
    main()
