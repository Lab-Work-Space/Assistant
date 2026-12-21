"""TASK-088 T88-40, spec 5.8/5.9: the core test for tools/self. Zone guard on every platform; the sandbox run needs Linux + bwrap."""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from core.artifacts import manifest as M
from core.config import PROJECT_ROOT
from core.selftools import runner as R
from core.selftools.discovery import FILES

ROOT = Path(PROJECT_ROOT)
ZONE = ROOT / "tools" / "self"
FIXTURE = ROOT / "tests" / "fixtures" / "selftools"

_spec = importlib.util.spec_from_file_location("self_classify", ROOT / ".github" / "scripts" / "self_classify.py")
SC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SC)

CASES_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["cases"], "properties": {"cases": {
    "type": "array", "minItems": 1, "maxItems": 20, "items": {
        "type": "object", "additionalProperties": False, "required": ["args", "expect"], "properties": {
            "args": {"type": "object"}, "expect": {"oneOf": [
                {"type": "object", "additionalProperties": False, "required": ["ok", "content"],
                 "properties": {"ok": {"const": True}, "content": {"type": "string", "maxLength": 4000}}},
                {"type": "object", "additionalProperties": False, "required": ["ok", "contains"],
                 "properties": {"ok": {"const": True}, "contains": {"type": "string", "minLength": 1, "maxLength": 400}}},
                {"type": "object", "additionalProperties": False, "required": ["ok", "error"],
                 "properties": {"ok": {"const": False}, "error": {"type": "string", "pattern": "^[a-z0-9_]{1,64}$"}}}]}}}}}}


def zone_problems(zone: Path, tools: Path) -> list[str]:
    """Spec 5.9 check 1: each dir under the zone has exactly the three files (README.md only at the zone root); no test_*.py or conftest.py under tools/."""
    bad = []
    for p in sorted(zone.iterdir()) if zone.is_dir() else []:
        if p.is_dir():
            if {c.name for c in p.iterdir()} != FILES:
                bad.append(f"shape:{p.name}")
        elif p.name != "README.md":
            bad.append(f"stray:{p.name}")
    for p in tools.rglob("*") if tools.is_dir() else []:
        if p.name == "conftest.py" or (p.name.startswith("test_") and p.name.endswith(".py")):
            bad.append(f"testfile:{p.relative_to(tools)}")
    return bad


def real_tools() -> list[Path]:
    return sorted(p for p in ZONE.iterdir() if p.is_dir()) if ZONE.is_dir() else []


@pytest.fixture(autouse=True)
def no_leaf(monkeypatch):
    """No delegated cgroup on dev/test hosts (the real one: tests/sandbox/test_cgroup.py)."""
    from core.sandbox import cgroup
    monkeypatch.setattr(cgroup, "new_leaf", lambda: "")


def _backend(tmp_path):
    if not sys.platform.startswith("linux"):
        return None
    from core.sandbox.linux import LinuxBackend
    from core.sandbox.macos import SandboxPaths
    rp = os.path.realpath
    for d in ("proj", "data", "knowledge", "logs"):
        (tmp_path / "be" / d).mkdir(parents=True, exist_ok=True)
    b = tmp_path / "be"
    be = LinuxBackend(SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(b / "proj"), data_dir=rp(b / "data"),
                                   db_path=rp(b / "data" / "x.db"), knowledge_dir=rp(b / "knowledge"), log_dir=rp(b / "logs")))
    return be if be.available() else None


class _Log:
    def write_log(self, *a, **k):
        pass


def test_zone_guard_real_tree():
    assert zone_problems(ZONE, ROOT / "tools") == []
    assert (ZONE / "README.md").is_file()


def test_zone_guard_detects_bad_trees(tmp_path):
    z, t = tmp_path / "tools" / "self", tmp_path / "tools"
    (z / "ok").mkdir(parents=True)
    for f in FILES:
        (z / "ok" / f).write_text("x")
    (z / "README.md").write_text("x")
    assert zone_problems(z, t) == []
    (z / "ok" / "extra.txt").write_text("x")
    (z / "NOTES.md").write_text("x")
    (t / "other").mkdir()
    (t / "other" / "test_a.py").write_text("x")
    (z / "ok" / "conftest.py").write_text("x")
    assert sorted(zone_problems(z, t)) == ["shape:ok", "stray:NOTES.md", "testfile:other/test_a.py", "testfile:self/ok/conftest.py"]
    (z / "ok" / "extra.txt").unlink()
    (z / "ok" / "tool.py").unlink()
    assert "shape:ok" in zone_problems(z, t)


def test_no_pytest_walk_into_tools_self_or_mcp_venvs():
    import tomllib
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    assert cfg["testpaths"] == ["tests", "core/migration/tests"] and cfg["addopts"] == "--ignore=tools/self"


def test_readme_documents_protocol_and_cases():
    t = (ZONE / "README.md").read_text()
    for needle in ("manifest.toml", "tool.py", "cases.json", '{"args":', '"ok": true', '"ok": false', "contains", "2048"):
        assert needle in t, needle


def _check_static(d: Path):
    m = M.load(str(d), "tool")
    reasons = []
    SC._manifest((d / "manifest.toml").read_text(), d.name, reasons.append)
    SC._cases((d / "cases.json").read_text(), reasons.append)
    assert reasons == [], reasons
    cases = json.loads((d / "cases.json").read_text())
    Draft202012Validator(CASES_SCHEMA).validate(cases)
    for c in cases["cases"]:
        Draft202012Validator(m["input_schema"]).validate(c["args"])
    return m, cases["cases"]


ALL = [pytest.param(p, id=p.name) for p in [*real_tools(), *sorted(p for p in FIXTURE.iterdir() if p.is_dir())]]


@pytest.mark.parametrize("d", ALL)
def test_tool_static_rules(d):
    _check_static(d)


@pytest.mark.parametrize("bad", [
    {"cases": []}, {"cases": [{"args": {}}]}, {"cases": [{"args": {}, "expect": {"ok": True}}]},
    {"cases": [{"args": {}, "expect": {"ok": False, "error": "Bad Token"}}]},
    {"cases": [{"args": {}, "expect": {"ok": True, "content": "x", "contains": "x"}}]},
    {"cases": [{"args": {}, "expect": {"ok": True, "contains": ""}}]},
    {"cases": [{"args": {}, "expect": {"ok": True, "content": "x"}}] * 21}, {"cases": [], "extra": 1}])
def test_cases_schema_rejects(bad):
    assert not Draft202012Validator(CASES_SCHEMA).is_valid(bad)


def ci_must_fail(have_backend: bool, n_tools: int) -> bool:
    """Spec 5.9 check 3: no sandbox fails under CI=true when a real tool exists; skips locally."""
    return not have_backend and n_tools > 0 and os.environ.get("CI") == "true"


def test_ci_rule(monkeypatch):
    monkeypatch.setenv("CI", "true")
    assert ci_must_fail(False, 1) and not ci_must_fail(True, 1) and not ci_must_fail(False, 0)
    monkeypatch.delenv("CI")
    assert not ci_must_fail(False, 1)


def test_no_sandbox_in_ci_fails_when_tool_exists(tmp_path):
    """The gate for real tools: with CI=true and a tool present there must be a backend (darwin cannot, by design: not CI)."""
    if ci_must_fail(_backend(tmp_path) is not None, len(real_tools())):
        pytest.fail("CI=true, a tool exists under tools/self, and no Linux sandbox is available")


def _copy(d: Path, tmp_path: Path, monkeypatch) -> Path:
    """Linux refuses reads under /home (_LIN_TREE) and CI checks out under /home/runner: run from tmp copies."""
    dst = tmp_path / "run" / "tools" / d.name
    shutil.copytree(d, dst)
    pyrun = tmp_path / "run" / "pyrun.py"
    shutil.copy(R.PYRUN, pyrun)
    monkeypatch.setattr(R, "PYRUN", str(pyrun))
    return dst


@pytest.mark.linux_sandbox
@pytest.mark.parametrize("d", ALL)
async def test_tool_cases_in_sandbox(d, tmp_path, monkeypatch):
    if sys.platform == "darwin":
        pytest.skip("self tools are not registered on darwin (G1T088-02)")
    be = _backend(tmp_path)
    if be is None:
        if ci_must_fail(False, len(real_tools())):
            pytest.fail("CI=true and no Linux sandbox")
        pytest.skip("no Linux bwrap sandbox")
    m, cases = _check_static(d)
    h = R.make_handler_factory(lambda: be, _Log())(d.name, str(_copy(d, tmp_path, monkeypatch)), m)
    for c in cases:
        r = await h(None, c["args"])
        e = c["expect"]
        assert r.ok is e["ok"], (c, r)
        if "error" in e:
            assert r.error == e["error"], (c, r)
        elif "content" in e:
            assert r.content == e["content"], (c, r)
        else:
            assert e["contains"] in r.content, (c, r)
