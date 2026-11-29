#!/usr/bin/env bash
# Run the CLI on a dev machine. Usage: scripts/dev-local.sh [--fake] [extra core.cli args, e.g. --script FILE]
# Data lives outside the repo: ${EMP_DEV_DIR:-$HOME/.local/share/employee-dev}. Never prints secret values.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=$ROOT/.venv/bin/python
D=${EMP_DEV_DIR:-$HOME/.local/share/employee-dev}
FAKE=0
if [ "${1:-}" = "--fake" ]; then FAKE=1; shift; fi
[ -x "$PY" ] || { echo "missing $PY - create the venv first (see docs/helper/local-dev.md)" >&2; exit 1; }

umask 077
mkdir -p "$D/db" "$D/knowledge" "$D/logs" "$D/voice"
chmod 700 "$D" "$D/db" "$D/knowledge" "$D/logs" "$D/voice"
[ -n "$(ls -A "$D/knowledge")" ] || cp -R "$ROOT/knowledge/." "$D/knowledge/"

run() (  # subshell: nothing it loads leaks into the caller
  cd "$ROOT"
  if [ "$FAKE" = 0 ]; then
    [ -f .env.local ] || { echo "real mode needs $ROOT/.env.local (or use --fake)" >&2; exit 1; }
    # G060-01: never sourced here; the CLI reads it in-process (core.config.load_env_file, cli=True drops Discord tokens)
    export EMP_ENV_FILE="$ROOT/.env.local"
  fi
  export DATABASE_PATH="$D/db/emp.db" KNOWLEDGE_DIR="$D/knowledge" LOG_DIR="$D/logs" VOICE_TMP_DIR="$D/voice" EMP_CLI_DEV=1
  "$PY" -m core.migration >/dev/null
  if [ "$FAKE" = 1 ]; then exec "$PY" -m core.cli --as admin --fake "$@"; fi
  exec "$PY" -m core.cli --as admin "$@"
)
run "$@"
