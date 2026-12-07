#!/usr/bin/env bash
# Weekly data snapshot: export data/*.csv (export_data.sh) and push it to
# main as a data-only commit. Cron calls it hourly so a sleeping PC catches
# up; it does nothing unless main's snapshot is SNAPSHOT_DAYS or more old.
#
# Works in its own detached worktree (default ~/pipeline-snapshot) reset to
# origin/main on every run, so the running checkout and its branch are never
# touched. Only data/ is committed. A rejected push (main moved meanwhile)
# is simply retried next hour.
set -euo pipefail
PIPELINE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WT=${SNAPSHOT_WORKTREE:-$HOME/pipeline-snapshot}
DAYS=${SNAPSHOT_DAYS:-7}
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

cd "$PIPELINE_DIR"
git fetch -q origin main
last=$(git log -1 --format=%ct origin/main -- data/EXPORTED_AT)
age_days=$(( ($(date +%s) - ${last:-0}) / 86400 ))
if (( age_days < DAYS )) && [[ "${1:-}" != "--force" ]]; then
    exit 0
fi
echo "--- $(date -Is) snapshot on main is ${age_days} d old; refreshing"

[[ -d "$WT" ]] || git worktree add -q --detach "$WT" origin/main
cd "$WT"
git checkout -q --detach origin/main
git reset -q --hard origin/main

SIGNALS_DB="$PIPELINE_DIR/signals.db" DATA_OUT="$WT/data" "$PIPELINE_DIR/export_data.sh"
git add data
if git diff --cached --quiet; then
    echo "snapshot unchanged"
    exit 0
fi
git commit -q -m "Data snapshot $(date -u +%F)"
git push -q origin HEAD:main
echo "pushed $(git rev-parse --short HEAD) to main"
