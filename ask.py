#!/usr/bin/env python3
"""Ask a question about the pipeline's own data and get an answer from Claude
that uses only that data, citing it.

The context is assembled here, deterministically: latest score and
components, 7-day score stats and coverage, the pm3-v1 forward record, stock
picks, biggest prediction-market moves, recent headlines, the Gulf-risk lens
(lens.py) for tickers named in the question, and portfolio exposure when
portfolio.csv exists. Claude gets no web access: if the data doesn't cover
the question, it has to say so.

Backend (CLAUDE_BACKEND): "auto" (default) runs Claude Code headless
(`claude -p`, no tools) on the logged-in Claude subscription and falls back
to the Anthropic API if that fails; "cli" or "api" forces one. The API uses
the SDK's usual credentials or ANTHROPIC_API_KEY in this repo's .env.

    python ask.py "why is the score 29 when tankers are hitting mines?"
    python ask.py "how exposed is DAL to a Hormuz closure?"
    python ask.py --ticker XOM --ticker FRO "which reacts more to escalation?"
    python ask.py --context-only "..."     # print the context, no API call
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
MODEL = os.environ.get("ASK_MODEL", "claude-opus-5-5")
BACKEND = os.environ.get("CLAUDE_BACKEND", "auto")  # auto | cli | api
CLI_TIMEOUT = int(os.environ.get("CLAUDE_CLI_TIMEOUT", "600"))
MAX_TICKERS = 6
NEWS_HOURS = 72

# Uppercase words that are not tickers in this domain.
NOT_TICKERS = {"IRGC", "GDELT", "VIX", "US", "USA", "UK", "UAE", "OPEC", "LNG", "ETF", "ETFS", "GPS", "GNSS",
               "AIS", "API", "CEO", "IS", "IT", "A", "I", "OK", "AND", "OR", "THE", "WHY", "HOW", "WHAT",
               "NATO", "UN", "EU", "IMF", "WTI", "OSINT", "ADSB", "PM", "SMA", "ET", "UTC", "AM", "ON",
               "IF", "MY", "ME", "DO", "TO", "AT", "IN", "OF", "BE", "NO", "SO", "AN"}

SYSTEM = """You answer questions about a Gulf/Strait of Hormuz geopolitical-risk monitoring pipeline, using only the data sections provided in the user turn. Each section has an id like [score].

How to answer:
- Use only figures that appear in the sections. Never estimate, recall or invent prices, returns, probabilities or events from outside them. If the sections don't contain what the question needs, say exactly what is missing and which part you can answer.
- Cite the section id in square brackets after each figure or claim, e.g. "the score is 28.9 [score]".
- Lens and portfolio figures describe past behaviour in-sample over a small number of escalation events. Present them that way, with the event count, never as a forecast.
- The pm3-v1 forward record is the only out-of-sample evidence; say so when performance comes up. If no signal has fired, say there is no live result yet.
- If the coverage section shows large gaps (the PC was off), mention when it affects the answer.
- This is monitoring output, not investment advice. Describe exposure and history; don't tell the user to buy or sell.
- Be brief: a direct answer first, then the supporting figures. Plain text, short paragraphs or a few bullets."""


def rows(conn, sql, args=()):
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def find_tickers(question, extra=()):
    cands = re.findall(r"\$?\b([A-Z]{2,5}(?:\.[A-Z]{1,2})?)\b", question)
    out = []
    for t in list(extra) + cands:
        t = t.upper().lstrip("$")
        if t not in NOT_TICKERS and t not in out:
            out.append(t)
    return out[:MAX_TICKERS]


def build_context(question, extra_tickers=(), use_portfolio=True, portfolio_ibkr=False):
    import brief
    now = int(time.time())
    d = brief.build(now)  # score, record, picks, odds, news over 7 days (portfolio below)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    latest = rows(conn, "SELECT ts, score, components FROM signals ORDER BY ts DESC LIMIT 1")
    day_ago = rows(conn, "SELECT score FROM signals WHERE ts <= ? ORDER BY ts DESC LIMIT 1",
                   (latest[0][0] - 86400,)) if latest else []
    news = rows(conn, "SELECT title, source, relevance, published_ts FROM news WHERE published_ts >= ? "
                      "ORDER BY relevance DESC, published_ts DESC LIMIT 200", (now - NEWS_HOURS * 3600,))
    picks = rows(conn, "SELECT ticker, grp, action, ret_5d, ret_20d, vs_sma50, regime, rationale "
                       "FROM stock_picks WHERE ts = (SELECT MAX(ts) FROM stock_picks)")
    conn.close()

    def t(ts):
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))

    S = {}
    S["now"] = f"Current time {t(now)}."
    if latest:
        ts, score, comps = latest[0]
        S["score"] = {
            "scored_at": t(ts), "score_0_100": round(score, 1),
            "score_24h_ago": round(day_ago[0][0], 1) if day_ago else None,
            "meaning": ("percentile: share of days since Sep 2024 with a lower 3-day signed Polymarket "
                        "escalation index (pm3_z); components.pm_index has the live pm3_z. Context items "
                        "(jets, gdelt, vix) carry no points: the research found they do not predict."),
            "regimes": "calm < 90 <= elevated < 98 <= high (alert, top 2% of days)",
            "components": json.loads(comps),
        }
    s = d["score"]
    S["week"] = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in s.items() if k not in ("gaps", "max_ts")}
    S["coverage"] = {"window_hours": 168, "hours_without_score_last_7d": round(s["gap_hours"], 1),
                     "gaps": [f"{t(a)} to {t(b)}" for a, b in s["gaps"]],
                     "why": "the pipeline runs on a laptop; nothing is collected while it sleeps"}
    r = d["record"]
    S["forward_record"] = {
        "rule": "pm3-v1, frozen 2026-12-01: if pm3_z >= 1.5, long BNO and XLE at next US close, exit after 5 trading days",
        "days_logged": r["total_days"], "since": r["first_day"], "fired_total": r["fired_total"],
        "fired_days": r["fired_days"], "max_pm3_z": r["max_z"], "recent": r["week"],
        "backtest_note": "backtest out-of-sample: BNO +4.7%/trade, XLE +2.3%/trade over 7 trades, p about 0.09-0.11, not significant",
    }
    S["picks"] = [dict(zip(("ticker", "group", "action", "ret_5d", "ret_20d", "vs_sma50", "regime", "rationale"), p))
                  for p in picks]
    S["picks_changed_7d"] = [f"{a}: {b} -> {c}" for a, b, c in d["picks"]["changes"]]
    S["markets_7d_moves"] = [{"question": qn, "yes_now": round(p, 3), "change_pts": round(dp * 100, 1)}
                             for qn, p, dp in d["odds"]]
    S["upcoming_14d"] = [{k: e.get(k) for k in ("date", "time_utc", "kind", "title", "detail")}
                          for e in __import__("upcoming").upcoming(days=14)]
    import insiders
    ins = insiders.recent(days=30)["trades"]
    if ins:
        S["insider_trades_30d"] = {
            "what": "open-market buys/sells by officers, directors, 10% owners in the watchlist (SEC Form 4); 10b5-1 = pre-scheduled",
            "per_ticker": [dict(zip(("ticker", "buys_usd", "sells_usd", "plan_sells_usd", "n"), r)) for r in insiders.summary(ins)],
            "largest": [{k: x[k] for k in ("tx_date", "ticker", "owner", "role", "code", "value", "plan_10b5_1", "after_signal", "n")}
                        for x in sorted(insiders.grouped(ins), key=lambda g: -(g["value"] or 0))[:10]]}
    S["news"] = [{"title": n[0], "source": n[1], "relevance": n[2], "published": t(n[3])}
                 for n in brief.dedupe_titles(news)[:15]]

    tickers = find_tickers(question, extra_tickers)
    if re.search(r"\b(macro|oil|brent|wti|crude|gas|gold|dollar|shekel|krone|currenc|fx|volatil|ovx|yield|treasur)", question, re.I):
        import lens
        S["macro_lens"] = {"method": "same as lens, on oil, gas, gold, volatility, dollar, FX and yields; futures are front-month",
                           "results": [{k: v for k, v in x.items() if k != "events"} | {"label": lens.MACRO.get(x["ticker"])}
                                       for x in lens.lens(list(lens.MACRO))]}
    if tickers:
        import lens
        S["lens"] = {"method": lens.__doc__.split("This is a historical")[0].strip(),
                     "results": [{k: v for k, v in x.items() if k != "events"} | {"event_entries": [e["entry"] for e in x.get("events", [])]}
                                 for x in lens.lens(tickers)]}
    import filings
    cached_filings = filings.latest_cached(tickers)  # cache only: no SEC fetch or API cost here
    cached_q = filings.latest_cached(tickers, kind="quarterly")
    if cached_q:
        S["earnings_releases"] = {"method": "Claude's reading of each company's latest earnings release; quotes checked verbatim in code",
                                  "results": [{k: v for k, v in r.items() if k not in ("url", "version")}
                                              for r in cached_q.values()]}
    if cached_filings:
        S["filings"] = {"method": "Claude's reading of each company's latest annual report; quotes checked verbatim in code",
                        "results": [{k: v for k, v in r.items() if k not in ("url", "version")}
                                    for r in cached_filings.values()]}
    if use_portfolio:
        x = brief.portfolio_section(use_ibkr=portfolio_ibkr)
        if x and "error" not in x:
            S["portfolio"] = {k: v for k, v in x.items() if k != "positions"} | {
                "positions": [{"ticker": p["ticker"], "shares": p["shares"], "value_usd": p["value"],
                               "weight": p.get("weight"),
                               "escalation_beta": p["lens"].get("escalation_beta"),
                               "brent_beta": p["lens"].get("brent_beta"),
                               "event_avg": p["lens"].get("event_avg"), "event_n": p["lens"].get("event_n")}
                              for p in x["positions"]]}
    return S


def render_context(S):
    return "\n\n".join(f"[{k}]\n{v if isinstance(v, str) else json.dumps(v, default=str, indent=1)}"
                       for k, v in S.items())


def load_api_key():
    if os.environ.get("ANTHROPIC_API_KEY"):
        return
    from scorer import read_env_file
    for path in (HERE / ".env", Path.home() / "ews" / ".env"):
        key = read_env_file(path).get("ANTHROPIC_API_KEY")
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key
            return


def claude_binary():
    import shutil
    found = shutil.which("claude")  # cron's PATH lacks ~/.local/bin
    alt = Path.home() / ".local" / "bin" / "claude"
    return found or (str(alt) if alt.exists() else None)


def call_claude_cli(system, user_text, json_schema=None):
    """Claude Code headless on the subscription login: no tools, no MCP
    servers, no saved session, run from an empty directory so no project
    CLAUDE.md is read. API-key variables are removed from its environment,
    otherwise Claude Code would bill the API account instead."""
    import subprocess
    import tempfile
    exe = claude_binary()
    if not exe:
        raise RuntimeError("Claude Code (`claude`) is not installed")
    cmd = [exe, "-p", "--tools", "", "--system-prompt", system, "--no-session-persistence",
           "--output-format", "json", "--strict-mcp-config", "--model", MODEL, "--effort", "medium"]
    if json_schema:
        cmd += ["--json-schema", json.dumps(json_schema)]
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    with tempfile.TemporaryDirectory(prefix="pipeline-claude-") as cwd:
        try:
            p = subprocess.run(cmd, input=user_text, capture_output=True, text=True,
                               timeout=CLI_TIMEOUT, cwd=cwd, env=env)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Claude Code timed out after {CLI_TIMEOUT} s")
    try:
        out = json.loads(p.stdout)
    except ValueError:
        tail = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"Claude Code failed (exit {p.returncode}): {tail[0][:300]}")
    if out.get("is_error") or out.get("subtype") != "success":
        raise RuntimeError(f"Claude Code: {str(out.get('result') or out.get('subtype'))[:300]}")
    if json_schema:
        if out.get("structured_output") is None:
            raise RuntimeError("Claude Code returned no structured output")
        return json.dumps(out["structured_output"])
    return (out.get("result") or "").strip()


def call_claude(system, user_text, max_tokens=16000, json_schema=None):
    """One grounded request through the configured backend (see BACKEND).
    Returns the answer text (JSON text when json_schema is given); raises
    RuntimeError with a plain message if every backend fails."""
    if BACKEND in ("auto", "cli"):
        try:
            return call_claude_cli(system, user_text, json_schema)
        except RuntimeError as cli_err:
            if BACKEND == "cli":
                raise
            try:
                return call_claude_api(system, user_text, max_tokens, json_schema)
            except RuntimeError as api_err:
                raise RuntimeError(f"{cli_err}; API fallback: {api_err}")
    return call_claude_api(system, user_text, max_tokens, json_schema)


def call_claude_api(system, user_text, max_tokens=16000, json_schema=None):
    """Anthropic API via the SDK (needs API credit)."""
    import anthropic
    load_api_key()
    try:
        client = anthropic.Anthropic()
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=system,
            output_config={"effort": "medium"} | (
                {"format": {"type": "json_schema", "schema": json_schema}} if json_schema else {}),
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": user_text}],
        )
    except (anthropic.AuthenticationError, TypeError):  # TypeError: SDK found no credentials at all
        raise RuntimeError("No valid Anthropic credentials: set ANTHROPIC_API_KEY (env or pipeline .env) "
                           "or run `ant auth login`.")
    except anthropic.RateLimitError:
        raise RuntimeError("Anthropic API rate limit hit; try again in a minute.")
    except anthropic.APIStatusError as e:
        msg = e.body.get("error", {}).get("message") if isinstance(e.body, dict) else None
        raise RuntimeError(f"Anthropic API error {e.status_code}: {msg or e.message}")
    except anthropic.APIConnectionError:
        raise RuntimeError("Could not reach the Anthropic API (network).")
    if resp.stop_reason == "refusal":
        raise RuntimeError("The model declined to answer this question.")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("The answer was cut off (max_tokens); try a narrower question.")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def ask(question, extra_tickers=(), use_portfolio=True):
    """Returns (answer_text, context_dict, fact_check). Raises RuntimeError on failure."""
    import factcheck
    S = build_context(question, extra_tickers, use_portfolio)
    ctx = render_context(S)
    text = call_claude(SYSTEM, f"{ctx}\n\nQuestion: {question}")
    return text, S, factcheck.check(text, ctx, question)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("question")
    ap.add_argument("--ticker", action="append", default=[], help="add a ticker to look up (repeatable)")
    ap.add_argument("--no-portfolio", action="store_true")
    ap.add_argument("--context-only", action="store_true", help="print the context and exit (no API call)")
    a = ap.parse_args()
    if a.context_only:
        print(render_context(build_context(a.question, a.ticker, not a.no_portfolio)))
        return
    try:
        text, _, fc = ask(a.question, a.ticker, not a.no_portfolio)
    except RuntimeError as e:
        raise SystemExit(str(e))
    import factcheck
    print(text)
    print("\n" + factcheck.note(fc))


if __name__ == "__main__":
    main()
