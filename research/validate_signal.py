#!/usr/bin/env python3
"""Does the risk score predict anything? Multi-year validation of the score
components that have history: GDELT Gulf conflict (research.db, from
backfill_gdelt_daily.py) and VIX (yfinance). Polymarket deltas and jets have
only ~weeks of history and can't be tested this way yet.

No lookahead: GDELT's day t is complete at 00:00 UTC (~19:00-20:00 New York,
after the US close), so a day-t signal is only tested against returns from
close(t+1) onwards. A "same day" column is shown for reference only -- it is
NOT tradeable.

Questions answered, per target (Brent, XLE, tankers FRO, airlines JETS):
  1. Information coefficient (rank correlation) of the signal with forward
     returns (direction) and forward absolute returns (size of the move),
     at 1 and 5 trading days. 5-day stats use non-overlapping samples.
  2. Spike days (GDELT z >= 2): forward returns vs all days.
  3. Event study on known Gulf events: did the signal move BEFORE the event
     (an early warning, what a buyer would pay for) or only on/after it?

Output: printed, and written to research/VALIDATION_RESULTS.md.
Usage: python3 research/validate_signal.py
"""

import math
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scorer import (  # noqa: E402  same formulas as the live score
    BASELINE_AVG_FLOOR, GDELT_FULL_SCALE_PCT, GDELT_MAX_POINTS,
    VIX_CEILING, VIX_FLOOR, VIX_MAX_POINTS, clamp,
)

HERE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("RESEARCH_DB", str(HERE / "research.db"))
OUT = HERE / "VALIDATION_RESULTS.md"

TARGETS = {"BZ=F": "Brent", "XLE": "XLE energy", "FRO": "FRO tankers", "JETS": "JETS airlines"}
VOL_TARGET = ("^OVX", "OVX oil volatility")
HORIZONS = [1, 5]
Z_WINDOW = 30
SPIKE_Z = 2.0

# Known Gulf/Iran escalation days (date of the event, local).
EVENTS = [
    ("2019-05-12", "Fujairah tanker sabotage"),
    ("2019-06-13", "Gulf of Oman tanker attacks"),
    ("2019-06-20", "Iran downs US drone"),
    ("2019-07-19", "Stena Impero seized"),
    ("2019-09-14", "Abqaiq-Khurais attack"),
    ("2020-01-03", "Soleimani killed"),
    ("2020-01-08", "Iran strikes Al Asad"),
    ("2021-07-29", "Mercer Street attack"),
    ("2022-01-17", "Houthi strike on Abu Dhabi"),
    ("2023-04-27", "Advantage Sweet seized"),
    ("2024-04-13", "MSC Aries seized; Iran strikes Israel"),
    ("2024-10-01", "Iran missile attack on Israel"),
    ("2024-10-26", "Israel strikes Iran"),
    ("2025-06-13", "Israel strikes Iran"),
    ("2025-06-22", "US strikes Fordow"),
    ("2025-06-23", "Iran strikes Al Udeid"),
]


# ---------------------------------------------------------------- signals

def load_gdelt():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    df = pd.read_sql("SELECT * FROM gdelt_daily ORDER BY day", conn, parse_dates=["day"], index_col="day")
    conn.close()
    # Normalise: Gulf conflict events per 10k events worldwide (GDELT's total
    # volume drifts several-fold over the years).
    df["conflict_share"] = df.gulf_material_conflict / df.total_events * 1e4
    # Reindex to calendar days so GDELT's missing files are NaN, not skipped.
    df = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="D"))
    x = df.conflict_share
    prior = x.shift(1)
    # Live-score formula: % above the trailing 7-day average -> 0..20 pts.
    avg7 = prior.rolling(7, min_periods=4).mean()
    pct = (x - avg7.clip(lower=BASELINE_AVG_FLOOR)) / avg7.clip(lower=BASELINE_AVG_FLOOR)
    df["gdelt_pts"] = (pct / GDELT_FULL_SCALE_PCT).clip(0, 1) * GDELT_MAX_POINTS
    # z-score vs the trailing 30 days (prior days only).
    df["gdelt_z"] = (x - prior.rolling(Z_WINDOW, min_periods=20).mean()) / prior.rolling(Z_WINDOW, min_periods=20).std()
    return df


def load_prices(start):
    tickers = list(TARGETS) + ["^VIX", VOL_TARGET[0]]
    raw = yf.download(tickers, start=start, auto_adjust=True, progress=False)["Close"]
    return raw.dropna(how="all")


# ---------------------------------------------------------------- stats

def spearman(a, b):
    m = a.notna() & b.notna()
    if m.sum() < 30:
        return float("nan"), int(m.sum())
    return float(a[m].rank().corr(b[m].rank())), int(m.sum())


def tstat(ic, n):
    if not np.isfinite(ic) or n < 3 or abs(ic) >= 1:
        return float("nan")
    return ic * math.sqrt(n - 2) / math.sqrt(1 - ic * ic)


def build_panel(gd, px):
    """One row per trading day t (index = trading date), signal known after
    t's close, targets measured from close(t+1)."""
    days = px.index
    sig = gd[["gdelt_pts", "gdelt_z", "conflict_share"]].reindex(days)
    panel = sig.copy()
    vix = px["^VIX"]
    panel["vix_pts"] = ((vix - VIX_FLOOR) / (VIX_CEILING - VIX_FLOOR)).clip(0, 1) * VIX_MAX_POINTS
    panel["partial_score"] = panel.gdelt_pts + panel.vix_pts  # out of 40
    for tk in TARGETS:
        p = px[tk]
        panel[f"{tk}_same"] = p.pct_change()  # close(t-1)->close(t): reference only
        for h in HORIZONS:
            panel[f"{tk}_fwd{h}"] = p.shift(-(1 + h)) / p.shift(-1) - 1
    ovx = px[VOL_TARGET[0]]
    for h in HORIZONS:
        panel[f"ovx_chg{h}"] = ovx.shift(-(1 + h)) - ovx.shift(-1)
    return panel


def ic_table(panel, signal):
    rows = []
    for tk, name in TARGETS.items():
        same, _ = spearman(panel[signal], panel[f"{tk}_same"])
        for h in HORIZONS:
            sample = panel.iloc[::h]  # non-overlapping for h>1
            ic_dir, n = spearman(sample[signal], sample[f"{tk}_fwd{h}"])
            ic_abs, _ = spearman(sample[signal], sample[f"{tk}_fwd{h}"].abs())
            rows.append((name, h, n, same, ic_dir, tstat(ic_dir, n), ic_abs, tstat(ic_abs, n)))
    for h in HORIZONS:
        sample = panel.iloc[::h]
        ic, n = spearman(sample[signal], sample[f"ovx_chg{h}"])
        rows.append((VOL_TARGET[1] + " change", h, n, float("nan"), ic, tstat(ic, n), float("nan"), float("nan")))
    return rows


def fmt(x, p=3):
    return "—" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{p}f}"


# ---------------------------------------------------------------- report

def main():
    gd = load_gdelt()
    px = load_prices(gd.index.min().strftime("%Y-%m-%d"))
    panel = build_panel(gd, px)
    L = []
    say = L.append
    say("# Signal validation results\n")
    say(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/validate_signal.py`.\n")
    say(f"GDELT history: {gd.index.min():%Y-%m-%d} to {gd.index.max():%Y-%m-%d}, "
        f"{int(gd.total_events.notna().sum())} days with data, {int(gd.total_events.isna().sum())} missing at source. "
        f"Trading days tested: {int(panel.gdelt_z.notna().sum())}.\n")
    say("Only the GDELT and VIX components have multi-year history. Polymarket and jets (35 + 25 of the 100 points) "
        "cannot be tested this way yet. Signals use data available after day t's close; returns are measured "
        "from close(t+1). 5-day statistics use non-overlapping samples. |t| > 2 is roughly significant at 5%, "
        "before correcting for the number of tests in these tables (~60).\n")

    for signal, label in [("gdelt_z", "GDELT Gulf-conflict z-score (30d)"),
                          ("gdelt_pts", "GDELT component as scored live (0-20 pts)"),
                          ("vix_pts", "VIX component alone (0-20 pts), for attribution"),
                          ("partial_score", "GDELT + VIX components (0-40 pts)")]:
        say(f"\n## {label}\n")
        say("| Target | Horizon (d) | n | Same-day IC (not tradeable) | Direction IC | t | Move-size IC | t |")
        say("|---|---|---|---|---|---|---|---|")
        for name, h, n, same, icd, td, ica, ta in ic_table(panel, signal):
            say(f"| {name} | {h} | {n} | {fmt(same)} | {fmt(icd)} | {fmt(td, 1)} | {fmt(ica)} | {fmt(ta, 1)} |")

    say(f"\n## Spike days (GDELT z ≥ {SPIKE_Z})\n")
    spikes = panel[panel.gdelt_z >= SPIKE_Z]
    say(f"{len(spikes)} spike days out of {int(panel.gdelt_z.notna().sum())}.\n")
    say("| Target | 5d fwd return, spike days | 5d fwd return, all days | 5d abs move, spike | 5d abs move, all |")
    say("|---|---|---|---|---|")
    for tk, name in TARGETS.items():
        c = f"{tk}_fwd5"
        say(f"| {name} | {spikes[c].mean():+.2%} | {panel[c].mean():+.2%} | "
            f"{spikes[c].abs().mean():.2%} | {panel[c].abs().mean():.2%} |")
    say(f"| OVX change (pts) | {spikes.ovx_chg5.mean():+.2f} | {panel.ovx_chg5.mean():+.2f} | | |")

    say("\n## Event study: did it warn before the event?\n")
    say("GDELT z-score on calendar days around each event (day 0 = event date), and Brent's return over the "
        "5 trading days from the first close after day 0. A useful early warning would show z ≥ 2 on day −2 or −1.\n")
    say("| Event | Date | z(−3) | z(−2) | z(−1) | z(0) | z(+1) | Brent 5d after |")
    say("|---|---|---|---|---|---|---|---|")
    warned = 0
    tested = 0
    for d, name in EVENTS:
        day = pd.Timestamp(d)
        if day < gd.index.min() or day > gd.index.max():
            continue
        tested += 1
        zs = [gd.gdelt_z.get(day + pd.Timedelta(days=k), np.nan) for k in (-3, -2, -1, 0, 1)]
        if any(np.isfinite(z) and z >= SPIKE_Z for z in zs[:3]):
            warned += 1
        brent = px["BZ=F"]
        after = brent.index[brent.index > day]
        b5 = brent[after[5]] / brent[after[0]] - 1 if len(after) > 5 else np.nan
        say(f"| {name} | {d} | " + " | ".join(fmt(z, 1) for z in zs) + f" | {fmt(b5 * 100, 1)}% |")
    say(f"\nEarly warning (z ≥ {SPIKE_Z} on day −3 to −1): **{warned} of {tested} events**.\n")

    text = "\n".join(L)
    OUT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
