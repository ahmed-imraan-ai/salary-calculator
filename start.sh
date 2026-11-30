#!/usr/bin/env bash
# Set up and start the Salary Calculator web UI.  Usage: ./start.sh [port]
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8000}"

# Python 3.9+ only, no packages to install (sqlite3 and http.server are stdlib)
python3 -c 'import sys, sqlite3; sys.exit(sys.version_info < (3, 9))' \
  || { echo "Need Python 3.9 or newer (found: $(python3 --version 2>&1))" >&2; exit 1; }

# First run: create salary.db with this year's public holidays, then apply your own rules from
# local/setup.sh if it exists (local/ is git-ignored). Only on first run, so Setup-tab edits aren't overwritten.
if [ ! -f salary.db ]; then
  echo "Creating salary.db with $(date +%Y) public holidays..."
  python3 salary.py seed-holidays "$(date +%Y)" > /dev/null
  if [ -f local/setup.sh ]; then
    echo "Applying local/setup.sh..."
    bash local/setup.sh > /dev/null
  fi
fi

exec python3 salary.py serve --port "$PORT"
