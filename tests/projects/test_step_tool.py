"""T94-13: project_step, project_plan, round_tools and the engine/search/link edits (spec 6.2 to 6.6, 9.4, 9.8)."""
import asyncio
import inspect
import itertools
import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_agent_engine import C, Sink, T, U, make, persona, req

from core.agent_tools import project as PT
from core.agent_tools.registry import Registry
from core.interfaces import ToolCall, ToolContext, ToolResult, ToolSpec
from core.projects.repo import ProjectRepo
from core.tools_builtin import net
from tools.analysis.link import tool as link_tool
from tools.search.web import tool as search_tool
from tools.search.web.tool import ToolErr

PLAN = {"about": "A project about something real", "structure": "s", "decisions": "d", "risks": "r", "unknowns": "u",
        "finished": "all done", "sources": "src",
        "tasks": [{"num": 1, "title": "Task one", "kind": "work", "what": "Do the work properly", "done_when": "It is done",
                   "maker": "mali", "checker": "ton"}]}


_THREAD = itertools.count(500)


class Pers:
    def all(self): return [NS(id="praw"), NS(id="mali"), NS(id="ton")]

    def get(self, i): return next((p for p in self.all() if p.id == i), None)


@pytest.fixture
def env(db):
    repo = ProjectRepo(db, 30)
    ctx = NS(projects=NS(repo=repo), personas=Pers(), settings=NS(is_disabled=lambda i: False))
    return ctx, repo, {s.name: s for s in PT.make_project_tools(ctx)}


async def project(repo, status="reporting"):
    p = await repo.create(guild_id=1, channel_id=2, thread_id=next(_THREAD), owner_agent="praw",
                          topic="T", lang="en", status=status, budget_micro=20_000_000)
    return p["id"]


def tc(trigger, run_id):
    return NS(trigger=trigger, run_id=run_id)


async def report_run(env, run_id="a" * 32):
    ctx, repo, tools = env
    pid = await project(repo)
    assert await repo.begin_run(run_id, pid, "report")
    return pid


async def task_run(env, db, kind, run_id="b" * 32):
    ctx, repo, tools = env
    pid = await project(repo)
    await db.execute("INSERT INTO project_tasks (project_id, version, num, kind, title, what, done_when, maker, checker, status)"
                     " VALUES (?1,1,1,'work','Task one','what to do here','done when','mali','ton','running')", pid)
    tid = await db.fetchval("SELECT id FROM project_tasks WHERE project_id=?1", pid)
    assert await repo.begin_run(run_id, pid, kind, tid)
    return pid


# ---- project_step ------------------------------------------------------------------------------------------------------
async def test_step_first_call_wins_and_text_is_cleaned(env, db):
    ctx, repo, tools = env
    await task_run(env, db, "round")
    h = tools["project_step"].handler
    r = await h(tc("project_task", "b" * 32), {"action": "continue", "note": "ok sk-ant-api03-" + "A" * 40})
    assert r.ok and r.content == "Recorded. Stop now."
    assert "sk-ant" not in json.dumps((await repo.run("b" * 32))["step"])
    r = await h(tc("project_task", "b" * 32), {"action": "continue", "note": "again"})
    assert r.error == "project_step_refused:already_called"


@pytest.mark.parametrize("kind,args,err", [
    ("round", {"action": "accept"}, "wrong_action"), ("check", {"action": "done", "title": "a", "result": "b"}, "wrong_action"),
    ("round", {"action": "continue", "note": "  "}, "missing_field field=note"),
    ("round", {"action": "done", "title": "t"}, "missing_field field=result"),
    ("round", {"action": "need_owner"}, "missing_field field=question"),
    ("round", {"action": "propose", "service": "g", "tool": "t", "why": "w"}, "missing_field field=args_json"),
    ("check", {"action": "return"}, "missing_field field=note")])
async def test_step_wrong_action_and_missing_field(env, db, kind, args, err):
    await task_run(env, db, kind)
    r = await env[2]["project_step"].handler(tc("project_task", "b" * 32), args)
    assert r.error == "project_step_refused:" + err
    assert (await env[1].run("b" * 32))["step"] is None


async def test_step_accept_and_return_in_a_check(env, db):
    await task_run(env, db, "check")
    h = env[2]["project_step"].handler
    assert (await h(tc("project_task", "b" * 32), {"action": "accept"})).ok


async def test_step_outside_a_project(env, db):
    ctx, repo, tools = env
    h = tools["project_step"].handler
    assert (await h(tc("project_task", "c" * 32), {"action": "continue", "note": "x"})).error == "project_step_refused:not_in_project"
    await task_run(env, db, "round")
    assert (await h(tc("human_message", "b" * 32), {"action": "continue", "note": "x"})).error == "project_step_refused:not_in_project"
    async with db.transaction() as tx:
        await repo.end_run(tx, "b" * 32, "ok")
    assert (await h(tc("project_task", "b" * 32), {"action": "continue", "note": "x"})).error == "project_step_refused:not_in_project"
    ctx.projects = None
    assert (await h(tc("project_task", "b" * 32), {"action": "continue", "note": "x"})).error == "project_step_refused:not_in_project"


async def test_step_lone_surrogate_in_args_json_is_stored_escaped(env, db):
    await task_run(env, db, "round")
    a = {"action": "propose", "service": "google", "tool": "t", "args_json": '{"a": "\ud800"}', "why": "w"}
    assert (await env[2]["project_step"].handler(tc("project_task", "b" * 32), a)).ok
    assert (await env[1].run("b" * 32))["step"]["args_json"] == '{"a": "\ud800"}'


async def test_step_too_large_is_a_refusal_not_a_crash(env, db):
    await task_run(env, db, "round")
    r = await env[2]["project_step"].handler(tc("project_task", "b" * 32), {"action": "propose", "service": "google", "tool": "t", "args_json": "\ud800" * 20000, "why": "w"})
    assert r.error == "project_step_refused:too_large"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1e999, [[]] * 3, 5, None, {"a": 1}])
async def test_step_args_json_must_be_a_string_schema(env, db, bad):
    deep = []
    for _ in range(1100):
        deep = [deep]
    reg = Registry(NS(write_log=lambda *a, **k: None))
    for t in env[2].values():
        reg.register(t)
    await task_run(env, db, "round")
    ctx = ToolContext(agent=persona(), run_id="b" * 32, guild_id=1, channel_id=1, thread_id=1, trigger="project_task",
                      human_user_id=None, sink=None, origin="discord")
    for v in (bad, deep):
        a = {"action": "propose", "service": "g", "tool": "t", "args_json": v, "why": "w"}
        r = await reg.invoke(ctx, ToolCall("1", "project_step", a), [env[2]["project_step"]])
        assert r.error.startswith("invalid_arguments")
    assert (await env[1].run("b" * 32))["step"] is None


# ---- project_plan ------------------------------------------------------------------------------------------------------
async def test_plan_refusal_tries_then_accept_once_with_carried_before_sha(env):
    ctx, repo, tools = env
    pid = await report_run(env)
    h = tools["project_plan"].handler
    bad = {**PLAN, "tasks": [{**PLAN["tasks"][0], "maker": "nobody"}]}
    r = await h(tc("project_report", "a" * 32), bad)
    assert r.error.startswith("project_plan_refused\nunknown_persona task=1:") and "Tries left: 2." in r.error
    assert (await h(tc("project_report", "a" * 32), PLAN)).content == "Plan accepted. Stop now."
    v = await repo.version(pid, 1)
    stored = json.loads(v["plan"])
    assert stored["carried"] == [] and v["plan_sha256"] == PT.P.plan_sha(pid, 1, v["budget_micro"], stored)
    assert (await h(tc("project_report", "a" * 32), PLAN)).error == "already_accepted"


async def test_plan_third_failure_and_wrong_run(env):
    ctx, repo, tools = env
    await report_run(env)
    h = tools["project_plan"].handler
    bad = {**PLAN, "tasks": [{**PLAN["tasks"][0], "maker": "nobody"}]}
    outs = [(await h(tc("project_report", "a" * 32), bad)).error.split("\n")[0] for _ in range(3)]
    assert outs == ["project_plan_refused", "project_plan_refused", "project_plan_failed"]
    assert (await h(tc("project_task", "a" * 32), PLAN)).error == "project_plan_refused:not_in_project"


# ---- registry pins -----------------------------------------------------------------------------------------------------
def test_tools_are_override_only_and_reached_by_no_normal_run(env):
    reg = Registry(NS(write_log=lambda *a, **k: None))
    for t in env[2].values():
        reg.register(t)
        assert t.override_only
    assert not (reg.listed() & {"project_step", "project_plan"})
    assert reg.for_agent(persona(tools=("*", "project_*", "project_step"))) == []
    assert [s.name for s in reg.for_agent(persona(), ("project_step",))] == ["project_step"]


# ---- round_tools -------------------------------------------------------------------------------------------------------
WRITERS = ("doc_create", "file_send", "file_library", "browser_chrome", "compression", "analysis_audio", "analysis_video",
           "analysis_code", "cmd", "task_create", "brainstorm_start", "code_task", "artifact_request", "reminder", "knowledge_write",
           "mcp_use", "tool_use", "respond", "image_generate", "github_createIssue", "github_getIssue_dispatch")


def rt_ctx(builtin=("web_search", "calc", *WRITERS[:10]), mcp=True):
    tp = lambda n, cls, d=None: NS(registered=n, cls=cls, dispatch=d)  # noqa: E731
    active = {"github": {"a": tp("github_getIssue", "read"), "b": tp("github_createIssue", "write"),
                         "c": tp("github_dispatch", "read", {"arg": "x"})}, "search": {"d": tp("search_web", "read")}}

    async def b_init(p, t): return [NS(name=n) for n in builtin]
    async def m_init(p, t): return [NS(name=n) for n in ("mcp_use", "github_getIssue", "github_createIssue", "github_dispatch", "search_web")]
    return NS(tools_builtin=NS(initial=b_init), mcp=NS(initial=m_init, host=NS(active=lambda s: active.get(s, {}))) if mcp else None)


async def test_round_tools_equals_the_allowlist_never_a_writer():
    p = persona(tools=("*",))
    got = await PT.round_tools(rt_ctx(), p, "task text")
    assert got == ("knowledge_read_index", "knowledge_read", "knowledge_search", "web_search", "calc", "github_getIssue",
                   "search_web", "project_step")
    assert not set(got) & (set(WRITERS) | {"github_createIssue", "github_dispatch"})
    assert (await PT.round_tools(rt_ctx(mcp=False), persona(tools=("respond",)), "x")) == ("web_search", "calc", "project_step")
    assert "calc" not in await PT.round_tools(rt_ctx(), persona(tools=("*",)).__class__(**{**persona().__dict__, "deny": ("calc",)}), "x")


async def test_round_tools_add_the_library_readers():
    async def readers(p):
        return ("docs_search", "docs_read")
    ctx = rt_ctx(mcp=False)
    ctx.docs = NS(readers=readers)
    assert await PT.round_tools(ctx, persona(tools=("respond",)), "x") == ("web_search", "calc", "docs_search", "docs_read", "project_step")


def test_allowlist_source_pins():
    assert set(PT.READ_BUILTIN).isdisjoint(WRITERS)
    src = inspect.getsource(PT.round_tools)
    assert "tp.cls == \"read\"" in src and "not tp.dispatch" in src


# ---- engine ------------------------------------------------------------------------------------------------------------
async def test_engine_uses_run_id_and_timeout_and_project_urls():
    seen = {}

    async def h(tctx, a):
        seen.update(urls=set(tctx.urls), run=tctx.run_id, tainted=tctx.tainted)
        return ToolResult(ok=True, content="x")
    spec = ToolSpec("project_step", "d", {"type": "object", "additionalProperties": False, "properties": {}}, h, override_only=True)
    e, ctx, ad, log = make([[C("project_step", {}), U()], [T("done"), U()]], tools=[spec])
    r = await e.run(req(Sink(), trigger="project_task", human_user_id=None, human_actor=None, tools_override=("project_step",),
                        run_id="r" * 32, timeout_s=3, text="see https://in.text/x", start_tainted=True,
                        human_context=("approved: https://approved.example/a",)))
    assert r.run_id == "r" * 32 and seen["run"] == "r" * 32 and seen["tainted"]
    assert seen["urls"] == {"https://approved.example/a"}  # the request text is not human text for a project


async def test_engine_project_run_times_out_by_timeout_s():
    async def slow():
        await asyncio.sleep(1)
    e, *_ = make([[slow]])
    r = await e.run(req(Sink(), trigger="project_task", human_user_id=None, human_actor=None, tools_override=(), timeout_s=0.05))
    assert not r.ok and r.error == "run_timeout"


@pytest.mark.parametrize("trigger", ["project_task", "project_report"])
async def test_engine_loop_pause_and_drain_refuse_without_writing(trigger):
    e, ctx, ad, log = make([[T("x"), U()]])
    ctx.loopguard = NS(global_rule="spend", blocked=lambda s: False)
    r = await e.run(req(Sink(), trigger=trigger, human_user_id=None, human_actor=None, tools_override=()))
    assert r.error == "loop_paused" and not ad.calls
    ctx.loopguard = NS(global_rule=None, blocked=lambda s: True)  # a thread rule is not checked for projects
    assert (await e.run(req(Sink(), trigger=trigger, human_user_id=None, human_actor=None, tools_override=()))).ok
    e._draining = True
    s = Sink()
    r = await e.run(req(s, trigger=trigger, human_user_id=None, human_actor=None, tools_override=()))
    assert r.error == "restarting" and not s.started and len(ad.calls) == 1


# ---- search and link ---------------------------------------------------------------------------------------------------
class Ad:
    async def web_search(self, **kw):
        self.calls = getattr(self, "calls", 0) + 1
        return [{"uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/A", "title": "T"}], NS(input_tokens=1, output_tokens=1,
                cache_read_tokens=0, cache_write_tokens=0), ["q"]


class Budget:
    async def record(self, *a, **k): pass


class Svc:
    def rundir(self):
        class CM:
            def __enter__(s): return NS(root="/nowhere")
            def __exit__(s, *a): return False
        return CM()


def senv(trigger):
    ad = Ad()
    app = NS(budget=Budget(), config=NS(default_cheap_model="google/gemini-3.8-flash", gemini_paid_tier_confirmed=True),
             providers={"google": ad})
    return NS(app=app, svc=Svc(), tctx=NS(agent=NS(id="p1"), run_id="r" + trigger, urls=set(), trigger=trigger, tainted=False)), ad


@pytest.mark.parametrize("q", ["mail ann@example.com about it", "call 081-234-5678 today", "id 1-2345-67890-12-3 owner",
                               "zero\u200bwidth query", "key sk-ant-api03-" + "A" * 40])
async def test_search_in_a_round_refuses_personal_data_and_sends_nothing(q):
    e, ad = senv("project_task")
    with pytest.raises(ToolErr) as x:
        await search_tool.run({"query": q}, e)
    assert x.value.token == "query_refused" and not hasattr(ad, "calls")


@pytest.mark.parametrize("q", ["mail ann@example.com about it", "call 081-234-5678 today"])
async def test_search_for_a_person_is_as_before(monkeypatch, q):
    async def f(url, root, **kw):
        return {"ok": True, "status": 302, "headers": [["Location", "https://o.example/a"]], "final_url": url}
    monkeypatch.setattr(net, "fetch", f)
    e, ad = senv("human_message")
    assert (await search_tool.run({"query": q}, e)).ok and e.tctx.urls == {"https://o.example/a"}


async def test_search_urls_join_in_a_round_too(monkeypatch):
    async def f(url, root, **kw):
        return {"ok": True, "status": 302, "headers": [["Location", "https://o.example/a"]], "final_url": url}
    monkeypatch.setattr(net, "fetch", f)
    e, _ = senv("project_task")
    assert (await search_tool.run({"query": "weather bkk"}, e)).ok and e.tctx.urls == {"https://o.example/a"}


def _link_helpers():
    path = Path(__file__).parents[1] / "tools_builtin" / "test_tool_link.py"
    sp = importlib.util.spec_from_file_location("_tl", path)
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


@pytest.mark.parametrize("trigger,joins", [("project_task", False), ("human_message", True)])
async def test_link_page_links_join_only_for_people(tmp_path, trigger, joins):
    m = _link_helpers()
    t = NS(urls=set(), tainted=False, trigger=trigger)
    r = await link_tool.run({"url": "https://x.example/p"}, NS(svc=m.FakeSvc(tmp_path, m.HTML), tctx=t))
    assert r.ok and r.data["links"] == ["https://x.example/a?x=1"]  # the model still sees them, wrapped
    assert t.urls == ({"https://x.example/a?x=1"} if joins else set())
