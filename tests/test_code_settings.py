"""TASK-060-03/04: code.* settings, CODE_COMMIT_EMAIL, github policy classes (phase 3 spec 5.4, 5.5)."""
from pathlib import Path

import pytest

from core.config import _SPEC
from core.mcp.policy import classify, load_policy
from core.settings.service import KEYS, SettingsError
from tests.test_settings import svc

INTS = {"code.tasks_per_day": (0, 50), "code.task_cap_cents": (10, 5000), "code.task_timeout_s": (900, 3600),
        "code.worker_max_turns": (5, 200), "code.workspace_max_mb": (50, 2000)}


@pytest.mark.parametrize("key", INTS)
def test_ranges(db, key):
    lo, hi = INTS[key]
    s = svc(db)
    assert s.validate(key, str(lo)) == str(lo) and s.validate(key, str(hi)) == str(hi)
    for bad in (lo - 1, hi + 1):
        with pytest.raises(SettingsError):
            s.validate(key, str(bad))


def test_enabled_validation(db):
    assert svc(db).validate("code.enabled", "OFF") == "off"
    with pytest.raises(SettingsError):
        svc(db).validate("code.enabled", "maybe")


async def test_seeds_and_accessors(db):
    s = svc(db)
    keys = ("code.enabled", *INTS)
    assert all(k in KEYS for k in keys)
    assert [await s.get(k) for k in keys] == ["off", "5", "300", "2400", "80", "500"]
    assert not await s.code_enabled() and await s.code_int("code.task_timeout_s") == 2400  # G060-01: seeds off
    await s.set("code.enabled", "on", "cli:test")
    assert await s.code_enabled()


def test_commit_email_optional():
    assert _SPEC["CODE_COMMIT_EMAIL"][0] is str


@pytest.mark.parametrize("tool,args", [
    ("merge_pull_request", {"pullNumber": 1}), ("push_files", {"branch": "b", "files": [{"path": "a.py"}]}),
    ("create_or_update_file", {"path": "a.py"}), ("delete_file", {"path": "a.py"})])
def test_github_tools_irreversible(tool, args):
    pol = load_policy(Path(__file__).resolve().parents[1] / "mcp" / "github" / "policy.toml")
    assert classify(pol.tools[tool], {"owner": "o", "repo": "r", **args})[0] == "irreversible"
    assert pol.tools[tool].tool_sha256  # hash untouched (pinned, non-empty)
