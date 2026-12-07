"""scorer.py outside the pm3_z percentile (that is tests/test_score_v2.py):
context components, feed health, credentials, the dead-man helpers and
main()'s alert wiring. No network."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scorer  # noqa: E402

NOW = 1_800_000_000
Q = 15 * 60  # poller cadence


def conn_with(table, col, rows):
    conn = sqlite3.connect(":memory:")
    conn.execute(f"CREATE TABLE {table} (ts INTEGER, {col} REAL)")
    conn.executemany(f"INSERT INTO {table} VALUES (?, ?)", rows)
    return conn


def baseline(n, value, latest):
    return [(NOW - (i + 1) * Q, value) for i in range(n)] + [(NOW - 60, latest)]


def comp(conn):
    return scorer.compute_vs_baseline_component(conn, "jets", "aircraft_count", NOW,
                                                scorer.JETS_FULL_SCALE_PCT, scorer.JETS_MAX_POINTS, "jets")


# --- vs-baseline component (jets, gdelt, and the shadow mil_jets/gnss) -----

def test_baseline_component_percent_above_and_cap():
    c = comp(conn_with("jets", "aircraft_count", baseline(40, 100, 150)))
    assert c["raw_avg_7d"] == 100 and c["pct_above_avg"] == 0.5
    assert c["points"] == 0.5 * scorer.JETS_MAX_POINTS
    assert comp(conn_with("jets", "aircraft_count", baseline(40, 100, 500)))["points"] == scorer.JETS_MAX_POINTS
    assert comp(conn_with("jets", "aircraft_count", baseline(40, 100, 50)))["points"] == 0  # below average: 0, not negative


def test_baseline_component_refuses_stale_thin_or_missing_data():
    assert "no jets data" in comp(conn_with("jets", "aircraft_count", []))["note"]
    stale = [(NOW - scorer.MAX_LATEST_AGE_SECONDS - 60, 100)]
    assert "stale" in comp(conn_with("jets", "aircraft_count", stale))["note"]
    thin = comp(conn_with("jets", "aircraft_count", baseline(scorer.MIN_BASELINE_SAMPLES - 1, 100, 300)))
    assert "too thin" in thin["note"] and thin["points"] == 0


def test_baseline_floor_keeps_zero_average_from_zeroing_the_component():
    c = comp(conn_with("jets", "aircraft_count", baseline(40, 0, 3)))
    assert c["pct_above_avg"] == (3 - scorer.BASELINE_AVG_FLOOR) / scorer.BASELINE_AVG_FLOOR


def test_gdelt_v2_six_hour_window_against_seven_day_average():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE gdelt_v2 (export_ts INTEGER, fetched_ts INTEGER, gulf_events INTEGER, "
                 "gulf_material_conflict INTEGER, gulf_violence INTEGER)")
    latest = NOW - Q
    rows = [(latest - i * Q, 0, 0, 1, 0) for i in range(24, 400)]  # baseline: 1 per export
    rows += [(latest - i * Q, 0, 0, 2, 0) for i in range(24)]      # last 6 h: 2 per export
    conn.executemany("INSERT INTO gdelt_v2 VALUES (?, ?, ?, ?, ?)", rows)
    c = scorer.compute_gdelt_v2_component(conn, NOW)
    assert c["raw_6h"] == 48 and c["raw_avg_6h_7d"] == 24 and c["pct_above_avg"] == 1.0
    assert c["points"] == scorer.GDELT_MAX_POINTS
    conn.execute("DELETE FROM gdelt_v2 WHERE export_ts < ?", (latest - 100 * Q,))
    assert "too thin" in scorer.compute_gdelt_v2_component(conn, NOW)["note"]


def test_vix_component_scale_and_failure(monkeypatch):
    import pandas as pd

    class T:
        def __init__(self, close):
            self.close = close

        def history(self, **k):
            if self.close is None:
                raise RuntimeError("yahoo down")
            return pd.DataFrame({"Close": [self.close]})

    monkeypatch.setattr(scorer.yf, "Ticker", lambda s: T(22.0))
    assert scorer.compute_vix_component() == {"raw_vix": 22.0, "points": 10.0}
    monkeypatch.setattr(scorer.yf, "Ticker", lambda s: T(None))
    c = scorer.compute_vix_component()
    assert c["raw_vix"] is None and "failed" in c["note"]


# --- feed health ------------------------------------------------------------

def health_db():
    conn = sqlite3.connect(":memory:")
    for table, col, _ in scorer.FEED_MAX_AGE_SECONDS.values():
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({col} INTEGER)")
        conn.execute(f"INSERT INTO {table} VALUES (?)", (NOW - 60,))
    return conn


def test_feed_down_alerts_once_after_an_hour_then_recovers():
    conn = health_db()
    conn.execute("DELETE FROM jets")
    down, msgs = scorer.check_feed_health(conn, NOW, vix_ok=True)
    assert down == {"jets": None} and msgs == []  # down, but not for an hour yet
    t = NOW + scorer.FEED_DOWN_ALERT_SECONDS
    for table, col, _ in scorer.FEED_MAX_AGE_SECONDS.values():
        if table != "jets":
            conn.execute(f"INSERT INTO {table} VALUES (?)", (t - 60,))
    assert scorer.check_feed_health(conn, t, True)[1] == ["DOWN  jets: no data at all"]
    assert scorer.check_feed_health(conn, t + Q, True)[1] == []  # not repeated every run
    for table, col, _ in scorer.FEED_MAX_AGE_SECONDS.values():
        conn.execute(f"INSERT INTO {table} VALUES (?)", (t + 2 * Q - 60,))
    msgs = scorer.check_feed_health(conn, t + 2 * Q, True)[1]
    assert len(msgs) == 1 and msgs[0].startswith("RECOVERED  jets")


def test_vix_failure_counts_as_a_down_feed():
    assert scorer.check_feed_health(health_db(), NOW, vix_ok=False)[0] == {"vix": None}


# --- credentials and dead-man helpers ---------------------------------------

def test_telegram_credentials_env_first_then_files(tmp_path, monkeypatch):
    a, b = tmp_path / "a.env", tmp_path / "b.env"
    a.write_text("# comment\nTELEGRAM_BOT_TOKEN=file-token\n")
    b.write_text("TELEGRAM_BOT_TOKEN=ignored\nTELEGRAM_CHANNEL=file-chan\n")
    monkeypatch.setattr(scorer, "TELEGRAM_ENV_FILES", [a, b, tmp_path / "missing.env"])
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL", raising=False)
    assert scorer.load_telegram_credentials() == ("file-token", "file-chan")
    monkeypatch.setenv("TELEGRAM_CHANNEL", "env-chan")
    assert scorer.load_telegram_credentials() == ("file-token", "env-chan")


def test_back_online_only_after_the_watchers_alert_window():
    limit = scorer.DEADMAN_ALERT_AFTER_MINUTES * 60
    assert scorer.back_online_message(NOW - limit + 1, NOW) is None
    assert "back online after 1.2 h" in scorer.back_online_message(NOW - limit, NOW)


# --- main(): row shape and alert wiring --------------------------------------

@pytest.fixture
def run_main(tmp_path, monkeypatch):
    db = tmp_path / "signals.db"
    monkeypatch.setattr(scorer, "DB_PATH", str(db))
    import poller  # the poller runs first in the same cron line and creates its tables
    c = sqlite3.connect(db)
    for schema in (poller.SCHEMA, poller.JETS_SCHEMA, poller.GDELT_SCHEMA):
        c.execute(schema)
    c.commit()
    c.close()
    sent, spawned = [], []
    monkeypatch.setattr(scorer, "send_telegram_message", lambda text: sent.append(text) or True)
    monkeypatch.setattr(scorer, "ping_healthcheck", lambda score: None)
    monkeypatch.setattr(scorer, "write_heartbeat", lambda score, ts: None)
    monkeypatch.setattr(scorer, "compute_vix_component", lambda: {"raw_vix": 18.0, "points": 3.0})
    import types
    monkeypatch.setitem(sys.modules, "explain", types.SimpleNamespace(spawn=lambda kind: spawned.append(kind)))

    def go(points):
        monkeypatch.setattr(scorer, "compute_pm_component",
                            lambda now: {"points": points, "pm3_z": 3.1, "n_active": 40, "basis": "live",
                                         "history_days": 700, "history_from": "2024-09-01"})
        scorer.main()
        rows = sqlite3.connect(db).execute("SELECT score, components FROM signals ORDER BY ts").fetchall()
        return rows[-1][0], json.loads(rows[-1][1])

    return go, sent, spawned


def test_main_score_is_the_percentile_and_context_carries_no_points(run_main):
    go, sent, spawned = run_main
    score, c = go(55.0)
    assert score == 55.0 and c["version"] == scorer.SCORE_VERSION
    assert "points" not in c["context"]["vix"] and c["context"]["vix"]["raw_vix"] == 18.0
    assert all("points" not in v for v in c["context"]["shadow"].values())
    assert not any("escalation score" in s for s in sent) and spawned == []


def test_main_alerts_at_threshold_and_explains_only_on_crossing(run_main):
    go, sent, spawned = run_main
    go(scorer.ALERT_THRESHOLD)
    assert any("escalation score" in s for s in sent) and spawned == ["score"]
    go(99.0)  # still above: alert again, but no second explanation
    assert sum("escalation score" in s for s in sent) == 2 and spawned == ["score"]
