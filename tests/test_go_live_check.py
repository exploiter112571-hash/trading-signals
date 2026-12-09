"""go_live_check.py: the docs/GO_LIVE.md gate tests on synthetic returns."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import go_live_check as gl  # noqa: E402


def test_constants_match_go_live_doc():
    doc = (Path(gl.__file__).parent / "docs" / "GO_LIVE.md").read_text()
    assert "**25 traded signals**" in doc and gl.MIN_TRADES == 25
    assert "**2028-12-31**" in doc and gl.EVAL_DEADLINE.isoformat() == "2028-12-31"
    assert "p < 0.05" in doc and gl.P_MAX == 0.05
    assert "within 0.3%" in doc and gl.FILL_GAP_MAX == 0.003
    assert "at least 90%" in doc and gl.TRADED_SHARE_MIN == 0.90


def test_strong_record_passes_evidence_gates():
    rng = np.random.default_rng(1)
    pool = rng.normal(0.002, 0.03, 500)
    r = np.full(25, 0.03) + rng.normal(0, 0.005, 25)
    assert all(ok for _, _, ok in gl.evidence_gates(r, pool, pool + gl.tr.COST_ROUND_TRIP))


def test_one_lucky_trade_fails_gate_3_and_noise_fails_gate_2():
    pool = np.random.default_rng(2).normal(0.0, 0.03, 500)
    lucky = np.array([0.40] + [-0.01] * 24)
    gates = gl.evidence_gates(lucky, pool, pool)
    assert gates[0][2] and not gates[2][2]
    noise = np.random.default_rng(3).normal(0.0, 0.03, 25)
    assert not gl.evidence_gates(noise, pool, pool)[1][2]


def test_no_trades_passes_nothing():
    assert not any(ok for _, _, ok in gl.evidence_gates(np.array([]), np.array([0.01]), np.array([0.01])))


def trade(day, bno, xle):
    return {"signal_day": pd.Timestamp(day), "entry": pd.Timestamp(day), "status": "closed", "BNO": bno, "XLE": xle}


def test_fill_gap_and_traded_share():
    trades = [trade("2027-01-04", 0.02, 0.01), trade("2027-02-01", -0.01, 0.0)]
    legs = [dict(signal_day="2027-01-04", symbol="BNO", status="closed", entry_price=100.0, exit_price=102.5,
                 qty=10, entry_commission=0, exit_commission=0),
            dict(signal_day="2027-02-01", symbol="XLE", status="missed", entry_price=None, exit_price=None, qty=None)]
    gap, n = gl.fill_gap(trades, legs)
    assert n == 1 and abs(gap - 0.005) < 1e-12
    share, n_sig = gl.traded_share(trades, legs)
    assert n_sig == 2 and share == 0.5
