"""recover_gaps.py: no-lookahead price slots, heatmap decoding and aircraft
counts on synthetic data (no network)."""
import gzip
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import recover_gaps as rg  # noqa: E402


def test_value_at_uses_only_earlier_prices_and_refuses_stale_ones():
    pts = [(1000, 0.30), (1900, 0.35), (2800, 0.50)]
    assert rg.value_at(pts, 1899) == 0.30   # the 1900 point is not known yet
    assert rg.value_at(pts, 1900) == 0.35
    assert rg.value_at(pts, 999) is None
    assert rg.value_at(pts, 2800 + rg.STALE_SECONDS + 1) is None


def heatmap(slices):
    """Build a gzipped readsb heatmap: per slice [MAGIC, ms_hi, ms_lo, interval]
    then [hex|flags, lat*1e6, lon*1e6, alt/gs] per aircraft, plus an info entry."""
    rows = []
    for t, aircraft in slices:
        ms = int(t * 1000)
        rows.append([rg.HEATMAP_MAGIC, ms >> 32, ms & 0xFFFFFFFF, 10000])
        rows.append([0x123456, 1 << 30, 0x41424344, 0])  # info entry (callsign): no position
        for hex_, lat, lon in aircraft:
            rows.append([hex_ | (1 << 27), int(lat * 1e6), int(lon * 1e6), 0])
    return gzip.compress(np.array(rows, dtype=np.int64).astype("<u4").astype("<i4").tobytes())


def test_decode_heatmap_slices_positions_and_skips_info_entries():
    t = 1_796_544_000
    out = rg.decode_heatmap(heatmap([(t, [(0xABCDEF, 26.5, 52.25)]), (t + 10, [(0x000001, -33.9, 151.2)])]))
    assert [s[0] for s in out] == [t, t + 10]
    assert out[0][1].tolist() == [0xABCDEF] and abs(out[0][2][0] - 26.5) < 1e-6 and abs(out[0][3][0] - 52.25) < 1e-6
    assert len(out[1][1]) == 1


def test_aircraft_at_counts_distinct_gulf_aircraft_seen_in_the_last_minute():
    t = 1_796_544_600
    s = rg.decode_heatmap(heatmap([
        (t - 70, [(0x1, 26.0, 52.0)]),                    # older than the window: not listed
        (t - 30, [(0x2, 26.0, 52.0), (0x3, 25.0, 55.0), (0x9, 40.0, 0.0)]),
        (t - 10, [(0x2, 26.1, 52.1), (0x4, 24.0, 50.0)]),  # 0x2 again: counted once
        (t + 10, [(0x5, 26.0, 52.0)]),                    # after t: no lookahead
    ]))
    mil = {0x3, 0x9}
    assert rg.aircraft_at(s, t, mil) == (3, 1, 2)  # Gulf {2,3,4}; Gulf military {3}; military anywhere {3,9}
    assert rg.aircraft_at(s, t - 200, mil) is None


def test_archive_download_resumes_after_a_dropped_connection(monkeypatch):
    import requests as rq
    monkeypatch.setattr(rg.time, "sleep", lambda s: None)
    data = {"u.aa": b"0123456789", "u.ab": b"abcdef"}
    calls = []

    class Raw:
        def __init__(self, body, fail_at):
            self.body, self.pos, self.fail_at = body, 0, fail_at

        def read(self, n):
            if self.fail_at is not None and self.pos >= self.fail_at:
                raise rq.exceptions.ConnectionError("dropped")
            out = self.body[self.pos:self.pos + 4]
            self.pos += len(out)
            return out

    class Resp:
        def __init__(self, url, headers):
            start = int(headers["Range"][6:-1]) if headers else 0
            calls.append((url, start))
            self.status_code = 206 if headers else (200 if url in data else 404)
            # the first connection to u.aa drops after 4 bytes
            fail = 4 if url == "u.aa" and len(calls) == 1 else None
            self.raw = Raw(data.get(url, b"")[start:], fail)

        def close(self):
            pass

    p = rg._Parts(["u.aa", "u.ab", "u.ac"], get=Resp)
    got = b""
    while (c := p.read()):
        got += c
    assert got == b"0123456789abcdef"
    assert ("u.aa", 4) in calls  # resumed at the byte where it dropped
