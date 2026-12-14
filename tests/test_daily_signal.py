import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_sync  # noqa: E402
import pm_daily_signal  # noqa: E402


def make_db(tmp_path, monkeypatch):
    db = tmp_path / "signals.db"
    monkeypatch.setattr(pm_daily_signal, "DB_PATH", str(db))
    conn = sqlite3.connect(db)
    conn.execute(pm_daily_signal.SCHEMA)
    return conn


def test_cloud_imported_row_does_not_count_as_todays_run(tmp_path, monkeypatch):
    conn = make_db(tmp_path, monkeypatch)
    conn.execute(cloud_sync.ORIGIN_SCHEMA)
    now = int(time.time())
    conn.execute("INSERT INTO pm_signal VALUES ('2027-01-04', ?, 'pm3-v1', 0, 0.4, 40, 0)", (now,))
    conn.execute("INSERT INTO pm_signal_origin VALUES ('2027-01-04', 'cloud', ?)", (now,))
    conn.commit()
    assert not pm_daily_signal.already_ran_today()

    conn.execute("INSERT INTO pm_signal VALUES ('2027-01-03', ?, 'pm3-v1', 0, 0.4, 40, 0)", (now,))
    conn.commit()
    assert pm_daily_signal.already_ran_today()


def test_local_row_today_counts_without_origin_table(tmp_path, monkeypatch):
    conn = make_db(tmp_path, monkeypatch)
    assert not pm_daily_signal.already_ran_today()
    conn.execute("INSERT INTO pm_signal VALUES ('2027-01-04', ?, 'pm3-v1', 0, 0.4, 40, 0)", (int(time.time()),))
    conn.commit()
    assert pm_daily_signal.already_ran_today()


def test_a_local_run_counts_even_when_it_logged_nothing_new(tmp_path, monkeypatch):
    make_db(tmp_path, monkeypatch)
    assert not pm_daily_signal.already_ran_today()
    pm_daily_signal.mark_ran_today()
    assert pm_daily_signal.already_ran_today()


def test_all_downloads_failing_warns_once_a_day_and_retries(tmp_path, monkeypatch):
    """2026-12-10: Polymarket retired its endpoint and every daily run stored
    0 histories without telling anyone. Now: one Telegram a day, no 'ran today'
    mark (so the next hourly run retries), and nothing logged from stale data."""
    conn = make_db(tmp_path, monkeypatch)
    sent, steps = [], []
    monkeypatch.setattr(pm_daily_signal.backfill, "main", lambda: (0, 62))
    monkeypatch.setattr(pm_daily_signal, "send_telegram_message", lambda text: sent.append(text) or True)
    monkeypatch.setattr(pm_daily_signal, "fill_daily_gaps_from_hourly", lambda: steps.append("fill"))
    monkeypatch.setattr(pm_daily_signal, "mark_ran_today", lambda: steps.append("mark"))
    monkeypatch.setattr(pm_daily_signal, "already_ran_today", lambda: False)
    pm_daily_signal.main()
    pm_daily_signal.main()
    assert len(sent) == 1 and "failed for all 62 markets" in sent[0] and "pm3_z" not in sent[0]
    assert steps == []


def test_partial_downloads_carry_on(tmp_path, monkeypatch):
    make_db(tmp_path, monkeypatch)
    steps = []
    monkeypatch.setattr(pm_daily_signal.backfill, "main", lambda: (60, 62))
    monkeypatch.setattr(pm_daily_signal, "send_telegram_message", lambda text: steps.append("warn") or True)
    monkeypatch.setattr(pm_daily_signal, "fill_daily_gaps_from_hourly", lambda: steps.append("fill"))
    monkeypatch.setattr(pm_daily_signal, "mark_ran_today", lambda: steps.append("mark") or (_ for _ in ()).throw(StopIteration))
    monkeypatch.setattr(pm_daily_signal, "already_ran_today", lambda: False)
    try:
        pm_daily_signal.main()
    except StopIteration:
        pass
    assert steps == ["fill", "mark"]
