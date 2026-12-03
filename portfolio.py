#!/usr/bin/env python3
"""Portfolio Gulf-risk exposure: applies lens.py to a set of holdings.

Holdings come from, first match wins:
  --ibkr            positions in the IB Gateway paper account (port 4002)
  --file PATH       a CSV of `ticker,shares` (default: portfolio.csv here,
                    gitignored; a header row is optional)

For each position: market value, weight, and its lens numbers. For the book:
value-weighted escalation beta (move per 1-sigma escalation day) and Brent
beta, and what the past escalation events would have done to it in dollars.
Read-only: never places or changes orders.

    python portfolio.py                 # portfolio.csv
    python portfolio.py --ibkr
    python portfolio.py --json
"""

import argparse
import csv
import json
import math
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FILE = Path(os.environ.get("PORTFOLIO_CSV", HERE / "portfolio.csv"))
IB_PORT = int(os.environ.get("IB_PORT", "4002"))


def read_csv(path):
    holdings = {}
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2 or row[0].strip().startswith("#"):
                continue
            try:
                shares = float(row[1])
            except ValueError:
                continue  # header row
            t = row[0].strip().upper()
            holdings[t] = holdings.get(t, 0) + shares
    return holdings


# Yahoo quotes London listings in pence; everything is converted to USD.
FX_PAIR = {"GBP": "GBPUSD=X", "EUR": "EURUSD=X", "CAD": "CADUSD=X", "HKD": "HKDUSD=X",
           "JPY": "JPYUSD=X", "AUD": "AUDUSD=X"}
YF_SUFFIX = {"GBP": ".L", "EUR": ".PA", "CAD": ".TO", "HKD": ".HK", "JPY": ".T", "AUD": ".AX"}


def yf_symbol(symbol, currency="USD"):
    """IBKR symbol -> Yahoo symbol: 'BP.' (LSE, GBP) -> 'BP.L', 'BRK B' -> 'BRK-B'."""
    base = symbol.rstrip(".").replace(" ", "-")
    if currency == "USD":
        return base.replace(".", "-")
    return base + YF_SUFFIX.get(currency, "")


def currency_of(ticker):
    suffix = {v: k for k, v in YF_SUFFIX.items()}
    for suf, cur in suffix.items():
        if ticker.endswith(suf):
            return cur
    return "USD"


def usd_factors(tickers):
    """Multiplier from a Yahoo last price to USD per ticker (pence -> pounds -> USD)."""
    curs = {t: currency_of(t) for t in tickers}
    need = sorted({FX_PAIR[c] for c in curs.values() if c in FX_PAIR})
    rates = {}
    if need:
        import yfinance as yf
        px = yf.download(need, period="5d", progress=False, auto_adjust=True)["Close"]
        for pair in need:
            col = px[pair] if pair in px else px
            rates[pair] = float(col.dropna().iloc[-1])
    out = {}
    for t, c in curs.items():
        f = rates.get(FX_PAIR.get(c), 1.0) if c != "USD" else 1.0
        out[t] = f / 100 if t.endswith(".L") else f
    return out


def read_ibkr():
    import asyncio
    try:
        asyncio.get_event_loop()
    except RuntimeError:  # worker thread (dashboard): ib_insync needs a loop of its own
        asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_insync import IB
    ib = IB()
    ib.connect("127.0.0.1", IB_PORT, clientId=17, readonly=True, timeout=10)
    try:
        holdings = {}
        for p in ib.positions():
            if p.contract.secType in ("STK", "ETF") and p.position:
                t = yf_symbol(p.contract.symbol, p.contract.currency)
                holdings[t] = holdings.get(t, 0) + float(p.position)
        return holdings
    finally:
        ib.disconnect()


def finite(x):
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def exposure(holdings, lens_rows, usd=None):
    """Pure: holdings {ticker: shares}, lens rows from lens.lens(), optional
    {ticker: multiplier} from a quoted price to USD (default 1)."""
    by = {r["ticker"]: r for r in lens_rows}
    usd = usd or {}
    positions, gross = [], 0.0
    for t, sh in holdings.items():
        r = by.get(t, {"ok": False, "note": "not looked up"})
        price = r.get("last_price")
        price = price * usd.get(t, 1.0) if finite(price) else None
        value = sh * price if finite(price) else None
        if value is not None:
            gross += abs(value)
        positions.append({"ticker": t, "shares": sh, "price": price, "value": value, "lens": r})
    esc = brent = ev = 0.0
    covered = 0.0
    for p in positions:
        r = p["lens"]
        if p["value"] is None or not r.get("ok") or gross == 0:
            p["weight"] = None
            continue
        w = p["value"] / gross  # signed: shorts count against
        p["weight"] = w
        covered += abs(w)
        esc += w * r["escalation_beta"]
        brent += w * r["brent_beta"]
        p["event_pnl"] = p["value"] * r["event_avg"] if finite(r.get("event_avg")) else None
        ev += p["event_pnl"] or 0.0
    contrib = sorted((p for p in positions if p.get("weight") is not None),
                     key=lambda p: abs(p["weight"] * p["lens"]["escalation_beta"]), reverse=True)
    return {
        "gross_value": gross,
        "covered_weight": covered,
        "escalation_beta": esc,           # book return per 1-sigma escalation day
        "escalation_dollars": esc * gross,
        "brent_beta": brent,
        "event_avg_dollars": ev,          # avg $ over 5d after past escalation signals
        "positions": positions,
        "top_drivers": [p["ticker"] for p in contrib[:3]],
        "missing": [p["ticker"] for p in positions if p.get("weight") is None],
    }


def summary_lines(x):
    if not x["positions"]:
        return ["No holdings."]
    lines = [
        f"Gross value ${x['gross_value']:,.0f} (positions with price data)"
        + (f"; not covered: {', '.join(x['missing'])}." if x["missing"] else "."),
        f"On a 1-sigma escalation day the book has historically moved {x['escalation_beta']:+.2%} "
        f"(${x['escalation_dollars']:+,.0f}); Brent beta {x['brent_beta']:+.2f}.",
        f"After past escalation signals (5 trading days) these positions averaged ${x['event_avg_dollars']:+,.0f} in total.",
    ]
    if x["top_drivers"]:
        lines.append("Biggest drivers: " + ", ".join(x["top_drivers"]) + ".")
    return lines


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--ibkr", action="store_true", help="read IB Gateway paper positions")
    src.add_argument("--file", type=Path, default=DEFAULT_FILE)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.ibkr:
        holdings = read_ibkr()
    elif a.file.exists():
        holdings = read_csv(a.file)
    else:
        raise SystemExit(f"No holdings: create {a.file} (lines of `ticker,shares`) or use --ibkr.")
    import lens
    x = exposure(holdings, lens.lens(list(holdings)), usd_factors(list(holdings)))
    if a.json:
        print(json.dumps(x, indent=2, default=str))
        return
    print(f"{'Ticker':<7}{'Shares':>9}{'Value':>12}{'Weight':>8}{'Esc β':>9}{'Brent β':>9}  Past events (5d avg)")
    for p in x["positions"]:
        r = p["lens"]
        if not r.get("ok") or p.get("weight") is None:
            print(f"{p['ticker']:<7}{p['shares']:>9g}  {r.get('note', 'no data')}")
            continue
        ev = "–" if not r["event_n"] else f"{r['event_avg']:+.1%} over {r['event_n']}"
        print(f"{p['ticker']:<7}{p['shares']:>9g}{p['value']:>12,.0f}{p['weight']:>8.1%}"
              f"{r['escalation_beta'] * 100:>8.2f}%{r['brent_beta']:>9.2f}  {ev}")
    print()
    print("\n".join(summary_lines(x)))
    print("In-sample history from lens.py; a description of past behaviour, not a forecast.")


if __name__ == "__main__":
    main()
