"""poller.py: parsing, filtering, feed-broken guards and the run's
independence between feeds. No network: every HTTP call is faked."""
import io
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import poller  # noqa: E402

IN_GULF = (26.0, 52.0)
OUTSIDE = (32.4, 53.7)  # Iran's centroid: north of GULF_BBOX


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(poller.time, "sleep", lambda s: None)


class Resp:
    def __init__(self, status=200, json_data=None, content=b"", headers=None, text=""):
        self.status_code, self._json, self.content = status, json_data, content
        self.headers, self.text = headers or {}, text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


# --- parsing and filtering --------------------------------------------------

@pytest.mark.parametrize("q, hit", [
    ("Will Iran close the Strait of Hormuz?", True),
    ("Israeli strike on Iranian nuclear sites by June?", True),
    ("Will OPEC cut output?", True),
    ("Flyers vs. Oilers", False),     # substring "oil" must not match
    ("Spoiled election?", False),
    (None, False),
])
def test_matches_keywords_whole_words_only(q, hit):
    assert poller.matches_keywords(q) is hit


def test_extract_yes_token_and_probability():
    m = {"outcomes": '["No", "Yes"]', "clobTokenIds": '["111", "222"]', "outcomePrices": '["0.37", "0.63"]'}
    assert poller.extract_yes_token(m) == "222"
    assert poller.extract_yes_token({"outcomes": ["Up", "Down"], "clobTokenIds": [5, 6]}) == "5"  # no YES: first
    assert poller.extract_yes_token({"outcomes": "not json"}) is None
    assert poller.extract_yes_probability(m) == 0.37
    assert poller.extract_yes_probability({"outcomePrices": [0.9, 0.1]}) == 0.9
    assert poller.extract_yes_probability({}) is None


def test_in_bbox_edges_and_missing_coordinates():
    assert poller.in_bbox(*IN_GULF, poller.GULF_BBOX)
    assert poller.in_bbox(22, 48, poller.GULF_BBOX)  # inclusive corners
    assert not poller.in_bbox(*OUTSIDE, poller.GULF_BBOX)
    assert not poller.in_bbox(None, 52, poller.GULF_BBOX)


def test_fetch_markets_pages_until_short_page_and_dedupes(monkeypatch):
    pages = {0: [{"id": i} for i in range(100)], 100: [{"id": 99}, {"id": 100}]}  # id 99 shifts between pages
    calls = []
    monkeypatch.setattr(poller, "get_with_timeout_retry",
                        lambda url, params, timeout: calls.append(params["offset"]) or Resp(json_data=pages[params["offset"]]))
    markets = poller.fetch_markets()
    assert calls == [0, 100] and len(markets) == 101


# --- feed-broken guards: a dead feed must not look like a quiet one ---------

def test_jets_counts_gulf_aircraft_across_categories(monkeypatch):
    data = {"commercial_flights": [{"lat": IN_GULF[0], "lng": IN_GULF[1]}, {"lat": 0, "lng": 0}],
            "military_flights": [{"lat": 25, "lng": 55}]}
    monkeypatch.setattr(poller, "osiris_get", lambda path: data)
    assert poller.fetch_jets_in_bbox() == 2


@pytest.mark.parametrize("data", [{}, {"commercial_flights": [{"lat": 0, "lng": 0}]}])
def test_jets_zero_raises_instead_of_storing_zero(monkeypatch, data):
    monkeypatch.setattr(poller, "osiris_get", lambda path: data)
    with pytest.raises(ValueError):
        poller.fetch_jets_in_bbox()


def test_gdelt_counts_bbox_or_gulf_headline(monkeypatch):
    events = [{"lat": IN_GULF[0], "lng": IN_GULF[1], "name": "x"},
              {"lat": OUTSIDE[0], "lng": OUTSIDE[1], "name": "IRGC seizes tanker"},  # centroid, but Gulf story
              {"lat": OUTSIDE[0], "lng": OUTSIDE[1], "name": "Election in Ohio"}]
    monkeypatch.setattr(poller, "osiris_get", lambda path: {"events": events})
    assert poller.fetch_gdelt_events_in_bbox() == 2


def test_mil_jets_empty_world_raises(monkeypatch):
    monkeypatch.setattr(poller, "get_with_rate_limit_retry", lambda *a, **k: Resp(json_data={"ac": []}))
    with pytest.raises(ValueError):
        poller.fetch_mil_jets()
    ac = [{"lat": IN_GULF[0], "lon": IN_GULF[1]}, {"lat": 0, "lon": 0}]
    monkeypatch.setattr(poller, "get_with_rate_limit_retry", lambda *a, **k: Resp(json_data={"ac": ac}))
    assert poller.fetch_mil_jets() == (1, 2)


def test_rate_limit_retry_then_give_up(monkeypatch):
    seq = iter([Resp(429, headers={"Retry-After": "2"}), Resp(200, json_data={"ok": 1})])
    monkeypatch.setattr(poller.requests, "get", lambda url, **k: next(seq))
    assert poller.get_with_rate_limit_retry("u").json() == {"ok": 1}
    monkeypatch.setattr(poller.requests, "get", lambda url, **k: Resp(429))
    with pytest.raises(requests.HTTPError):
        poller.get_with_rate_limit_retry("u")


def test_gnss_dedupes_aircraft_across_anchors_and_waits_out_502(monkeypatch):
    rows = [{"hex": "a", "lat": 25, "lon": 52, "degraded": True},
            {"hex": "b", "lat": 25, "lon": 52, "degraded": False},
            {"hex": "c", "lat": 25, "lon": 52, "degraded": True},
            {"hex": "z", "lat": 40, "lon": 52, "degraded": True}]  # outside the box
    first = {"done": False}

    def fake(url, params, timeout):
        if not first["done"]:
            first["done"] = True
            raise requests.HTTPError("502", response=Resp(502))
        return Resp(json_data={"rows": rows})  # every anchor sees the same aircraft

    monkeypatch.setattr(poller, "get_with_rate_limit_retry", fake)
    # 3 distinct Gulf aircraft, 2 degraded; gpsjam formula 100*(2-1)/3
    assert poller.fetch_gnss_integrity() == (3, 2, 33.33)


# --- GDELT 2.0 export parsing and catch-up ----------------------------------

def gdelt_line(country="", lat="", lon="", quad="1", root="01"):
    f = [""] * 61
    f[poller.GDELT_COL_COUNTRY], f[poller.GDELT_COL_LAT], f[poller.GDELT_COL_LON] = country, lat, lon
    f[poller.GDELT_COL_QUAD_CLASS], f[poller.GDELT_COL_ROOT_CODE] = quad, root
    return "\t".join(f)


def test_gdelt_export_counts_from_zip(monkeypatch):
    lines = [gdelt_line("IR", quad="4", root="19"),              # Gulf by action country, violence
             gdelt_line("", "26", "52", quad="4", root="14"),     # Gulf by bbox, protest
             gdelt_line("US", "40", "-75", quad="4", root="19"),  # elsewhere
             gdelt_line("QA", quad="1"), "short\tline"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.export.CSV", "\n".join(lines))
    monkeypatch.setattr(poller.requests, "get", lambda url, timeout: Resp(content=buf.getvalue()))
    assert poller.fetch_gdelt_export_counts(0) == (3, 2, 1)
    monkeypatch.setattr(poller.requests, "get", lambda url, timeout: Resp(404))
    assert poller.fetch_gdelt_export_counts(0) is None


def test_gdelt_v2_catches_up_only_missing_exports():
    conn = sqlite3.connect(":memory:")
    conn.execute(poller.GDELT_V2_SCHEMA)
    step, latest = poller.GDELT_STEP_SECONDS, 1_800_000_000
    asked = []
    poller_latest, poller_fetch = poller.latest_gdelt_export_ts, poller.fetch_gdelt_export_counts
    try:
        poller.latest_gdelt_export_ts = lambda: latest
        poller.fetch_gdelt_export_counts = lambda ts: asked.append(ts) or (5, 2, 1)
        stored, row = poller.poll_gdelt_v2(conn)  # empty table: at most GDELT_MAX_CATCHUP exports
        assert stored == poller.GDELT_MAX_CATCHUP and row == (5, 2, 1)
        asked.clear()
        poller.latest_gdelt_export_ts = lambda: latest + 2 * step
        assert poller.poll_gdelt_v2(conn)[0] == 2 and asked == [latest + step, latest + 2 * step]
    finally:
        poller.latest_gdelt_export_ts, poller.fetch_gdelt_export_counts = poller_latest, poller_fetch


# --- main(): each feed independent ------------------------------------------

def test_main_gamma_down_still_stores_other_feeds(tmp_path, monkeypatch):
    db = tmp_path / "signals.db"
    monkeypatch.setattr(poller, "DB_PATH", str(db))
    monkeypatch.setattr(sys, "argv", ["poller.py"])

    def gamma_down():
        raise requests.Timeout("gamma slow")

    monkeypatch.setattr(poller, "fetch_markets", gamma_down)
    monkeypatch.setattr(poller, "fetch_jets_in_bbox", lambda: 90)
    monkeypatch.setattr(poller, "fetch_gdelt_events_in_bbox", lambda: 3)
    monkeypatch.setattr(poller, "poll_gdelt_v2", lambda conn: (0, None))
    monkeypatch.setattr(poller, "fetch_mil_jets", lambda: (4, 300))

    def gnss_broken():
        raise ValueError("no aircraft")

    monkeypatch.setattr(poller, "fetch_gnss_integrity", gnss_broken)
    poller.main()
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM odds").fetchone()[0] == 0
    assert conn.execute("SELECT aircraft_count FROM jets").fetchall() == [(90,)]
    assert conn.execute("SELECT event_count FROM gdelt").fetchall() == [(3,)]
    assert conn.execute("SELECT gulf_count, global_count FROM mil_jets").fetchall() == [(4, 300)]
    assert conn.execute("SELECT COUNT(*) FROM gnss").fetchone()[0] == 0  # broken feed: no row, not a 0


def test_main_stores_only_keyword_markets_and_their_tokens(tmp_path, monkeypatch):
    db = tmp_path / "signals.db"
    monkeypatch.setattr(poller, "DB_PATH", str(db))
    monkeypatch.setattr(sys, "argv", ["poller.py"])
    markets = [{"slug": "iran-x", "question": "Iran strikes?", "outcomes": '["Yes","No"]',
                "clobTokenIds": '["t1","t2"]', "outcomePrices": '["0.2","0.8"]'},
               {"slug": "nhl", "question": "Flyers vs. Oilers", "outcomePrices": '["0.5","0.5"]'}]
    monkeypatch.setattr(poller, "fetch_markets", lambda: markets)
    for name in ("fetch_jets_in_bbox", "fetch_gdelt_events_in_bbox", "fetch_mil_jets", "fetch_gnss_integrity"):
        monkeypatch.setattr(poller, name, lambda: (_ for _ in ()).throw(ValueError("off")))
    monkeypatch.setattr(poller, "poll_gdelt_v2", lambda conn: (_ for _ in ()).throw(ValueError("off")))
    poller.main()
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT slug, yes_probability FROM odds").fetchall() == [("iran-x", 0.2)]
    assert conn.execute("SELECT slug, yes_token FROM odds_tokens").fetchall() == [("iran-x", "t1")]
