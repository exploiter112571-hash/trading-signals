#!/bin/bash
# Export a CSV snapshot of the pipeline's own data into data/ for the repo.
# The raw .db files stay out of git (size; kalshi/polymarket market dumps are
# multi-GB, above GitHub's 100 MB file limit). deploy/refresh_snapshot.sh runs
# this weekly and pushes the result; run it by hand to refresh in between.
#
# scores.csv is the OLD points-scale score (table signals_v0, Sep-Dec 2026).
# The live score (table signals, pm-pctl-v1 from 2026-12-04) is deliberately
# not exported: every row carries pm3_z, the frozen rule's signal, and the
# pm3-v1 forward record stays local (docs/SIGNAL_RULE.md).
#
# Env: SIGNALS_DB (default ./signals.db), DATA_OUT (default ./data).
set -eu
cd "$(dirname "$0")"
S=${SIGNALS_DB:-signals.db}; M=$HOME/macro.db; O=$HOME/polymarket_odds.db
OUT=${DATA_OUT:-data}
mkdir -p "$OUT"
q() { sqlite3 -header -csv "$1" "$2" > "$OUT/$3"; echo "$OUT/$3: $(($(wc -l < "$OUT/$3")-1)) rows"; }
q "$S" "select datetime(ts,'unixepoch') utc, score, components from signals_v0 order by ts" scores.csv
q "$S" "select datetime(ts,'unixepoch') utc, aircraft_count from jets order by ts" jets.csv
q "$S" "select datetime(ts,'unixepoch') utc, event_count from gdelt order by ts" gdelt.csv
q "$S" "select datetime(ts,'unixepoch') utc, * from odds order by ts" pipeline_odds.csv
q "$O" "select datetime(ts,'unixepoch') utc, * from odds order by ts" polymarket_odds.csv
q "$M" "select * from prices order by date" macro_prices.csv
q "$M" "select * from fred_series order by date" fred_series.csv
date -u '+exported %F %T UTC' > "$OUT/EXPORTED_AT"
