#!/usr/bin/env python3
"""Gulf exposure from a company's annual report (SEC 10-K / 20-F / 40-F).

The lens says how much a stock has moved with Gulf escalation; this says why.
For a ticker it fetches the latest annual report from SEC EDGAR, keeps the
passages that mention the Gulf, Iran, shipping routes, fuel or oil prices
and the like, and has Claude classify the company's exposure (structured
output): overall level, direction (does escalation help or hurt it), and
the channels, each backed by a verbatim quote. Every quote is then checked
against the report text in code; a quote that isn't there is flagged.

Results are cached per filing in signals.db table `filing_exposure`, so a
company costs one API call per new annual report.

SEC requires automated clients to identify themselves with a contact
(https://www.sec.gov/os/accessing-edgar-data). Set SEC_USER_AGENT, e.g.
"Your Name your@email", in the environment or this repo's .env.

    python filings.py DAL XOM FRO
    python filings.py --json DAL
    python filings.py --refresh DAL      # ignore the cache
"""

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
FORMS = ("10-K", "20-F", "40-F")
MAX_EXCERPT_CHARS = 60_000
TIMEOUT = 30
VERSION = "filings-v1"

KEYWORDS = [
    "middle east", "persian gulf", "arabian gulf", "strait of hormuz", "hormuz", "iran", "iraq", "israel",
    "saudi", "qatar", "united arab emirates", "u.a.e", "kuwait", "oman", "bahrain", "yemen", "red sea",
    "suez", "houthi", "geopolitic", "jet fuel", "fuel hedg", "fuel price", "fuel cost", "price of oil",
    "oil price", "crude oil price", "brent", "tanker", "shipping route", "sanctions", "armed conflict",
    "hostilities", "opec",
]
KW_RE = re.compile("|".join(re.escape(k) for k in KEYWORDS), re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS filing_exposure (
    ticker TEXT NOT NULL,
    accession TEXT NOT NULL,
    form TEXT, filed TEXT, url TEXT,
    computed_at INTEGER NOT NULL,
    version TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (ticker, accession)
);
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "exposure": {"type": "string", "enum": ["none", "low", "medium", "high"]},
        "direction": {"type": "string", "enum": ["benefits", "hurts", "mixed", "unclear"]},
        "summary": {"type": "string"},
        "channels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "enum": [
                        "revenue_in_region", "operations_or_assets_in_region", "fuel_costs",
                        "shipping_routes", "commodity_prices", "demand", "sanctions_or_legal", "other"]},
                    "effect": {"type": "string", "enum": ["benefits", "hurts", "mixed"]},
                    "detail": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["channel", "effect", "detail", "quote"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["exposure", "direction", "summary", "channels"],
    "additionalProperties": False,
}

SYSTEM = """You read excerpts from a company's annual report (SEC 10-K, 20-F or 40-F) and classify how an escalation of conflict in the Persian Gulf / Strait of Hormuz region would affect the company.

- Use only the excerpts. Don't use outside knowledge of the company.
- exposure: how material the Gulf is to this company according to the report: none, low, medium or high.
- direction: whether escalation (higher oil prices, disrupted shipping, regional conflict) would on balance help (benefits), hurt, have mixed effects, or the report doesn't say (unclear).
- channels: each distinct way the report links the company to the region or to oil/shipping shocks. For each, quote one sentence or clause VERBATIM from the excerpts (exact wording, no ellipses or edits) that supports it. Omit a channel you can't support with a quote. Generic boilerplate risk factors ("geopolitical events could affect our business") count only as low exposure.
- summary: at most 50 words, plain English, no figures that aren't in the quotes."""


def user_agent():
    ua = os.environ.get("SEC_USER_AGENT")
    if not ua:
        from scorer import read_env_file
        for path in (HERE / ".env", Path.home() / "ews" / ".env"):
            ua = read_env_file(path).get("SEC_USER_AGENT")
            if ua:
                break
    ua = (ua or "").strip().strip('"').strip("'")
    if not ua:
        raise RuntimeError("SEC_USER_AGENT is not set: SEC requires a contact, e.g. "
                           "SEC_USER_AGENT=\"Your Name your@email\" in the pipeline .env.")
    return ua


def get(url, ua, **kw):
    r = requests.get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, timeout=TIMEOUT, **kw)
    if r.status_code == 403:
        raise RuntimeError("SEC refused the request (403): check SEC_USER_AGENT has a real contact.")
    r.raise_for_status()
    time.sleep(0.15)  # SEC fair access: well under 10 requests a second
    return r


_cik_map = None


def sec_ticker(ticker):
    """Yahoo symbol -> SEC symbol: BP.L -> BP, TTE.PA -> TTE, BRK-B -> BRK-B."""
    t = ticker.upper()
    return t.split(".")[0] if "." in t else t


def cik_for(ticker, ua):
    global _cik_map
    if _cik_map is None:
        data = get("https://www.sec.gov/files/company_tickers.json", ua).json()
        _cik_map = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
    return _cik_map.get(sec_ticker(ticker))


def latest_annual(cik, ua):
    sub = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", ua).json()
    r = sub["filings"]["recent"]
    for i, form in enumerate(r["form"]):
        if form in FORMS:
            acc = r["accessionNumber"][i]
            url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
                   f"{r['primaryDocument'][i]}")
            return {"name": sub.get("name"), "form": form, "filed": r["filingDate"][i], "accession": acc, "url": url}
    return None


BLOCK = re.compile(r"<\s*/?\s*(p|div|br|tr|li|h[1-6]|table|section)\b[^>]*>", re.I)


def html_to_paragraphs(doc):
    doc = re.sub(r"<(script|style|ix:header)\b.*?</\1\s*>", " ", doc, flags=re.I | re.S)
    doc = BLOCK.sub("\n", doc)
    doc = re.sub(r"<[^>]+>", " ", doc)
    text = html.unescape(doc).replace("\xa0", " ")
    paras = [re.sub(r"\s+", " ", p).strip() for p in text.split("\n")]
    return [p for p in paras if len(p) >= 60]


def select_excerpts(paras, max_chars=MAX_EXCERPT_CHARS):
    """Paragraphs that mention a keyword, most mentions first, returned in
    document order, up to max_chars."""
    hits = [(i, len(KW_RE.findall(p))) for i, p in enumerate(paras)]
    hits = [(i, n) for i, n in hits if n]
    chosen, total = [], 0
    for i, _ in sorted(hits, key=lambda h: -h[1]):
        p = paras[i][:3000]
        if total + len(p) > max_chars:
            continue
        chosen.append(i)
        total += len(p)
    return [paras[i][:3000] for i in sorted(chosen)], len(hits)


def _norm(s):
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def verify_quotes(result, excerpts):
    """Mark each channel's quote as found (verbatim, modulo whitespace and
    typographic quotes) in the excerpts or not."""
    hay = _norm(" ".join(excerpts))
    for ch in result.get("channels", []):
        ch["quote_verified"] = bool(ch.get("quote")) and _norm(ch["quote"]).rstrip(".") in hay
    result["quotes_unverified"] = sum(not ch["quote_verified"] for ch in result.get("channels", []))
    return result


def cached(conn, ticker, accession=None):
    sql = "SELECT result FROM filing_exposure WHERE ticker = ? AND version = ?"
    args = [ticker, VERSION]
    if accession:
        sql += " AND accession = ?"
        args.append(accession)
    row = conn.execute(sql + " ORDER BY computed_at DESC LIMIT 1", args).fetchone()
    return json.loads(row[0]) if row else None


def latest_cached(tickers):
    """Cached results only (no network, no API cost) for the given tickers."""
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
        out = {t: r for t in tickers if (r := cached(conn, t))}
        conn.close()
        return out
    except sqlite3.Error:
        return {}


def fetch_excerpts(ticker):
    """SEC part only (no Claude): filing metadata and the selected passages."""
    ua = user_agent()
    cik = cik_for(ticker, ua)
    if not cik:
        return None, [], 0
    f = latest_annual(cik, ua)
    if not f:
        return None, [], 0
    ex, n = select_excerpts(html_to_paragraphs(get(f["url"], ua).text))
    return f, ex, n


def analyse(ticker, refresh=False):
    import ask
    ticker = ticker.upper()
    ua = user_agent()
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.executescript(SCHEMA)
    cik = cik_for(ticker, ua)
    if not cik:
        return {"ticker": ticker, "ok": False, "note": "not an SEC filer (ETF/fund or foreign-only listing?)"}
    f = latest_annual(cik, ua)
    if not f:
        return {"ticker": ticker, "ok": False, "note": "no 10-K, 20-F or 40-F on EDGAR"}
    if not refresh and (hit := cached(conn, ticker, f["accession"])):
        return hit
    paras = html_to_paragraphs(get(f["url"], ua).text)
    excerpts, n_hits = select_excerpts(paras)
    base = {"ticker": ticker, "company": f["name"], "form": f["form"], "filed": f["filed"], "url": f["url"],
            "paragraphs_matched": n_hits}
    if not excerpts:
        result = base | {"ok": True, "exposure": "none", "direction": "unclear", "channels": [],
                         "summary": "The annual report doesn't mention the Gulf, oil prices or shipping routes.",
                         "quotes_unverified": 0}
    else:
        body = "\n\n".join(f"[{i + 1}] {p}" for i, p in enumerate(excerpts))
        text = ask.call_claude(SYSTEM, f"Company: {f['name']} ({ticker}), {f['form']} filed {f['filed']}.\n\n"
                                       f"Excerpts:\n{body}", max_tokens=8000, json_schema=OUTPUT_SCHEMA)
        result = verify_quotes(base | {"ok": True} | json.loads(text), excerpts)
    result["version"] = VERSION
    conn.execute("INSERT OR REPLACE INTO filing_exposure VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (ticker, f["accession"], f["form"], f["filed"], f["url"], int(time.time()), VERSION,
                  json.dumps(result)))
    conn.commit()
    conn.close()
    return result


def fmt(r):
    if not r.get("ok"):
        return f"{r['ticker']}: {r.get('note')}"
    lines = [f"{r['ticker']} ({r.get('company')}, {r['form']} filed {r['filed']}): exposure {r['exposure'].upper()}, "
             f"escalation {r['direction']}", f"  {r['summary']}"]
    for ch in r["channels"]:
        mark = "" if ch["quote_verified"] else "  [QUOTE NOT FOUND IN REPORT]"
        lines.append(f"  - {ch['channel']} ({ch['effect']}): {ch['detail']}{mark}")
        lines.append(f"      \"{ch['quote']}\"")
    if r.get("quotes_unverified"):
        lines.append(f"  {r['quotes_unverified']} quote(s) could not be found verbatim: treat those channels as unverified.")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tickers", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--excerpts-only", action="store_true", help="fetch from SEC and show the passages; no API call")
    a = ap.parse_args()
    if a.excerpts_only:
        for t in a.tickers:
            f, ex, n = fetch_excerpts(t.upper())
            if not f:
                print(f"{t.upper()}: no annual report found")
                continue
            print(f"{t.upper()} {f['name']} {f['form']} filed {f['filed']}: {n} matching paragraphs, "
                  f"{len(ex)} kept ({sum(map(len, ex)):,} chars)")
            for p in ex[:3]:
                print("   - " + p[:220])
        return
    out = []
    for t in a.tickers:
        try:
            r = analyse(t, refresh=a.refresh)
        except (RuntimeError, requests.RequestException) as exc:
            r = {"ticker": t.upper(), "ok": False, "note": str(exc)}
        out.append(r)
        if not a.json:
            print(fmt(r) + "\n")
    if a.json:
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
