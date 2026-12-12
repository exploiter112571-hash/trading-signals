"""The data-api v2 price-history client and the one-daily-point-per-day rule."""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
import backfill_polymarket_history as backfill  # noqa: E402
import polymarket_history as ph  # noqa: E402

DAY = 86400


class Resp:
    def __init__(self, body, status=200, headers=None):
        self.body, self.status_code, self.headers = body, status, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.body


def page(pts, cursor=None):
    return {"data": [{"timestamp": t, "price": p, "resolution_seconds": r} for t, p, r in pts],
            "pagination": {"has_more": cursor is not None, "next_cursor": cursor}}


def test_params_pagination_and_retry(monkeypatch):
    calls = []
    replies = [Resp({}, 429, {"Retry-After": "0"}), Resp(page([(10, 0.5, 86400)], "c1")),
               Resp(page([(20, 0.6, 0)]))]
    monkeypatch.setattr(ph.time, "sleep", lambda s: None)
    monkeypatch.setattr(ph.requests, "get", lambda url, params, timeout: calls.append(params) or replies.pop(0))
    got = ph.history("tok", interval="max", bucket_seconds=86400)
    assert got == [(10, 0.5, 86400), (20, 0.6, 0)]
    assert calls[0] == {"token_id": "tok", "interval": "max", "bucket_seconds": 86400}
    assert calls[-1]["cursor"] == "c1" and "market" not in calls[0]
    assert ph.URL == "https://data-api.polymarket.com/v2/prices-history"


def test_long_ranges_split_into_15_day_windows(monkeypatch):
    seen = []
    monkeypatch.setattr(ph.requests, "get", lambda url, params, timeout: seen.append((params["start"], params["end"]))
                        or Resp(page([])))
    ph.points("tok", start=0, end=40 * DAY, bucket_seconds=900)
    assert seen == [(0, 15 * DAY), (15 * DAY, 30 * DAY), (30 * DAY, 40 * DAY)]
    with pytest.raises(ValueError):
        ph.history("tok")


def test_gives_up_with_history_error(monkeypatch):
    monkeypatch.setattr(ph.time, "sleep", lambda s: None)
    monkeypatch.setattr(ph.requests, "get", lambda url, params, timeout: Resp({"error": "gone"}, 410))
    with pytest.raises(ph.HistoryError):
        ph.history("tok", interval="1d")


def test_store_keeps_one_daily_point_per_day():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE pm_daily (token TEXT NOT NULL, ts INTEGER NOT NULL, p REAL NOT NULL, PRIMARY KEY (token, ts))")
    d0 = 20_000 * DAY
    conn.executemany("INSERT INTO pm_daily VALUES ('t', ?, ?)", [(d0 + 12, 0.30), (d0 + DAY + 26, 0.31)])  # old 00:00:xx
    hist = [(d0, 0.30, 86400), (d0 + DAY, 0.33, 86400), (d0 + 2 * DAY, 0.35, 86400),
            (d0 + 2 * DAY + 60, 0.36, 0),          # tick just after midnight: not a second daily point
            (d0 + 2 * DAY + 9 * 3600, 0.37, 0)]    # latest tick, stored as before
    assert backfill.store_history(conn, "t", hist) == 3
    rows = conn.execute("SELECT ts - ?, p FROM pm_daily ORDER BY ts", (d0,)).fetchall()
    assert rows == [(12, 0.30), (DAY + 26, 0.33), (2 * DAY, 0.35), (2 * DAY + 9 * 3600, 0.37)]
    daily = conn.execute("SELECT ts / 86400, COUNT(*) FROM pm_daily WHERE ts % 86400 < 900 GROUP BY 1").fetchall()
    assert all(n == 1 for _, n in daily)


def test_no_caller_uses_the_retired_endpoint():
    hits = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*.py")
            if "clob.polymarket.com/prices-history" in p.read_text(errors="ignore")
            and "polymarket_history.py" not in p.name and "test_polymarket_history" not in p.name]
    assert hits == []
