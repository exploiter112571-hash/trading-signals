#!/usr/bin/env python3
"""Web dashboard for the pipeline (score, odds, stock picks, news, forward
record, weekly brief, Gulf-risk lens, portfolio exposure, ask-your-data).

Read-only apart from two things: /api/lens caches results in signals.db
(lens_cache), and POST /api/ask calls the Anthropic API, which costs money;
it is limited to ASK_PER_HOUR questions an hour and one at a time.

Standard library only. Binds to 127.0.0.1 by default so nothing is exposed on
your network; reach it from your phone through Tailscale with
`tailscale serve --bg 8050` (tailnet-only HTTPS) -- see docs/PHONE_ACCESS.md.

    python dashboard/server.py                 # http://127.0.0.1:8050
    DASHBOARD_PORT=9000 python dashboard/server.py
"""
import json
import os
import re
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE.parent / "signals.db"))
HOST = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
PORT = int(os.environ.get("DASHBOARD_PORT", "8050"))
INDEX_HTML = HERE / "index.html"
PIPELINE = HERE.parent
sys.path.insert(0, str(PIPELINE))
BRIEF_DIR = Path(os.environ.get("BRIEF_DIR", PIPELINE / "briefs"))
ASK_PER_HOUR = int(os.environ.get("ASK_PER_HOUR", "20"))
ASK_MAX_CHARS = 500
STATIC = {  # installable-app files (manifest, service worker, icons)
    "/manifest.webmanifest": (HERE / "manifest.webmanifest", "application/manifest+json"),
    "/sw.js": (HERE / "sw.js", "text/javascript; charset=utf-8"),
    **{f"/icons/{p.name}": (p, "image/png") for p in (HERE / "icons").glob("*.png")},
}
_ask_lock = threading.Lock()
_ask_times = []

FRESHNESS = {  # table -> timestamp column
    "signals": "ts", "odds": "ts", "jets": "ts", "gdelt": "ts", "gdelt_v2": "fetched_ts",
    "mil_jets": "ts", "gnss": "ts", "news": "fetched_ts", "stock_picks": "ts",
}


def connect():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def safe(fn, default):
    try:
        return fn()
    except sqlite3.OperationalError:  # table not created yet on a fresh clone
        return default


def summary(hours):
    now = int(time.time())
    since = now - hours * 3600
    with connect() as conn:
        latest = safe(lambda: conn.execute(
            "SELECT ts, score, components FROM signals ORDER BY ts DESC LIMIT 1").fetchone(), None)
        history = safe(lambda: [
            [r["ts"], r["score"]] for r in conn.execute(
                "SELECT ts, score FROM signals WHERE ts >= ? ORDER BY ts", (since,))], [])
        odds = safe(lambda: [dict(r) for r in conn.execute("""
            WITH cur AS (SELECT slug, question, yes_probability, MAX(ts) ts FROM odds GROUP BY slug)
            SELECT cur.slug, cur.question, cur.yes_probability AS p, cur.ts,
                   (SELECT o.yes_probability FROM odds o WHERE o.slug = cur.slug
                      AND o.ts <= cur.ts - 86400 ORDER BY o.ts DESC LIMIT 1) AS p_24h
            FROM cur WHERE cur.ts >= ? ORDER BY cur.yes_probability DESC""", (now - 2 * 86400,))], [])
        picks = safe(lambda: [dict(r) for r in conn.execute("""
            SELECT ticker, name, grp, action, rank_score, price, ret_5d, ret_20d, vs_sma50,
                   regime, rationale, ts
            FROM stock_picks WHERE ts = (SELECT MAX(ts) FROM stock_picks)
            ORDER BY CASE action WHEN 'LONG-WATCH' THEN 0 WHEN 'HEDGE-WATCH' THEN 1
                     WHEN 'AVOID' THEN 2 ELSE 3 END, rank_score DESC""")], [])
        news = safe(lambda: [dict(r) for r in conn.execute("""
            SELECT title, link, source, published_ts, relevance FROM news
            WHERE published_ts >= ? ORDER BY published_ts DESC LIMIT 60""",
            (now - 3 * 86400,))], [])
        record = safe(lambda: [dict(r) for r in conn.execute(
            "SELECT signal_day, computed_at, pm3_z, fired FROM pm_signal "
            "WHERE rule_version = 'pm3-v1' ORDER BY signal_day")], [])
        fresh = {}
        for table, col in FRESHNESS.items():
            fresh[table] = safe(lambda: conn.execute(f"SELECT MAX({col}) FROM {table}").fetchone()[0], None)
    return {
        "now": now,
        "latest": None if latest is None else {
            "ts": latest["ts"], "score": latest["score"],
            "components": json.loads(latest["components"])},
        "history": history,
        "odds": odds,
        "picks": picks,
        "news": news,
        "freshness": fresh,
        "record": record,
    }


def latest_brief():
    files = sorted(BRIEF_DIR.glob("brief-*.md"))
    if not files:
        return {"name": None, "text": None}
    return {"name": files[-1].stem, "text": files[-1].read_text()}


def lens_api(query):
    import lens
    if query.strip().lower() == "macro":
        return {"results": [r | {"label": lens.MACRO.get(r["ticker"])} for r in lens.lens(list(lens.MACRO))]}
    tickers = [t for t in re.split(r"[\s,]+", query.upper()) if re.fullmatch(r"\^?[A-Z]{1,5}(\.[A-Z]{1,2})?", t)][:8]
    if not tickers:
        return {"error": "give one or more tickers, e.g. DAL,XOM"}
    return {"results": lens.lens(tickers)}


def filing_api(ticker, kind="annual"):
    import filings
    t = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z]{1,5}(\.[A-Z]{1,2})?|[A-Z]{1,4}-[A-Z]", t):
        return {"error": "one ticker, e.g. DAL"}
    try:
        return filings.analyse(t, kind=kind)
    except RuntimeError as exc:
        return {"ticker": t, "ok": False, "note": str(exc)}


def exposure_api(use_ibkr):
    import brief
    x = brief.portfolio_section(use_ibkr)
    if not x:
        return {"error": "no holdings: create portfolio.csv (ticker,shares) next to scorer.py, or use IBKR"}
    if "error" in x:
        return x
    import portfolio
    x["summary"] = portfolio.summary_lines(x)
    return x


def ask_api(question):
    question = (question or "").strip()
    if not question:
        return 400, {"error": "empty question"}
    if len(question) > ASK_MAX_CHARS:
        return 400, {"error": f"question too long (max {ASK_MAX_CHARS} characters)"}
    now = time.time()
    with _ask_lock:
        _ask_times[:] = [t for t in _ask_times if now - t < 3600]
        if len(_ask_times) >= ASK_PER_HOUR:
            return 429, {"error": f"limit of {ASK_PER_HOUR} questions an hour reached"}
        _ask_times.append(now)
    import ask
    try:
        text, ctx, fc = ask.ask(question)
    except RuntimeError as exc:
        return 502, {"error": str(exc)}
    import factcheck
    return 200, {"answer": text, "sections": list(ctx), "factcheck": fc, "factcheck_note": factcheck.note(fc)}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/summary":
            try:
                hours = int(parse_qs(url.query).get("hours", ["168"])[0])
            except ValueError:
                hours = 168
            hours = max(1, min(hours, 24 * 90))
            try:
                body = json.dumps(summary(hours)).encode()
                self._send(200, body, "application/json")
            except sqlite3.Error as exc:
                self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")
        elif url.path in ("/api/brief", "/api/lens", "/api/exposure", "/api/filing", "/api/upcoming", "/api/insiders"):
            qs = parse_qs(url.query)
            try:
                if url.path == "/api/brief":
                    out = latest_brief()
                elif url.path == "/api/lens":
                    out = lens_api(qs.get("t", [""])[0])
                elif url.path == "/api/insiders":
                    import insiders
                    r = insiders.recent(days=30)
                    out = {"updated": r["updated"], "summary": insiders.summary(r["trades"]),
                           "trades": insiders.grouped(r["trades"])[:25]}
                elif url.path == "/api/upcoming":
                    import upcoming
                    out = {"events": upcoming.upcoming(days=14), "later": upcoming.next_manual()}
                elif url.path == "/api/filing":
                    out = filing_api(qs.get("t", [""])[0], "quarterly" if qs.get("kind", [""])[0] == "quarterly" else "annual")
                else:
                    out = exposure_api(qs.get("ibkr", ["0"])[0] == "1")
                self._send(200, json.dumps(out, default=str).encode(), "application/json")
            except Exception as exc:  # network (Yahoo/IBKR) or missing research.db
                self._send(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"}).encode(), "application/json")
        elif url.path in STATIC:
            f, ctype = STATIC[url.path]
            self._send(200, f.read_bytes(), ctype)
        elif url.path == "/healthz":
            self._send(200, b"ok", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if urlparse(self.path).path != "/api/ask":
            self._send(404, b"not found", "text/plain")
            return
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 8192)
            question = json.loads(self.rfile.read(n) or b"{}").get("question")
        except (ValueError, AttributeError):
            self._send(400, b'{"error": "bad JSON"}', "application/json")
            return
        status, out = ask_api(question)
        self._send(status, json.dumps(out).encode(), "application/json")

    def log_message(self, fmt, *args):  # keep journald quiet
        pass


if __name__ == "__main__":
    print(f"dashboard on http://{HOST}:{PORT}  (db: {DB_PATH})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
