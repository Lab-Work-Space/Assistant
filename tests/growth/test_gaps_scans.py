"""TASK-089 source scans for the self-grow loop (test #61 here; later tasks add more scans)."""
import subprocess
from pathlib import Path

from core.code import checks as c

ROOT = Path(__file__).resolve().parents[2]
EXEMPT = {"skills/"}  # only an ignored .DS_Store is tracked there today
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
    dead = [e for e in c.PROTECTED if e not in EXEMPT and not any(f.startswith(e) for f in files)]
    assert not dead, dead
    assert c.protected("x/conftest.py") and c.protected("mcp/a/requirements.lock") and c.protected("tools/self/n/a", ("n",))


# ---- T89-11 #59: every ERROR log event is classified (C-14a)
import re

from core.growth import gaps as G

EVENT_LIT = re.compile(r'"([a-z][a-z0-9_]*\.[a-z0-9_.]+)"')


def classified(e):
    return e in G.COUNTED_EVENTS or e in G.EXCLUDED_EVENTS or e.startswith(G.EXCLUDED_PREFIXES) or e.endswith(G.EXCLUDED_SUFFIXES)


def unclassified(sources):
    bad = []
    for name, text in sources:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if '"ERROR"' not in line:
                continue
            found = EVENT_LIT.findall(line + "\n" + (lines[i + 1] if i + 1 < len(lines) else ""))
            bad += [f"{name}:{i + 1}:{e}" for e in found if not classified(e)] or ([] if found else [f"{name}:{i + 1}:no event literal"])
    return bad


def test_error_inventory():
    files = [*ROOT.glob("core/**/*.py"), *ROOT.glob("*.py")]
    srcs = [(str(f.relative_to(ROOT)), f.read_text()) for f in files if "core/functions/logs/" not in f.as_posix()
            and not f.as_posix().endswith("core/code/fix_checks.py")]  # its LOUD line is pasted from the spec and names levels; it logs nothing
    assert not unclassified(srcs)
    assert unclassified([("x.py", 'self.log.write_log("x", "x.new_failed", "ERROR")')]) == ["x.py:1:x.new_failed"]
    assert unclassified([("x.py", 'write_log("x", "ERROR")')]) == ["x.py:1:no event literal"]
    assert unclassified([("x.py", 'write_log("x", "gap.new", "ERROR")')]) == []


# ---- T89-30 #64: the settings write path is closed (C-21)
def set_sites(text):
    n = len(re.findall(r"settings\)?\.set\(", text))
    for alias in set(re.findall(r"\b(\w+) = [^\n]*settings\b", text)) - {"settings"}:
        n += len(re.findall(rf"\b{alias}\.set\(", text))
    return n


def test_settings_write_scan():
    hits = {f: n for f in tracked() if f.startswith("core/") and f.endswith(".py") and (n := set_sites((ROOT / f).read_text()))}
    assert hits == {"core/discord/commands.py": 1, "core/growth/personas.py": 3}, hits
    assert set_sites("st = self.ctx.settings\nawait st.set('a')\nawait self.settings.set('b')") == 2  # a new site fails


# ---- T89-33 #65: raw-text source pins, no comment stripping (G1T089-02, C-22)
def core_sources():
    return [(f, (ROOT / f).read_text()) for f in tracked() if f.startswith("core/") and f.endswith(".py")]


def where(pattern, sources, flags=0):
    return sorted({n for n, t in sources if re.search(pattern, t, flags)})


TRIG = r"""trigger\s*=\s*["']self_grow["']"""
BARE = r"""["']self_grow["']"""


def window(sources, token, pat, n=200):
    """Files where `token` is followed within n chars by `pat` (a multi-line call)."""
    return sorted({name for name, t in sources for m in re.finditer(re.escape(token), t) if re.search(pat, t[m.end():m.end() + n])})


def test_source_pins():
    src = core_sources()
    assert where(TRIG, src) == ["core/growth/selfgrow.py"]
    assert window(src, "AgentRequest(", TRIG) == ["core/growth/selfgrow.py"]
    assert window([x for x in src if "class GrowCtx" not in x[1]] + [x for x in src if "class GrowCtx" in x[1]], "GrowCtx(", r"""["']self_grow["']""", 160) == ["core/growth/gaps.py", "core/projects/toolbuild.py"]  # TASK-096
    assert window(src, "GrowCtx(", r"""["']human_message["']""", 160) == ["core/discord/gap_commands.py"]
    assert where(r"\.start_grow\(", src) == ["core/discord/gap_commands.py", "core/growth/gaps.py", "core/projects/toolbuild.py"]
    assert where(r"start_grow", src) == ["core/code/service.py", "core/discord/gap_commands.py", "core/growth/gaps.py", "core/projects/toolbuild.py"]  # no getattr/string route
    assert window(src, "tools_override=", r"""["']gap_(list|group)["']""", 200) == ["core/growth/selfgrow.py"]
    assert where(BARE, src) == ["core/agents/engine.py", "core/code/service.py", "core/growth/gaps.py", "core/growth/selfgrow.py", "core/interfaces.py",
                                "core/projects/repo.py", "core/projects/toolbuild.py"]  # repo.py only filters on it, to find a build to cancel (G2T096-13)


FIX_TRIG_FILES = {"core/agents/engine.py", "core/interfaces.py", "core/code/service.py", "core/growth/fixes.py"}


def fix_pins(sources):
    """TASK-099 spec 18.4: who may name the fix trigger or start a fix; returns the files that must not."""
    return sorted(set(where(r"log_fix", sources)) - FIX_TRIG_FILES), sorted(set(where(r"\.start_fix\(", sources)) - {"core/growth/fixes.py"})


def test_fix_source_pins():
    assert fix_pins(core_sources()) == ([], [])
    assert fix_pins([("core/x.py", 'trigger="log_fix"'), ("core/y.py", "await code.start_fix(g)")]) == (["core/x.py"], ["core/y.py"])


def test_source_pins_catch_planted_violations():  # negative controls: each pin fires on a planted site
    bad = [("core/x.py", 'AgentRequest(\n  agent_id="p", trigger="self_grow")'), ("core/y.py", "await code.start_grow(g, a, s)"),
           ("core/z.py", 'GrowCtx(a, "self_grow", None)\nGrowCtx(a, "human_message", None)'), ("core/w.py", 'run(tools_override=("gap_list",))\nx = "self_grow"')]
    assert where(TRIG, bad) == ["core/x.py"] and window(bad, "AgentRequest(", TRIG) == ["core/x.py"]
    assert where(r"\.start_grow\(", bad) == ["core/y.py"]
    assert window(bad, "GrowCtx(", r"""["']self_grow["']""", 160) == ["core/z.py"] and window(bad, "GrowCtx(", r"""["']human_message["']""", 160) == ["core/z.py"]
    assert window(bad, "tools_override=", r"""["']gap_(list|group)["']""", 200) == ["core/w.py"] and where(BARE, bad) == ["core/w.py", "core/x.py", "core/z.py"]
