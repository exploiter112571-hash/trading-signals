#!/usr/bin/env python3
"""Turn Polymarket Gulf/Iran escalation markets into a daily signal and test
whether it is tradeable: information coefficients, then a simple event-driven
strategy with costs, tuned in-sample and judged out-of-sample.

Index: for each day, the volume-weighted average 1-day change in YES price of
all active escalation markets, signed by direction (+1 escalation, -1
de-escalation; from backfill_polymarket_history.py). A change is used only if
both prices are inside [P_MIN, 1 - P_MIN] and the market is more than
END_BUFFER_DAYS from its end date, so expiring "by date" markets drifting to
0 or snapping to 0/1 at resolution don't count as news.

Timing: CLOB daily points are stamped 00:00 UTC, i.e. after the US close of
the previous calendar day. A point stamped D is the signal for trading day
D-1 ("known after day t's close"); trades enter at close(t+1). No lookahead.

Strategy: when the index z-score >= threshold, take a position at close(t+1)
for h trading days (no overlapping trades; next signal after exit). Tuned on
the first half (in-sample); the second half is the honest out-of-sample test.
Costs: COST_BPS per side. Baselines: buy-and-hold, and the same number of
random-entry trades (bootstrap) over the same period.

Writes research/PM_SIGNAL_RESULTS.md.
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_signal import fmt, spearman, tstat  # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
OUT = HERE / "PM_SIGNAL_RESULTS.md"

P_MIN = 0.02
END_BUFFER_DAYS = 2
MIN_ACTIVE_MARKETS = 3
Z_WINDOW = 60
COST_BPS = 5  # per side; liquid ETFs
# (ticker, side): +1 long, -1 short. BNO = Brent ETF (BZ=F is not tradeable as-is).
TRADES = [("BNO", +1), ("XLE", +1), ("FRO", +1), ("JETS", -1)]
THRESHOLDS = [1.0, 1.5, 2.0, 2.5]
HOLDS = [1, 3, 5, 10]
N_RANDOM = 2000
SEED = 7


def build_index(extra=None):
    """extra: optional DataFrame (token, ts, p) of price points to add to
    pm_daily before the index is built. scorer.py passes each open market's
    current price stamped at the next 00:00 UTC, giving a live reading of
    today's value; omitted (the pm3-v1 job and the backtest), the result is
    unchanged."""
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    m = pd.read_sql("SELECT token, direction, volume, end_date FROM pm_markets WHERE direction != 0", conn)
    d = pd.read_sql("SELECT token, ts, p FROM pm_daily", conn)
    conn.close()
    if extra is not None and len(extra):
        d = pd.concat([d, extra[["token", "ts", "p"]]], ignore_index=True)
    # Open markets also return a "now" point at fetch time; keep only the
    # daily points (stamped a few seconds after 00:00 UTC) so live runs match
    # the backtest exactly. The live job runs at 00:30 UTC, outside this window.
    d = d[d.ts % 86400 < 15 * 60]
    d["day"] = pd.to_datetime(d.ts, unit="s").dt.normalize()
    d = d.sort_values(["token", "day"]).drop_duplicates(["token", "day"], keep="last")
    d = d.merge(m, on="token")
    d["prev_p"] = d.groupby("token").p.shift(1)
    d["prev_day"] = d.groupby("token").day.shift(1)
    end = pd.to_datetime(d.end_date, errors="coerce")
    ok = (
        d.prev_p.between(P_MIN, 1 - P_MIN) & d.p.between(P_MIN, 1 - P_MIN)
        & ((d.day - d.prev_day).dt.days == 1)
        & ((end.isna()) | ((end - d.day).dt.days > END_BUFFER_DAYS))
    )
    d = d[ok].copy()
    d["w"] = np.sqrt(d.volume.clip(lower=1))
    d["x"] = d.direction * (d.p - d.prev_p) * d.w
    g = d.groupby("day")
    idx = pd.DataFrame({"pm_raw": g.x.sum() / g.w.sum(), "n_active": g.size()})
    idx = idx[idx.n_active >= MIN_ACTIVE_MARKETS]
    # Stamp D (00:00 UTC) -> info known after the close of D-1.
    idx.index = idx.index - pd.Timedelta(days=1)
    idx = idx.reindex(pd.date_range(idx.index.min(), idx.index.max(), freq="D"))
    prior = idx.pm_raw.shift(1)
    sd = prior.rolling(Z_WINDOW, min_periods=30).std()
    idx["pm_z"] = (idx.pm_raw - prior.rolling(Z_WINDOW, min_periods=30).mean()) / sd
    # 3-day cumulative move, for slower-building escalations.
    raw3 = idx.pm_raw.rolling(3, min_periods=2).sum()
    p3 = raw3.shift(1)
    idx["pm3_z"] = (raw3 - p3.rolling(Z_WINDOW, min_periods=30).mean()) / p3.rolling(Z_WINDOW, min_periods=30).std()
    return idx


def load_prices(start):
    tickers = sorted({t for t, _ in TRADES} | {"BZ=F", "^OVX"})
    return yf.download(tickers, start=start, auto_adjust=True, progress=False)["Close"].dropna(how="all")


def run_strategy(signal, price, side, thr, hold):
    """Non-overlapping trades: signal on day t -> enter close(t+1), exit
    close(t+1+hold). Returns list of (entry_date, net return)."""
    days = price.index
    sig = signal.reindex(days)
    trades = []
    i = 0
    while i < len(days) - 2 - hold:
        if sig.iloc[i] >= thr:
            entry, exit_ = price.iloc[i + 1], price.iloc[i + 1 + hold]
            if np.isfinite(entry) and np.isfinite(exit_):
                gross = side * (exit_ / entry - 1)
                trades.append((days[i + 1], gross - 2 * COST_BPS / 1e4))
            i += 1 + hold
        else:
            i += 1
    return trades


def random_baseline(price, side, hold, n_trades, rng):
    r = (price.shift(-hold) / price - 1).dropna() * side - 2 * COST_BPS / 1e4
    if n_trades == 0 or len(r) == 0:
        return np.array([])
    return np.array([rng.choice(r.values, n_trades).mean() for _ in range(N_RANDOM)])


def summarise(trades):
    if not trades:
        return 0, float("nan"), float("nan"), float("nan")
    r = np.array([t[1] for t in trades])
    return len(r), r.mean(), (r > 0).mean(), r.sum()


def main():
    idx = build_index()
    px = load_prices((idx.index.min() - pd.Timedelta(days=5)).strftime("%Y-%m-%d"))
    days = px.index
    panel = idx.reindex(days)
    L = []
    say = L.append
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    mk = conn.execute("SELECT direction, COUNT(*), SUM(n_days > 0) FROM pm_markets GROUP BY direction").fetchall()
    conn.close()
    valid = idx.pm_z.dropna()
    say("# Polymarket escalation signal: results\n")
    say(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/pm_signal.py`.\n")
    say("Markets (direction: count, with history): " + ", ".join(f"{d:+d}: {n} ({h or 0})" for d, n, h in mk) + "\n")
    say(f"Index days with ≥{MIN_ACTIVE_MARKETS} active markets: {int(idx.pm_raw.notna().sum())}, "
        f"{idx.index.min():%Y-%m-%d} to {idx.index.max():%Y-%m-%d}; usable z-score days: {len(valid)} "
        f"(median {int(idx.n_active.median())} active markets/day).\n")

    say("## 1. Information coefficients (signal on day t vs returns from close t+1)\n")
    say("5-day rows use non-overlapping samples.\n")
    say("| Signal | Target | h | n | Direction IC | t | Move-size IC | t |")
    say("|---|---|---|---|---|---|---|---|")
    for s in ("pm_z", "pm3_z"):
        for tk in ["BZ=F", "XLE", "FRO", "JETS"]:
            p = px[tk]
            for h in (1, 5):
                fwd = (p.shift(-(1 + h)) / p.shift(-1) - 1)
                sample = pd.DataFrame({"s": panel[s], "f": fwd}).iloc[::h]
                ic, n = spearman(sample.s, sample.f)
                ica, _ = spearman(sample.s, sample.f.abs())
                say(f"| {s} | {tk} | {h} | {n} | {fmt(ic)} | {fmt(tstat(ic, n), 1)} | {fmt(ica)} | {fmt(tstat(ica, n), 1)} |")

    # ---- strategy: tune in-sample, test out-of-sample
    usable = panel.pm_z.dropna().index
    split = usable[len(usable) // 2]
    say(f"\n## 2. Strategy backtest (costs {COST_BPS} bp per side)\n")
    say(f"In-sample {usable[0]:%Y-%m-%d} to {split:%Y-%m-%d} (used to pick threshold and hold); "
        f"out-of-sample {split:%Y-%m-%d} to {usable[-1]:%Y-%m-%d} (untouched until the end).\n")
    rng = np.random.default_rng(SEED)
    say("| Trade | Signal | Best in-sample (z ≥, hold d) | IS trades | IS avg net | OOS trades | OOS avg net | "
        "OOS hit rate | OOS total | Random-entry avg (OOS) | p (random ≥ OOS) |")
    say("|---|---|---|---|---|---|---|---|---|---|---|")
    any_pass = []
    for tk, side in TRADES:
        price = px[tk].dropna()
        for s in ("pm_z", "pm3_z"):
            sig = panel[s]
            is_price = price[price.index < split]
            oos_price = price[price.index >= split]
            best = None
            for thr in THRESHOLDS:
                for hold in HOLDS:
                    n, avg, _, _ = summarise(run_strategy(sig, is_price, side, thr, hold))
                    if n >= 5 and (best is None or avg > best[2]):
                        best = (thr, hold, avg, n)
            if best is None:
                say(f"| {'long' if side > 0 else 'short'} {tk} | {s} | too few in-sample trades | | | | | | | | |")
                continue
            thr, hold, is_avg, is_n = best
            oos = run_strategy(sig, oos_price, side, thr, hold)
            n, avg, hit, tot = summarise(oos)
            rnd = random_baseline(oos_price, side, hold, n, rng)
            p = float((rnd >= avg).mean()) if n and len(rnd) else float("nan")
            if n >= 5 and avg > 0 and p < 0.05:
                any_pass.append(f"{'long' if side > 0 else 'short'} {tk} on {s}")
            say(f"| {'long' if side > 0 else 'short'} {tk} | {s} | {thr}, {hold}d | {is_n} | {is_avg:+.2%} | {n} | "
                f"{fmt(avg * 100, 2)}% | {fmt(hit * 100, 0)}% | {fmt(tot * 100, 1)}% | "
                f"{fmt(rnd.mean() * 100 if len(rnd) else float('nan'), 2)}% | {fmt(p, 3)} |")
    bh = {tk: px[tk][px[tk].index >= split].dropna() for tk, _ in TRADES}
    say("\nBuy-and-hold over the out-of-sample window: " + ", ".join(
        f"{tk} {s.iloc[-1] / s.iloc[0] - 1:+.1%}" for tk, s in bh.items() if len(s)) + ".\n")
    say("8 strategy rows are tested, so one p < 0.05 is roughly what chance alone produces; "
        "look for several, consistent across instruments.\n")
    say("**Out-of-sample passes (avg net > 0, ≥5 trades, p < 0.05):** "
        + (", ".join(any_pass) if any_pass else "none") + "\n")

    text = "\n".join(L)
    OUT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
