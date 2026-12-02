"""Trade logic of track_record.py on synthetic prices (no network, no DB)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import track_record as tr  # noqa: E402


def make(fired_days, n_days=20):
    days = pd.bdate_range("2027-01-04", periods=n_days)
    px = pd.DataFrame({"BNO": np.arange(100.0, 100 + n_days), "XLE": np.full(n_days, 50.0)}, index=days)
    rec = pd.DataFrame({"pm3_z": 2.0, "fired": 0, "computed_at": 0}, index=days)
    rec.loc[[days[i] for i in fired_days], "fired"] = 1
    return rec, px, days


def test_entry_next_close_exit_after_hold_minus_costs():
    rec, px, days = make([0])
    (t,) = tr.evaluate_trades(rec, px)
    assert t["entry"] == days[1] and t["exit"] == days[1 + tr.HOLD_DAYS] and t["status"] == "closed"
    assert np.isclose(t["BNO"], 106 / 101 - 1 - tr.COST_ROUND_TRIP)
    assert np.isclose(t["XLE"], -tr.COST_ROUND_TRIP)


def test_no_new_entry_while_position_open():
    rec, px, days = make([0, 2, 6])  # day 2 inside trade 1 (exit day 6); day 6 = exit day, allowed
    t = tr.evaluate_trades(rec, px)
    assert [x["status"] for x in t] == ["closed", "skipped (position open)", "closed"]
    assert t[2]["entry"] == days[7]


def test_open_and_pending_trades_are_reported_not_dropped():
    rec, px, days = make([15, 19], n_days=20)  # 15: open 4/5 days; 19: skipped while open
    t = tr.evaluate_trades(rec, px)
    assert t[0]["status"].startswith("open") and "BNO_mtm" in t[0]
    assert t[1]["status"] == "skipped (position open)"
    rec2, px2, days2 = make([19], n_days=20)
    assert tr.evaluate_trades(rec2, px2)[0]["status"] == "pending entry"
