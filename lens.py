#!/usr/bin/env python3
"""Gulf-risk lens: how any ticker has behaved against the Polymarket
escalation index (research/pm_signal.py: build_index) and Brent.

For a ticker it reports, over the index history (2024-01 onwards):

  - escalation beta: same-day return per 1-sigma move of the daily index
    (pm_z), from an OLS fit on trading days;
  - Brent beta: daily return per 1% move in Brent futures (BZ=F);
  - escalation events: the trades the frozen rule would have taken on this
    ticker (pm3_z >= 1.5, enter next close, hold 5 trading days, no overlap,
    10 bp round trip), their average and hit rate, against the average of
    every 5-day window over the same span (random entry).

This is a historical description, in-sample for every ticker, from a
handful of events. It is context for a question, not a forecast and not a
trade rule; only pm3-v1 on BNO/XLE has a forward record (docs/SIGNAL_RULE.md).

Results are cached for CACHE_HOURS in signals.db table `lens_cache`.

    python lens.py DAL XOM FRO          # print
    python lens.py --json DAL           # machine-readable
    python lens.py --macro              # oil, gas, gold, volatility, dollar, FX
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "research"))
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))

LENS_VERSION = "lens-v1"
EVENT_Z = 1.5          # same threshold and hold as pm3-v1, so results compare
HOLD_DAYS = 5
COST_ROUND_TRIP = 10 / 1e4
CACHE_HOURS = 24
MIN_OVERLAP_DAYS = 120  # trading days with both a price and an index value

# Macro preset: Yahoo symbols and what they are. Futures are continuous
# front-month series, so multi-day returns include roll effects.
MACRO = {
    "BZ=F": "Brent crude (front month)",
    "CL=F": "WTI crude (front month)",
    "NG=F": "US natural gas (front month)",
    "GC=F": "Gold (front month)",
    "^OVX": "Oil volatility index (OVX)",
    "^VIX": "Equity volatility index (VIX)",
    "DX-Y.NYB": "US dollar index",
    "ILS=X": "USD/ILS (shekels per dollar)",
    "NOK=X": "USD/NOK (krone, a petrocurrency)",
    "^TNX": "US 10-year Treasury yield",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS lens_cache (
    ticker TEXT PRIMARY KEY,
    computed_at INTEGER NOT NULL,
    version TEXT NOT NULL,
    result TEXT NOT NULL
);
"""


def ols_beta(y, x):
    """Slope and its t-stat of y on x (with intercept); NaN if too few points."""
    m = np.isfinite(y) & np.isfinite(x)
    y, x = y[m], x[m]
    n = len(y)
    if n < 30 or np.std(x) == 0:
        return float("nan"), float("nan"), n
    xc = x - x.mean()
    beta = (xc * (y - y.mean())).sum() / (xc ** 2).sum()
    resid = y - y.mean() - beta * xc
    se = np.sqrt((resid ** 2).sum() / (n - 2) / (xc ** 2).sum())
    return float(beta), float(beta / se) if se > 0 else float("nan"), n


def event_trades(signal, price, thr=EVENT_Z, hold=HOLD_DAYS):
    """Rule-style events on one price series: signal on trading day t ->
    enter close(t+1), exit close(t+1+hold); no new entry while one is open.
    `signal` is indexed by calendar day; returns [(entry_date, net_return)]."""
    days = price.index
    sig = signal.reindex(days)
    out, i = [], 0
    while i < len(days) - 1 - hold:
        if sig.iloc[i] >= thr:
            entry, exit_ = price.iloc[i + 1], price.iloc[i + 1 + hold]
            if np.isfinite(entry) and np.isfinite(exit_) and entry > 0:
                out.append((days[i + 1], float(exit_ / entry - 1 - COST_ROUND_TRIP)))
            i += 1 + hold
        else:
            i += 1
    return out


def random_entry_avg(price, hold=HOLD_DAYS):
    r = (price.shift(-hold) / price - 1).dropna() - COST_ROUND_TRIP
    return float(r.mean()) if len(r) else float("nan")


def describe(ticker, idx, px, brent):
    """Pure computation, no network: idx from build_index(), px and brent
    are daily close series indexed by trading day."""
    px = px.dropna()
    ret = px.pct_change()
    aligned = pd.DataFrame({"ret": ret, "pm_z": idx.pm_z.reindex(px.index),
                            "brent": brent.pct_change().reindex(px.index)})
    overlap = int(aligned[["ret", "pm_z"]].dropna().shape[0])
    if overlap < MIN_OVERLAP_DAYS:
        return {"ticker": ticker, "ok": False,
                "note": f"only {overlap} trading days overlap the escalation index (need {MIN_OVERLAP_DAYS})"}
    esc_b, esc_t, n_esc = ols_beta(aligned.ret.values, aligned.pm_z.values)
    br_b, br_t, n_br = ols_beta(aligned.ret.values, aligned.brent.values)
    span = px[(px.index >= idx.index.min()) & (px.index <= idx.index.max() + pd.Timedelta(days=10))]
    trades = event_trades(idx.pm3_z, span)
    rets = np.array([r for _, r in trades])
    base = random_entry_avg(span)
    return {
        "ticker": ticker, "ok": True, "version": LENS_VERSION,
        "from": str(span.index.min().date()), "to": str(span.index.max().date()),
        "escalation_beta": esc_b, "escalation_beta_t": esc_t, "days": n_esc,
        "brent_beta": br_b, "brent_beta_t": br_t,
        "events": [{"entry": str(d.date()), "ret": r} for d, r in trades],
        "event_n": len(rets),
        "event_avg": float(rets.mean()) if len(rets) else None,
        "event_hit": float((rets > 0).mean()) if len(rets) else None,
        "random_avg": base,
        "event_edge": float(rets.mean() - base) if len(rets) else None,
        "last_price": float(px.iloc[-1]),
    }


def verdict(r):
    """One plain-English line; deliberately hedged by sample size."""
    if not r.get("ok"):
        return r.get("note", "no data")
    b, t = r["escalation_beta"], r["escalation_beta_t"]
    if not np.isfinite(t) or abs(t) < 2:
        tone = "no reliable same-day link to escalation news"
    else:
        tone = ("tends to rise" if b > 0 else "tends to fall") + " on escalation days"
    ev = ""
    if r["event_n"]:
        ev = (f"; after {r['event_n']} past escalation signals it averaged {r['event_avg']:+.1%} over "
              f"{HOLD_DAYS}d vs {r['random_avg']:+.1%} for any {HOLD_DAYS}d window")
        if r["event_n"] < 30:
            ev += " (small sample, in-sample)"
    return f"{r['ticker']} {tone}{ev}."


def _download(tickers, start):
    import yfinance as yf
    data = yf.download(sorted(set(tickers) | {"BZ=F"}), start=start, auto_adjust=True, progress=False)["Close"]
    if isinstance(data, pd.Series):
        data = data.to_frame()
    return data


def _cache_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.executescript(SCHEMA)
    return conn


def cached(ticker, max_age_hours=CACHE_HOURS):
    try:
        with _cache_conn() as conn:
            row = conn.execute("SELECT computed_at, version, result FROM lens_cache WHERE ticker = ?",
                               (ticker,)).fetchone()
    except sqlite3.Error:
        return None
    if row and row[1] == LENS_VERSION and time.time() - row[0] < max_age_hours * 3600:
        return json.loads(row[2])
    return None


def lens(tickers, refresh=False):
    """Lens results for each ticker, from cache when fresh. Network on miss."""
    tickers = [t.strip().upper() for t in tickers if t.strip()]
    out = {} if refresh else {t: c for t in tickers if (c := cached(t))}
    todo = [t for t in tickers if t not in out]
    if todo:
        from pm_signal import build_index  # research/; needs research/research.db
        idx = build_index()
        px = _download(todo, (idx.index.min() - pd.Timedelta(days=10)).strftime("%Y-%m-%d"))
        brent = px["BZ=F"] if "BZ=F" in px else pd.Series(dtype=float)
        now = int(time.time())
        with _cache_conn() as conn:
            for t in todo:
                if t not in px or px[t].dropna().empty:
                    out[t] = {"ticker": t, "ok": False, "note": "no price data (unknown ticker?)"}
                    continue
                r = describe(t, idx, px[t], brent)
                r["computed_at"] = now
                out[t] = r
                if r["ok"]:
                    conn.execute("INSERT OR REPLACE INTO lens_cache VALUES (?, ?, ?, ?)",
                                 (t, now, LENS_VERSION, json.dumps(r)))
    for r in out.values():
        r["verdict"] = verdict(r)
    return [out[t] for t in tickers]


def fmt_row(r):
    if not r["ok"]:
        return f"{r['ticker']:<6} {r['note']}"
    ev = "–" if not r["event_n"] else f"{r['event_avg']:+6.1%} ({r['event_n']}, hit {r['event_hit']:.0%})"
    return (f"{r['ticker']:<6} esc β {r['escalation_beta'] * 100:+.2f}%/σ (t {r['escalation_beta_t']:+.1f})  "
            f"Brent β {r['brent_beta']:+.2f}  events {ev}  vs random {r['random_avg']:+.1%}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tickers", nargs="*")
    ap.add_argument("--macro", action="store_true", help="run the macro preset (oil, gas, gold, vol, dollar, FX)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache")
    a = ap.parse_args()
    tickers = a.tickers + (list(MACRO) if a.macro else [])
    if not tickers:
        ap.error("give tickers or --macro")
    res = lens(tickers, refresh=a.refresh)
    if a.json:
        print(json.dumps(res, indent=2))
        return
    for r in res:
        if r["ticker"] in MACRO:
            print(f"{'':7}{MACRO[r['ticker']]}")
        print(fmt_row(r))
        if r["ok"]:
            print("       " + r["verdict"])
    print(f"\nIn-sample history, {EVENT_Z}σ / {HOLD_DAYS}d events as in pm3-v1. Description, not a forecast.")


if __name__ == "__main__":
    main()
