"""T94-25 scans of the projects code (static, from the AST) with negative controls: every scan must flag a synthetic offender."""
import ast
import asyncio
import pathlib
from types import SimpleNamespace as NS

import pytest

from core.agent_tools import project as PT

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOG_FILES = [*sorted((ROOT / "core/projects").glob("*.py")), ROOT / "core/discord/project_cards.py", ROOT / "core/discord/project_commands.py",
             ROOT / "core/agent_tools/project.py", ROOT / "core/mcp/project_call.py",
             *sorted((ROOT / "core/staff").glob("*.py")), ROOT / "core/agent_tools/staff.py", ROOT / "core/discord/staff_notices.py"]
LOG_NAMES = {"log", "write_log", "_log", "_deny_log"}
# keyword names a log call of the projects code may carry: ids, states, counters, tokens
OK_KEYS = {"project", "task", "version", "n", "status", "step", "error", "reason", "effect", "state", "doc", "text", "card", "kind", "action",
           "thread", "agent", "run", "service", "tool", "ms", "lens",
           "request", "persona", "notice", "code", "dept"}
# columns and names that hold project text (titles, results, notes, questions, arguments, topics)
TEXT_KEYS = {"title", "what", "done_when", "topic", "note", "result_text", "result_title", "feedback", "goal", "owner_words", "question", "payload",
             "plan", "change_request", "args", "why", "step_what", "result", "args_json", "summary"}
TEXT_NAMES = TEXT_KEYS | {"md", "words", "step", "body", "content", "m", "got", "extra"}
# the only f-strings allowed in a log value, each pinned with the reason it holds a token and no text
PINNED_FSTRING = {("core/projects/outside.py", "f'unsent:{text}'")}  # text is a gateway refusal token on the `unsent` path
PINNED_NAMES = {("core/projects/outside.py", "got"), ("core/projects/outside.py", "text"),
                ("core/projects/docs.py", "why"), ("core/projects/runner.py", "step")}  # runner: step.__name__  # why: a gateway token or an exception class name  # got[0] is a gateway token, text a token


def violations(src: str, rel: str = "x.py") -> list[str]:
    out = []
    for n in ast.walk(ast.parse(src)):
        if not (isinstance(n, ast.Call) and isinstance(n.func, (ast.Attribute, ast.Name))):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
        if name not in LOG_NAMES:
            continue
        for k in n.keywords:
            if k.arg is None:
                continue  # `**ids` of Projects.log: the callers are scanned
            where = f"{rel}:{n.lineno} {k.arg}={ast.unparse(k.value)}"
            if k.arg not in OK_KEYS:
                out.append(where + " (key)")
            for v in ast.walk(k.value):
                if isinstance(v, ast.JoinedStr) and (rel, ast.unparse(v)) not in PINNED_FSTRING:
                    out.append(where + " (f-string)")
                elif isinstance(v, ast.Subscript) and isinstance(v.slice, ast.Constant) and v.slice.value in TEXT_KEYS:
                    out.append(where + " (text column)")
                elif isinstance(v, ast.Name) and v.id in TEXT_NAMES and (rel, v.id) not in PINNED_NAMES:
                    out.append(where + " (text name)")
                elif isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr in ("format", "join"):
                    out.append(where + " (format)")
    return out


def test_no_project_text_in_any_log_call():
    bad = []
    for f in LOG_FILES:
        bad += violations(f.read_text(), str(f.relative_to(ROOT)))
    assert bad == []


@pytest.mark.parametrize("src", [
    "px.log('project.state', project=p['id'], title=t['title'])",
    "px.log('project.state', error=t['title'])",
    "px.log('project.state', error=f\"bad {t['id']}\")",
    "px.log('project.state', status=md)",
    "ctx.log.write_log('projects', 'x', 'INFO', note=n)",
    "px.log('project.state', error=str(e))" .replace("str(e)", "'a {}'.format(e)"),
    "self.px.log('project.call', status=step)",
])
def test_log_scan_negative_controls(src):
    assert violations(src), src


def test_log_scan_passes_a_clean_call():
    assert violations("px.log('project.state', 'ERROR', project=p['id'], task=t['id'], error=type(e).__name__)") == []


# ---- host-only entries -----------------------------------------------------------------------------------------
HOST_NAMES = {"project_check", "project_run", "start_project", "claim", "project_call"}
# every place the names appear in the code base: (file, kind, enclosing function). A new place fails: it must be reviewed.
PINNED_HOST = {
    ("core/budget/repo.py", "def", "claim"), ("core/budget/report.py", "attr", "tick"), ("core/jobs/repo.py", "def", "claim"),
    ("core/jobs/runner.py", "attr", "_claim_loop"),  # unrelated claims of other services
    ("core/code/service.py", "def", "start_project"), ("core/mcp/gateway.py", "def", "project_check"), ("core/mcp/gateway.py", "def", "project_run"),
    ("core/projects/codewatch.py", "attr", "_launch"), ("core/projects/outside.py", "attr", "propose"), ("core/projects/outside.py", "attr", "approve"),
    ("core/projects/repo.py", "def", "claim"),
}


def host_refs(src: str, rel: str) -> set:
    found = set()

    def walk(node, fn):
        for c in ast.iter_child_nodes(node):
            nf = c.name if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and c.name in HOST_NAMES:
                found.add((rel, "def", c.name))
            elif isinstance(c, ast.Attribute) and c.attr in HOST_NAMES:
                found.add((rel, "attr", nf))
            elif isinstance(c, ast.Name) and c.id in HOST_NAMES:
                found.add((rel, "name", nf))
            elif isinstance(c, ast.ImportFrom) and any(a.name in HOST_NAMES for a in c.names):
                found.add((rel, "import", nf))
            elif isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value in HOST_NAMES:
                found.add((rel, "str", nf))
            walk(c, nf)
    walk(ast.parse(src), None)
    return found


def test_host_only_entries_are_called_from_no_tool_or_prompt_path():
    found = set()
    for d in ("core", "tools", "mcp"):
        for f in (ROOT / d).rglob("*.py"):
            rel = str(f.relative_to(ROOT))
            if "/tests/" in rel or ".venv" in rel or "/node_modules/" in rel:
                continue
            try:
                found |= host_refs(f.read_text(), rel)
            except SyntaxError:
                continue
    assert found == PINNED_HOST, (sorted(found - PINNED_HOST), sorted(PINNED_HOST - found))


def test_host_scan_negative_control():
    assert host_refs("async def h(ctx, a):\n    return await ctx.mcp.project_run(a, 'x')", "core/tools_builtin/x.py") == {("core/tools_builtin/x.py", "attr", "h")}
    assert host_refs("async def h(ctx, a):\n    return await ctx.code.start_project(a)", "core/code/tools.py")


def test_no_toolspec_module_names_a_host_entry_and_none_is_called_so():
    """A file that builds ToolSpecs (outside the pinned definers) must not mention the host entries at all."""
    definers = {rel for rel, _, _ in PINNED_HOST}
    for d in ("core", "tools"):
        for f in (ROOT / d).rglob("*.py"):
            rel = str(f.relative_to(ROOT))
            if "/tests/" in rel or rel in definers or ".venv" in rel:
                continue
            s = f.read_text()
            if "ToolSpec(" in s:
                assert not host_refs(s, rel), rel


# ---- the round allowlist ---------------------------------------------------------------------------------------
def test_round_allowlist_constants_are_pinned():
    assert PT.READ_BUILTIN == ("web_search", "analysis_link", "analysis_pdf", "analysis_docs", "analysis_image", "data_analyze", "calc")
    assert PT.KNOWLEDGE_TOOLS == ("knowledge_read_index", "knowledge_read", "knowledge_search")
    assert set(PT._ROUND) == {"continue", "done", "need_owner", "propose", "need_tool"} and set(PT._CHECK) == {"accept", "return"}
    src = (ROOT / "core/agent_tools/project.py").read_text()
    assert 'tp.cls == "read" and not tp.dispatch' in src and 'override_only=True' in src and src.count("override_only=True") == 3


async def _tools(persona, builtin, mcp):
    ctx = NS(tools_builtin=NS(initial=lambda p, t: asyncio.sleep(0, [NS(name=n) for n in builtin])),
             mcp=NS(initial=lambda p, t: asyncio.sleep(0, [NS(name=n) for n in mcp]),
                    host=NS(active=lambda svc: {
                        "a": NS(registered="gh_read", cls="read", dispatch=False), "b": NS(registered="gh_write", cls="write", dispatch=False),
                        "c": NS(registered="gh_disp", cls="read", dispatch=True), "d": NS(registered="gh_pay", cls="payment", dispatch=False),
                        "e": NS(registered="gh_hidden", cls="read", dispatch=False)} if svc == "github" else {})))
    return await PT.round_tools(ctx, persona, "text")


async def test_round_allowlist_exact_list():
    p = NS(tools=("*",), deny=())
    got = await _tools(p, ["web_search", "cmd", "task_create", "calc", "analysis_link", "file_write", "approval_decide"],
                       ["gh_read", "gh_write", "gh_disp", "gh_pay"])
    assert got == ("knowledge_read_index", "knowledge_read", "knowledge_search", "web_search", "calc", "analysis_link", "gh_read", "project_step")


async def test_round_allowlist_respects_the_persona_and_deny():
    p = NS(tools=("knowledge_read",), deny=("web_search", "gh_read"))
    assert await _tools(p, ["web_search", "calc"], ["gh_read"]) == ("knowledge_read", "calc", "project_step")
    assert await _tools(NS(tools=(), deny=()), [], []) == ("project_step",)


# ---- requests of the three model jobs stay tainted and narrow ----------------------------------------------------
def _request_kwargs(rel: str) -> list[dict]:
    out = []
    for n in ast.walk(ast.parse((ROOT / rel).read_text())):
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "AgentRequest":
            out.append({k.arg: ast.unparse(k.value) for k in n.keywords})
    return out


@pytest.mark.parametrize("rel,tools", [("core/projects/rounds.py", "tools_override"), ("core/projects/report.py", "('project_plan',)"),
                                       ("core/projects/closing.py", "()")])
def test_every_project_request_starts_tainted_with_an_override_list(rel, tools):
    reqs = _request_kwargs(rel)
    assert len(reqs) == 1
    k = reqs[0]
    assert k["start_tainted"] == "True" and k["human_user_id"] == "None" and k["human_actor"] == "None"
    assert k["tools_override"] == (tools if tools != "tools_override" else "tools") or "tools" in k["tools_override"]
    assert k["trigger"] in ("'project_task'", "'project_report'")


def test_projects_switch_is_not_written_by_project_code_or_a_tool():
    for d in ("core", "tools"):
        for f in (ROOT / d).rglob("*.py"):
            rel = str(f.relative_to(ROOT))
            if "/tests/" in rel or ".venv" in rel:
                continue
            for n in ast.walk(ast.parse(f.read_text())):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "set" and n.args \
                        and isinstance(n.args[0], ast.Constant) and str(n.args[0].value).startswith("projects."):
                    pytest.fail(f"{rel}:{n.lineno} writes a projects.* setting")
    src = (ROOT / "core/discord/commands.py").read_text()
    assert '"projects.enabled", "qa.lenses", "staff.auto_hire")  # RT-B-01' in src  # only a Founder turns it on: listed in OWNER_ON


def test_settings_scan_negative_control():
    n = ast.parse("await ctx.settings.set('projects.enabled', 'on', 'x')").body[0].value.value
    assert n.func.attr == "set" and n.args[0].value.startswith("projects.")
