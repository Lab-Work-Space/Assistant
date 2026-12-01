"""TASK-074 install step 7b: SearXNG pin, hashed wheels, runuser, secret (G1T074-07, G1T074-08). Reuses the stubbed install.sh harness."""
import re

import pytest

from tests.test_install_plan import DEPLOY, SHA, _run


def test_searxng_step_pins_hashes_and_runs_as_searxng(tmp_path):
    r, log = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "searxng: installed, not started" in r.stdout and "enable --now searxng" not in log
    assert re.search(r"^runuser -u searxng -- git -C \S+/sx/src checkout --detach " + SHA, log, re.M)
    assert not re.search(r"git .*\bpull\b", log)
    assert re.search(r"^runuser -u searxng -- \S+/sx/venv/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r \S+requirements.lock", log, re.M)
    assert re.search(r"^runuser -u searxng -- git clone --no-checkout https://github.com/searxng/searxng", log, re.M)
    assert re.fullmatch(r"SEARXNG_SECRET=[0-9a-f]{64}\n", (tmp_path / "sxetc/searxng.env").read_text())  # generated once


def test_searxng_pin_mismatch_aborts(tmp_path):
    r, _ = _run(tmp_path, pin="b" * 40)  # the git stub reports SHA ("a" * 40) for HEAD
    assert r.returncode == 1 and "searxng_pin_mismatch" in r.stderr


@pytest.mark.parametrize("pin", ["", "abc", "A" * 40, "g" * 40, "a" * 39])
def test_searxng_bad_pin_refused(tmp_path, pin):
    r, _ = _run(tmp_path, pin=pin)
    assert r.returncode == 1 and "searxng_pin_bad" in r.stderr


@pytest.mark.parametrize("env", ["SEARXNG_SECRET=\n", "SEARXNG_SECRET=short\n", "FOO=1\n"])
def test_searxng_empty_or_short_secret_refused_and_not_overwritten(tmp_path, env):
    r, _ = _run(tmp_path, sx_env=env)
    assert r.returncode == 1 and "searxng_secret_invalid" in r.stderr
    assert (tmp_path / "sxetc/searxng.env").read_text() == env


def test_searxng_existing_secret_kept(tmp_path):
    keep = "SEARXNG_SECRET=" + "c" * 40 + "\n"
    r, _ = _run(tmp_path, sx_env=keep)
    assert r.returncode == 0 and (tmp_path / "sxetc/searxng.env").read_text() == keep


def test_searxng_unit_caps_and_privacy():
    u = (DEPLOY / "searxng.service").read_text().splitlines()
    for line in ("MemoryMax=512M", "CPUQuota=40%", "TasksMax=64", "Nice=10", "User=searxng", "StandardOutput=null",
                 "StandardError=null", "Restart=on-failure", "NoNewPrivileges=yes", "ProtectSystem=strict"):
        assert line in u
    assert any(x.startswith("ExecStartPre=") and "-ge 32" in x and "SEARXNG_SECRET" in x for x in u)
    assert "ExecStart=/opt/searxng/venv/bin/python -m searx.webapp" in u and "EnvironmentFile=/etc/searxng/searxng.env" in u


def test_searxng_pin_and_lock_committed():
    d = DEPLOY / "searxng"
    assert re.fullmatch(r"[0-9a-f]{40}\n", (d / "PIN").read_text())
    lock = (d / "requirements.lock").read_text()
    reqs = re.findall(r"^[a-z0-9.\-]+==\S+ \\$", lock, re.M)
    assert reqs and lock.count("--hash=sha256:") >= len(reqs)
