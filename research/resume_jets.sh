#!/usr/bin/env bash
# Finish the ADS-B backfill, then run the jets event study, surviving
# shutdowns and sleep. Run from cron at boot and hourly; safe to run
# repeatedly. Once JETS_RESULTS.md exists it does nothing, and the cron
# lines can be removed.
#
# Each run fetches only the days still missing (backfill_adsb_gulf.py skips
# complete days). The study runs once a backfill pass finishes with no
# failed days, or after MAX_ATTEMPTS passes if some days never download.

set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HOME/.venv/bin/python"
LOG="$HERE/adsb_backfill.log"
STATE="$HERE/.resume_jets_attempts"
MAX_ATTEMPTS=6

[ -f "$HERE/JETS_RESULTS.md" ] && exit 0

exec 9>"$HERE/.resume_jets.lock"
flock -n 9 || exit 0                                   # a pass is already running
pgrep -f backfill_adsb_gulf.py >/dev/null && exit 0    # started by hand
getent hosts github.com >/dev/null || exit 0           # offline: try next hour

attempts=$(( $(cat "$STATE" 2>/dev/null || echo 0) + 1 ))
echo "$attempts" > "$STATE"

RUN_OUT="$(mktemp)"
echo "=== resume_jets pass $attempts $(date -Is)" >> "$LOG"
"$PY" "$HERE/backfill_adsb_gulf.py" > "$RUN_OUT" 2>&1
status=$?
cat "$RUN_OUT" >> "$LOG"

if [ $status -eq 0 ] && ! grep -q FAILED "$RUN_OUT" || [ "$attempts" -ge "$MAX_ATTEMPTS" ]; then
    echo "=== running jets_event_study $(date -Is)" >> "$LOG"
    "$PY" "$HERE/jets_event_study.py" >> "$LOG" 2>&1
fi
rm -f "$RUN_OUT"
