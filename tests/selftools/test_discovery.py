"""Self-tool discovery (TASK-088 T88-21, spec 3.6)."""
import json
import os
import re
import sys
from pathlib import Path

import pytest

from core.selftools import discovery as D



@pytest.fixture(autouse=True)
def _linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")

GOOD = {"name": "echo", "description": "Echo text.", "language": "python", "class": "read", "timeout_s": 10,
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {"t": {"type": "string"}}}}


class Log:
    def __init__(self):
        self.rows = []

    def write_log(self, mod, event, level="INFO", **f):
        self.rows.append((event, f))

    def reasons(self):
        return [f["reason"] for e, f in self.rows if e == "self_tool.skipped"]


def _v(v):
    if isinstance(v, dict):
        return "{" + ", ".join(f"{json.dumps(k)} = {_v(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(_v(x) for x in v) + "]"
    return json.dumps(v)  # JSON scalars are valid TOML


def _toml(m):
    return "".join(f"{k} = {_v(v)}\n" for k, v in m.items())


def mk(root, name="echo", **over):
    m = {**GOOD, "name": name, **over}
    d = Path(root) / "tools" / "self" / name
    d.mkdir(parents=True)
    (d / "manifest.toml").write_text(_toml(m))
    (d / "tool.py").write_text("x=1\n")
    (d / "cases.json").write_text("[]")
    return d


def run(root, taken=(), trusted=frozenset()):
    log = Log()
    specs = D.discover(Path(root), log, lambda n, d, m: "H" + n, taken, trusted)
    return specs, log


def one_skip(tmp_path, reason):
    specs, log = run(tmp_path)
    assert specs == [] and log.reasons() == [reason]


def test_registers_good_tool(tmp_path):
    mk(tmp_path)
    (s,), log = run(tmp_path, trusted={"echo"})  # untrusted text is plain: tests/selftools/test_plain_schema.py
    assert (s.name, s.override_only, s.handler, s.timeout_s) == ("self_echo", True, "Hecho", 15)
    assert s.description == "[self-written tool] Echo text." and log.reasons() == []
    assert s.parameters == GOOD["input_schema"]


def test_description_bounds(tmp_path):
    mk(tmp_path, "a1", description="x" * 300)
    mk(tmp_path, "b1", description="a\tb\nc")
    specs, _ = run(tmp_path)
    for s in specs:
        assert len(s.description) <= 300 and s.description.startswith("[self-written tool] ")
        assert not re.search(r"[\t\n]", s.description)


def test_missing_root_dir(tmp_path):
    specs, log = run(tmp_path)
    assert specs == [] and log.rows == []


@pytest.mark.parametrize("name", ["Echo", "e", "ſelf", "e\u212a", "a_b", "x" * 17])
def test_bad_name(tmp_path, name):
    mk(tmp_path, name)
    one_skip(tmp_path, "bad_name")


def test_bad_shape_extra_and_missing_and_file(tmp_path):
    d = mk(tmp_path, "extra")
    (d / "README").write_text("x")
    d2 = mk(tmp_path, "gone")
    (d2 / "cases.json").unlink()
    (tmp_path / "tools" / "self" / "plain").write_text("x")
    specs, log = run(tmp_path)
    assert specs == [] and log.reasons() == ["bad_shape"] * 3


def test_bad_shape_subdir(tmp_path):
    d = mk(tmp_path)
    (d / "cases.json").unlink()
    (d / "cases.json").mkdir()
    one_skip(tmp_path, "bad_shape")


def test_symlink_dir(tmp_path):
    real = mk(tmp_path, "real1")
    os.symlink(real, real.parent / "link1")
    specs, log = run(tmp_path)
    assert [s.name for s in specs] == ["self_real1"] and log.reasons() == ["symlink"]


def test_symlink_file(tmp_path):
    d = mk(tmp_path)
    (d / "tool.py").unlink()
    os.symlink("/etc/passwd", d / "tool.py")
    one_skip(tmp_path, "symlink")


def test_exec_bit(tmp_path):
    os.chmod(mk(tmp_path) / "tool.py", 0o755)
    one_skip(tmp_path, "exec_bit")


def test_too_large(tmp_path):
    (mk(tmp_path) / "tool.py").write_text("#" * 65537)
    one_skip(tmp_path, "too_large")


def test_size_at_limit_ok(tmp_path):
    (mk(tmp_path) / "tool.py").write_text("#" * 65536)
    assert len(run(tmp_path)[0]) == 1


@pytest.mark.parametrize("over", [{"class": "write"}, {"timeout_s": 31}, {"allow": ["praw"]},
                                  {"language": "node"}])
def test_manifest_invalid(tmp_path, over):
    mk(tmp_path, **over)
    one_skip(tmp_path, "manifest_invalid")


def test_allow_empty_list_ok(tmp_path):
    mk(tmp_path, allow=[])
    assert len(run(tmp_path)[0]) == 1


@pytest.mark.parametrize("over", [{"hosts": ["api.example.com"]}, {"secrets": ["ART_ECHO_KEY"]}])
def test_needs_grants(tmp_path, over):
    mk(tmp_path, **over)
    one_skip(tmp_path, "needs_grants")


def test_schema_too_large(tmp_path):
    props = {f"p{i}": {"type": "string", "description": "d" * 100} for i in range(25)}
    mk(tmp_path, input_schema={"type": "object", "additionalProperties": False, "properties": props})
    assert len(json.dumps(props)) > 2048
    one_skip(tmp_path, "schema_too_large")


def test_name_taken(tmp_path):
    mk(tmp_path)
    specs, log = run(tmp_path, taken={"self_echo"})
    assert specs == [] and log.reasons() == ["name_taken"]


def test_darwin_registers_nothing(tmp_path, monkeypatch):
    mk(tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    specs, log = run(tmp_path)
    assert specs == [] and log.rows == []


def test_never_raises(tmp_path):
    d = mk(tmp_path, "bad1")
    (d / "manifest.toml").write_text("name = [[[[\n")
    d = mk(tmp_path, "deep1")
    (d / "manifest.toml").write_text("a = " + "[" * 16000 + "]" * 16000 + "\n")
    mk(tmp_path, "ok1")
    specs, log = run(tmp_path)
    assert [s.name for s in specs] == ["self_ok1"] and log.reasons() == ["manifest_invalid"] * 2


def test_handler_factory_error_skips(tmp_path):
    mk(tmp_path)
    log = Log()

    def boom(*a):
        raise RuntimeError("x")

    assert D.discover(Path(tmp_path), log, boom) == [] and log.reasons() == ["manifest_invalid"]


def test_no_ignorecase():
    src = Path(D.__file__).read_text()
    assert "IGNORECASE" not in src and "re.I)" not in src and "(?i" not in src


def test_manifest_name_differs_from_dir(tmp_path):
    d = mk(tmp_path)
    (d / "manifest.toml").write_text(_toml({**GOOD, "name": "other"}))
    one_skip(tmp_path, "manifest_invalid")


def _sized(n):
    """Schema whose compact UTF-8 JSON is exactly n bytes (strings capped at 200 chars; e-acute is 2 bytes)."""
    def dump(x):
        return len(json.dumps(x, separators=(",", ":"), ensure_ascii=False).encode())
    sch = {"type": "object", "additionalProperties": False, "properties": {f"p{i}": {"type": "string", "description": ""} for i in range(9)}}
    need = n - dump(sch)
    for i in range(9):
        k = min(need // 2, 190)
        sch["properties"][f"p{i}"]["description"] = "\u00e9" * k
        need -= 2 * k
    if need:
        sch["properties"]["p0"]["description"] += "a" * need
    assert dump(sch) == n and need < 9
    return sch


def test_schema_boundary_2048_ok_2049_refused(tmp_path):
    mk(tmp_path, "ok1", input_schema=_sized(2048))
    mk(tmp_path, "big1", input_schema=_sized(2049))
    specs, log = run(tmp_path)
    assert [s.name for s in specs] == ["self_ok1"] and log.reasons() == ["schema_too_large"]


def test_missing_language_refused(tmp_path):
    d = mk(tmp_path)
    (d / "manifest.toml").write_text(_toml({k: v for k, v in GOOD.items() if k != "language"}))
    one_skip(tmp_path, "manifest_invalid")
