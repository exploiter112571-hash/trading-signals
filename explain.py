#!/usr/bin/env python3
"""Explain an alert in plain English and send it to Telegram right after it.

Two triggers, each started in the background so the alert itself is never
delayed or blocked:
  - scorer.py, when the score crosses ALERT_THRESHOLD from below:
        explain.py score
  - pm_daily_signal.py, when pm3-v1 fires for a newly logged day:
        explain.py signal --day YYYY-MM-DD

The explanation comes from Claude using only pipeline data (the same context
as ask.py, plus the last 24 h of component history and the lens for BNO, XLE
and the portfolio's holdings), then every figure in it is checked against
that data in code (factcheck.py) and the result is appended.

At most one explanation per score crossing within COOLDOWN_HOURS and one per
signal day (table `alert_explain`). If Claude is unavailable, a one-line
"explanation unavailable" note is sent instead so a silent failure is visible.

    python explain.py score --dry-run     # print, don't send or record
    python explain.py signal --day 2026-12-01 --force
"""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
LOG_PATH = HERE / "explain.log"
COOLDOWN_HOURS = 6
USE_IBKR = os.environ.get("EXPLAIN_IBKR", "1") == "1"  # portfolio from IB Gateway paper positions
ALWAYS_LENS = ["BNO", "XLE"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_explain (
    kind TEXT NOT NULL,          -- 'score' or 'signal'
    key TEXT NOT NULL,           -- score: alert ts; signal: signal_day
    ts INTEGER NOT NULL,
    text TEXT,
    factcheck TEXT,
    error TEXT,
    PRIMARY KEY (kind, key)
);
"""

SYSTEM = """You explain an alert from a Gulf/Strait of Hormuz geopolitical-risk monitoring pipeline to the person who runs it. Use only the data sections in the user turn; each has an id like [score].

Write at most 120 words, plain text for a Telegram message, no headings:
1. One sentence: what triggered the alert.
2. Which components or markets moved, with figures, and the headlines that most plausibly explain it.
3. What the lens and portfolio sections say about the person's positions and BNO/XLE, as past in-sample behaviour with the event count, never as a forecast.

Rules: only figures that appear in the sections; cite the section id in brackets after each figure; if the data doesn't explain the move, say so plainly; if the coverage section shows a gap in the last 24 hours, mention it. Monitoring output, not investment advice: no buy/sell instructions."""


def spawn(*args):
    """Start explain.py detached so the caller (cron job) finishes at once."""
    with open(LOG_PATH, "a") as log:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *args],
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True, cwd=HERE)


def recent(conn, kind, key):
    if kind == "signal":
        return conn.execute("SELECT 1 FROM alert_explain WHERE kind = 'signal' AND key = ?", (key,)).fetchone()
    return conn.execute("SELECT 1 FROM alert_explain WHERE kind = 'score' AND ts >= ?",
                        (int(time.time()) - COOLDOWN_HOURS * 3600,)).fetchone()


def component_history(conn, hours=24):
    """Hourly component points over the last `hours`, oldest first."""
    since = int(time.time()) - hours * 3600
    out, last_hour = [], None
    for ts, score, comps in conn.execute(
            "SELECT ts, score, components FROM signals WHERE ts >= ? ORDER BY ts", (since,)):
        hour = ts // 3600
        if hour == last_hour:
            continue
        last_hour = hour
        c = json.loads(comps)
        out.append({"time": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)), "score": round(score, 1)}
                   | {k: v.get("points") for k, v in c.items() if isinstance(v, dict) and "points" in v})
    return out


def trigger_text(kind, day, conn):
    if kind == "signal":
        row = conn.execute("SELECT pm3_z, n_active FROM pm_signal WHERE signal_day = ?", (day,)).fetchone()
        z = f"{row[0]:.2f}" if row else "?"
        return (f"The frozen pm3-v1 escalation signal fired for US trading day {day}: 3-day Polymarket "
                f"escalation z = {z} (threshold 1.5). The rule goes long BNO and XLE at the next US close for "
                f"5 trading days. Explain what drove it.")
    row = conn.execute("SELECT score FROM signals ORDER BY ts DESC LIMIT 1").fetchone()
    return (f"The Gulf escalation score crossed the alert line (98, the top 2% of days since Sep 2024) and is "
            f"now {row[0]:.1f}: the 3-day signed Polymarket escalation index is unusually high. Explain which "
            f"markets drove it.")


def build(kind, day, conn):
    import ask
    holdings = []
    if USE_IBKR:
        try:
            import portfolio
            holdings = list(portfolio.read_ibkr())
        except Exception:
            holdings = []  # gateway down: the context just has no portfolio section
    question = trigger_text(kind, day, conn)
    S = ask.build_context(question, ALWAYS_LENS + holdings, use_portfolio=True, portfolio_ibkr=USE_IBKR)
    S["component_history_24h"] = component_history(conn)
    return question, S


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("kind", choices=["score", "signal"])
    ap.add_argument("--day", help="signal day (kind=signal)")
    ap.add_argument("--force", action="store_true", help="ignore the cooldown / already-explained check")
    ap.add_argument("--dry-run", action="store_true", help="print only: don't send to Telegram or record")
    a = ap.parse_args()
    if a.kind == "signal" and not a.day:
        ap.error("--day is required for kind=signal")
    import ask
    import factcheck
    from scorer import send_telegram_message

    print(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} explain {a.kind} {a.day or ''}", flush=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.executescript(SCHEMA)
    key = a.day if a.kind == "signal" else str(int(time.time()))
    if not a.force and recent(conn, a.kind, key):
        print("already explained recently; skipping")
        return
    question, S = build(a.kind, a.day, conn)
    ctx = ask.render_context(S)
    text = err = fc = None
    try:
        text = ask.call_claude(SYSTEM, f"{ctx}\n\nAlert: {question}", max_tokens=4000)
        fc = factcheck.check(text, ctx, question)
        message = f"Why ({'signal' if a.kind == 'signal' else 'score alert'}):\n{text}\n\n{factcheck.note(fc)}"
    except RuntimeError as exc:
        err = str(exc)
        message = f"(Alert explanation unavailable: {err})"
    print(message)
    if a.dry_run:
        return
    sent = send_telegram_message(message[:3900])
    print("telegram: sent" if sent else "telegram: NOT sent")
    conn.execute("INSERT OR REPLACE INTO alert_explain VALUES (?, ?, ?, ?, ?, ?)",
                 (a.kind, key, int(time.time()), text, json.dumps(fc) if fc else None, err))
    conn.commit()


if __name__ == "__main__":
    main()
