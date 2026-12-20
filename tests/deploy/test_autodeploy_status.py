"""TASK-088 T88-34 / OQ-1: the deployer's status file (fixed tokens only; the bot never reads deploy.jsonl)."""
import importlib.util
import json
import os
import re
import stat
from pathlib import Path

import pytest

T = Path(__file__).resolve().parents[1]
_s = importlib.util.spec_from_file_location("td", T / "test_autodeploy.py")
TD = importlib.util.module_from_spec(_s)
_s.loader.exec_module(TD)
AD, A, B, C = TD.AD, TD.A, TD.B, TD.C


@pytest.fixture
def w(tmp_path):
    w = TD.World(tmp_path)
    w.d.status_dir = str(tmp_path / "status")
    w.status_file = tmp_path / "status" / "deploy-status.json"
    return w


def read(w):
    return json.loads(w.status_file.read_text())


def valid(d, sha):
    assert set(d) == {"sha", "outcome", "reason", "ts"}
    assert d["sha"] == sha and all(re.fullmatch(AD.STATUS_RE[k], d[k]) for k in d)


def test_contract_constants():
    assert AD.STATUS_PATH == "/var/lib/employee-deploy-status/deploy-status.json"
    assert AD.STATUS_RE["outcome"] == r"^(deployed|rolled_back|paused|failed)$"


def test_deployed(w):
    assert w.tick() == 0
    d = read(w)
    valid(d, B)
    assert (d["outcome"], d["reason"]) == ("deployed", "healthy")
    m = os.stat(w.status_file)
    assert stat.S_IMODE(m.st_mode) == 0o644 and not list(w.status_file.parent.glob("*.tmp"))
    assert stat.S_IMODE(os.stat(w.status_file.parent).st_mode) == 0o755


def test_rolled_back(w):
    w.refuse_n = 1
    assert w.tick() == 1
    d = read(w)
    valid(d, B)
    assert d["outcome"] == "rolled_back" and d["reason"] in AD.STATUS_REASONS


def test_paused_after_two_rollbacks(w):
    w.refuse_n = 1
    w.tick()
    w.remote, w.api, w.refuse_n = C, TD.body(TD.run_json(C)), 1
    w.tick()
    d = read(w)
    valid(d, C)
    assert (d["outcome"], d["reason"]) == ("paused", "two_rollbacks")


def test_rollback_failed_is_paused(w):
    w.refuse_n = 2
    w.tick()
    d = read(w)
    valid(d, B)
    assert (d["outcome"], d["reason"]) == ("paused", "rollback_failed")


def test_failed_held_path(w):
    w.diff = ["deploy/install.sh"]
    w.tick()
    d = read(w)
    valid(d, B)
    assert (d["outcome"], d["reason"]) == ("failed", "manual_required")


def test_failed_venv(w):
    w.lock = "-r /etc/employee/employee.env\n"
    (w.venv / ".lock-sha256").write_text("old\n")
    w.tick()
    d = read(w)
    valid(d, B)
    assert d["outcome"] == "failed" and d["reason"] in AD.STATUS_REASONS


def test_no_free_text_can_reach_the_file(w):
    for raw in ("refused:Bad Code! \n$(x)", "x" * 500, "import1", "", "pip tail \u00e9"):
        w.d.write_status("rolled_back", B, raw)
        d = read(w)
        valid(d, B)
        assert d["reason"] in AD.STATUS_REASONS
    w.d.write_status("rolled_back", "not-a-sha", "pip")  # bad sha: nothing written, nothing raised
    assert read(w)["sha"] == B


def test_unwritable_dir_does_not_change_deploy(w, tmp_path):
    (tmp_path / "blocker").write_text("")
    w.d.status_dir = str(tmp_path / "blocker" / "x")  # makedirs fails
    assert w.tick() == 0 and w.head == B


def test_symlink_temp_not_followed(w, tmp_path):
    w.d.write_status("deployed", B, "healthy")
    victim = tmp_path / "victim"
    (w.status_file.parent / "deploy-status.json.tmp").symlink_to(victim)
    w.d.write_status("deployed", B, "healthy")
    assert not victim.exists() and read(w)["sha"] == B
