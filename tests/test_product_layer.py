"""lens / portfolio / brief / ask helpers on synthetic data (no network, no DB)."""
import calendar
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ask  # noqa: E402
import brief  # noqa: E402
import lens  # noqa: E402
import portfolio  # noqa: E402


# --- lens ---

def test_event_trades_matches_rule_timing_and_no_overlap():
    days = pd.bdate_range("2027-01-04", periods=20)
    px = pd.Series(np.arange(100.0, 120.0), index=days)
    sig = pd.Series(0.0, index=pd.date_range(days[0], days[-1]))
    sig[days[0]] = 2.0      # fires: enter day 1, exit day 6
    sig[days[3]] = 2.0      # inside the open trade: ignored
    sig[days[8]] = 1.4      # below threshold
    sig[days[10]] = 1.5     # fires at exactly the threshold
    trades = lens.event_trades(sig, px)
    assert [d for d, _ in trades] == [days[1], days[11]]
    assert np.isclose(trades[0][1], 106 / 101 - 1 - lens.COST_ROUND_TRIP)


def test_ols_beta_recovers_slope():
    rng = np.random.default_rng(0)
    x = rng.normal(size=500)
    y = 0.5 * x + rng.normal(scale=0.1, size=500)
    b, t, n = lens.ols_beta(y, x)
    assert abs(b - 0.5) < 0.02 and t > 50 and n == 500


def test_describe_needs_enough_overlap():
    days = pd.bdate_range("2027-01-04", periods=50)
    idx = pd.DataFrame({"pm_z": 0.0, "pm3_z": 0.0}, index=pd.date_range(days[0], days[-1]))
    r = lens.describe("XYZ", idx, pd.Series(100.0, index=days), pd.Series(80.0, index=days))
    assert not r["ok"] and "overlap" in r["note"]


def test_describe_signs_escalation_beta():
    rng = np.random.default_rng(1)
    days = pd.bdate_range("2025-01-01", periods=400)
    z = pd.Series(rng.normal(size=400), index=days)
    idx = pd.DataFrame({"pm_z": z, "pm3_z": z}).reindex(pd.date_range(days[0], days[-1]))
    falls = pd.Series(100 * np.cumprod(1 - 0.01 * z.values + rng.normal(scale=0.002, size=400)), index=days)
    brent = pd.Series(100 * np.cumprod(1 + rng.normal(scale=0.01, size=400)), index=days)
    r = lens.describe("AIR", idx, falls, brent)
    assert r["ok"] and r["escalation_beta"] < 0 and r["escalation_beta_t"] < -2
    assert "tends to fall" in lens.verdict(r)


# --- portfolio ---

def test_yf_symbol_mapping():
    assert portfolio.yf_symbol("BP.", "GBP") == "BP.L"
    assert portfolio.yf_symbol("TTE", "EUR") == "TTE.PA"
    assert portfolio.yf_symbol("BRK B", "USD") == "BRK-B"
    assert portfolio.yf_symbol("CVX", "USD") == "CVX"
    assert portfolio.currency_of("SHEL.L") == "GBP" and portfolio.currency_of("CVX") == "USD"


def test_exposure_weights_currency_and_missing():
    rows = [
        {"ticker": "AAA", "ok": True, "last_price": 10.0, "escalation_beta": 0.01, "brent_beta": 1.0, "event_avg": 0.05},
        {"ticker": "BBB.L", "ok": True, "last_price": 500.0, "escalation_beta": -0.01, "brent_beta": 0.0, "event_avg": None},
        {"ticker": "ZZZ", "ok": False, "note": "no price data"},
    ]
    # BBB.L: 500 pence * 1.25 USD/GBP / 100 = 6.25 USD a share
    x = portfolio.exposure({"AAA": 30, "BBB.L": 16, "ZZZ": 5}, rows, {"BBB.L": 1.25 / 100})
    assert np.isclose(x["gross_value"], 300 + 100)
    assert np.isclose(x["escalation_beta"], 0.75 * 0.01 + 0.25 * -0.01)
    assert np.isclose(x["brent_beta"], 0.75)
    assert np.isclose(x["event_avg_dollars"], 300 * 0.05)
    assert x["missing"] == ["ZZZ"] and x["top_drivers"][0] == "AAA"


def test_read_csv_skips_header_and_sums(tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("ticker,shares\nxle,10\n# comment,1\nXLE,5\nDAL,-3\n")
    assert portfolio.read_csv(f) == {"XLE": 15, "DAL": -3}


# --- brief ---

def test_score_stats_gaps_and_hours_above():
    start, end = 0, 6 * 3600
    rows = [(t, 70.0 if t < 1800 else 20.0) for t in range(0, 3600, 900)] + [(5 * 3600, 25.0)]
    s = brief.score_stats(rows, start, end)
    assert s["gaps"] == [(2700, 5 * 3600), (5 * 3600, end)]
    assert np.isclose(s["hours_above_alert"], 0.5)
    assert s["max"] == 70.0 and s["last"] == 25.0


def test_is_late_uses_utc_point():
    point = calendar.timegm(datetime(2026, 12, 2).timetuple())  # 00:00 UTC after US day 12-01
    assert not brief.is_late("2026-12-01", point + 23 * 3600)
    assert brief.is_late("2026-12-01", point + 25 * 3600)


def test_dedupe_titles_keeps_first_of_each_story():
    rows = [("Third tanker hits naval mine in Strait of Hormuz",),
            ("IRGC says third tanker hit mine in Strait of Hormuz",),
            ("Brent holds near $95 as traders weigh supply",)]
    assert [r[0] for r in brief.dedupe_titles(rows)] == [rows[0][0], rows[2][0]]


def test_due_only_from_monday_morning(tmp_path):
    mon_7 = datetime(2026, 12, 7, 7).timestamp()  # 2026-12-07 is a Monday
    mon_9 = datetime(2026, 12, 7, 9).timestamp()
    out = tmp_path / "brief.md"
    assert datetime(2026, 12, 7).weekday() == 0
    assert not brief.due(mon_7, out)
    assert brief.due(mon_9, out)
    out.write_text("x")
    assert not brief.due(mon_9, out)


# --- ask ---

def test_find_tickers_skips_domain_words():
    assert ask.find_tickers("How exposed is DAL vs $XOM to an IRGC move? And VIX, OPEC, BP.L") == ["DAL", "XOM", "BP.L"]
    assert ask.find_tickers("why is the score low", ["fro"]) == ["FRO"]


# --- factcheck ---

import factcheck  # noqa: E402
import filings  # noqa: E402


def test_factcheck_accepts_rescaled_and_rounded_figures():
    ctx = '{"score": 28.9, "pct": 0.073, "beta": -0.003559, "gross": 4747.2, "when": "2026-12-03 09:01 UTC"}'
    r = factcheck.check("Score 28.9 [score]; jets 7.3% above; DAL falls 0.36%; book $4,747; on 2026-12-03 09:01 UTC; 5 days.", ctx)
    assert r == {"checked": 4, "unverified": []}


def test_factcheck_flags_invented_figures():
    r = factcheck.check("Brent will hit $112 and the score 72.4 tomorrow.", '{"score": 28.9}')
    assert r["unverified"] == ["$112", "72.4"]
    assert "NOT found" in factcheck.note(r)


def test_factcheck_numbers_in_question_count():
    assert factcheck.check("Above 60 the alert fires.", "{}", "why not over 60?")["unverified"] == []


# --- filings ---

def test_html_to_paragraphs_and_excerpts():
    doc = ("<html><ix:header><p>hidden xbrl header text that is long enough to count as a paragraph here</p></ix:header>"
           "<p>We operate refineries in Texas and Louisiana and sell gasoline across the United States market.</p>"
           "<div>Our results depend on the price of oil, which rose after hostilities in the Middle East and near the "
           "Strait of Hormuz disrupted tanker traffic.</div>"
           "<p>Jet fuel is our largest expense after labour; we do not hedge fuel price exposure at present.</p></html>")
    paras = filings.html_to_paragraphs(doc)
    assert not any("hidden xbrl" in p for p in paras) and len(paras) == 3
    ex, n = filings.select_excerpts(paras)
    assert n == 2 and ex[0].startswith("Our results") and ex[1].startswith("Jet fuel")


def test_verify_quotes_flags_paraphrase():
    ex = ["Our results depend on the price of oil, which rose after hostilities in the Middle East."]
    r = filings.verify_quotes({"channels": [
        {"quote": "Our results depend on the price of oil,  which rose after hostilities in the Middle East."},
        {"quote": "Results depend heavily on oil prices."}]}, ex)
    assert [c["quote_verified"] for c in r["channels"]] == [True, False] and r["quotes_unverified"] == 1


def test_sec_ticker_strips_yahoo_suffix():
    assert filings.sec_ticker("BP.L") == "BP" and filings.sec_ticker("tte.pa") == "TTE" and filings.sec_ticker("DAL") == "DAL"


# --- upcoming ---

import upcoming  # noqa: E402
from datetime import date  # noqa: E402


def test_weekly_slots_in_utc():
    ev = upcoming.weekly(date(2026, 12, 7), date(2026, 12, 13))  # Mon..Sun, US on EST (UTC-5)
    assert [(e["date"], e["time_utc"]) for e in ev] == [("2026-12-09", "15:30"), ("2026-12-11", "18:00")]
    summer = upcoming.weekly(date(2027, 6, 9), date(2027, 6, 9))  # EDT (UTC-4)
    assert summer[0]["time_utc"] == "14:30"


def test_collapse_series_keeps_first_and_counts_rest():
    rows = [("Israel x Iran ceasefire continues through December 6?", "2026-12-07", 100.0, -1),
            ("Israel x Iran ceasefire continues through December 11?", "2026-12-12", 300.0, -1),
            ("Iran full airspace closure by December 15, 2026?", "2026-12-16", 50.0, 1)]
    out = upcoming.collapse_series(rows)
    assert [m["date"] for m in out] == ["2026-12-07", "2026-12-16"]  # by series volume: 400 then 50
    assert "1 more in this series through 2026-12-12" in out[0]["detail"]
    assert "escalation" in out[1]["detail"]


def test_factcheck_ignores_month_name_dates():
    r = factcheck.check("The gap ran from Nov 26 to 30 November 2026, and Dec 3rd.", "{}")
    assert r["unverified"] == []


# --- insiders ---

import insiders  # noqa: E402

FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <issuer><issuerTradingSymbol>DAL</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>1</isOfficer><officerTitle>CFO</officerTitle></reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-12</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts><transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>50.5</value></transactionPricePerShare></transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-12</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
      <transactionAmounts><transactionShares><value>5000</value></transactionShares></transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
  <footnotes><footnote id="F1">Sold under a Rule 10b5-1 trading plan adopted May 1.</footnote></footnotes>
</ownershipDocument>"""


def test_parse_form4_keeps_open_market_only_and_flags_plan():
    (x,) = insiders.parse_form4(FORM4, "DAL")
    assert (x["code"], x["shares"], x["value"], x["role"], x["plan_10b5_1"]) == ("S", 1000, 50500, "CFO", 1)
    assert insiders.parse_form4(FORM4, "UAL") == []  # filing about another issuer


def test_summary_and_grouping():
    base = {"ticker": "RCL", "owner": "A", "role": "director", "tx_date": "2026-11-13", "code": "S",
            "shares": 1, "price": 1, "plan_10b5_1": 0, "after_signal": None}
    trades = [base | {"value": 100.0}, base | {"value": 50.0}, base | {"value": 7.0, "plan_10b5_1": 1},
              base | {"value": 20.0, "code": "P", "owner": "B"}]
    assert insiders.summary(trades) == [("RCL", 20.0, 150.0, 7.0, 4)]
    g = insiders.grouped(trades)
    assert [(x["owner"], x["code"], x["n"], x["value"]) for x in g] == [("A", "S", 2, 150.0), ("B", "P", 1, 20.0), ("A", "S", 1, 7.0)]


# --- filings: PDF-style line breaks ---

def test_html_to_paragraphs_rejoins_broken_lines():
    doc = "<p>The third quarter was defined by</p><p>the escalation in the Middle East and record</p><p>freight rates.</p>"
    assert filings.html_to_paragraphs(doc) == [
        "The third quarter was defined by the escalation in the Middle East and record freight rates."]


def test_macro_preset_symbols():
    assert {"BZ=F", "^OVX", "GC=F"} <= set(lens.MACRO)


# --- scorer: 24h-old price from Polymarket history when the PC was off ---

import sqlite3 as _sqlite3  # noqa: E402
import scorer  # noqa: E402


def test_market_delta_backfills_from_history(monkeypatch):
    now = 1_800_000_000
    conn = _sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE odds (ts INTEGER, slug TEXT, question TEXT, yes_probability REAL)")
    conn.execute("INSERT INTO odds VALUES (?, 'm1', 'q', 0.30)", (now - 600,))   # seen now, nothing 24h ago
    conn.executescript(scorer.BACKFILL_SCHEMA)
    conn.execute("INSERT INTO odds_tokens VALUES ('m1', 'tok1', ?)", (now,))
    calls = []

    class Resp:  # data-api v2 /prices-history
        status_code, headers = 200, {}

        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"timestamp": now - 86400 - 7200, "price": 0.18, "resolution_seconds": 3600},
                             {"timestamp": now - 86400 - 600, "price": 0.20, "resolution_seconds": 0}],
                    "pagination": {"has_more": False, "next_cursor": None}}

    monkeypatch.setattr(scorer.requests, "get", lambda *a, **k: calls.append(k["params"]) or Resp())
    c = scorer.compute_market_delta_component(conn, now)
    assert c["n_backfilled"] == 1 and abs(c["raw_avg_delta"] - 0.10) < 1e-9
    assert np.isclose(c["points"], 0.10 / scorer.MARKET_DELTA_FULL_SCALE * scorer.MARKET_DELTA_MAX_POINTS)
    scorer.compute_market_delta_component(conn, now)   # second run: served from odds_backfill
    assert len(calls) == 1 and calls[0]["token_id"] == "tok1"
