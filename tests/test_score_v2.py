"""Score pm-pctl-v1: live pm3_z percentile (scorer.compute_pm_component),
build_index's optional live points, and archiving old-scale rows."""

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
import pm_signal  # noqa: E402
import scorer  # noqa: E402

DAY = 86400
START = 1_767_225_600  # 2026-01-01 00:00 UTC
N_DAYS = 90
TOKENS = ["a", "b", "c", "d"]


@pytest.fixture
def research_db(tmp_path, monkeypatch):
    path = tmp_path / "research.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE pm_markets (token TEXT PRIMARY KEY, market_id TEXT, question TEXT, event_title TEXT,
            direction INTEGER, volume REAL, start_date TEXT, end_date TEXT, closed INTEGER, n_days INTEGER);
        CREATE TABLE pm_daily (token TEXT NOT NULL, ts INTEGER NOT NULL, p REAL NOT NULL, PRIMARY KEY (token, ts));
    """)
    rng = np.random.default_rng(0)
    for i, tok in enumerate(TOKENS):
        conn.execute("INSERT INTO pm_markets VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (tok, tok, f"q{tok}", "e", 1 if i % 2 == 0 else -1, 1e6, "2025-12-01", "2027-01-01", 0, N_DAYS))
        p = 0.3 + 0.02 * rng.standard_normal(N_DAYS).cumsum()
        conn.executemany("INSERT INTO pm_daily VALUES (?,?,?)",
                         [(tok, START + d * DAY + 5, float(np.clip(p[d], 0.05, 0.95))) for d in range(N_DAYS)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(pm_signal, "DB_PATH", str(path))
    return path


NOW = START + (N_DAYS - 1) * DAY + 12 * 3600  # midday on the last day with a 00:00 point


def fake_prices(monkeypatch, price_of):
    class Resp:  # data-api v2 /prices-history
        status_code, headers = 200, {}

        def __init__(self, token):
            self.token = token

        def raise_for_status(self):
            pass

        def json(self):
            p = price_of(self.token)
            pts = [] if p is None else [{"timestamp": NOW - 1800, "price": p, "resolution_seconds": 0}]
            return {"data": pts, "pagination": {"has_more": False, "next_cursor": None}}

    monkeypatch.setattr(scorer.requests, "get", lambda url, params, timeout: Resp(params["token_id"]))


def test_build_index_extra_adds_live_day(research_db):
    base = pm_signal.build_index()
    extra = pd.DataFrame([(t, START + N_DAYS * DAY, 0.5) for t in TOKENS], columns=["token", "ts", "p"])
    live = pm_signal.build_index(extra)
    last_day = pd.Timestamp(START + (N_DAYS - 1) * DAY, unit="s")
    assert last_day not in base.index and last_day in live.index
    pd.testing.assert_frame_equal(live.loc[base.index], base)  # earlier days unchanged


def test_pm_component_live_percentile(research_db, monkeypatch):
    fake_prices(monkeypatch, lambda t: 0.9 if t in ("a", "c") else 0.05)  # escalation up, de-escalation down
    c = scorer.compute_pm_component(NOW)
    assert c["basis"] == "live" and c["n_live_prices"] == 4
    assert c["points"] == 100.0  # sharpest escalation in the history
    hist = pm_signal.build_index().pm3_z.dropna()
    assert c["history_days"] == len(hist)


def test_pm_component_falls_back_to_daily(research_db, monkeypatch):
    fake_prices(monkeypatch, lambda t: None)  # no fresh prices
    c = scorer.compute_pm_component(NOW)
    assert c["n_live_prices"] == 0 and c["basis"].startswith("daily value")
    hist = pm_signal.build_index().pm3_z.dropna()
    assert c["pm3_z"] == round(float(hist.iloc[-1]), 2)
    assert c["points"] == round(100 * float((hist < hist.iloc[-1]).mean()), 1)


def test_archive_old_scale_moves_only_old_rows():
    conn = sqlite3.connect(":memory:")
    conn.execute(scorer.SCHEMA)
    conn.execute("INSERT INTO signals VALUES (1, 30.0, ?)", (json.dumps({"vix": {"points": 20}}),))
    conn.execute("INSERT INTO signals VALUES (2, 70.0, ?)", (json.dumps({"version": scorer.SCORE_VERSION}),))
    scorer.archive_old_scale(conn)
    scorer.archive_old_scale(conn)  # idempotent
    assert conn.execute("SELECT ts FROM signals").fetchall() == [(2,)]
    assert conn.execute("SELECT ts, score FROM signals_v0").fetchall() == [(1, 30.0)]
