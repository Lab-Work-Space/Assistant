"""TASK-089 source scans for the self-grow loop (test #61 here; later tasks add more scans)."""
import subprocess
from pathlib import Path

from core.code import checks as c

ROOT = Path(__file__).resolve().parents[2]
EXEMPT = {"skills/"}  # only an ignored .DS_Store is tracked there today
PENDING = {"core/growth/selfgrow", "core/discord/gap_commands", "tests/growth/test_selfgrow"}  # files of later TASK-089 tasks; delete each entry when its file lands
PINNED = ("core/discord/approver.py", "core/discord/allowlist.py", "core/discord/code_commands.py", "core/discord/growth_commands.py",
          "core/settings/service.py", "core/code/checks.py", "core/selftools/discovery.py", "prompts/_system/wrapper.md",
          "core/jobs/kinds/code_task.py", "pyproject.toml", ".github/CODEOWNERS", "tests/conftest.py")


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def test_protected_tree():
    files = tracked()
    for p in PINNED:
        assert p in files and c.path_rule(p, grow=True) in ("protected_path", "ci_change_refused"), p
        assert c.protected(p), p
    dead = [e for e in c.PROTECTED if e not in EXEMPT | PENDING and not any(f.startswith(e) for f in files)]
    assert not dead, dead
    assert c.protected("x/conftest.py") and c.protected("mcp/a/requirements.lock") and c.protected("tools/self/n/a", ("n",))
