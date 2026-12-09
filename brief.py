#!/usr/bin/env python3
"""Weekly brief: one page on the last 7 days of the pipeline.

Sections: composite score (level, range, time above the alert line), the
pm3-v1 forward record (straight from `pm_signal`, nothing dropped), stock
picks and what changed, the biggest prediction-market moves, top headlines,
data coverage (hours with no score, i.e. the PC was off), and portfolio
exposure when portfolio.csv exists (or --ibkr).

Writes briefs/brief-<ISO week>.md (gitignored) and sends a short version to
Telegram. Cron runs it hourly; it does the work once per ISO week, on the
first run from Monday BRIEF_HOUR local time on, so a sleeping PC catches up
on wake. --force rebuilds this week's brief; --no-send skips Telegram.
"""

import argparse
import calendar
import json
import re
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SIGNALS_DB", str(HERE / "signals.db"))
OUT_DIR = Path(os.environ.get("BRIEF_DIR", HERE / "briefs"))
BRIEF_HOUR = 8            # local time, Monday
WEEK_S = 7 * 86400
SCORE_EVERY_S = 15 * 60
GAP_S = 45 * 60           # no score for longer than this counts as a gap
from scorer import ALERT_THRESHOLD as ALERT_AT  # noqa: E402  top 2% of days
RULE_VERSION = "pm3-v1"
TELEGRAM_LIMIT = 3900


def q(conn, sql, args=()):
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # table missing on a fresh clone
        return []


def score_stats(rows, start, end):
    """rows: [(ts, score)] sorted. Stats plus coverage over [start, end]."""
    if not rows:
        return {"n": 0, "gap_hours": (end - start) / 3600, "gaps": [(start, end)]}
    scores = [s for _, s in rows]
    above = sum(SCORE_EVERY_S for _, s in rows if s >= ALERT_AT)
    gaps, prev = [], start
    for ts, _ in rows + [(end, None)]:
        if ts - prev > GAP_S:
            gaps.append((prev, ts))
        prev = ts
    return {
        "n": len(rows), "last": scores[-1], "first": scores[0],
        "avg": sum(scores) / len(scores), "min": min(scores), "max": max(scores),
        "max_ts": rows[scores.index(max(scores))][0],
        "hours_above_alert": above / 3600,
        "gap_hours": sum(b - a for a, b in gaps) / 3600, "gaps": gaps,
    }


def is_late(signal_day, computed_at):
    """Same rule as track_record.py: the signal for US day D is the 00:00 UTC
    point of D+1; on time if logged within 24 h of it."""
    point = calendar.timegm(datetime.strptime(signal_day, "%Y-%m-%d").timetuple()) + 86400
    return computed_at - point > 86400


def dedupe_titles(rows, overlap=0.5):
    """Drop headlines whose word set overlaps an earlier (higher-ranked) one by >= overlap."""
    kept, seen = [], []
    for row in rows:
        words = set(re.findall(r"[a-z]{4,}", row[0].lower()))
        if any(len(words & w) / max(1, min(len(words), len(w))) >= overlap for w in seen):
            continue
        seen.append(words)
        kept.append(row)
    return kept


def forward_record(conn, start):
    rows = q(conn, "SELECT signal_day, computed_at, pm3_z, fired FROM pm_signal "
                   "WHERE rule_version = ? ORDER BY signal_day", (RULE_VERSION,))
    week = [r for r in rows if r[1] >= start or datetime.strptime(r[0], "%Y-%m-%d").timestamp() >= start]
    return {
        "total_days": len(rows),
        "first_day": rows[0][0] if rows else None,
        "fired_total": sum(r[3] for r in rows),
        "fired_days": [r[0] for r in rows if r[3]],
        "week": [{"day": r[0], "pm3_z": r[2], "fired": bool(r[3]), "late": is_late(r[0], r[1])}
                 for r in week],
        "max_z": max((r[2] for r in rows if r[2] is not None), default=None),
    }


def picks(conn, start):
    latest = q(conn, "SELECT ticker, action, ret_5d, rationale FROM stock_picks "
                     "WHERE ts = (SELECT MAX(ts) FROM stock_picks)")
    then = dict(q(conn, "SELECT ticker, action FROM stock_picks WHERE ts = "
                        "(SELECT MAX(ts) FROM stock_picks WHERE ts <= ?)", (start,)))
    changes = [(t, then[t], a) for t, a, _, _ in latest if t in then and then[t] != a]
    active = [(t, a, r5, why) for t, a, r5, why in latest if a != "NEUTRAL"]
    return {"active": active, "changes": changes, "n": len(latest)}


def odds_movers(conn, start, n=5):
    rows = q(conn, """
        WITH cur AS (SELECT slug, question, yes_probability p, MAX(ts) ts FROM odds GROUP BY slug)
        SELECT cur.question, cur.p,
               (SELECT o.yes_probability FROM odds o WHERE o.slug = cur.slug AND o.ts <= ?
                ORDER BY o.ts DESC LIMIT 1) AS p0
        FROM cur WHERE cur.ts >= ?""", (start, start))
    moves = [(qn, p, p - p0) for qn, p, p0 in rows if p0 is not None]
    return sorted(moves, key=lambda m: abs(m[2]), reverse=True)[:n]


def top_news(conn, start, n=8):
    rows = q(conn, "SELECT title, source, link, relevance, published_ts FROM news "
                   "WHERE published_ts >= ? ORDER BY relevance DESC, published_ts DESC LIMIT 200", (start,))
    return dedupe_titles(rows)[:n]


def portfolio_section(use_ibkr):
    csv_path = Path(os.environ.get("PORTFOLIO_CSV", HERE / "portfolio.csv"))
    if not use_ibkr and not csv_path.exists():
        return None
    try:
        import lens
        import portfolio as pf
        holdings = pf.read_ibkr() if use_ibkr else pf.read_csv(csv_path)
        if not holdings:
            return None
        return pf.exposure(holdings, lens.lens(list(holdings)), pf.usd_factors(list(holdings)))
    except Exception as exc:  # the brief must not die because IBKR or Yahoo is down
        return {"error": f"{type(exc).__name__}: {exc}"}


def build(now, use_ibkr=False):
    start = now - WEEK_S
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    rows = q(conn, "SELECT ts, score FROM signals WHERE ts >= ? ORDER BY ts", (start,))
    latest = q(conn, "SELECT components FROM signals ORDER BY ts DESC LIMIT 1")
    data = {
        "now": now, "start": start,
        "score": score_stats(rows, start, now),
        "components": json.loads(latest[0][0]) if latest else {},
        "record": forward_record(conn, start),
        "picks": picks(conn, start),
        "odds": odds_movers(conn, start),
        "news": top_news(conn, start),
    }
    conn.close()
    data["portfolio"] = portfolio_section(use_ibkr)
    try:
        import insiders
        data["insiders"] = insiders.recent(days=7)["trades"]
    except Exception as exc:
        data["insiders"] = None
        print(f"insiders: {type(exc).__name__}: {exc}")
    try:
        import upcoming
        data["upcoming"] = upcoming.upcoming(days=7)
        data["upcoming_later"] = upcoming.next_manual()
    except Exception as exc:  # calendar is a nice-to-have; never kill the brief
        data["upcoming"], data["upcoming_later"] = [], None
        print(f"upcoming: {type(exc).__name__}: {exc}")
    return data


def fmt_t(ts):
    return datetime.fromtimestamp(ts).strftime("%a %d %b %H:%M")


def render_md(d):
    s, r, p = d["score"], d["record"], d["picks"]
    week = datetime.fromtimestamp(d["now"]).strftime("%G-W%V")
    L = [f"# Gulf risk weekly brief, {week}",
         f"{fmt_t(d['start'])} to {fmt_t(d['now'])} (local time). Generated by `brief.py`.", ""]
    L.append("## Risk score")
    if s["n"]:
        L += [f"- Now **{s['last']:.1f}** / 100 (week start {s['first']:.1f}); average {s['avg']:.1f}, "
              f"range {s['min']:.1f} to {s['max']:.1f} (peak {fmt_t(s['max_ts'])}).",
              f"- Time at or above the alert line ({ALERT_AT}): {s['hours_above_alert']:.1f} h."]
        comps = {k: v.get("points") for k, v in d["components"].items() if isinstance(v, dict) and "points" in v}
        if comps:
            L.append("- Latest components: " + ", ".join(f"{k} {v:.1f}" for k, v in comps.items()) + ".")
    else:
        L.append("- No scores this week.")
    L += ["", f"## Forward record ({RULE_VERSION})"]
    L.append(f"- {r['total_days']} signal days logged since {r['first_day']}; "
             f"{r['fired_total']} fired" + (f" ({', '.join(r['fired_days'])})" if r["fired_days"] else "") +
             (f"; highest pm3_z so far {r['max_z']:.2f} (fires at 1.5)." if r["max_z"] is not None else "."))
    for w in r["week"]:
        L.append(f"  - {w['day']}: pm3_z {w['pm3_z']:+.2f}" + (" **FIRED**" if w["fired"] else "")
                 + (" (logged late)" if w["late"] else ""))
    L.append("- Returns per fired signal: run `track_record.py` (needs market prices).")
    L += ["", "## Stock picks"]
    if p["active"]:
        for t, a, r5, why in p["active"]:
            L.append(f"- **{t}** {a}: {why}")
    else:
        L.append(f"- All {p['n']} names NEUTRAL." if p["n"] else "- No picks yet.")
    if p["changes"]:
        L.append("- Changed this week: " + "; ".join(f"{t} {a} -> {b}" for t, a, b in p["changes"]) + ".")
    L += ["", "## Prediction markets: biggest 7-day moves"]
    L += [f"- {qn}: {pp:.0%} ({dp * 100:+.1f} pt)" for qn, pp, dp in d["odds"]] or ["- No market history this week."]
    L += ["", "## Top headlines"]
    L += [f"- [{t}]({link}) ({src}, relevance {rel})" for t, src, link, rel, _ in d["news"]] or ["- None stored."]
    x = d["portfolio"]
    if x:
        L += ["", "## Portfolio exposure"]
        if "error" in x:
            L.append(f"- Not available: {x['error']}")
        else:
            import portfolio as pf
            L += [f"- {line}" for line in pf.summary_lines(x)]
    if d.get("insiders") is not None:
        import insiders
        L += ["", "## Insider trades (watchlist, open market, 7 days)"]
        rows = insiders.summary(d["insiders"])
        L += [f"- {t}: buys ${b:,.0f}, sells ${sd:,.0f}, 10b5-1 plan sells ${sp:,.0f} ({n} trades)"
              for t, b, sd, sp, n in rows] or ["- None filed."]
        flagged = [x for x in d["insiders"] if x["after_signal"]]
        if flagged:
            L.append(f"- {len(flagged)} trade(s) came within {insiders.POST_SIGNAL_DAYS} days after a pm3-v1 signal.")
    if d.get("upcoming") is not None:
        import upcoming
        L += ["", "## Coming up (next 7 days)"]
        L += [f"- {upcoming.fmt(e)}" for e in d["upcoming"]] or ["- Nothing scheduled."]
        later = d.get("upcoming_later")
        if later and later not in d["upcoming"]:
            L.append(f"- Later: {upcoming.fmt(later)}")
    L += ["", "## Data coverage"]
    L.append(f"- No score for {s['gap_hours']:.1f} h of the 168 h week"
             + (" (PC asleep or off):" if s["gaps"] else "."))
    for a, b in s["gaps"][:8]:
        L.append(f"  - {fmt_t(a)} to {fmt_t(b)} ({(b - a) / 3600:.1f} h)")
    L += ["", "_Monitoring output, not investment advice. The pipeline places no trades._"]
    return "\n".join(L) + "\n"


def render_telegram(d):
    s, r = d["score"], d["record"]
    week = datetime.fromtimestamp(d["now"]).strftime("%G-W%V")
    L = [f"Gulf risk weekly brief {week}"]
    if s["n"]:
        L.append(f"Score {s['last']:.1f} now; week avg {s['avg']:.1f}, range {s['min']:.1f}-{s['max']:.1f}, "
                 f"{s['hours_above_alert']:.1f} h above {ALERT_AT}.")
    fired_week = sum(w["fired"] for w in r["week"])
    L.append(f"{RULE_VERSION}: {len(r['week'])} days logged this week, {fired_week} fired; "
             f"{r['fired_total']} fired since {r['first_day']}.")
    if d["picks"]["active"]:
        L.append("Picks: " + ", ".join(f"{t} {a}" for t, a, _, _ in d["picks"]["active"]))
    if d["odds"]:
        qn, pp, dp = d["odds"][0]
        L.append(f"Biggest market move: {qn} {dp * 100:+.1f} pt to {pp:.0%}.")
    for t, src, _, _, _ in d["news"][:3]:
        L.append(f"- {t} ({src})")
    x = d["portfolio"]
    if x and "error" not in x and x["positions"]:
        L.append(f"Portfolio: {x['escalation_beta']:+.2%} per 1-sigma escalation day, Brent beta {x['brent_beta']:+.2f}.")
    key = [e for e in d.get("upcoming", []) if e["kind"] != "data"][:3]
    if key:
        import upcoming
        L.append("Coming up: " + "; ".join(upcoming.fmt(e) for e in key))
    if s["gap_hours"] > 1:
        L.append(f"Coverage: no data for {s['gap_hours']:.0f} h of the week.")
    return "\n".join(L)[:TELEGRAM_LIMIT]


def due(now, out_path):
    dt = datetime.fromtimestamp(now)
    monday = (dt - timedelta(days=dt.weekday())).replace(hour=BRIEF_HOUR, minute=0, second=0, microsecond=0)
    return dt >= monday and not out_path.exists()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="build now even if this week's brief exists")
    ap.add_argument("--no-send", action="store_true", help="don't send to Telegram")
    ap.add_argument("--ibkr", action="store_true", help="portfolio section from IB Gateway paper positions")
    ap.add_argument("--stdout", action="store_true", help="print the brief")
    a = ap.parse_args()
    now = int(time.time())
    out = OUT_DIR / f"brief-{datetime.fromtimestamp(now).strftime('%G-W%V')}.md"
    if not a.force and not due(now, out):
        return
    d = build(now, use_ibkr=a.ibkr)
    md = render_md(d)
    OUT_DIR.mkdir(exist_ok=True)
    out.write_text(md)
    print(f"{datetime.now():%Y-%m-%d %H:%M} wrote {out}")
    if a.stdout:
        print(md)
    if not a.no_send:
        from scorer import send_telegram_message
        sent = send_telegram_message(render_telegram(d))
        print("telegram: sent" if sent else "telegram: not sent")


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    main()
