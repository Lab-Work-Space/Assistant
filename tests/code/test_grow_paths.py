"""TASK-089 T89-04: PROTECTED paths for grow rows (spec 3.7; test #61 part, RF-02)."""
import pytest

from core.code import checks as c

SELF_ONLY = ("core/discord/approver.py", "core/discord/allowlist.py", "core/discord/code_commands.py", "core/discord/growth_commands.py")


def rule(p, **kw):
    return c.path_rule(p, **kw)


@pytest.mark.parametrize("p", [*c.PROTECTED, *SELF_ONLY, "CORE/Code/x.py", "Prompts/_system/a.md", "a/b/conftest.py",
                               "mcp/x/requirements.lock", "tools/self/pdfx/tool.py"])
def test_grow_path_rule(p):
    q = p if p.endswith("/") or "." in p.rsplit("/", 1)[-1] else p + "x"
    assert rule(q, grow=True, locked=("pdfx",)) == "protected_path"
    assert rule(q, grow=False, locked=("pdfx",)) in (None, "ci_change_refused", *(("protected_path",) if "tools/self/pdfx/" in q else ()))


def test_grow_allows_new_tool_and_plain_paths():
    for p in ("tools/self/new/tool.py", "tools/self/pdfy/manifest.toml", "core/other/x.py", "README.md"):
        assert rule(p, grow=True, locked=("pdfx",)) is None


def test_codeowners_entry_removed_and_ci_unchanged():
    assert "codeowners" not in c.PROTECTED and rule(".github/CODEOWNERS", grow=True) == "ci_change_refused"


@pytest.mark.parametrize("p", ["./core/code/x.py", "core//code/x.py", "core/../core/code/x.py", "a/../x.py", "/core/code/x.py",
                               '"core/code/\\303\\251.py"', "core/code/", "tools/self/pdfx//tool.py", "./tools/self/pdfx/tool.py"])
def test_path_rule_odd_forms_never_allowed(p):
    assert rule(p, grow=True, locked=("pdfx",)) is not None


def test_prefilter_and_check_index_pass_grow():
    st = lambda p: None  # noqa: E731
    with pytest.raises(c.Refused) as e:
        c.prefilter(["core/code/x.py"], st, st, grow=True)
    assert e.value.args[0] == "protected_path"
    c.prefilter(["core/code/x.py"], st, st)
    ent = [("100644", "000000", "0" * 40, "D", "tools/self/pdfx/tool.py")]
    with pytest.raises(c.Refused) as e:
        c.check_index(ent, lambda s: b"", {}, grow=True, locked=("pdfx",))
    assert e.value.args[0] == "protected_path"
    assert c.check_index(ent, lambda s: b"", {}) == []


def test_rename_old_path_checked():  # check_index runs with --no-renames: a rename is D(old) + A(new); both go through path_rule
    ent = [("100644", "000000", "0" * 40, "D", "core/code/x.py"), ("000000", "100644", "s", "A", "tools/self/new/a.py")]
    with pytest.raises(c.Refused) as e:
        c.check_index(ent, lambda s: b"", {"s": 1}, grow=True)
    assert e.value.args[0] == "protected_path"


def test_job_payload_grow_and_locked():
    from core.jobs.kinds import code_task as T
    base = dict(code="CT-HQ-0001", persona_name="p", requested_by="u", commit_email="a@b.c", timeout_s=900, max_turns=5, ws_max_mb=50,
                root="/x", goal="g", repo="r", base="main", branch="ai/ct-hq-0001-x")
    v = T._validate({**base, "grow": True, "locked": ["pdfx", "Bad", 5, "a" * 17]})
    assert v.grow is True and v.locked == ("pdfx",)
    for g in ("true", 1, None):
        assert T._validate({**base, "grow": g, "locked": ["pdfx"]}).grow is False
    assert T._validate({**base, "grow": True, "locked": "pdfx"}).locked == ()


_BASE = dict(code="CT-HQ-0001", persona_name="p", requested_by="u", commit_email="a@b.c", timeout_s=900, max_turns=5, ws_max_mb=50,
             root="/x", goal="g", repo="r", base="main", branch="ai/ct-hq-0001-x")


def test_payload_locked_malformed_ignored():  # RF-11
    from core.jobs.kinds import code_task as T
    for bad in ("pdfx", None, 5, {"pdfx": 1}, [5, None, ["pdfx"]], ["PDFX", "a" * 17, "a", "p-x"]):
        assert T._validate({**_BASE, "grow": True, "locked": bad}).locked == ()
    assert T._validate({**_BASE, "grow": True, "locked": ["pdfx", "Bad", 5, "abc"]}).locked == ("pdfx", "abc")


def test_payload_grow_must_be_true():  # RF-11
    from core.jobs.kinds import code_task as T
    for g in ("true", 1, "1", [True], None, 0):
        assert T._validate({**_BASE, "grow": g, "locked": ["pdfx"]}).grow is False
    assert T._validate({**_BASE, "grow": True}).grow is True


@pytest.mark.parametrize("p", ["pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg", "tests/pytest.ini", "Pytest.INI"])
def test_pytest_config_files_protected(p):  # RV-3
    assert c.path_rule(p, True, True) == "protected_path"


AUTHORITY = ["mcp/access.toml", "mcp/github/server.toml", "mcp/github/policy.toml", "tools/access.toml",
             "core/artifacts/toolhost.py", "core/artifacts/manifest.py", "core/artifacts/checks.py", "core/mcp/host.py",
             "core/mcp/gateway.py", "core/db/sqlite.py", "core/__main__.py", "core/growth/lessons.py", "core/growth/g1.py",
             "core/growth/overlays.py", "core/tools_builtin/net.py"]


@pytest.mark.parametrize("p", AUTHORITY)
def test_rta01_authority_paths_protected(p):  # RT-A-01
    import os
    assert os.path.exists(os.path.join(os.path.dirname(__file__), "..", "..", p)), p
    assert c.path_rule(p, True, True) == "protected_path"
    assert c.path_rule(p, True, False) is None


G2_01 = ["tools/calc/tool.py", "tools/CMD/tool.py", "tools/compression/child.py", "core/tools_builtin/access.py", "core/tools_builtin/service.py",
         "core/tools_builtin/pins.py", "core/tools_builtin/loader.py", "core/tools_builtin/run.py", "core/tools_builtin/fetch_child.py",
         "core/config.py", "core/config/__init__.py", "core/interfaces/__init__.py", "core/discord/commands/__init__.py",
         "core/tools_builtin/net/__init__.py", "core/__init__.py", "core/discord/__init__.py", "core/jobs/kinds/__init__.py",
         "core/jobs/runner.py", "core/jobs/__init__.py", "core/discord/buttons.py"]
G2_01_EXISTS = [x for x in G2_01 if "/config/" not in x and "interfaces/" not in x and "commands/" not in x and "net/" not in x]


@pytest.mark.parametrize("p", G2_01_EXISTS)
def test_g2t089_01_paths_exist(p):
    import os
    assert os.path.exists(os.path.join(os.path.dirname(__file__), "..", "..", p)), p


@pytest.mark.parametrize("p", G2_01 + ["Tools/Calc/Tool.py", "./tools/calc/tool.py", "tools//calc/tool.py", "/core/jobs/runner.py",
                                       "tools/self/x/__init__.py", "a/b/__init__.py"])
def test_g2t089_01_protected(p):
    assert c.path_rule(p, True, True) == "protected_path"


@pytest.mark.parametrize("p", ["tools/self/newtool/tool.py", "tools/self/newtool/manifest.toml", "tools/self/README.md"])
def test_g2t089_01_tools_self_open(p):
    assert c.path_rule(p, True, True) is None


def test_grow_refuses_native_and_pth_files():  # G2T089-06
    from core.code.checks import path_rule
    for p in ("core/config.so", "core/agents/engine.cpython-313-darwin.so", "core/x.PYD", "evil.pth", "tools/self/t/lib.dylib"):
        assert path_rule(p, self_row=True, grow=True) == "protected_path", p
        assert path_rule(p) != "protected_path" or p.startswith("tools/"), p
    assert path_rule("tools/self/t/tool.py", self_row=True, grow=True) is None


def test_open_files_of_a_fix_change_nothing_for_grow_rows():  # T99-22: PROTECTED stays as it was for self-grow
    from core.code.fix_checks import OPEN
    assert {p: rule(p, self_row=True, grow=True) for p in OPEN} == {p: "protected_path" if p == "core/agents/messages.py" else None
                                                                   for p in OPEN}
    st = lambda p: None  # noqa: E731
    with pytest.raises(c.Refused) as e:
        c.prefilter(["core/agents/messages.py"], st, st, self_row=True, grow=True)
    assert e.value.args[0] == "protected_path"
    with pytest.raises(c.Refused) as e:
        c.check_index([("100644", "100644", "s", "M", "core/agents/messages.py")], lambda s: b"", {"s": 1}, self_row=True, grow=True)
    assert e.value.args[0] == "protected_path"
