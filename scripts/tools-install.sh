#!/usr/bin/env bash
# Install the round 2-3 tools (TASK-062, spec 3.5): .venv-tools (hash-locked), chromium headless shell, static ffmpeg, deno.
# Idempotent. An empty pin prints the computed hash and exits non-zero. Usage: scripts/tools-install.sh  (PYTHON=... to pick the interpreter)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
VENV="$ROOT/.venv-tools"
T="$ROOT/.tools"
PIN="$ROOT/constraints/tools.toml"
die() { echo "tools-install: $*" >&2; exit 1; }

"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "need Python >= 3.11 (set PYTHON=...)"
grep -q -- '--hash=sha256:' "$ROOT/constraints/tools.lock" || die "constraints/tools.lock has no hashes"
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) PLAT=darwin-arm64; CHR=chrome-headless-shell-mac-arm64 ;;
  Linux-x86_64) PLAT=linux-x86_64; CHR=chrome-headless-shell-linux64 ;;
  *) die "only darwin-arm64 and linux-x86_64 are pinned" ;;
esac
command -v unzip >/dev/null || die "unzip not found"

chmod -R u+w "$VENV" "$T" 2>/dev/null || true
"$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --require-hashes --only-binary=:all: --no-cache-dir --no-input -r "$ROOT/constraints/tools.lock"

# pin <section> <key> -> value ("" if empty/absent)
pin() { "$VENV/bin/python" -I -c 'import sys,tomllib; d=tomllib.load(open(sys.argv[1],"rb"))[sys.argv[2]]; d=d.get(sys.argv[3],"") if len(sys.argv)<5 else d.get(sys.argv[3],{}).get(sys.argv[4],""); print(d)' "$PIN" "$@"; }
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
need() { [ -n "$2" ] || die "empty pin $1; computed $3 - review, then commit it to constraints/tools.toml"; }

# dist-info versions must equal tools.in (name==version lines)
"$VENV/bin/python" -I - "$ROOT" <<'PYEOF'
import glob, os, re, sys
root = sys.argv[1]
site = glob.glob(os.path.join(root, ".venv-tools", "lib", "python3*", "site-packages"))[0]
for n, v in re.findall(r"^([A-Za-z0-9_.-]+)==([0-9][0-9A-Za-z.]*)\s*$", open(os.path.join(root, "constraints", "tools.in")).read(), re.M):
    if not os.path.isdir(os.path.join(site, f"{n.replace('-', '_')}-{v}.dist-info")):
        sys.exit(f"tools-install: {n}=={v} not installed")
PYEOF

# chromium revision must match browsers.json of the pinned playwright wheel
"$VENV/bin/python" -I - "$ROOT" "$(pin chromium revision)" "$(pin chromium browser_version)" <<'PYEOF'
import glob, json, os, sys
root, rev, ver = sys.argv[1:4]
f = glob.glob(os.path.join(root, ".venv-tools", "lib", "python3*", "site-packages", "playwright", "driver", "package", "browsers.json"))[0]
b = next(x for x in json.load(open(f))["browsers"] if x["name"] == "chromium-headless-shell")
if (b["revision"], b["browserVersion"]) != (rev, ver):
    sys.exit(f"tools-install: chromium pin {rev}/{ver} != playwright browsers.json {b['revision']}/{b['browserVersion']}")
PYEOF

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
# fetch_unpack <section> <exe path in archive> <dest dir> <dest exe relative>
fetch_unpack() {
  local sec="$1" inner="$2" dest="$3" rel="$4" want exe url
  want="$(pin "$sec" exe_sha256 "$PLAT")"; exe="$dest/$rel"
  if [ -n "$want" ] && [ -f "$exe" ] && [ ! -L "$exe" ] && [ "$(sha "$exe")" = "$want" ]; then echo "tools-install: $sec ok (present)"; return; fi
  url="$(pin "$sec" url "$PLAT")"; [ -n "$url" ] || die "no url pin for $sec"
  curl --proto '=https' --tlsv1.2 -fL --silent --show-error -o "$WORK/$sec.zip" "$url"
  local got; got="$(sha "$WORK/$sec.zip")"
  need "$sec.sha256.$PLAT" "$(pin "$sec" sha256 "$PLAT")" "$got"
  [ "$got" = "$(pin "$sec" sha256 "$PLAT")" ] || die "$sec archive sha256 mismatch (got $got)"
  rm -rf "$WORK/$sec"; mkdir "$WORK/$sec"; unzip -q "$WORK/$sec.zip" -d "$WORK/$sec"
  got="$(sha "$WORK/$sec/$inner")"
  need "$sec.exe_sha256.$PLAT" "$want" "$got"
  [ "$got" = "$want" ] || die "$sec exe sha256 mismatch (got $got)"
  if [ "$inner" = "$rel" ]; then mkdir -p "$dest"; cp -p "$WORK/$sec/$inner" "$exe"
  else rm -rf "$dest"; mkdir -p "$(dirname "$dest")"; mv "$WORK/$sec/$(dirname "$inner")" "$dest"; fi
  echo "tools-install: $sec installed"
}

REV="$(pin chromium revision)"
fetch_unpack chromium "$CHR/chrome-headless-shell" \
  "$T/ms-playwright/chromium_headless_shell-$REV/$CHR" chrome-headless-shell
mkdir -p "$T/bin"
fetch_unpack ffmpeg ffmpeg "$T/bin" ffmpeg
fetch_unpack deno deno "$T/bin" deno
CHROME="$T/ms-playwright/chromium_headless_shell-$REV/$CHR/chrome-headless-shell"
if [ "$(uname -s)" = Darwin ]; then
# signer check: verify --strict, then exact TeamIdentifier= line (a substring match is spoofable); "none" = ad-hoc, reported as "not set"
check_signer() {
  local n="$1" exe="$2" team id
  team="$(pin "$n" signer_team)"; [ -n "$team" ] || die "$n has no signer_team pin"
  [ "$team" = none ] && team="not set"
  codesign --verify --strict "$exe" || die "$n codesign verify failed"
  id="$(codesign -dv "$exe" 2>&1 | sed -n 's/^TeamIdentifier=//p')"
  [ "$id" = "$team" ] || die "$n TeamIdentifier '$id' != '$team'"
}
check_signer chromium "$CHROME"
check_signer ffmpeg "$T/bin/ffmpeg"
check_signer deno "$T/bin/deno"
bad="$(otool -L "$T/bin/ffmpeg" | tail -n +2 | awk '{print $1}' | grep -v -e '^/usr/lib/' -e '^/System/' || true)"
[ -z "$bad" ] || die "ffmpeg links outside /usr/lib and /System: $bad"
else
# Linux has no code signing: the sha256 pins are the trust root. ffmpeg may only link system libc-family libs.
bad="$(ldd "$T/bin/ffmpeg" | grep -o '/[^ ]*' | grep -v -e '^/lib/' -e '^/lib64/' -e '^/usr/lib/' || true)"
[ -z "$bad" ] || die "ffmpeg links outside /lib, /lib64, /usr/lib: $bad"
fi
[[ "$("$T/bin/ffmpeg" -hide_banner -encoders 2>&1)" == *libopus* ]] || die "ffmpeg has no libopus"
chmod -R go-w "$VENV" "$T"
echo "tools-install: ok $PLAT"
