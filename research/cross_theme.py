#!/usr/bin/env python3
"""Cross-theme test of the frozen pm3-v1 method (pre-registered in
research/themes.py).

  python3 research/cross_theme.py collect [theme ...]
      Backfill each theme's Polymarket markets and daily prices into
      research/research_<theme>.db, then print market counts, sample
      questions by direction and how often pm3_z >= 1.5 fires. Shows NO
      asset returns, so the universe can be checked and fixed without
      peeking at results.

  python3 research/cross_theme.py evaluate
      Runs the frozen method on every theme and writes
      research/CROSS_THEME_RESULTS.md. Refuses to run unless themes.py is
      committed and unmodified, so the git history shows the test was fixed
      before the results existed.

Reuses backfill_polymarket_history.py and pm_signal.py unchanged (they are
imported by the live pm_daily_signal.py job); per-theme settings are applied
to their module globals inside this process only.
"""

import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backfill_polymarket_history as backfill  # noqa: E402
import pm_signal  # noqa: E402
from themes import THEMES  # noqa: E402

THRESHOLD, HOLD = 1.5, 5          # pm3-v1, docs/SIGNAL_RULE.md
OUT = HERE / "CROSS_THEME_RESULTS.md"
SEED = 11


def db_path(theme):
    return str(HERE / f"research_{theme}.db")


def configure(theme):
    """Point both research modules at one theme (this process only)."""
    t = THEMES[theme]
    backfill.DB_PATH = pm_signal.DB_PATH = db_path(theme)
    backfill.QUERIES = t["queries"]
    backfill.RELEVANT = re.compile(t["relevant"], re.I)
    backfill.DIRECTION_RULES = t["direction_rules"]
    backfill.EXCLUDE = re.compile(r"\b(" + t["exclude"] + r")\b", re.I)


def fire_days(idx):
    return idx.index[idx.pm3_z >= THRESHOLD]


def resign(theme):
    """Re-apply the theme's current classify() to every stored market. Search
    results vary between runs, so markets found earlier must not keep signs
    from older rules."""
    import sqlite3
    conn = sqlite3.connect(db_path(theme))
    conn.executescript(backfill.SCHEMA)
    rows = conn.execute("SELECT token, question FROM pm_markets").fetchall()
    conn.executemany("UPDATE pm_markets SET direction = ? WHERE token = ?",
                     [(backfill.classify(q), tok) for tok, q in rows])
    conn.commit()
    conn.close()


def collect(themes):
    import sqlite3
    for theme in themes:
        print(f"\n===== {theme}: {THEMES[theme]['label']} =====", flush=True)
        configure(theme)
        resign(theme)  # stored markets follow the current rules before new ones are fetched
        backfill.main()
        resign(theme)
        conn = sqlite3.connect(db_path(theme))
        print(f"\nMeaning: {THEMES[theme]['meaning']}")
        for d in (+1, -1, 0):
            n = conn.execute("SELECT COUNT(*) FROM pm_markets WHERE direction = ?", (d,)).fetchone()[0]
            print(f"\ndirection {d:+d}: {n} markets; largest by volume:")
            for q, v in conn.execute("SELECT question, volume FROM pm_markets WHERE direction = ? "
                                     "ORDER BY volume DESC LIMIT 12", (d,)):
                print(f"   ${v / 1e6:6.1f}M  {q}")
        conn.close()
        idx = pm_signal.build_index()
        z = idx.pm3_z.dropna()
        fired = fire_days(idx)
        print(f"\nindex days with >= {pm_signal.MIN_ACTIVE_MARKETS} active markets: {int(idx.pm_raw.notna().sum())}; "
              f"usable pm3_z days: {len(z)} ({z.index.min():%Y-%m-%d} to {z.index.max():%Y-%m-%d}); "
              f"days with pm3_z >= {THRESHOLD}: {len(fired)}")


def committed_unchanged(path):
    rel = str(path.relative_to(HERE.parent))
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=HERE.parent,
                             capture_output=True).returncode == 0
    clean = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", rel], cwd=HERE.parent).returncode == 0
    return tracked and clean


def evaluate():
    if not committed_unchanged(HERE / "themes.py"):
        sys.exit("research/themes.py must be committed and unmodified before evaluate (pre-registration).")
    commit = subprocess.run(["git", "log", "-1", "--format=%h %cI", "--", "research/themes.py"], cwd=HERE.parent,
                            capture_output=True, text=True).stdout.strip()
    import yfinance as yf
    rng = np.random.default_rng(SEED)
    rows, pooled, pooled_rnd = [], [], []
    runs = [("gulf (reference)", str(HERE / "research.db"), [("BNO", +1), ("XLE", +1)], None)]
    for theme, t in THEMES.items():
        runs.append((theme, db_path(theme), [t["primary"], *t["secondary"]], t["primary"]))
    beats = 0
    for name, path, assets, primary in runs:
        if primary is not None:
            configure(name)
        else:
            pm_signal.DB_PATH = path
        idx = pm_signal.build_index()
        sig = idx.pm3_z
        start = (sig.dropna().index.min() - pd.Timedelta(days=5)).strftime("%Y-%m-%d")
        px = yf.download(sorted({a for a, _ in assets}), start=start, auto_adjust=True, progress=False)["Close"]
        if isinstance(px, pd.Series):
            px = px.to_frame(assets[0][0])
        for tk, side in assets:
            price = px[tk].dropna()
            price = price[price.index >= sig.dropna().index.min()]
            trades = pm_signal.run_strategy(sig.reindex(price.index), price, side, THRESHOLD, HOLD)
            n, avg, hit, tot = pm_signal.summarise(trades)
            rnd = pm_signal.random_baseline(price, side, HOLD, n, rng)
            p = float((rnd >= avg).mean()) if n and len(rnd) else float("nan")
            is_primary = (tk, side) == primary
            if is_primary:
                pooled.append(np.array([r for _, r in trades]))
                one = (price.shift(-HOLD) / price - 1).dropna() * side - 2 * pm_signal.COST_BPS / 1e4
                pooled_rnd.append((one.values, n))
                beats += int(n > 0 and len(rnd) and avg > rnd.mean())
            rows.append((name, f"{'long' if side > 0 else 'short'} {tk}", "primary" if is_primary else
                         ("reference" if primary is None else "secondary"), n, avg, hit, tot,
                         rnd.mean() if len(rnd) else float("nan"), p,
                         f"{sig.dropna().index.min():%Y-%m-%d} to {sig.dropna().index.max():%Y-%m-%d}"))

    allp = np.concatenate(pooled) if pooled else np.array([])
    if len(allp):
        sims = np.array([np.concatenate([rng.choice(v, n) for v, n in pooled_rnd if n and len(v)]).mean()
                         for _ in range(pm_signal.N_RANDOM)])
        pooled_p = float((sims >= allp.mean()).mean())
    else:
        sims, pooled_p = np.array([np.nan]), float("nan")
    k = len(THEMES)
    if len(allp) and pooled_p < 0.05 and beats >= 2:
        verdict = "generalises"
    elif not len(allp) or pooled_p >= 0.20 or beats < 2:
        verdict = "does not generalise"
    else:
        verdict = "inconclusive"

    f = pm_signal.fmt
    L = ["# Cross-theme test of the pm3-v1 method\n",
         f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `research/cross_theme.py`. "
         f"Pre-registration: `research/themes.py` at commit {commit}.\n",
         f"Method unchanged from pm3-v1: pm3_z >= {THRESHOLD}, hold {HOLD} trading days, "
         f"{pm_signal.COST_BPS} bp a side, no tuning per theme. Gulf row is for reference only: the method "
         "was tuned there and it does not count toward the verdict.\n",
         "| Theme | Trade | Role | Trades | Avg net | Hit rate | Total | Random-entry avg | p (random ≥ avg) | Signal period |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for name, tr, role, n, avg, hit, tot, ravg, p, period in rows:
        L.append(f"| {name} | {tr} | {role} | {n} | {f(avg * 100, 2)}% | {f(hit * 100, 0)}% | {f(tot * 100, 1)}% | "
                 f"{f(ravg * 100, 2)}% | {f(p, 3)} | {period} |")
    L += ["",
          f"**Pooled primary trades (excluding Gulf):** {len(allp)} trades, avg net "
          f"{f(allp.mean() * 100 if len(allp) else float('nan'), 2)}% vs random entry {f(np.nanmean(sims) * 100, 2)}%, "
          f"p = {f(pooled_p, 3)}. Themes beating their own random entry: {beats} of {k}.\n",
          f"**Verdict (rules fixed in themes.py): {verdict}.**\n",
          "Caveats: themes can share risk-off days, so they are not fully independent; p-values come from "
          "random-entry bootstraps on the same assets and periods."]
    text = "\n".join(L)
    OUT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("collect", "evaluate"):
        sys.exit(__doc__)
    if sys.argv[1] == "collect":
        chosen = sys.argv[2:] or list(THEMES)
        unknown = set(chosen) - set(THEMES)
        if unknown:
            sys.exit(f"unknown theme(s): {', '.join(sorted(unknown))}; choose from {', '.join(THEMES)}")
        collect(chosen)
    else:
        evaluate()
