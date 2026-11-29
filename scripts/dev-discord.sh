#!/usr/bin/env bash
# Run the Discord bot on a dev Mac (spec 12.4, S12-06, 12.9, 12.10). Usage: scripts/dev-discord.sh
# Single-instance rule: stop the VPS service before starting here, and the reverse. Never prints the env file or secrets.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=$ROOT/.venv/bin/python
ENVF=${EMP_DISCORD_ENV_FILE:-$ROOT/.env.local}
D=${EMP_DEV_DIR:-$HOME/.local/share/employee-dev}/discord
die() { echo "dev-discord: $1" >&2; exit 1; }

[ -x "$PY" ] || die "missing $PY - create the venv first (see docs/helper/local-dev.md)"
[ -z "${EMP_CLI_DEV:-}" ] || die "EMP_CLI_DEV is set: the Discord run must not carry the CLI dev flag"
# S12-06 (12.13): regular file, not a symlink, owned by me, mode 0600
[ -e "$ENVF" ] || die "missing $ENVF (see docs/helper/discord-apps.md)"
[ ! -L "$ENVF" ] && [ -f "$ENVF" ] || die "$ENVF must be a regular file, not a symlink"
if mode_owner=$(stat -f '%Lp %u' "$ENVF" 2>/dev/null); then :; else mode_owner=$(stat -c '%a %u' "$ENVF"); fi
[ "$mode_owner" = "600 $(id -u)" ] || die "$ENVF must be owned by you with mode 0600"

umask 077
mkdir -p "$D/db" "$D/knowledge" "$D/logs" "$D/voice"
chmod 700 "$D" "$D/db" "$D/knowledge" "$D/logs" "$D/voice"
[ -n "$(ls -A "$D/knowledge")" ] || cp -R "$ROOT/knowledge/." "$D/knowledge/"

# G060-01: the env file is never sourced or exported: the bot reads it in-process (core.config.load_env_file), so no
# secret is in any exec-time environment. Checks below read it as text and never print a value.
envval() { sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" "$ENVF" | tail -n1 | sed -E "s/^(\"\"|'')\$//"; }

run() (
  cd "$ROOT"
  for v in EMP_CLI_DEV DATABASE_PATH KNOWLEDGE_DIR LOG_DIR VOICE_TMP_DIR; do
    [ -z "$(envval "$v")" ] || die "$ENVF must not set $v (the script owns it)"
  done
  [ -z "$(envval DISCORD_BOT_TOKEN)" ] || die "DISCORD_BOT_TOKEN is not used: set DISCORD_BOT_TOKEN_<PERSONA> per persona"
  [ -n "$(envval CHANNEL_ALLOWLIST)" ] || die "CHANNEL_ALLOWLIST is empty"
  unset DATABASE_PATH KNOWLEDGE_DIR LOG_DIR VOICE_TMP_DIR
  export DATABASE_PATH="$D/db/emp.db" KNOWLEDGE_DIR="$D/knowledge" LOG_DIR="$D/logs" VOICE_TMP_DIR="$D/voice" EMP_ENV_FILE="$ENVF"
  "$PY" -m core.migration >/dev/null
  # clean env: only what the bot needs; nothing inherited from the caller (G060-01, procargs)
  exec env -i PATH="$PATH" HOME="$HOME" USER="${USER:-}" LANG="${LANG:-C.UTF-8}" TMPDIR="${TMPDIR:-/tmp}" no_proxy="${no_proxy:-}" \
    DATABASE_PATH="$DATABASE_PATH" KNOWLEDGE_DIR="$KNOWLEDGE_DIR" LOG_DIR="$LOG_DIR" VOICE_TMP_DIR="$VOICE_TMP_DIR" EMP_ENV_FILE="$EMP_ENV_FILE" \
    "$PY" -m core
)
run
