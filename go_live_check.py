#!/usr/bin/env python3
"""Score the pm3-v1 forward record against the pre-registered gates in
docs/GO_LIVE.md, and say how far it has to go.

Writes go_live.md (local and untracked, like track_record.md: the record is
not published) and, with --notify, sends a one-line progress note to
Telegram (counts only, no returns). The verdict is only binding once the
record reaches MIN_TRADES traded signals or EVAL_DEADLINE, whichever is
first; before that every figure is information only, as GO_LIVE.md says.

Trades are scored exactly as track_record.py does (same entry, hold, costs and
one-position rule); this file only adds the gate tests.

    python3 go_live_check.py            # write go_live.md and print it
    python3 go_live_check.py --notify   # also send the progress line
    python3 go_live_check.py --weekly --notify  # cron: hourly, acts once per ISO week
"""

import sqlite3
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

import track_record as tr

HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "go_live.md"

# docs/GO_LIVE.md, fixed 2026-12-09. Changing any of these is a new test.
RECORD_START = "2026-12-01"
MIN_TRADES = 25
EVAL_DEADLINE = date(2028, 12, 31)
P_MAX = 0.05
FILL_GAP_MAX = 0.003      # mean |paper - rule| per trade
TRADED_SHARE_MIN = 0.90   # traded signals with cloud (Alpaca) paper entries
N_RANDOM = 2000
SEED = 7


# --- gate tests (pure, tested) ---------------------------------------------

def trade_returns(trades):
    """Net return per closed trade: equal weight across the rule's tickers."""
    return np.array([np.mean([t[tk] for tk in tr.TICKERS]) for t in trades if t.get("status") == "closed"])


def hold_returns(px, start):
    """5-session returns of an equal-weight hold from every day since start,
    net of costs (for random entry) and gross (for the buy-and-hold bar)."""
    p = px[px.index >= start]
    gross = sum(p[tk].shift(-tr.HOLD_DAYS) / p[tk] - 1 for tk in tr.TICKERS) / len(tr.TICKERS)
    gross = gross.dropna()
    return gross - tr.COST_ROUND_TRIP, gross


def random_entry_p(r, pool, n_random=N_RANDOM, seed=SEED):
    """Share of random-entry samples (same number of trades, drawn from pool)
    whose mean is at least the record's mean (research/pm_signal.py method)."""
    if len(r) == 0 or len(pool) == 0:
        return float("nan")
    rng = np.random.default_rng(seed)
    sims = np.array([rng.choice(pool, len(r)).mean() for _ in range(n_random)])
    return float((sims >= r.mean()).mean())


def evidence_gates(r, pool_net, pool_gross):
    """[(gate, value text, passed)] for gates 1-4 of docs/GO_LIVE.md."""
    mean = r.mean() if len(r) else float("nan")
    p = random_entry_p(r, pool_net)
    rest = np.sort(r)[:-1]
    hold = float(np.mean(pool_gross)) if len(pool_gross) else float("nan")
    return [
        ("1. Average net return per trade > 0", tr.fmt_pct(mean), bool(len(r) and mean > 0)),
        (f"2. Beats random entry, p < {P_MAX}", f"p = {p:.3f}" if np.isfinite(p) else "—",
         bool(np.isfinite(p) and p < P_MAX)),
        ("3. Still > 0 without the best trade", tr.fmt_pct(rest.mean() if len(rest) else float("nan")),
         bool(len(rest) and rest.mean() > 0)),
        ("4. Beats an equal-weight BNO/XLE hold (5-day, gross)", f"{tr.fmt_pct(mean)} vs {tr.fmt_pct(hold)}",
         bool(len(r) and np.isfinite(hold) and mean > hold)),
    ]


def paper_legs(table):
    conn = sqlite3.connect(tr.DB_PATH)
    try:
        return [dict(zip([c[0] for c in cur.description], row)) for cur in
                [conn.execute(f"SELECT * FROM {table}")] for row in cur.fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def fill_gap(trades, legs):
    """Mean |paper net - rule net| over closed paper legs matched to closed rule trades."""
    rule = {(t["signal_day"].date().isoformat(), tk): t[tk]
            for t in trades if t.get("status") == "closed" for tk in tr.TICKERS}
    gaps = []
    for g in legs:
        key = (g["signal_day"], g["symbol"])
        if g["status"] == "closed" and key in rule and g["entry_price"] and g["exit_price"] and g["qty"]:
            cost = ((g.get("entry_commission") or 0) + (g.get("exit_commission") or 0)) / (g["entry_price"] * g["qty"])
            gaps.append(abs(g["exit_price"] / g["entry_price"] - 1 - cost - rule[key]))
    return (float(np.mean(gaps)) if gaps else float("nan")), len(gaps)


def traded_share(trades, legs):
    """Share of traded signals (not skipped by the one-position rule) that
    have a real paper entry (not missed, skipped or errored) on this account."""
    signals = {t["signal_day"].date().isoformat() for t in trades if "entry" in t}
    entered = {g["signal_day"] for g in legs
               if g["status"] in ("entry_placed", "open", "exit_placed", "closed", "stopped")}
    return (len(signals & entered) / len(signals) if signals else float("nan")), len(signals)


def execution_gates(trades, ibkr, alpaca, controls_seen):
    gap, n_gap = fill_gap(trades, alpaca + ibkr)
    share, n_sig = traded_share(trades, alpaca)
    errors = sum(g["status"] == "error" for g in ibkr + alpaca)
    return [
        (f"5. Paper fills within {FILL_GAP_MAX * 100:.1f}% of the rule",
         f"{gap * 100:.2f}% over {n_gap} legs" if n_gap else "no closed paper legs yet",
         bool(n_gap and gap <= FILL_GAP_MAX)),
        (f"6. ≥ {TRADED_SHARE_MIN:.0%} of traded signals entered on the cloud account",
         f"{share:.0%} of {n_sig}" if n_sig else "no traded signals yet",
         bool(n_sig and share >= TRADED_SHARE_MIN)),
        ("7. No error rows in the paper ledgers", f"{errors} error row(s)", errors == 0),
        ("8. Kill switch cycled and test trade completed", controls_seen[1], controls_seen[0]),
    ]


def controls_status():
    """(ok, text) for gate 8, from the kill-switch log and the test ledger."""
    conn = sqlite3.connect(tr.DB_PATH)
    try:
        ks = conn.execute("SELECT value FROM pm_risk_state WHERE key = 'kill_switch_cycled'").fetchone()
    except sqlite3.OperationalError:
        ks = None
    conn.close()
    test = "test trade not started"
    done = False
    for f in sorted(HERE.glob("paper_test.db*")):
        c = sqlite3.connect(f)
        try:
            st = [r[0] for r in c.execute("SELECT status FROM pm_paper_trades")]
        except sqlite3.OperationalError:
            st = []
        c.close()
        if st:
            done = all(s in ("closed", "stopped") for s in st)
            test = f"test trade {'completed' if done else 'running'} ({', '.join(st)})"
    return bool(ks) and done, f"kill switch {'cycled ' + ks[0] if ks else 'not cycled'}; {test}"


# --- report -----------------------------------------------------------------

def main():
    week = "%d-W%02d" % date.today().isocalendar()[:2]
    if "--weekly" in sys.argv:
        from pm_paper_trader import db, state_get
        if state_get(db(), "go_live_check_week") == week:
            return
    record = tr.load_record(tr.RULE_VERSION)
    record = record[record.index >= RECORD_START]
    px = tr.load_prices(RECORD_START)
    trades = tr.evaluate_trades(record, px)
    r = trade_returns(trades)
    traded = sum(1 for t in trades if "entry" in t)
    fires = int(record.fired.sum())
    pool_net, pool_gross = hold_returns(px, RECORD_START)
    today = date.today()
    due = traded >= MIN_TRADES or today >= EVAL_DEADLINE

    ev = evidence_gates(r, pool_net.values, pool_gross.values)
    ex = execution_gates(trades, paper_legs("pm_paper_trades"), paper_legs("pm_paper_trades_alpaca"),
                         controls_status())
    every = all(g[2] for g in ev + ex)
    if not due:
        verdict = (f"**Not due.** {traded} of {MIN_TRADES} traded signals; due at {MIN_TRADES} or on "
                   f"{EVAL_DEADLINE}. Every figure below is information only and cannot start live trading.")
    elif every:
        verdict = "**Due: all gates pass.** pm3-v1 may go live as docs/GO_LIVE.md section 4 sets out."
    else:
        verdict = "**Due: gates fail.** pm3-v1 does not go live (docs/GO_LIVE.md)."

    days = len(record)
    rate = fires / days * 252 if days else float("nan")
    lines = [f"# pm3-v1 go-live check, {today}", "", verdict, "",
             f"Forward record since {RECORD_START}: {days} signal days, {fires} fire(s), {traded} traded, "
             f"{len(r)} closed." + (f" At this pace (~{rate:.0f} fires a year) {MIN_TRADES} traded signals "
                                    f"take about {MIN_TRADES / rate:.1f} years." if fires else ""),
             "", "## Evidence gate", "", "| Gate | Now | Pass |", "|---|---|---|"]
    lines += [f"| {g} | {v} | {'yes' if ok else 'no'} |" for g, v, ok in ev]
    lines += ["", "## Execution gate", "", "| Gate | Now | Pass |", "|---|---|---|"]
    lines += [f"| {g} | {v} | {'yes' if ok else 'no'} |" for g, v, ok in ex]
    lines += ["", "Gates and method: docs/GO_LIVE.md. Trades scored as track_record.py."]
    text = "\n".join(lines) + "\n"
    OUT_PATH.write_text(text)
    print(text)

    if "--notify" in sys.argv:
        from pm_paper_trader import notify
        msg = (f"pm3-v1 go-live check: {traded}/{MIN_TRADES} traded signals ({fires} fires since "
               f"{RECORD_START}). ")
        msg += ("Not due yet; nothing to decide." if not due else
                ("DUE: all gates pass, see go_live.md." if every else "DUE: gates fail; pm3-v1 stays on paper."))
        notify(msg)
    if "--weekly" in sys.argv:
        from pm_paper_trader import db, state_set
        state_set(db(), "go_live_check_week", week)


if __name__ == "__main__":
    main()
