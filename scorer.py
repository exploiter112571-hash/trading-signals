#!/usr/bin/env python3
"""Compute the 0-100 Gulf escalation score (SCORE_VERSION pm-pctl-v1).

The score is a percentile: where today's signed 3-day Polymarket escalation
index (pm3_z, the index behind the frozen pm3-v1 rule; research/pm_signal.py)
stands against every daily value since the history starts (Sep 2024). 98
means higher than 98% of past days. Today's value is live: each open
market's current price is fed in as if the day closed now. If that fails,
the latest daily value is used and the component says so.

Why: the research found that GDELT news volume and jets predict nothing
(research/FINDINGS.md, research/JETS_RESULTS.md), and VIX only predicts
general volatility. Under the old points score (now in table signals_v0)
VIX gave ~66% of the points, the Polymarket part 4%, and the score never
reached its alert level of 60. Jets, GDELT and VIX are still logged, under
"context", with no points: they show what is happening now.

Caveat: the backtest used the once-a-day value; intraday readings are not
backtested.

Every run is logged to table `signals` (ts, score, components JSON) in the
same signals.db. If score >= ALERT_THRESHOLD (top 2% of days), sends a
Telegram message with the breakdown. Telegram credentials (TELEGRAM_BOT_TOKEN,
TELEGRAM_CHANNEL) are read from, first match wins: the environment, this
repo's .env (see .env.example), then ~/ews/.env.
"""

import json
import os
from datetime import datetime
import sqlite3
import time
from pathlib import Path

import requests
import yfinance as yf

HERE = Path(__file__).resolve().parent
# signals.db lives next to this file unless SIGNALS_DB points elsewhere.
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
TELEGRAM_ENV_FILES = [HERE / ".env", Path.home() / "ews" / ".env"]
REQUEST_TIMEOUT_SECONDS = 15

SCORE_VERSION = "pm-pctl-v1"
# Percentile bands of the score (share of past days with a lower pm3_z).
ALERT_THRESHOLD = 98   # top 2% of days
ELEVATED_AT = 90       # top 10% of days
LIVE_PRICE_MAX_AGE_SECONDS = 2 * 60 * 60  # a "current" price older than this is not used
LIVE_PRICE_WORKERS = 6

LOOKBACK_DAYS = 7
DELTA_WINDOW_SECONDS = 24 * 60 * 60
# The "24h-ago" odds snapshot must be no older than 24h + this slack. Without
# it, after the machine sleeps for days/weeks the delta silently compares
# against stale odds from long ago.
DELTA_MAX_SLACK_SECONDS = 6 * 60 * 60
# Latest jets/gdelt row must be this fresh, else that component scores 0
# (protects against scoring a stale reading when Osiris is down).
MAX_LATEST_AGE_SECONDS = 45 * 60
# Minimum baseline rows (~4h at 15-min cadence) before a 7-day average is
# trusted; with gaps in collection a handful of rows makes a noisy baseline.
MIN_BASELINE_SAMPLES = 16
# Floor on the baseline average for count data, so a 0 baseline doesn't
# zero out the component (previously avg 0 -> pct_above forced to 0).
BASELINE_AVG_FLOOR = 1.0

# --- component point caps ---
MARKET_DELTA_MAX_POINTS = 35
JETS_MAX_POINTS = 25
GDELT_MAX_POINTS = 20
VIX_MAX_POINTS = 20

# Market delta of 0 -> 0 pts, +0.20 (20 percentage points, 24h) -> full points.
# Negative deltas (probability falling) score 0, not negative.
MARKET_DELTA_FULL_SCALE = 0.20

# Percent-above-7-day-average that earns full points for jets/gdelt.
JETS_FULL_SCALE_PCT = 1.0   # +100% above average -> full 25 pts
GDELT_FULL_SCALE_PCT = 1.0  # +100% above average -> full 20 pts

# VIX linear scale: at/below VIX_FLOOR -> 0 pts, at/above VIX_CEILING -> full pts.
VIX_FLOOR = 12.0
VIX_CEILING = 32.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    ts INTEGER NOT NULL,
    score REAL NOT NULL,
    components TEXT NOT NULL
)
"""


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def read_env_file(path):
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def load_telegram_credentials():
    """Token and channel from the environment, else the first env file that sets them."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    channel = os.environ.get("TELEGRAM_CHANNEL")
    for path in TELEGRAM_ENV_FILES:
        if token and channel:
            break
        values = read_env_file(path)
        token = token or values.get("TELEGRAM_BOT_TOKEN")
        channel = channel or values.get("TELEGRAM_CHANNEL")
    return token or None, channel or None


def send_telegram_message(text):
    token, channel = load_telegram_credentials()
    if not token or not channel:
        print("Telegram credentials not set (env vars, pipeline .env or ~/ews/.env) -- skipping alert send.")
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": channel, "text": text},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        print(f"Telegram send failed: {exc}")
        return False
    if not resp.ok:
        print(f"Telegram send failed: {resp.status_code} {resp.text}")
        return False
    return True


def ping_healthcheck(score):
    """Dead-man's switch: tell an external monitor (e.g. healthchecks.io) this
    run scored. If the PC sleeps, crashes or loses network, the pings stop
    and the monitor alerts you -- the one failure this pipeline can't report
    itself. URL from HEALTHCHECK_URL (env or .env); no URL, no ping."""
    url = os.environ.get("HEALTHCHECK_URL")
    for path in TELEGRAM_ENV_FILES:
        url = url or read_env_file(path).get("HEALTHCHECK_URL")
    url = (url or "").strip().strip('"').strip("'")
    if not url:
        return
    try:
        requests.post(url, data=f"score {score}", timeout=10)
    except requests.RequestException as exc:
        print(f"healthcheck ping failed: {exc}")


DEADMAN_ALERT_AFTER_MINUTES = 75  # keep in step with .github/workflows/deadman.yml


def env_value(key):
    val = os.environ.get(key)
    for path in TELEGRAM_ENV_FILES:
        val = val or read_env_file(path).get(key)
    return (val or "").strip().strip('"').strip("'") or None


def write_heartbeat(score, now_ts):
    """Dead-man's switch, GitHub side: write {ts, score} to a secret gist
    (HEARTBEAT_GIST_ID) through the gh CLI. A scheduled GitHub Action reads
    it and sends one Telegram message when it goes stale (PC off/asleep)."""
    gist = env_value("HEARTBEAT_GIST_ID")
    if not gist:
        return
    import shutil
    import subprocess
    gh = shutil.which("gh") or str(Path.home() / ".local" / "bin" / "gh")  # cron's PATH lacks ~/.local/bin
    body = json.dumps({"files": {"heartbeat.json": {"content": json.dumps({"ts": now_ts, "score": score})}}})
    try:
        p = subprocess.run([gh, "api", "-X", "PATCH", f"gists/{gist}", "--input", "-", "--silent"],
                           input=body, capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            print(f"heartbeat gist update failed: {p.stderr.strip()[:200]}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"heartbeat gist update failed: {exc}")


def back_online_message(prev_ts, now_ts):
    """Pairs the GitHub watcher's 'stopped' alert: sent on the first run after
    a gap long enough for that alert to have fired."""
    gap = now_ts - prev_ts
    if gap < DEADMAN_ALERT_AFTER_MINUTES * 60:
        return None
    last = datetime.fromtimestamp(prev_ts).strftime("%a %d %b %H:%M")
    return f"Pipeline back online after {gap / 3600:.1f} h without data (last score {last} local)."


# --- component: prediction-market 24h delta ---

CLOB_HISTORY_URL = "https://clob.polymarket.com/prices-history"
HISTORY_TIMEOUT_SECONDS = 6
HISTORY_MAX_FAILURES = 3      # stop asking Polymarket after this many errors in one run
FRESH_MARKET_SECONDS = 60 * 60  # only backfill markets seen in the last hour

BACKFILL_SCHEMA = """
CREATE TABLE IF NOT EXISTS odds_backfill (
    slug TEXT NOT NULL,
    ts INTEGER NOT NULL,          -- time of Polymarket's price point
    yes_probability REAL NOT NULL,
    fetched_ts INTEGER NOT NULL,
    PRIMARY KEY (slug, ts)
);
CREATE TABLE IF NOT EXISTS odds_tokens (slug TEXT PRIMARY KEY, yes_token TEXT, updated_ts INTEGER);
"""


def backfill_old_price(conn, slug, now_ts, state):
    """24h-old YES price for a market from Polymarket's own price history,
    for when this PC wasn't running 24 h ago. Cached in odds_backfill (kept
    apart from `odds`, which only holds what the poller observed)."""
    lo, hi = now_ts - DELTA_WINDOW_SECONDS - DELTA_MAX_SLACK_SECONDS, now_ts - DELTA_WINDOW_SECONDS
    row = conn.execute("SELECT yes_probability FROM odds_backfill WHERE slug = ? AND ts BETWEEN ? AND ? "
                       "ORDER BY ts DESC LIMIT 1", (slug, lo, hi)).fetchone()
    if row:
        return row[0]
    if state["failures"] >= HISTORY_MAX_FAILURES:
        return None
    tok = conn.execute("SELECT yes_token FROM odds_tokens WHERE slug = ?", (slug,)).fetchone()
    if not tok:
        return None
    try:
        resp = requests.get(CLOB_HISTORY_URL, params={"market": tok[0], "startTs": lo, "endTs": hi, "fidelity": 60},
                            timeout=HISTORY_TIMEOUT_SECONDS)
        resp.raise_for_status()
        points = [pt for pt in resp.json().get("history", []) if lo <= pt["t"] <= hi]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        state["failures"] += 1
        return None
    if not points:
        return None
    pt = max(points, key=lambda x: x["t"])
    conn.execute("INSERT OR REPLACE INTO odds_backfill VALUES (?, ?, ?, ?)", (slug, pt["t"], float(pt["p"]), now_ts))
    return float(pt["p"])


def compute_market_delta_component(conn, now_ts):
    markets = [r[0] for r in conn.execute("SELECT DISTINCT slug FROM odds")]
    if not markets:
        return {"raw_avg_delta": None, "points": 0, "note": "no market data"}
    conn.executescript(BACKFILL_SCHEMA)
    state = {"failures": 0}
    n_backfilled = 0

    deltas = []
    for slug in markets:
        newer = conn.execute(
            "SELECT yes_probability FROM odds WHERE slug = ? AND ts <= ? ORDER BY ts DESC LIMIT 1",
            (slug, now_ts),
        ).fetchone()
        older = conn.execute(
            "SELECT yes_probability FROM odds WHERE slug = ? AND ts <= ? AND ts >= ? "
            "ORDER BY ts DESC LIMIT 1",
            (slug, now_ts - DELTA_WINDOW_SECONDS, now_ts - DELTA_WINDOW_SECONDS - DELTA_MAX_SLACK_SECONDS),
        ).fetchone()
        if newer and newer[0] is not None and not (older and older[0] is not None):
            # PC was off 24 h ago: use Polymarket's history, for markets seen this hour.
            seen = conn.execute("SELECT MAX(ts) FROM odds WHERE slug = ?", (slug,)).fetchone()[0]
            if seen and now_ts - seen <= FRESH_MARKET_SECONDS:
                p_old = backfill_old_price(conn, slug, now_ts, state)
                if p_old is not None:
                    older = (p_old,)
                    n_backfilled += 1
        if newer and older and newer[0] is not None and older[0] is not None:
            deltas.append(newer[0] - older[0])
    conn.commit()

    if not deltas:
        note = "no 24h-old pair available yet"
        if state["failures"]:
            note += f" (Polymarket history unreachable: {state['failures']} errors)"
        return {"raw_avg_delta": None, "points": 0, "note": note}

    avg_delta = sum(deltas) / len(deltas)
    points = clamp(avg_delta / MARKET_DELTA_FULL_SCALE, 0, 1) * MARKET_DELTA_MAX_POINTS
    out = {"raw_avg_delta": round(avg_delta, 4), "n_markets": len(deltas), "points": round(points, 2)}
    if n_backfilled:
        out["n_backfilled"] = n_backfilled  # 24h-old price taken from Polymarket's history
    return out


# --- component: Gulf jet count vs 7-day average ---

def compute_vs_baseline_component(conn, table, value_col, now_ts, full_scale_pct, max_points, label):
    latest_row = conn.execute(
        f"SELECT ts, {value_col} FROM {table} ORDER BY ts DESC LIMIT 1"
    ).fetchone()
    if not latest_row:
        return {"raw_latest": None, "raw_avg_7d": None, "points": 0, "note": f"no {label} data"}

    latest_ts, latest_value = latest_row
    if now_ts - latest_ts > MAX_LATEST_AGE_SECONDS:
        return {
            "raw_latest": latest_value,
            "raw_avg_7d": None,
            "points": 0,
            "note": f"latest {label} row is stale ({(now_ts - latest_ts) // 60} min old)",
        }

    cutoff = now_ts - LOOKBACK_DAYS * 24 * 60 * 60
    baseline_rows = conn.execute(
        f"SELECT {value_col} FROM {table} WHERE ts >= ? AND ts < ?",
        (cutoff, latest_ts),
    ).fetchall()

    if len(baseline_rows) < MIN_BASELINE_SAMPLES:
        return {
            "raw_latest": latest_value,
            "raw_avg_7d": None,
            "n_baseline": len(baseline_rows),
            "points": 0,
            "note": f"{label} baseline too thin ({len(baseline_rows)}/{MIN_BASELINE_SAMPLES} rows in last 7d)",
        }

    avg_7d = sum(r[0] for r in baseline_rows) / len(baseline_rows)
    denom = max(avg_7d, BASELINE_AVG_FLOOR)
    pct_above = (latest_value - denom) / denom

    points = clamp(pct_above / full_scale_pct, 0, 1) * max_points
    return {
        "raw_latest": latest_value,
        "raw_avg_7d": round(avg_7d, 2),
        "n_baseline": len(baseline_rows),
        "pct_above_avg": round(pct_above, 3),
        "points": round(points, 2),
    }


# --- component: VIX level via fresh yfinance fetch ---

def compute_vix_component():
    try:
        df = yf.Ticker("^VIX").history(period="5d", interval="1d", auto_adjust=False)
        if df.empty:
            return {"raw_vix": None, "points": 0, "note": "yfinance returned no data"}
        vix_level = float(df["Close"].iloc[-1])
    except Exception as exc:
        return {"raw_vix": None, "points": 0, "note": f"yfinance fetch failed: {exc}"}

    span = VIX_CEILING - VIX_FLOOR
    points = clamp((vix_level - VIX_FLOOR) / span, 0, 1) * VIX_MAX_POINTS
    return {"raw_vix": round(vix_level, 2), "points": round(points, 2)}


# --- the score: live pm3_z as a percentile of its daily history ---

def _pm_signal():
    import sys
    sys.path.insert(0, str(HERE / "research"))
    import pm_signal
    return pm_signal


def fetch_live_prices(tokens, now_ts):
    """Current YES price per token from the CLOB hourly series (newest point,
    if no older than LIVE_PRICE_MAX_AGE_SECONDS)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(token):
        try:
            r = requests.get(CLOB_HISTORY_URL, params={"market": token, "interval": "1d", "fidelity": 60},
                             timeout=HISTORY_TIMEOUT_SECONDS)
            r.raise_for_status()
            pts = [(int(h["t"]), float(h["p"])) for h in r.json().get("history") or []]
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return token, None
        pts = [pt for pt in pts if now_ts - LIVE_PRICE_MAX_AGE_SECONDS <= pt[0] <= now_ts + 300]
        return token, (max(pts)[1] if pts else None)

    with ThreadPoolExecutor(LIVE_PRICE_WORKERS) as pool:
        return {t: p for t, p in pool.map(one, tokens) if p is not None}


def compute_pm_component(now_ts):
    import pandas as pd

    pm = _pm_signal()
    today = pd.Timestamp(now_ts, unit="s").normalize()
    next_midnight = int((today + pd.Timedelta(days=1)).timestamp())
    try:
        rconn = sqlite3.connect(f"file:{pm.DB_PATH}?mode=ro", uri=True)
        tokens = [r[0] for r in rconn.execute(
            "SELECT token FROM pm_markets WHERE direction != 0 AND closed = 0 "
            "AND (end_date IS NULL OR end_date = '' OR end_date > ?)",
            ((today + pd.Timedelta(days=pm.END_BUFFER_DAYS)).strftime("%Y-%m-%d"),))]
        rconn.close()
    except sqlite3.Error as exc:
        return {"points": 0, "note": f"research.db unavailable: {exc}"}
    live = fetch_live_prices(tokens, now_ts) if tokens else {}
    extra = pd.DataFrame([(t, next_midnight, p) for t, p in live.items()], columns=["token", "ts", "p"])
    idx = pm.build_index(extra)
    # Stamp next_midnight -> signal day `today` (build_index shifts by a day).
    hist = idx.pm3_z[idx.index < today].dropna()
    if hist.empty:
        return {"points": 0, "note": "no pm3_z history"}
    out = {"n_live_prices": len(live), "n_open_markets": len(tokens), "history_days": int(len(hist)),
           "history_from": hist.index.min().strftime("%Y-%m-%d"),
           "z_at_elevated": round(float(hist.quantile(ELEVATED_AT / 100)), 2),
           "z_at_alert": round(float(hist.quantile(ALERT_THRESHOLD / 100)), 2)}
    row = idx.loc[today] if today in idx.index else None
    if row is not None and pd.notna(row.pm3_z):
        z, n_active, basis = float(row.pm3_z), int(row.n_active), "live"
    else:
        z, n_active = float(hist.iloc[-1]), int(idx.n_active.get(hist.index[-1], 0) or 0)
        basis = f"daily value for {hist.index[-1]:%Y-%m-%d} (live reading unavailable)"
    points = round(100.0 * float((hist < z).mean()), 1)
    out.update({"pm3_z": round(z, 2), "n_active": n_active, "basis": basis, "points": points})
    return out


def strip_points(component):
    """Context components keep their raw readings but carry no points."""
    return {k: v for k, v in component.items() if k != "points"}


def archive_old_scale(conn):
    """Move rows scored on the old points scale to signals_v0 (kept, not
    deleted), so history, charts and trends only compare like with like."""
    conn.execute("CREATE TABLE IF NOT EXISTS signals_v0 (ts INTEGER NOT NULL, score REAL NOT NULL, "
                 "components TEXT NOT NULL)")
    marker = f'%"version": "{SCORE_VERSION}"%'
    n = conn.execute("INSERT INTO signals_v0 SELECT * FROM signals WHERE components NOT LIKE ?", (marker,)).rowcount
    if n:
        conn.execute("DELETE FROM signals WHERE components NOT LIKE ?", (marker,))
        print(f"Archived {n} old-scale score rows to signals_v0.")
    conn.commit()


# --- shadow components (God's Eye View sources; see docs/OSINT_SOURCES.md) ---
# Computed and logged with every score so they can be compared against the
# Osiris-based jets/gdelt components, but their points are NOT added to the
# score until they have been checked against real data. To switch over, add
# them to the score sum in main() and drop the components they replace.

# gdelt_v2 compares the last 6h of Gulf material-conflict events with the
# average 6h total over the past 7 days. 15-min counts alone are mostly 0.
GDELT_V2_WINDOW_SECONDS = 6 * 60 * 60
# An export covers the 15 min before it is published, and is polled every
# 15 min, so the newest export_ts is normally 15-30 min old.
GDELT_V2_MAX_LATEST_AGE_SECONDS = 60 * 60
# Minimum exports (~2 days) before the 7-day baseline is trusted.
GDELT_V2_MIN_BASELINE_EXPORTS = 192


def compute_gdelt_v2_component(conn, now_ts):
    latest = conn.execute("SELECT MAX(export_ts) FROM gdelt_v2").fetchone()[0]
    if latest is None:
        return {"points": 0, "note": "no gdelt_v2 data"}
    if now_ts - latest > GDELT_V2_MAX_LATEST_AGE_SECONDS:
        return {"points": 0, "note": f"latest gdelt_v2 export is stale ({(now_ts - latest) // 60} min old)"}

    window_start = latest - GDELT_V2_WINDOW_SECONDS
    recent = conn.execute(
        "SELECT SUM(gulf_material_conflict), COUNT(*) FROM gdelt_v2 WHERE export_ts > ?", (window_start,)
    ).fetchone()
    baseline = conn.execute(
        "SELECT AVG(gulf_material_conflict), COUNT(*) FROM gdelt_v2 WHERE export_ts > ? AND export_ts <= ?",
        (now_ts - LOOKBACK_DAYS * 24 * 60 * 60, window_start),
    ).fetchone()
    raw_6h = recent[0] or 0
    if baseline[1] < GDELT_V2_MIN_BASELINE_EXPORTS:
        return {"raw_6h": raw_6h, "points": 0,
                "note": f"gdelt_v2 baseline too thin ({baseline[1]}/{GDELT_V2_MIN_BASELINE_EXPORTS} exports)"}

    # Scale the per-export mean to the number of exports actually in the window.
    avg_6h = baseline[0] * recent[1]
    denom = max(avg_6h, BASELINE_AVG_FLOOR)
    pct_above = (raw_6h - denom) / denom
    points = clamp(pct_above / GDELT_FULL_SCALE_PCT, 0, 1) * GDELT_MAX_POINTS
    return {
        "raw_6h": raw_6h,
        "raw_avg_6h_7d": round(avg_6h, 2),
        "n_baseline": baseline[1],
        "pct_above_avg": round(pct_above, 3),
        "points": round(points, 2),
    }


def compute_shadow_components(conn, now_ts):
    shadow = {}
    try:
        shadow["gdelt_v2"] = compute_gdelt_v2_component(conn, now_ts)
    except sqlite3.OperationalError as exc:  # table not created yet
        shadow["gdelt_v2"] = {"points": 0, "note": f"gdelt_v2 unavailable: {exc}"}
    try:
        shadow["mil_jets"] = compute_vs_baseline_component(
            conn, "mil_jets", "gulf_count", now_ts, JETS_FULL_SCALE_PCT, JETS_MAX_POINTS, "mil_jets"
        )
    except sqlite3.OperationalError as exc:
        shadow["mil_jets"] = {"points": 0, "note": f"mil_jets unavailable: {exc}"}
    try:
        # Relative to the 7-day average rather than gpsjam's fixed 2%/10%
        # bands: the Gulf has chronic GPS interference, so a fixed band
        # would read "high" permanently.
        shadow["gnss"] = compute_vs_baseline_component(
            conn, "gnss", "degraded_pct", now_ts, JETS_FULL_SCALE_PCT, JETS_MAX_POINTS, "gnss"
        )
    except sqlite3.OperationalError as exc:
        shadow["gnss"] = {"points": 0, "note": f"gnss unavailable: {exc}"}
    return shadow


# --- feed health (KNOWN_RISKS #2: a dead feed used to look like a quiet one) ---
# Each feed's newest row must be younger than its max age; otherwise it is
# "down". One Telegram message when a feed has been down for
# FEED_DOWN_ALERT_SECONDS, one when it recovers. State lives in feed_status
# so alerts aren't repeated every 15 minutes.
FEED_MAX_AGE_SECONDS = {
    # feed: (table, timestamp column, max age)
    "polymarket_odds": ("odds", "ts", MAX_LATEST_AGE_SECONDS),
    "jets": ("jets", "ts", MAX_LATEST_AGE_SECONDS),
    "gdelt": ("gdelt", "ts", MAX_LATEST_AGE_SECONDS),
    "gdelt_v2": ("gdelt_v2", "export_ts", GDELT_V2_MAX_LATEST_AGE_SECONDS),
    "mil_jets": ("mil_jets", "ts", MAX_LATEST_AGE_SECONDS),
    "gnss": ("gnss", "ts", MAX_LATEST_AGE_SECONDS),
}
FEED_DOWN_ALERT_SECONDS = 60 * 60

FEED_STATUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS feed_status (
    feed TEXT PRIMARY KEY,
    down_since INTEGER,          -- NULL while healthy
    alerted INTEGER NOT NULL DEFAULT 0
)
"""


def check_feed_health(conn, now_ts, vix_ok):
    """Return {feed: age_seconds or None if no data} for feeds that are down,
    update feed_status, and return the list of alert lines to send."""
    conn.execute(FEED_STATUS_SCHEMA)
    down = {}
    for feed, (table, col, max_age) in FEED_MAX_AGE_SECONDS.items():
        try:
            latest = conn.execute(f"SELECT MAX({col}) FROM {table}").fetchone()[0]
        except sqlite3.OperationalError:
            latest = None
        age = None if latest is None else now_ts - latest
        if age is None or age > max_age:
            down[feed] = age
    if not vix_ok:
        down["vix"] = None

    messages = []
    known = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT feed, down_since, alerted FROM feed_status")}
    for feed in list(FEED_MAX_AGE_SECONDS) + ["vix"]:
        down_since, alerted = known.get(feed, (None, 0))
        if feed in down:
            if down_since is None:
                down_since, alerted = now_ts, 0
            if not alerted and now_ts - down_since >= FEED_DOWN_ALERT_SECONDS:
                age = down[feed]
                age_txt = "no data at all" if age is None else f"newest row {age // 60} min old"
                messages.append(f"DOWN  {feed}: {age_txt}")
                alerted = 1
        else:
            if down_since is not None and alerted:
                messages.append(f"RECOVERED  {feed} (down {(now_ts - down_since) // 60} min)")
            down_since, alerted = None, 0
        conn.execute(
            "INSERT INTO feed_status (feed, down_since, alerted) VALUES (?, ?, ?) "
            "ON CONFLICT(feed) DO UPDATE SET down_since = excluded.down_since, alerted = excluded.alerted",
            (feed, down_since, alerted),
        )
    conn.commit()
    return down, messages


def main():
    # Run header so failures in the cron log can be dated.
    print(f"--- {datetime.now().isoformat(timespec='seconds')}", flush=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA)
    archive_old_scale(conn)

    now_ts = int(time.time())
    prev = conn.execute("SELECT score, ts FROM signals ORDER BY ts DESC LIMIT 1").fetchone()
    if prev is None:  # first run on the new scale: keep "back online" working
        old = conn.execute("SELECT score, ts FROM signals_v0 ORDER BY ts DESC LIMIT 1").fetchone()
        prev = (0.0, old[1]) if old else None

    pm_component = compute_pm_component(now_ts)
    jets_component = compute_vs_baseline_component(
        conn, "jets", "aircraft_count", now_ts, JETS_FULL_SCALE_PCT, JETS_MAX_POINTS, "jets"
    )
    gdelt_component = compute_vs_baseline_component(
        conn, "gdelt", "event_count", now_ts, GDELT_FULL_SCALE_PCT, GDELT_MAX_POINTS, "gdelt"
    )
    vix_component = compute_vix_component()

    score = pm_component["points"]

    components = {
        "version": SCORE_VERSION,
        "pm_index": pm_component,
        # Logged with no points: what is happening now, not a forecast.
        "context": {
            "jets": strip_points(jets_component),
            "gdelt": strip_points(gdelt_component),
            "vix": strip_points(vix_component),
            "shadow": {k: strip_points(v) for k, v in compute_shadow_components(conn, now_ts).items()},
        },
    }

    conn.execute(
        "INSERT INTO signals (ts, score, components) VALUES (?, ?, ?)",
        (now_ts, score, json.dumps(components)),
    )
    conn.commit()

    down, health_messages = check_feed_health(conn, now_ts, vix_component.get("raw_vix") is not None)
    conn.close()
    if down:
        print("Feeds down: " + ", ".join(f"{f} ({'no data' if a is None else f'{a // 60} min'})" for f, a in down.items()))
    if health_messages:
        text = "Pipeline feed health:\n" + "\n".join(health_messages)
        sent = send_telegram_message(text)
        print(text + ("" if sent else "\n(Telegram NOT sent, see above)"))

    ping_healthcheck(score)
    write_heartbeat(score, now_ts)
    if prev and (msg := back_online_message(prev[1], now_ts)) and env_value("HEARTBEAT_GIST_ID"):
        print(msg if send_telegram_message(msg) else msg + " (Telegram NOT sent)")
    print(f"Score: {score}/100")
    print(json.dumps(components, indent=2))

    if score >= ALERT_THRESHOLD:
        pc = pm_component
        lines = [
            f"Gulf escalation score: {score}/100 (alert at {ALERT_THRESHOLD}, the top 2% of days)",
            f"3-day Polymarket escalation z = {pc.get('pm3_z')} across {pc.get('n_active')} markets; "
            f"higher than {score}% of {pc.get('history_days')} days since {pc.get('history_from')}. "
            f"Basis: {pc.get('basis')}.",
            "",
            "Context (no points):",
            f"Gulf jets: {jets_component.get('raw_latest')} vs 7d avg {jets_component.get('raw_avg_7d')}",
            f"GDELT conflict events: {gdelt_component.get('raw_latest')} vs 7d avg {gdelt_component.get('raw_avg_7d')}",
            f"VIX: {vix_component.get('raw_vix')}",
        ]
        if send_telegram_message("\n".join(lines)):
            print("Score >= threshold, Telegram alert sent.")
        else:
            print("Score >= threshold, but Telegram alert was NOT sent (see above).")
        if prev is None or prev[0] < ALERT_THRESHOLD:
            # Crossed the line: a plain-English explanation follows in the
            # background (explain.py; cooldown and failures handled there).
            from explain import spawn
            spawn("score")
            print("Crossed the threshold: explanation started in the background (explain.log).")


if __name__ == "__main__":
    main()
