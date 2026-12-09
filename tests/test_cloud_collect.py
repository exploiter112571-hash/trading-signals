"""cloud_collect.py: the Osiris jet count and God's Eye View GPS rule, on
synthetic adsb.lol payloads (no network)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cloud_collect as cc  # noqa: E402

GULF = {"lat": 26.0, "lon": 52.0}


def test_jets_dedupes_across_tiles_and_drops_towers_and_unplaced():
    t1 = [dict(GULF, hex="AAA111"), dict(GULF, hex="bbb222"), dict(GULF, hex="ccc333", t="TWR")]
    t2 = [dict(GULF, hex=" aaa111 "), {"hex": "ddd444", "lat": None, "lon": 52}, {"hex": "eee555", "lat": 0, "lon": 0}]
    assert cc.jets_count([t1, t2]) == 2  # aaa111 once, bbb222; tower, unplaced and outside excluded


def test_jets_broken_feed_raises():
    with pytest.raises(ValueError):
        cc.jets_count([[], []])


def ac(hex_, **kw):
    base = {"hex": hex_, "type": "adsb_icao", "version": 2, "alt_baro": 30000, "lat": 26.0, "lon": 52.0,
            "seen_pos": 5, "nic": 8, "nac_p": 9}
    base.update(kw)
    return base


def test_gnss_rule_matches_gods_eye_view():
    rows = {r["hex"]: r["degraded"] for r in cc.gnss_rows([
        ac("a00001"),                          # healthy
        ac("a00002", nac_p=7),                 # NACp below 8
        ac("a00003", nic=6),                   # NIC below 7
        ac("a00004", nic=0, nac_p=10),         # NIC 0 with good NACp: not degraded
        ac("a00005", gpsOkBefore=1.0),         # GPS lost
        ac("a00006", nic=3, mlat=["nic"]),     # derived NIC ignored -> healthy
        ac("a00007", alt_baro="ground"),       # on the ground: skipped
        ac("a00008", version=0),               # old transponder: skipped
        ac("a00009", seen_pos=90),             # stale position: skipped
        ac("ZZZ", nic=1),                      # bad hex: skipped
        ac("a00001", nic=1),                   # duplicate hex: first wins
    ])}
    assert rows == {"a00001": False, "a00002": True, "a00003": True, "a00004": False,
                    "a00005": True, "a00006": False}


def test_gnss_summary_uses_gpsjam_formula_in_the_box():
    anchors = [[ac("a00001"), ac("a00002", nac_p=5), ac("a00003", nac_p=5)],
               [ac("a00004", lat=40.0)]]  # outside the Gulf box
    assert cc.gnss_summary(anchors) == (3, 2, 33.33)
