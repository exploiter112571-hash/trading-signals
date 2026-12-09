#!/bin/bash
# Test pm_paper_trader.py end to end on the IBKR paper account: entry, stop,
# position checks and exit, with a made-up signal. It cannot touch the rule:
#   - its own ledger (paper_test.db), never signals.db;
#   - symbols pm3-v1 never trades (USO, VDE), so share checks stay separate;
#   - order tag "test" instead of "pm3-v1", and Telegram messages say TEST;
#   - 1,000 USD a leg.
# Usage:
#   deploy/paper_test.sh start [signal_day]  # made-up fire; entry at the next session's close
#   deploy/paper_test.sh run                 # one pass (cron runs this every 15 min)
#   deploy/paper_test.sh status
#   deploy/paper_test.sh stop                # ends the test (remove the cron line too)
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-$HOME/.venv/bin/python}"
export SIGNALS_DB="$DIR/paper_test.db" PM_PAPER_LEGS=USO,VDE PM_PAPER_TAG=test \
       PM_PAPER_NOTIONAL=1000 PM_HALT_FILE="$DIR/TEST_HALTED"
case "${1:-run}" in
  start)
    day="${2:-$(TZ=America/New_York date -d yesterday +%F)}"
    export PM_PAPER_START="$day"
    "$PY" - "$day" <<'PYEOF'
import os, sqlite3, sys, time
c = sqlite3.connect(os.environ["SIGNALS_DB"])
c.execute("CREATE TABLE IF NOT EXISTS pm_signal (signal_day TEXT, computed_at INTEGER, rule_version TEXT, "
          "pm_raw REAL, pm3_z REAL, n_active INTEGER, fired INTEGER)")
c.execute("CREATE TABLE IF NOT EXISTS test_meta (k TEXT PRIMARY KEY, v TEXT)")
c.execute("INSERT INTO pm_signal VALUES (?, ?, 'pm3-v1', 0, 9.99, 0, 1)", (sys.argv[1], int(time.time())))
c.execute("INSERT OR REPLACE INTO test_meta VALUES ('start', ?)", (sys.argv[1],))
c.commit()
print(f"test signal day {sys.argv[1]} written to {os.environ['SIGNALS_DB']}")
PYEOF
    exec "$PY" "$DIR/pm_paper_trader.py" ;;
  run|status)
    [ -f "$SIGNALS_DB" ] || exit 0
    export PM_PAPER_START="$("$PY" -c "import sqlite3,os; print(sqlite3.connect(os.environ['SIGNALS_DB']).execute(\"SELECT v FROM test_meta WHERE k='start'\").fetchone()[0])")"
    exec "$PY" "$DIR/pm_paper_trader.py" $([ "$1" = status ] && echo --status) ;;
  stop)
    [ -f "$SIGNALS_DB" ] && mv "$SIGNALS_DB" "$SIGNALS_DB.done-$(date +%Y%m%d)"
    echo "test ledger archived; remove the paper_test.sh line from crontab" ;;
  *) echo "usage: $0 start [day] | run | status | stop" >&2; exit 2 ;;
esac
