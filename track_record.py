#!/usr/bin/env python3
"""Evaluate the forward record of the frozen signal rule, exactly as
docs/SIGNAL_RULE.md ("Evaluating the forward record") prescribes:

  - every fired signal in signals.db pm_signal is a trade: long BNO and long
    XLE from the close of the next US trading day to 5 trading days later,
    minus 10 bp round trip; no new entry while a position is open;
  - each is compared with the random-entry average over the same period;
  - no fired signal is dropped. Trades still open are listed as open.

It also reports record coverage, which a buyer will check first: signal days
logged on time, logged late (the PC was off; computed_at shows it), and
trading days with no row at all.

Output: track_record.md next to this file (gitignored -- the record stays
local) and the same text on stdout.

Usage: python3 track_record.py [--rule pm3-v1]
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
OUT_PATH = HERE / "track_record.md"

# Must match docs/SIGNAL_RULE.md and pm_daily_signal.py.
RULE_VERSION = "pm3-v1"
HOLD_DAYS = 5
COST_ROUND_TRIP = 10 / 1e4
TICKERS = ["BNO", "XLE"]
ON_TIME_HOURS = 24  # logged within a day of the 00:00 UTC point that defines it


def load_record(rule):
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        "SELECT signal_day, computed_at, rule_version, pm_raw, pm3_z, n_active, fired "
        "FROM pm_signal WHERE rule_version = ? ORDER BY signal_day", conn, params=(rule,))
    conn.close()
    df["signal_day"] = pd.to_datetime(df["signal_day"])
    return df.set_index("signal_day")


def load_prices(start):
    import yfinance as yf
    px = yf.download(TICKERS, start=start, auto_adjust=True, progress=False)["Close"]
    return px.dropna(how="all")


def evaluate_trades(record, px):
    """Walk the fired signals in order, skipping any that fall inside an open
    position (the rule allows one position at a time). Returns one dict per
    trade: entry/exit dates and net return per ticker (NaN while open)."""
    days = px.index
    trades = []
    busy_until = None
    for day, row in record[record.fired == 1].iterrows():
        after = days[days > day]
        if busy_until is not None and day < busy_until:
            trades.append({"signal_day": day, "status": "skipped (position open)"})
            continue
        if len(after) == 0:
            trades.append({"signal_day": day, "pm3_z": row.pm3_z, "status": "pending entry"})
            busy_until = pd.Timestamp.max
            continue
        entry_day = after[0]
        i = days.get_loc(entry_day)
        t = {"signal_day": day, "pm3_z": row.pm3_z, "entry": entry_day}
        if i + HOLD_DAYS < len(days):
            exit_day = days[i + HOLD_DAYS]
            t["exit"], t["status"] = exit_day, "closed"
            for tk in TICKERS:
                t[tk] = px[tk].iloc[i + HOLD_DAYS] / px[tk].iloc[i] - 1 - COST_ROUND_TRIP
            busy_until = exit_day
        else:
            t["status"] = f"open ({len(days) - 1 - i}/{HOLD_DAYS} days)"
            for tk in TICKERS:
                t[tk + "_mtm"] = px[tk].iloc[-1] / px[tk].iloc[i] - 1 - COST_ROUND_TRIP
            busy_until = pd.Timestamp.max
        trades.append(t)
    return trades


def random_entry_avg(px, start):
    """Average 5-day net return from entering on any trading day since the
    record began: the baseline every closed trade is judged against."""
    p = px[px.index >= start]
    out = {}
    for tk in TICKERS:
        r = (p[tk].shift(-HOLD_DAYS) / p[tk] - 1).dropna() - COST_ROUND_TRIP
        out[tk] = (r.mean(), len(r))
    return out


def coverage(record, px):
    """On-time vs late rows, and US trading days in the record's span with no
    row. A row is on time if written within ON_TIME_HOURS of 00:00 UTC on
    the day after its signal day (when its defining price point exists)."""
    due = record.index + pd.Timedelta(days=1)
    written = pd.to_datetime(record.computed_at, unit="s")
    lag_h = (written.values - due.values) / np.timedelta64(1, "h")
    late = record.index[lag_h > ON_TIME_HOURS]
    span = px.index[(px.index >= record.index.min()) & (px.index <= record.index.max())]
    missing = span.difference(record.index)
    return late, lag_h, missing


def cloud_rows():
    """Signal days imported from the cloud runner by cloud_sync.py."""
    conn = sqlite3.connect(DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM pm_signal_origin WHERE source = 'cloud'").fetchone()[0]
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def fmt_pct(x):
    return "—" if x is None or not np.isfinite(x) else f"{x * 100:+.2f}%"


def main():
    rule = sys.argv[sys.argv.index("--rule") + 1] if "--rule" in sys.argv else RULE_VERSION
    record = load_record(rule)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Forward record: {rule}", "",
             f"Generated {now} by `track_record.py` from `signals.db` table `pm_signal`.",
             "Rule and evaluation method: `docs/SIGNAL_RULE.md`. Every fired signal is listed.", ""]
    if record.empty:
        lines.append("No signal days logged yet.")
        return finish(lines)

    px = load_prices((record.index.min() - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
    late, lag_h, missing = coverage(record, px)
    first, last = record.index.min(), record.index.max()
    n_cloud = cloud_rows()

    lines += ["## Coverage", "",
              f"- Signal days logged: **{len(record)}**, {first:%Y-%m-%d} to {last:%Y-%m-%d}",
              f"- Logged on time (within {ON_TIME_HOURS} h): {len(record) - len(late)}; "
              f"logged late (PC was off): {len(late)}"
              + (f" — {', '.join(d.strftime('%Y-%m-%d') for d in late)}" if len(late) else ""),
              f"- Filled in from the cloud runner (GitHub Actions; the laptop was off): {n_cloud}",
              f"- US trading days in that span with no row: {len(missing)}"
              + (f" — {', '.join(d.strftime('%Y-%m-%d') for d in missing)}" if len(missing) else ""),
              f"- Signals fired: {int(record.fired.sum())} "
              f"(max pm3_z so far {record.pm3_z.max():.2f}; threshold 1.5)", ""]

    trades = evaluate_trades(record, px)
    lines += ["## Trades", ""]
    if not trades:
        lines.append("No signal has fired yet, so there is nothing to evaluate. "
                     "At the backtest rate (~15 a year) expect the first within a few weeks; "
                     "a meaningful sample needs roughly a year.")
    else:
        lines += ["| Signal day | pm3_z | Entry close | Exit close | Status | BNO net | XLE net |",
                  "|---|---|---|---|---|---|---|"]
        for t in trades:
            bno = t.get("BNO", t.get("BNO_mtm"))
            xle = t.get("XLE", t.get("XLE_mtm"))
            mtm = " (mark-to-market)" if "BNO_mtm" in t else ""
            z = t.get("pm3_z")
            entry = f"{t['entry']:%Y-%m-%d}" if "entry" in t else "—"
            exit_ = f"{t['exit']:%Y-%m-%d}" if "exit" in t else "—"
            lines.append(f"| {t['signal_day']:%Y-%m-%d} | {'—' if z is None else f'{z:.2f}'} | {entry} | "
                         f"{exit_} | {t['status']} | {fmt_pct(bno)}{mtm} | {fmt_pct(xle)}{mtm} |")

        closed = [t for t in trades if t.get("status") == "closed"]
        base = random_entry_avg(px, first)
        lines += ["", "## Summary (closed trades only)", ""]
        if closed:
            lines += ["| Ticker | Trades | Avg net | Hit rate | Total | Random-entry avg (same period) |",
                      "|---|---|---|---|---|---|"]
            for tk in TICKERS:
                r = np.array([t[tk] for t in closed])
                lines.append(f"| {tk} | {len(r)} | {fmt_pct(r.mean())} | {(r > 0).mean():.0%} | "
                             f"{fmt_pct(r.sum())} | {fmt_pct(base[tk][0])} (n={base[tk][1]}) |")
            if len(closed) < 10:
                lines += ["", f"Only {len(closed)} closed trade(s): far too few to judge. "
                          "The backtest's p ≈ 0.1 came from 7 out-of-sample trades."]
        else:
            lines.append("No closed trades yet.")
    lines += paper_section()
    lines += paper_section("pm_paper_trades_alpaca", "Alpaca paper, cloud runner")
    return finish(lines)


def paper_section(table="pm_paper_trades", title="IBKR paper, `pm_paper_trader.py`"):
    """Broker-recorded paper trades (pm_paper_trader.py): real fills and
    commissions next to the theoretical close-to-close returns above."""
    from pm_paper_trader import STOP_PCT
    conn = sqlite3.connect(DB_PATH)
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone()
    rows = conn.execute(
        "SELECT signal_day, symbol, status, entry_due, qty, entry_price, entry_commission, "
        f"exit_time, exit_price, exit_commission, exit_late, note FROM {table} "
        "ORDER BY signal_day, symbol").fetchall() if has else []
    conn.close()
    out = ["", f"## Paper account fills ({title})", ""]
    if not rows:
        return out + ["No paper trades yet."]
    out += ["| Signal day | Ticker | Status | Entry close | Shares | Entry fill | Exit fill | Commissions | Net |",
            "|---|---|---|---|---|---|---|---|---|"]
    for sd, sym, status, entry_due, qty, ep, ec, _, xp, xc, late, note in rows:
        net = None
        if ep and xp and qty:
            net = ((xp - ep) * qty - (ec or 0) - (xc or 0)) / (ep * qty)
        st = status + (" (late exit)" if late else "") + (f": {note}" if status in ("error", "missed") and note else "")
        comm = (ec or 0) + (xc or 0)
        out.append(f"| {sd} | {sym} | {st} | {entry_due or '—'} | {qty or 0:g} | "
                   f"{'—' if ep is None else f'{ep:.2f}'} | {'—' if xp is None else f'{xp:.2f}'} | "
                   f"{'—' if not comm else f'${comm:.2f}'} | {fmt_pct(net)} |")
    return out + ["", "Paper fills differ from the rule's returns by fill prices, actual commissions "
                  f"and the {STOP_PCT:g}% catastrophe stop. The rule's figures above are the record; "
                  "these show it can be traded at those closes."]


def finish(lines):
    text = "\n".join(lines) + "\n"
    OUT_PATH.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
