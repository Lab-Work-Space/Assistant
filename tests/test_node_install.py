"""G2T084-04: scripts/node-install.sh verifies a GPG-signed SHASUMS256 and the sha256 pin before extracting."""
import hashlib, io, shutil, subprocess, tarfile, tempfile, tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/node-install.sh"
needs_gpg = pytest.mark.skipif(not shutil.which("gpg"), reason="gpg not installed")


def test_pin_is_well_formed():
    n = tomllib.loads((ROOT / "constraints/tools.toml").read_text())["node"]
    assert n["version"].count(".") == 2 and len(n["sha256"]["linux-x86_64"]) == 64
    keys = (ROOT / "deploy/node-release-keys.asc").read_text()
    assert n["release_key_fprs"] and keys.count("BEGIN PGP PUBLIC KEY BLOCK") >= len(n["release_key_fprs"])


def _gpg(home, *a, inp=None):
    return subprocess.run(["gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback", "--passphrase", "", *a],
                          input=inp, capture_output=True, check=True)


def _setup(tmp_path, *, pin_signer=True, tamper=False, bad_pin=False):
    home = Path(tempfile.mkdtemp(prefix="gh"))  # short path: gpg-agent socket paths are length-limited on macOS
    _gpg(home, "--quick-generate-key", "t <t@x>", "ed25519", "sign", "never")
    fpr = [ln.split(":")[9] for ln in _gpg(home, "--with-colons", "--list-keys").stdout.decode().splitlines() if ln.startswith("fpr")][0]
    ver = "9.9.9"; tb = f"node-v{ver}-linux-x64.tar.xz"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as t:
        for name, body in ((f"node-v{ver}-linux-x64/bin/node", f'#!/bin/sh\necho v{ver}\n'), (f"node-v{ver}-linux-x64/bin/npm", "#!/bin/sh\n")):
            i = tarfile.TarInfo(name); i.size = len(body); i.mode = 0o755; t.addfile(i, io.BytesIO(body.encode()))
    data = buf.getvalue(); digest = hashlib.sha256(data).hexdigest()
    files = tmp_path / "files"; files.mkdir()
    (files / tb).write_bytes(data + (b"x" if tamper else b""))
    sums = _gpg(home, "--clearsign", "-u", fpr, inp=f"{digest}  {tb}\n".encode()).stdout
    (files / "SHASUMS256.txt.asc").write_bytes(sums)
    (tmp_path / "keys.asc").write_bytes(_gpg(home, "--armor", "--export", fpr).stdout)
    (tmp_path / "tools.toml").write_text(
        f'[node]\nversion = "{ver}"\nrelease_key_fprs = ["{fpr if pin_signer else "A" * 40}"]\n[node.sha256]\nlinux-x86_64 = "{"0" * 64 if bad_pin else digest}"\n')
    subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"])
    shutil.rmtree(home, ignore_errors=True)
    return subprocess.run(["bash", str(SCRIPT), "--test-dir", str(tmp_path)], capture_output=True, text=True)


@needs_gpg
def test_valid_signature_and_hash_installs(tmp_path):
    r = _setup(tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "prefix/bin/node").exists()


@needs_gpg
@pytest.mark.parametrize("kw,err", [({"pin_signer": False}, "not a pinned"), ({"tamper": True}, "sha256 mismatch"), ({"bad_pin": True}, "!= pin")])
def test_fails_closed_before_extraction(tmp_path, kw, err):
    r = _setup(tmp_path, **kw)
    assert r.returncode != 0 and err in r.stderr
    assert not (tmp_path / "prefix").exists()
