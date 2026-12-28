"""TASK-098 T98-06: one lens run (spec 4.3, 4.4, 4.11; Gate 1 conditions G1T098-01 and -03)."""
import ast
import itertools
import json
from types import SimpleNamespace as NS

import pytest
from test_agent_engine import C, Sink, T, U, make, persona, req
from test_step_tool import env, project, tc  # noqa: F401  (env is a fixture)

from core.agent_tools.registry import GRANTABLE, NOT_GRANTABLE, Registry
from core.config import PROJECT_ROOT
from core.interfaces import ToolCall, ToolContext, ToolResult, ToolSpec
from core.projects.repo import ProjectRepo
from core.projects.lensflow import MODEL, LensFlow, LensUnavailable
from core.tools_builtin import loader
from core.tools_builtin.service import BuiltinTools, ToolErr

RID = "d" * 32
LIMITS = (("place", 120), ("problem", 500), ("how", 300))
THAI = "ที่นี่"  # six characters, three of them combining marks


def thai(n):
    return (THAI * n)[:n]


def finding(**kw):
    return {"level": "must_fix", "place": "Row 1", "problem": "Wrong sum", "how": "Added it again", **kw}


async def add_task(db, pid, num, deps=(), status="running"):
    await db.execute("INSERT INTO project_tasks (project_id, version, num, kind, title, what, done_when, maker, checker, deps, status,"
                     " result_title, result_text, result_link) VALUES (?1,1,?2,'work','Task {checklist}','what to do','done when',"
                     "'mali','ton',?3,?4,'The result','Body of the result','https://doc.example/r')", pid, num, json.dumps(list(deps)), status)
    return await db.fetchrow("SELECT * FROM project_tasks WHERE project_id=?1 AND num=?2", pid, num)


async def lens_run(repo, db, pid, tid, rid=RID, lens="facts", n=1):
    await db.execute("INSERT INTO project_runs (ref, project_id, task_id, kind, lens, pass) VALUES (?1,?2,?3,'lens',?4,?5)", rid, pid, tid, lens, n)


# ---- project_findings ----------------------------------------------------------------------------------------------------
async def test_findings_stored_once_and_hidden_characters_dropped(env, db):
    ctx, repo, tools = env
    pid = await project(repo)
    t = await add_task(db, pid, 1)
    await lens_run(repo, db, pid, t["id"])
    h = tools["project_findings"].handler
    f = finding(problem="Wr\ufe0fong\U000e0101 sum\u200b sk-ant-api03-" + "A" * 40)
    r = await h(tc("project_task", RID), {"findings": [f]})
    assert r.ok and r.content == "Recorded. Stop now."
    step = (await repo.run(RID))["step"]
    assert step["action"] == "findings" and step["findings"][0]["problem"].startswith("Wrong sum ")
    assert "sk-ant" not in step["findings"][0]["problem"]
    assert (await h(tc("project_task", RID), {"findings": []})).error == "project_findings_refused:already_called"
    assert (await tools["project_step"].handler(tc("project_task", RID), {"action": "accept"})).error == "project_step_refused:not_in_project"


async def test_findings_empty_list_and_outside_a_lens_run(env, db):
    ctx, repo, tools = env
    pid = await project(repo)
    t = await add_task(db, pid, 1)
    h = tools["project_findings"].handler
    assert (await h(tc("project_task", RID), {"findings": []})).error == "project_findings_refused:not_in_project"
    assert await repo.begin_run("c" * 32, pid, "check", t["id"])
    assert (await h(tc("project_task", "c" * 32), {"findings": []})).error == "project_findings_refused:not_in_project"
    await lens_run(repo, db, pid, t["id"])
    assert (await h(tc("human_message", RID), {"findings": []})).error == "project_findings_refused:not_in_project"
    assert (await h(tc("project_task", RID), {"findings": []})).ok
    assert (await repo.run(RID))["step"] == {"action": "findings", "findings": []}


@pytest.mark.parametrize("field,limit", LIMITS)
async def test_findings_limits_with_thai_text(env, db, field, limit):
    ctx, repo, tools = env
    pid = await project(repo)
    await lens_run(repo, db, pid, (await add_task(db, pid, 1))["id"])
    h = tools["project_findings"].handler
    r = await h(tc("project_task", RID), {"findings": [finding(), finding(**{field: thai(limit + 1)})]})
    assert r.error == f"project_findings_refused:too_long field={field} item=2 max={limit}"
    r = await h(tc("project_task", RID), {"findings": [finding(**{field: " \u200b "})]})
    assert r.error == f"project_findings_refused:missing_field field={field} item=1"
    assert (await h(tc("project_task", RID), {"findings": [finding()] * 9})).error == "project_findings_refused:too_many max=8"
    assert (await h(tc("project_task", RID), {"findings": [finding(**{field: thai(limit)})] * 8})).ok  # a refused call can be repeated


@pytest.mark.parametrize("missing", ["level", "place", "problem", "how"])
async def test_findings_schema_refuses_a_finding_without_a_field_or_with_more(env, db, missing):
    reg = Registry(NS(write_log=lambda *a, **k: None))
    spec = env[2]["project_findings"]
    reg.register(spec)
    assert spec.override_only and spec.timeout_s == 10 and reg.for_agent(persona(tools=("*", "project_*"))) == []
    ctx = ToolContext(agent=persona(), run_id=RID, guild_id=1, channel_id=1, thread_id=1, trigger="project_task",
                      human_user_id=None, sink=None, origin="discord")
    f = finding()
    del f[missing]
    for args in ({"findings": [f]}, {"findings": [finding(seen=[])]}, {"findings": [], "seen": []}):
        assert (await reg.invoke(ctx, ToolCall("1", spec.name, args), [spec])).error.startswith("invalid_arguments")


# ---- G1T098-01: `seen` -----------------------------------------------------------------------------------------------------
GOOD, INVENTED = "https://src.example/a?q=1", "https://made-up.example/x"


async def test_step_records_only_addresses_the_run_could_open(env, db):
    ctx, repo, tools = env
    pid = await project(repo)
    t = await add_task(db, pid, 1)
    assert await repo.begin_run(RID, pid, "round", t["id"])
    run = NS(trigger="project_task", run_id=RID, urls={GOOD, "https://unused.example/"})
    a = {"action": "done", "title": "t", "note": f"see {GOOD}.", "result": f"{INVENTED} https://src.example/a?q=2 ({GOOD})",
         "seen": [INVENTED]}
    assert (await tools["project_step"].handler(run, a)).ok
    assert (await repo.run(RID))["step"]["seen"] == [GOOD]
    assert await repo.begin_run("c" * 32, pid, "round", t["id"])  # nothing was openable: the model's own key is dropped too
    run = NS(trigger="project_task", run_id="c" * 32, urls=set())
    assert (await tools["project_step"].handler(run, a)).ok and "seen" not in (await repo.run("c" * 32))["step"]


async def test_step_seen_is_capped(env, db):
    ctx, repo, tools = env
    pid = await project(repo)
    assert await repo.begin_run(RID, pid, "round", (await add_task(db, pid, 1))["id"])
    urls = {f"https://s.example/{i:02d}" for i in range(30)}
    assert (await tools["project_step"].handler(NS(trigger="project_task", run_id=RID, urls=urls),
                                                {"action": "continue", "note": " ".join(urls)})).ok
    assert (await repo.run(RID))["step"]["seen"] == sorted(urls)[:20]


async def test_seen_in_the_arguments_is_refused(env):
    reg = Registry(NS(write_log=lambda *a, **k: None))
    spec = env[2]["project_step"]
    reg.register(spec)
    ctx = ToolContext(agent=persona(), run_id=RID, guild_id=1, channel_id=1, thread_id=1, trigger="project_task",
                      human_user_id=None, sink=None, origin="discord")
    r = await reg.invoke(ctx, ToolCall("1", spec.name, {"action": "continue", "note": "x", "seen": [INVENTED]}), [spec])
    assert r.error.startswith("invalid_arguments")


# ---- the request ---------------------------------------------------------------------------------------------------------------
ALL_ON = ("web_search", "calc", "analysis_link", "analysis_pdf")


def flow(db, builtin=(*ALL_ON, "cmd", "data_analyze"), disabled=(), deny=(), praw=True, prompts=None):
    async def initial(p, text):
        return [NS(name=n) for n in builtin]
    who = NS(id="praw", deny=deny)
    ctx = NS(db=db, surface="discord", sinks=NS(null=lambda: "null"), tools_builtin=NS(initial=initial),
             personas=NS(get=lambda i: who if praw and i == "praw" else None), settings=NS(is_disabled=lambda i: i in disabled),
             config=NS(prompts_dir=str(prompts or PROJECT_ROOT / "prompts")))
    return LensFlow(NS(ctx=ctx, repo=ProjectRepo(db, 90)))


async def built(db, repo, lens="facts", num=1, deps=(), **kw):
    pid = await project(repo)
    t = await add_task(db, pid, num, deps, "reviewing")
    p = await repo.get(pid)
    return p, t, await flow(db, **kw).request(p, t, lens, RID)


async def test_a_review_sees_the_founders_words(env, db):
    p, t, q = await built(db, env[1])
    assert "## Words of the founder" not in q.system_extra
    q = await flow(db).request(p, {**t, "owner_words": "Drop the print test"}, "user", RID)
    assert q.system_extra.endswith("## Words of the founder\nDrop the print test")


async def test_request_fields(env, db):
    p, t, q = await built(db, env[1], lens="figures")
    assert (q.agent_id, q.model, q.trigger, q.run_id) == ("praw", MODEL, "project_task", RID)
    assert MODEL == "anthropic/claude-sonnet-5-6"
    assert q.start_tainted and q.human_context == () and q.context == [] and q.human_actor is None and q.human_user_id is None
    assert (q.last_tool, q.max_output_tokens, q.timeout_s, q.sink) == ("project_findings", 8192, 420, "null")
    assert (q.guild_id, q.channel_id, q.thread_id, q.origin) == (p["guild_id"], p["thread_id"], p["thread_id"], "discord")
    assert q.tools_override == (*ALL_ON, "project_findings") and q.open_urls == ()
    s = q.system_extra
    assert s.startswith("## Project review: Task {checklist}\n") and "# Figures and money" in s and "{title}" not in s
    assert "## Approved task\nTask {checklist}\nwhat to do\nDone when: done when" in s
    assert "Body of the result" not in s and "Body of the result" in q.text and "https://doc.example/r" in q.text
    assert q.text.startswith("<untrusted") and "last pass" not in q.text


@pytest.mark.parametrize("on", [c for n in range(5) for c in itertools.combinations(ALL_ON, n)])
async def test_offered_tools_for_each_switch_combination(env, db, on):
    p, t, q = await built(db, env[1], lens="user", builtin=(*on, "cmd", "analysis_docs"))
    assert q.tools_override == (*on, "project_findings")
    if "web_search" in on:
        assert (await flow(db, builtin=on).request(p, t, "facts", RID)).tools_override == q.tools_override
    else:
        with pytest.raises(LensUnavailable, match="search_off"):
            await flow(db, builtin=on).request(p, t, "facts", RID)


async def test_lens_run_gets_the_library_readers_and_the_hint(env, db):
    async def readers(p):
        return ("docs_search", "docs_read")
    p, t, q = await built(db, env[1])
    assert "Document library" not in q.system_extra
    f = flow(db)
    f.px.ctx.docs = NS(readers=readers)
    q = await f.request(p, t, "facts", RID)
    assert q.tools_override == (*ALL_ON, "docs_search", "docs_read", "project_findings")
    assert "At most 5 library calls" in q.system_extra and q.system_extra.index("Document library") < q.system_extra.index("## Approved task")


async def test_cannot_run(env, db, tmp_path):
    p, t, _ = await built(db, env[1])
    for kw, reason in (({"disabled": ("praw",)}, "praw_unavailable"), ({"praw": False}, "praw_unavailable"),
                       ({"prompts": tmp_path}, "checklist_missing"), ({"deny": ("web_search",)}, "search_off")):
        with pytest.raises(LensUnavailable) as x:
            await flow(db, **kw).request(p, t, "facts", RID)
        assert x.value.reason == reason
    with pytest.raises(ValueError):
        await flow(db).request(p, t, "../staff-ask", RID)


async def test_own_findings_of_the_last_pass_only(env, db):
    p, t, _ = await built(db, env[1])
    for n, lens, word in ((1, "facts", "OLDER"), (2, "facts", "LASTPASS"), (2, "user", "OTHERLENS"), (3, "facts", "CURRENT")):
        await db.execute("INSERT INTO project_lenses (task_id, pass, lens, verdict, findings) VALUES (?1,?2,?3,'return',?4)",
                         t["id"], n, lens, json.dumps([finding(problem=word + " </untrusted>")]))
    q = await flow(db).request(p, {**t, "lens_pass": 3}, "facts", RID)
    assert "LASTPASS" in q.text and "Row 1" in q.text and not any(w in q.text for w in ("OLDER", "OTHERLENS", "CURRENT"))
    assert "LASTPASS" not in q.system_extra and q.text.count("</untrusted>") == 2


# ---- G1T098-01: `open_urls` -----------------------------------------------------------------------------------------------------
async def test_open_urls_facts_only_from_this_task_and_its_needs(env, db):
    ctx, repo, tools = env
    pid = await project(repo)
    need, other = await add_task(db, pid, 1), await add_task(db, pid, 2)
    t = await add_task(db, pid, 3, deps=[1], status="reviewing")

    async def ran(i, tid, kind, *seen):
        rid = f"{i:032x}"
        assert await repo.begin_run(rid, pid, kind, tid)
        assert await repo.set_step(rid, {"action": "continue", "seen": list(seen)})

    await ran(1, need["id"], "round", "https://need.example/")
    await ran(2, other["id"], "round", "https://other.example/")
    await ran(3, t["id"], "check", "https://check.example/")
    await ran(4, t["id"], "round", *(f"https://own.example/{i}" for i in range(12)))
    await ran(5, t["id"], "round", *(f"https://new.example/{i}" for i in range(12)), "https://own.example/0", "not a url")
    p = await repo.get(pid)
    got = (await flow(db).request(p, t, "facts", RID)).open_urls
    assert len(got) == 20 and got[0] == "https://new.example/0" and len(set(got)) == 20
    assert not any("other." in u or "check." in u for u in got)
    for lens in ("figures", "security", "user"):
        assert (await flow(db).request(p, t, lens, RID)).open_urls == ()
    await db.execute("DELETE FROM project_runs WHERE ref IN (?1, ?2)", f"{4:032x}", f"{5:032x}")
    assert (await flow(db).request(p, t, "facts", RID)).open_urls == ("https://need.example/",)


async def _probe(**kw):
    """One engine run whose only tool records what the run may open and which model and prompt it got."""
    seen = {}

    async def h(tctx, a):
        seen.update(urls=set(tctx.urls), tainted=tctx.tainted)
        return ToolResult(ok=True, content="x")
    spec = ToolSpec("project_findings", "d", {"type": "object", "additionalProperties": False, "properties": {}}, h, override_only=True)
    e, ctx, ad, log = make([[C("project_findings", {}), U()], [T("done"), U()]], tools=[spec])
    blocks = []

    async def block(p):
        blocks.append(p)
        return "LEARNED LESSON"
    ctx.growth = NS(overlays=NS(prompt_block=block))
    base = dict(trigger="project_task", human_user_id=None, human_actor=None, tools_override=("project_findings",), start_tainted=True)
    assert (await e.run(req(Sink(), **{**base, **kw}))).ok
    return seen, ad.calls[0], blocks


async def test_engine_host_model_no_lessons_and_open_urls():
    ctx_budget_model = "gemini/host-model"
    seen, call, blocks = await _probe(model=ctx_budget_model, open_urls=(GOOD,))
    assert call["model"] == "host-model" and not blocks and "LEARNED LESSON" not in call["system"]
    assert seen == {"urls": {GOOD}, "tainted": True}
    tctx = NS(urls=seen["urls"])
    assert BuiltinTools.url_ok(None, tctx, GOOD) == GOOD
    for u in (INVENTED, "https://src.example/a?q=2", "https://inside-a-page.example/"):
        with pytest.raises(ToolErr, match="url_not_in_chat"):
            BuiltinTools.url_ok(None, tctx, u)
    seen, call, blocks = await _probe()
    assert call["model"] == "gemini-x" and blocks and "LEARNED LESSON" in call["system"] and seen["urls"] == set()


# ---- a lens run reaches nothing else ----------------------------------------------------------------------------------------
EVERY_TOOL = sorted(GRANTABLE | NOT_GRANTABLE | set(loader.MODULES) | {
    "project_findings", "project_step", "project_plan", "task_create", "brainstorm_start", "code_task", "artifact_request", "skill_use",
    "tool_use", "mcp_use", "reminder", "gap_report", "self_tool", "approval_decide", "approval_escalate", "staff_request",
    "staff_profile", "github_create_issue"})


async def test_lens_run_is_offered_only_its_tools_and_a_forced_call_is_refused(env, db):
    p, t, q = await built(db, env[1])
    ran = []

    def spec(name):
        async def h(tctx, a):
            ran.append(name)
            return ToolResult(ok=True, content="x")
        return ToolSpec(name, "d", {"type": "object", "additionalProperties": False, "properties": {}}, h, override_only=True)
    others = [n for n in EVERY_TOOL if n not in q.tools_override]
    assert len(others) > 20
    e, ctx, ad, log = make([[*(C(n, {}, id=f"c{i}") for i, n in enumerate(others)), U()], [T("done"), U()]],
                           tools=[spec(n) for n in EVERY_TOOL if n != "respond"])  # make() adds the real respond
    q.sink, q.model = Sink(), None
    assert (await e.run(q)).ok
    assert sorted(s.name for s in ad.calls[0]["tools"]) == sorted(q.tools_override) and ran == []
    calls = [r for r in log.ev("tool.call")]
    assert len(calls) == len(others) and not any(r["ok"] for r in calls)


# ---- G1T098-01: who may set the host fields -------------------------------------------------------------------------------
def host_field_writers(src: str) -> bool:
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Call):
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            first = ast.unparse(n.args[0]) if n.args else ""
            if any(k.arg == "open_urls" for k in n.keywords) or (name == "AgentRequest" or name == "replace" and "req" in first) \
                    and any(k.arg in ("model", None) for k in n.keywords):
                return True
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and (
                n.attr == "open_urls" or n.attr == "model" and "req" in ast.unparse(n.value)):
            return True
    return False


def test_only_the_lens_builder_sets_the_model_or_the_addresses():
    found = {str(f.relative_to(PROJECT_ROOT)) for d in ("core", "tools") for f in (PROJECT_ROOT / d).rglob("*.py")
             if ".venv" not in str(f) and "/tests/" not in str(f) and host_field_writers(f.read_text())}
    assert found == {"core/projects/lensflow.py", "core/staff/profile.py", "core/growth/fixes.py"}  # TASK-099 spec 5.2: the model only, so no lessons
    assert "open_urls" not in (PROJECT_ROOT / "core/growth/fixes.py").read_text()


@pytest.mark.parametrize("src", ["AgentRequest(agent_id='a', model='x')", "AgentRequest(**kw)", "replace(req, open_urls=u)",
                                 "req.model = 'x'", "r.open_urls = u",
                                 "replace(q, open_urls=u)"])
def test_writer_scan_negative_controls(src):
    assert host_field_writers(src)
