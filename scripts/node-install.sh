#!/bin/bash
# Pinned Node.js into /usr/local (G2T084-04). Run as root by deploy/install.sh. Pins: constraints/tools.toml [node].
# Trust: SHASUMS256.txt.asc must be signed by a pinned Node release key (deploy/node-release-keys.asc) and the tarball must match both the
# signed line and the committed sha256. Any mismatch aborts before extraction. Linux x86_64 only (the Debian 13 VPS); Darwin uses its own Node.
# Test hook (non-root only): --test-dir D uses D/{tools.toml,keys.asc,files/,prefix/} and never touches the network.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PIN="$ROOT/constraints/tools.toml"; KEYS="$ROOT/deploy/node-release-keys.asc"; PREFIX=/usr/local; FILES=""
die() { echo "node-install: $*" >&2; exit 1; }
if [ "${1:-}" = --test-dir ]; then
  [ "$(id -u)" != 0 ] || die "--test-dir is refused for root"
  D="$2"; PIN="$D/tools.toml"; KEYS="$D/keys.asc"; PREFIX="$D/prefix"; FILES="$D/files"
else
  [ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] || die "only linux-x86_64 is pinned"
  [ "$(id -u)" = 0 ] || die "must run as root"
fi
command -v gpg >/dev/null || die "gpg not found"
read -r VER WANT FPRS < <(python3 -I -c 'import sys,tomllib; n=tomllib.load(open(sys.argv[1],"rb"))["node"]; print(n["version"], n["sha256"]["linux-x86_64"] or "-", ",".join(n["release_key_fprs"]))' "$PIN")
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "bad version pin '$VER'"
[ "$WANT" != - ] || die "empty sha256 pin for node $VER"
TB="node-v$VER-linux-x64.tar.xz"
if [ -x "$PREFIX/bin/node" ] && [ "$("$PREFIX/bin/node" --version)" = "v$VER" ] && [ -x "$PREFIX/bin/npm" ]; then echo "node-install: v$VER ok (present)"; exit 0; fi

W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
if [ -n "$FILES" ]; then cp "$FILES"/* "$W/"; else
  for f in "$TB" SHASUMS256.txt.asc; do curl --proto '=https' --tlsv1.2 -fL --silent --show-error -o "$W/$f" "https://nodejs.org/dist/v$VER/$f"; done
fi
export GNUPGHOME="$W/gnupg"; mkdir -m 0700 "$GNUPGHOME"
gpg --batch -q --import "$KEYS" 2>/dev/null || die "cannot import $KEYS"
ST="$(gpg --batch --status-fd 1 --output "$W/SHASUMS256.txt" --decrypt "$W/SHASUMS256.txt.asc" 2>/dev/null)" || die "SHASUMS256.txt.asc signature check failed"
SIGNER="$(printf '%s\n' "$ST" | awk '$2=="VALIDSIG"{print $NF}')"   # last field = primary key fingerprint
[ -n "$SIGNER" ] && [ "$(printf '%s\n' "$ST" | grep -c ' VALIDSIG ')" = 1 ] || die "no single valid signature"
case ",$FPRS," in *",$SIGNER,"*) ;; *) die "signer $SIGNER is not a pinned Node release key" ;; esac
SIGNED="$(awk -v f="$TB" '$2==f{print $1}' "$W/SHASUMS256.txt")"
GOT="$(sha256sum "$W/$TB" | cut -d' ' -f1)"
[ "$SIGNED" = "$WANT" ] || die "signed sha256 ($SIGNED) != pin ($WANT); review the release, then update constraints/tools.toml"
[ "$GOT" = "$WANT" ] || die "$TB sha256 mismatch (got $GOT)"
mkdir -p "$PREFIX"
tar -xJf "$W/$TB" -C "$PREFIX" --strip-components=1 --no-same-owner --exclude='*/CHANGELOG.md' --exclude='*/LICENSE' --exclude='*/README.md'
[ "$("$PREFIX/bin/node" --version)" = "v$VER" ] && [ -x "$PREFIX/bin/npm" ] || die "installed node is not v$VER with npm"
echo "node-install: v$VER installed (signer $SIGNER)"
