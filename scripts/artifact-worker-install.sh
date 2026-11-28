#!/usr/bin/env bash
# Install the Agent SDK worker venv (TASK-050 T4). Hash-pinned install, then the bundled CLI sha256 must equal
# constraints/artifact-worker.toml (committed anchor). Usage: scripts/artifact-worker-install.sh   (PYTHON=... to pick the interpreter)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
VENV="${ARTIFACT_WORKER_VENV:-$ROOT/.venv-artifact-worker}"
LOCK="$ROOT/constraints/artifact-worker.lock"
PIN="$ROOT/constraints/artifact-worker.toml"
die() { echo "artifact-worker-install: $*" >&2; exit 1; }

"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "need Python >= 3.11 (set PYTHON=...)"
grep -q -- '--hash=sha256:' "$LOCK" || die "$LOCK has no hashes: generate it first (see the header of that file)"

"$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --require-hashes --only-binary=:all: --no-cache-dir --no-input -r "$LOCK"

"$VENV/bin/python" -I - "$PIN" "$VENV" <<'PYEOF'
import glob, hashlib, os, platform, sys, tomllib
pin_file, venv = sys.argv[1:3]
pin = tomllib.load(open(pin_file, "rb"))["pin"]
site = glob.glob(os.path.join(venv, "lib", "python3*", "site-packages"))[0]
if not os.path.isdir(os.path.join(site, f"claude_agent_sdk-{pin['sdk']}.dist-info")):
    sys.exit(f"artifact-worker-install: installed SDK is not {pin['sdk']}")
cli = os.path.join(site, "claude_agent_sdk", "_bundled", "claude")
got = hashlib.sha256(open(cli, "rb").read()).hexdigest()
key = f"{sys.platform}_{platform.machine()}".lower()
want = pin["sha256"].get(key)
if not want:
    sys.exit(f"artifact-worker-install: no pin for {key}. Review the CLI, then commit this to constraints/artifact-worker.toml:\n  {key} = \"{got}\"")
if got != want:
    sys.exit(f"artifact-worker-install: CLI sha256 mismatch for {key} (got {got})")
print("artifact-worker-install: ok", key, got)
PYEOF
