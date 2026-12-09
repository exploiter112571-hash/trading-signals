#!/usr/bin/env python3
"""Collect the poller's live-only feeds without the local apps, so the cloud
runner can keep sampling them while this PC is off.

poller.py gets two of its feeds through apps that run on this PC:
  jets  Osiris /api/flights: aircraft in GULF_BBOX from adsb.lol tiles
  gnss  God's Eye View /api/gnss-integrity: GPS-integrity verdicts on adsb.lol data
This module computes both straight from adsb.lol with the same tiles,
filters and rules (checked against the apps' source, see each function), so
cloud rows can share the laptop's tables. odds and mil_jets reuse poller.py's
own functions, which already call public APIs directly. GDELT 2.0 is not
needed here: the poller re-downloads missed exports itself.

    python3 cloud_collect.py OUT_DIR   append one row per feed to OUT_DIR/*.csv
    python3 cloud_collect.py --compare compare with Osiris/GEV running locally
"""

import csv
import math
import sys
import time
from pathlib import Path

import requests

import poller

ADSB_POINT = "https://api.adsb.lol/v2/lat/{lat}/lon/{lon}/dist/{dist}"
# Osiris src/app/api/flights/route.ts REGIONS: the four 250 NM tiles that
# cover GULF_BBOX (its six continental regions do not reach the box).
OSIRIS_GULF_TILES = [(24.0, 50.5), (28.0, 50.5), (24.0, 55.5), (28.0, 55.5)]
TILE_NM = 250
# God's Eye View src/layers/gnss/records.js (classifier gev-nic-nacp-v2).
GNSS_NIC_THRESHOLD = 7
GNSS_NACP_THRESHOLD = 8
GNSS_MAX_POSITION_AGE_S = 60
GNSS_TYPES = {"adsb_icao", "mlat"}
GNSS_VERSIONS = {1, 2}


def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def adsb_point(lat, lon):
    resp = poller.get_with_rate_limit_retry(ADSB_POINT.format(lat=lat, lon=lon, dist=TILE_NM),
                                            timeout=poller.ADSB_TIMEOUT_SECONDS,
                                            headers={"User-Agent": poller.USER_AGENT})
    return resp.json().get("ac") or []


def jets_count(tiles_ac):
    """Osiris: aircraft from all tiles, first occurrence per hex (lower-cased,
    trimmed; no hex = skipped), minus fixed towers (type TWR) and rows with no
    position; poller.py then counts those inside GULF_BBOX."""
    seen, count, total = set(), 0, 0
    for ac in (a for tile in tiles_ac for a in tile):
        hex_ = (ac.get("hex") or "").lower().strip()
        if not hex_ or hex_ in seen:
            continue
        seen.add(hex_)
        if (ac.get("t") or "").upper() == "TWR" or ac.get("lat") is None or ac.get("lon") is None:
            continue
        total += 1
        if poller.in_bbox(ac["lat"], ac["lon"], poller.GULF_BBOX):
            count += 1
    if total == 0 or count == 0:  # same broken-feed guard as poller.fetch_jets_in_bbox
        raise ValueError(f"adsb.lol tiles: {count} Gulf aircraft of {total} (feed broken)")
    return count


def gnss_rows(payload_ac):
    """God's Eye View normalizeGnssAircraft(): one verdict per qualifying aircraft."""
    rows, seen = [], set()
    for a in payload_ac:
        if not isinstance(a, dict):
            continue
        hex_ = a.get("hex") if isinstance(a.get("hex"), str) else ""
        if not (len(hex_.lstrip("~")) == 6 and all(c in "0123456789abcdef" for c in hex_.lstrip("~"))
                and hex_.count("~") <= 1 and (hex_[0] == "~" or "~" not in hex_)) or hex_ in seen:
            continue
        if a.get("type") not in GNSS_TYPES or a.get("version") not in GNSS_VERSIONS:
            continue
        if a.get("alt_baro") == "ground" or not _finite(a.get("alt_baro")):
            continue
        derived = lambda f: f in (a.get("tisb") or []) or f in (a.get("mlat") or [])  # noqa: E731
        nic = a["nic"] if _finite(a.get("nic")) and not derived("nic") else None
        nacp = a["nac_p"] if _finite(a.get("nac_p")) and not derived("nac_p") else None
        lat, lon = a.get("lat"), a.get("lon")
        if not _finite(lat) or abs(lat) > 90 or not _finite(lon) or abs(lon) > 180:
            continue
        age = a.get("seen_pos")
        if not _finite(age) or age < 0 or age > GNSS_MAX_POSITION_AGE_S:
            continue
        gps_lost = _finite(a.get("gpsOkBefore")) and a["gpsOkBefore"] > 0
        if nic is None and nacp is None and not gps_lost:
            continue
        if gps_lost and _finite(a.get("gpsOkLat")) and abs(a["gpsOkLat"]) <= 90 \
                and _finite(a.get("gpsOkLon")) and abs(a["gpsOkLon"]) <= 180:
            lat, lon = a["gpsOkLat"], a["gpsOkLon"]
        seen.add(hex_)
        degraded = gps_lost or (nacp is not None and nacp < GNSS_NACP_THRESHOLD) or (
            nic is not None and nic < GNSS_NIC_THRESHOLD and not (nic == 0 and nacp is not None and nacp >= 10))
        rows.append({"hex": hex_, "lat": lat, "lon": lon, "degraded": degraded})
    return rows


def gnss_summary(anchor_ac):
    """poller.fetch_gnss_integrity() over GEV's anchors: Gulf aircraft by hex
    (a later anchor overwrites), then the gpsjam formula."""
    aircraft = {}
    for ac in anchor_ac:
        for row in gnss_rows(ac):
            if poller.in_bbox(row["lat"], row["lon"], poller.GULF_BBOX):
                aircraft[row["hex"]] = row["degraded"]
    if not aircraft:
        raise ValueError("no qualifying aircraft in the Gulf bbox")
    total, degraded = len(aircraft), sum(aircraft.values())
    return total, degraded, round(100 * max(0, degraded - 1) / total, 2)


def fetch_tiles(points):
    out = []
    for lat, lon in points:
        time.sleep(poller.ADSB_SPACING_SECONDS)
        out.append(adsb_point(lat, lon))
    return out


def collect():
    """{table: [row, ...]} for this moment; a failing feed is left out."""
    ts = int(time.time())
    out = {}
    try:
        rows = [(ts, m.get("slug"), m.get("question"), poller.extract_yes_probability(m))
                for m in poller.fetch_markets() if poller.matches_keywords(m.get("question"))]
        if rows:
            out["odds"] = rows
    except Exception as exc:
        print(f"odds: {exc}")
    for table, fn in (("jets", lambda: [(ts, jets_count(fetch_tiles(OSIRIS_GULF_TILES)))]),
                      ("gnss", lambda: [(ts, *gnss_summary(fetch_tiles(poller.GEV_GNSS_ANCHORS)))]),
                      ("mil_jets", lambda: [(ts, *poller.fetch_mil_jets())])):
        try:
            out[table] = fn()
        except Exception as exc:
            print(f"{table}: {exc}")
    return out


COLUMNS = {"odds": ["ts", "slug", "question", "yes_probability"], "jets": ["ts", "aircraft_count"],
           "gnss": ["ts", "aircraft", "degraded", "degraded_pct"], "mil_jets": ["ts", "gulf_count", "global_count"]}


def main():
    if "--compare" in sys.argv:
        tiles = fetch_tiles(OSIRIS_GULF_TILES)
        anchors = fetch_tiles(poller.GEV_GNSS_ANCHORS)
        print(f"jets  local Osiris {poller.fetch_jets_in_bbox()}  |  direct {jets_count(tiles)}")
        print(f"gnss  local GEV {poller.fetch_gnss_integrity()}  |  direct {gnss_summary(anchors)}")
        return
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    for table, rows in collect().items():
        path = out_dir / f"{table}.csv"
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(COLUMNS[table])
            w.writerows(rows)
        print(f"{table}: {len(rows)} row(s)")


if __name__ == "__main__":
    main()
