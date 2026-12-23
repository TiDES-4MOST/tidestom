#!/usr/bin/env bash
#
# Release every 'ready' target in the marshal to the public, from the host
# (outside Docker). Runs `manage.py release_staged` in the running web
# container; the Release Queue's "Release now" button runs the same code,
# and a lock stops the two from releasing at the same time.
#
# Usage (from anywhere):
#   ./release_now.sh --dry-run   # list what would be released
#   ./release_now.sh             # release now
#
# Output is shown and appended to logs/release.log next to this script.
#
# Cron, once you're happy with it (e.g. daily at 12:00 UTC):
#   0 12 * * * /path/to/tidestom/release_now.sh >/dev/null 2>&1
#
# Environment overrides:
#   COMPOSE      compose command        (default: "docker compose")
#   WEB_SERVICE  Django service name    (default: web)
#   LOG_DIR      where release.log goes (default: <script dir>/logs)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"   # so compose finds this project's docker-compose.yml

COMPOSE="${COMPOSE:-docker compose}"
WEB_SERVICE="${WEB_SERVICE:-web}"
LOG_DIR="${LOG_DIR:-$SCRIPT_DIR/logs}"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/release.log"

{
  echo "=== $(date -u '+%Y-%m-%d %H:%M:%S UTC') release_now.sh $* ==="
  # -T: no TTY, so this also works from cron
  status=0
  $COMPOSE exec -T "$WEB_SERVICE" python manage.py release_staged "$@" || status=$?
  echo "=== finished (exit $status) ==="
  exit $status
} 2>&1 | tee -a "$LOG_FILE"

exit "${PIPESTATUS[0]}"
