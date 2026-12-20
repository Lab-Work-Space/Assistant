"""Worker options (spec 3.6 verbatim), prompt template, and the stdlib copier (G050-01c), without any sandbox."""
import ast
from pathlib import Path
import os
import re

import pytest

from core.artifacts import prompts, worker_main as W


class Opts:
    def __init__(self, **kw):
        self.kw = kw


REQ = {"system": "S", "model": "claude-x", "max_turns": 7, "cwd": "/w", "cli_path": "/c"}


def test_options_are_the_pasted_ones():
    kw = W.build_options(REQ, Opts).kw
    assert kw == {
        "tools": ["Read", "Write", "Edit", "Glob", "Grep", "Bash"], "allowed_tools": ["Read", "Write", "Edit", "Glob", "Grep", "Bash"],
        "permission_mode": "dontAsk", "setting_sources": [], "strict_mcp_config": True, "mcp_servers": {}, "plugins": [],
        "system_prompt": {"type": "preset", "preset": "claude_code", "append": "S"}, "model": "claude-x", "max_turns": 7,
        "cwd": "/w", "cli_path": "/c", "env": {}}
    for banned in ("WebSearch", "WebFetch", "Task", "NotebookEdit"):
        assert banned not in kw["tools"]


def test_no_budget_option_and_sdk_default_is_unlimited():  # P-NB1 (TASK-067)
    assert "max_budget_usd" not in W.build_options(REQ, Opts).kw
    sdk = pytest.importorskip("claude_agent_sdk")
    assert sdk.ClaudeAgentOptions().max_budget_usd is None


def test_sandbox_option_is_never_set():
    src = Path(W.__file__).read_text()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Call):
            assert "sandbox" not in [k.arg for k in n.keywords]


def test_worker_main_imports_only_stdlib_at_top():
    top = [n for n in ast.parse(Path(W.__file__).read_text()).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert {a.name for n in top for a in n.names} <= {"json", "os", "posixpath", "stat", "sys"}


@pytest.mark.parametrize("t", ["skill", "tool", "mcp", "plugin"])
def test_prompt_filled_and_user_text_absent(t):
    s = prompts.system_prompt(t, "demo")
    assert not re.search(r"\{[A-Z_]+\}", s)
    assert '"demo"' in s and "ART_DEMO_<KEY>" in s and "./out/demo/" in s
    assert prompts.SECTIONS[t] in s


def test_prompt_refuses_bad_names():
    with pytest.raises(ValueError):
        prompts.system_prompt("tool", "Bad Name")


@pytest.fixture
def tree(tmp_path):
    out = tmp_path / "out"
    (out / "x" / "sub").mkdir(parents=True)
    (out / "x" / "a.txt").write_text("a")
    (out / "x" / "run.sh").write_text("#!/bin/sh")
    os.chmod(out / "x" / "run.sh", 0o755)
    (out / "x" / "sub" / "b.txt").write_text("b")
    for d in ("vendor", "node_modules", ".venv", "__pycache__"):
        (out / "x" / d).mkdir()
        (out / "x" / d / "junk").write_text("j")
    (out / "x" / "sub" / "vendor").mkdir()
    dest = tmp_path / "dest"
    dest.mkdir()
    return out, dest


def test_copy_drops_deps_and_keeps_modes(tree):
    out, dest = tree
    os.symlink("a.txt", out / "x" / "ok_link")
    W.copy_candidate(str(out), "x", str(dest))
    assert sorted(os.listdir(dest)) == ["a.txt", "ok_link", "run.sh", "sub"]
    assert os.listdir(dest / "sub") == ["b.txt"]
    assert os.stat(dest / "run.sh").st_mode & 0o777 == 0o755 and os.stat(dest / "a.txt").st_mode & 0o777 == 0o644
    assert os.readlink(dest / "ok_link") == "a.txt"


@pytest.mark.parametrize("target", ["/etc/passwd", "../../outside", "sub/../../x"])
def test_copy_refuses_escaping_symlinks(tree, target):
    out, dest = tree
    os.symlink(target, out / "x" / "l")
    with pytest.raises(W.CopyRefused, match="symlink_escape"):
        W.copy_candidate(str(out), "x", str(dest))


def test_copy_refuses_fifo_and_never_hangs(tree):
    out, dest = tree
    os.mkfifo(out / "x" / "f")
    with pytest.raises(W.CopyRefused, match="special_file"):
        W.copy_candidate(str(out), "x", str(dest))


def test_copy_does_not_follow_a_swapped_root(tree, tmp_path):
    out, dest = tree
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "k").write_text("S3CRET")
    os.rename(out / "x", out / "old")
    os.symlink(secret, out / "x")
    assert W.copier([str(out), "x", str(dest)]) == 3
    assert os.listdir(dest) == []


def test_copier_cli_prints_token(tree, capsys):
    out, dest = tree
    os.symlink("/etc/passwd", out / "x" / "l")
    assert W.copier([str(out), "x", str(dest)]) == 3
    assert capsys.readouterr().out.strip() == "copy_error:symlink_escape"


def test_config_entries_for_the_worker():
    from core import config
    assert "ARTIFACT_WORKER_ANTHROPIC_KEY" in config.SECRETS
    assert {"ARTIFACT_WORKER_ANTHROPIC_KEY", "ARTIFACT_WORKER_MODEL", "ARTIFACT_WORKER_VENV"} <= set(config._SPEC)
    assert config._SPEC["ARTIFACT_WORKER_VENV"][1].endswith(".venv-artifact-worker")
    vals = {k: None for k in ("discord_bot_token", "anthropic_api_key", "google_api_token", "google_stt_api_key")}
    vals.update(artifact_worker_anthropic_key="wk-" * 8, self_fork_token=None, self_pr_token=None, persona_tokens={}, system_token=None)
    assert "wk-" * 8 in config._secret_values(vals)
