"""TASK-098 T98-25 (spec 3.4, 6.1, 6.7; AS-1): each head is asked once before the report. Real engine and database."""
import dataclasses
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from core.agent_tools.project import make_project_tools
from core.projects import plan as P
from core.projects.cost import Cost
from core.projects.docs import Docs
from core.projects.repo import ProjectRepo
from core.projects.report import Report
from core.projects.runner import Runner
from core.projects.service import Projects
from core.staff.profile import Profiles
from core.staff.staffing import Staffing
from tests.staff.test_check import PROFILE, REQ
from tests.staff.test_hire import hired, rows
from tests.staff.test_request import env
from tests.test_agent_engine import C, T, U

NEED = {k: REQ[k] for k in ("skill", "why", "first_job")}
HEADS = ["thara", "somo", "mali"]  # legal, marketing, account
NONE = [C("staff_need", {"needs": []}), U()]
DONE = [T("ok"), U()]


def need(*skills):
    return [C("staff_need", {"needs": [{**NEED, "skill": s} for s in skills]}), U()]


class Surface:
    def __init__(self):
        self.said = []

    async def say(self, tid, text, mention=False):
        self.said.append(text)

    async def close_card(self, card):
        pass

    async def status(self, pid):
        pass


class Threads:
    async def history(self, tid, n):
        return [("Mali", "We need a contract review.")]


def clock(**kw):
    return datetime.now(timezone.utc) + timedelta(**kw)


async def world(db, script=(), heads=HEADS, projects="on"):
    ctx, ad, repo, _ = await env(db, script)
    await ctx.settings.set("projects.enabled", projects, "cli:test")
    for code, who in (("mkt", "somo"), ("fin", "mali")):
        await ctx.settings.set(f"approval.head.{code}", who, "cli:test")
    ctx.threads, ctx.mcp, ctx.surface = Threads(), None, "discord"
    ctx.providers["google"] = ad  # heads run on their own model

    async def under():
        return False
    ctx.budget.over_ceiling = under  # the real budget guard has it
    px = Projects(ctx)
    px.repo, px.surface, px.cost = ProjectRepo(db, 30), Surface(), Cost(px)
    px.docs, px.report, px.runner = Docs(px), Report(px), Runner(px)
    px.codewatch = types.SimpleNamespace(poll=nothing)
    ctx.projects = px
    for s in make_project_tools(ctx):
        ctx.tools.register(s)
    st = Staffing(ctx, Profiles(ctx, ctx.hr), ctx.hr)
    reports = []

    async def report(pid):
        reports.append(pid)
    px.report.run = report
    await db.execute("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent,"
                     " participants, turn_limit, token_budget, initiated_by_kind, initiated_by_id, status)"
                     " VALUES ('brainstorm',1,2,900,'t','praw',?1,50,1000,'human','1','closed')", json.dumps(["praw", "anan", *heads]))
    return ctx, ad, repo, st, reports


async def nothing():
    pass


async def close_meeting(ctx, normal=True, at="2026-12-27T10:00:00.000Z"):
    await ctx.projects.report.meeting_closed({"id": "b1", "guild_id": 1, "parent_channel_id": 2, "thread_id": 900,
                                              "owner_agent": "praw", "topic": "New contracts", "closed_at": at}, normal)
    return await ctx.projects.repo.live_by_thread(900)


async def tick(ctx, **later):
    """One runner tick and its flights."""
    import asyncio
    r = ctx.projects.runner
    r.clock, r.ended = (lambda: clock(**later)), {}
    for _ in range(10):  # one place in this config: tick until nothing new starts
        await r.tick()
        if not r.flight:
            return
        while r.flight:
            await asyncio.gather(*[t for _, t in r.flight.values()])


async def reqs(repo):
    return [(r["head"], r["seat"], r["status"], r["code"]) for r in await repo.requests()]


async def step(repo, pid, n=1):
    s = await repo.step(pid, n)
    return s and (s["end_reason"] or "open")


async def test_each_head_is_asked_once_and_the_report_starts_when_all_ended(db):
    ctx, ad, repo, st, reports = await world(db, [NONE, DONE] * 3)
    p = await close_meeting(ctx)
    assert await reqs(repo) == [(h, 1, "asking", None) for h in HEADS] and await step(repo, p["id"]) == "open"
    said = ctx.projects.surface.said
    assert len(said) == 1 and "Asking the department heads" in said[0]
    await tick(ctx)
    assert {s for *_, s, _ in await reqs(repo)} == {"none"}
    call = ad.calls[0]
    assert [t.name for t in call["tools"]] == ["staff_need"] and "## Staffing question" in call["system"]
    assert "We need a contract review." in str(call["messages"][0].content) and "New contracts" in str(call["messages"][0].content)
    await tick(ctx, seconds=3)
    assert await step(repo, p["id"]) == "complete" and set(reports) == {p["id"]}
    done = next(i for i, s in enumerate(said) if "Staffing is done" in s)
    assert sum("Staffing is done" in s for s in said) == 1
    assert not any("Writing the project report" in s for s in said[:done])
    await tick(ctx, seconds=6)
    assert len(ad.calls) == 6 and len(await rows(db, "staff_requests")) == 3
    assert await db.fetchval("SELECT count(*) FROM project_runs WHERE kind='staff' AND status='ok'") == 3


async def test_a_need_becomes_a_member_and_counts_in_the_budget(db):
    ctx, ad, repo, st, reports = await world(db, [need("Contract review"), DONE, [C("staff_profile", PROFILE), U()], DONE],
                                             heads=["thara"])
    p = await close_meeting(ctx)
    for s in (0, 3, 6):
        await tick(ctx, seconds=s)
    assert await reqs(repo) == [("thara", 1, "hired", None)] and set(reports) == {p["id"]}
    assert await db.fetchval("SELECT count(*) FROM project_runs WHERE kind='staff'") == 2
    assert all(ref for *_, ref in ctx.budget.rec)  # spend is recorded under the run rows


async def test_seats_of_three_heads_run_first_seats_first(db):
    ctx, ad, repo, st, _ = await world(db)
    await close_meeting(ctx)
    for r, skills in zip(await repo.requests(), (("A one", "A two"), ("B one",), ("C one", "C two"))):
        await repo.update_request(r["id"], status="writing", **{**NEED, "skill": skills[0]})
        for seat, s in enumerate(skills[1:], 2):
            await repo.add_request(origin="project", project_id=1, version=1, seat=seat, dept=r["dept"], head=r["head"],
                                   channel_id=900, status="writing", **{**NEED, "skill": s})
    got = [(await repo.request(j[0][1]))["skill"] for j in await st.jobs()]
    assert got == ["A one", "B one", "C one", "A two", "C two"]


async def test_no_heads_ends_at_once_and_a_maker_of_the_last_plan_is_the_fallback(db):
    ctx, ad, repo, st, reports = await world(db, heads=[])
    p = await close_meeting(ctx)
    assert await step(repo, p["id"]) == "no_heads" and not ctx.projects.surface.said
    await tick(ctx)
    assert set(reports) == {p["id"]}


async def test_ask_for_changes_has_no_step_and_a_switch_off_has_none(db):
    ctx, ad, repo, st, reports = await world(db)
    await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    p = await close_meeting(ctx)
    await tick(ctx)
    assert await rows(db, "staff_steps") == [] and set(reports) == {p["id"]}
    assert not any("Asking" in s for s in ctx.projects.surface.said)
    await ctx.settings.set("staff.auto_hire", "on", "cli:test")
    await db.execute("INSERT INTO project_cards (project_id, version, kind, payload, id) VALUES (1,1,'approve','{}',?1)", "c" * 36)
    assert await ctx.projects.report.change("c" * 36, "discord:1", "shorter", None) == "ok"
    assert await rows(db, "staff_steps") == []


async def test_the_report_waits_at_most_600_seconds_also_without_the_staff_module(db):
    ctx, ad, repo, st, reports = await world(db)
    p = await close_meeting(ctx)
    ctx.projects.staffing = None
    await tick(ctx, seconds=30)
    assert not reports and not any("Writing" in s for s in ctx.projects.surface.said)
    await tick(ctx, seconds=601)
    assert set(reports) == {p["id"]}


async def test_a_member_made_after_the_timeout_does_not_change_the_step(db):
    ctx, ad, repo, st, reports = await world(db, heads=["thara"])
    p = await close_meeting(ctx)
    await st.tick(clock(seconds=601))
    assert await step(repo, p["id"]) == "timeout" and await reqs(repo) == [("thara", 1, "dropped", "timeout")]
    assert any("took over 10 minutes" in s for s in ctx.projects.surface.said)


@pytest.mark.parametrize("tries", [[DONE] * 3, [[C("staff_need", {"needs": [NEED] * 4}), U()], DONE] * 3])
async def test_three_runs_without_an_answer_drop_the_request_and_the_report_runs(db, tries):
    ctx, ad, repo, st, reports = await world(db, tries, heads=["thara"])
    p = await close_meeting(ctx)
    for s in (0, 3, 6, 9):
        await tick(ctx, seconds=s)
    assert await reqs(repo) == [("thara", 1, "dropped", "run_failed")] and set(reports) == {p["id"]}


# ---- AS-1 ---------------------------------------------------------------------------------------------------------
async def test_as1_cancel(db):
    ctx, ad, repo, st, reports = await world(db)
    p = await close_meeting(ctx)
    await ctx.projects.repo.cancel(p["id"], "discord:1")
    await tick(ctx)
    assert await step(repo, p["id"]) == "cancelled" and not ad.calls and not reports
    assert {(s, c) for *_, s, c in await reqs(repo)} == {("dropped", "cancelled")}


async def test_as1_restart_keeps_the_start_time_and_does_not_ask_twice(db):
    ctx, ad, repo, st, reports = await world(db, [NONE, DONE], heads=["thara", "somo"])
    p = await close_meeting(ctx)
    await repo.update_request(1, status="none")
    before = (await repo.step(p["id"], 1))["started_at"]
    fresh = Staffing(ctx, Profiles(ctx, ctx.hr), ctx.hr)
    await tick(ctx)
    assert ad.calls and len(ad.calls) == 2 and (await repo.step(p["id"], 1))["started_at"] == before
    await fresh.open(p["id"], 1)
    assert len(await rows(db, "staff_requests")) == 2


@pytest.mark.parametrize("gate", ["ceiling", "budget"])
async def test_as1_gate_ends_the_step_without_an_ask(db, gate):
    ctx, ad, repo, st, reports = await world(db)
    p = await close_meeting(ctx)
    if gate == "ceiling":
        async def over():
            return True
        ctx.budget.over_ceiling = over
    else:
        async def spent(pid):
            return 10 ** 10
        ctx.projects.cost.spent = spent
    await tick(ctx)
    assert await step(repo, p["id"]) == "gate" and not ad.calls
    assert {(s, c) for *_, s, c in await reqs(repo)} == {("dropped", "gate")}


async def test_as1_orphan_a_replaced_head_is_not_asked(db):
    ctx, ad, repo, st, reports = await world(db, [NONE, DONE], heads=["thara", "somo"])
    p = await close_meeting(ctx)
    await ctx.settings.set("approval.head.mkt", "none", "cli:test")
    await tick(ctx)
    assert await reqs(repo) == [("thara", 1, "none", None), ("somo", 1, "dropped", "wrong_head")]


# ---- the planner ---------------------------------------------------------------------------------------------------
async def test_the_planner_sees_a_member_with_its_field_and_off_is_as_before(db):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    pid = f"legal-s{rid}"
    ctx.settings.is_disabled = lambda i: i == pid  # no bot of its own
    ctx.threads = Threads()
    px = Projects(ctx)
    px.repo = ProjectRepo(db, 30)
    p = {"id": 1, "guild_id": 1, "thread_id": 900, "owner_agent": "praw", "topic": "t", "lang": "en",
         "status": "reporting", "version": None}
    text = (await Report(px)._request(p, {"n": 1, "change_request": None, "error": None}, "r")).text
    line = next(x for x in text.splitlines() if x.startswith(f"{pid} |"))
    assert line == f"{pid} | {PROFILE['name']} | {PROFILE['role']} | legal | field: {REQ['skill']}" and len(line) <= 230
    assert "thara | " in text and "| field:" not in text.replace(line, "")


def test_a_member_cannot_make_an_outside_call_and_a_combining_task_passes():
    def t(num, maker, **kw):
        return {"num": num, "kind": "work", "title": f"Task {num}", "what": "Do the work properly",
                "done_when": "it is done", "maker": maker, "checker": "praw", "needs": [], **kw}
    raw = {"about": "x" * 30, "structure": "s", "decisions": "d", "risks": "r", "unknowns": "u", "finished": "finished",
           "sources": "src", "tasks": [t(1, "legal-s1"), t(2, "legal-s2"), t(3, "thara", needs=[1, 2])]}
    who = {"legal-s1", "legal-s2", "thara", "praw"}
    kw = dict(personas=who, owner="praw", carried=set(), own_repos=set(), members=frozenset({"legal-s1", "legal-s2"}))
    assert P.check(raw, **kw)[1] == []
    raw["tasks"][0]["outside"] = {"kind": "call", "what": "Change the record"}
    assert [e.token for e in P.check(raw, **kw)[1]] == ["member_no_call"]


@pytest.mark.parametrize("action,extra", [("propose", {"service": "google", "tool": "x", "args_json": "{}", "why": "w"}),
                                          ("need_tool", {"need": "n", "note": "n"})])
async def test_a_member_cannot_propose_or_ask_for_a_tool(db, action, extra):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"

    async def run(run_id):
        return {"status": "running", "kind": "round"}
    ctx.projects = types.SimpleNamespace(repo=types.SimpleNamespace(run=run))
    spec = next(s for s in make_project_tools(ctx) if s.name == "project_step")
    tctx = types.SimpleNamespace(agent=ctx.personas.get(f"legal-s{rid}"), run_id="r", trigger="project_task")
    assert (await spec.handler(tctx, {"action": action, **extra})).error == "project_step_refused:member_action"


async def test_a_broken_staffing_module_stops_no_other_work(db):
    ctx, ad, repo, st, reports = await world(db)
    p = await close_meeting(ctx)

    async def boom(*a):
        raise RuntimeError("x")
    st.jobs = st.tick = boom
    await tick(ctx, seconds=601)
    assert reports and set(reports) == {p["id"]}
    st.open = boom
    assert await ctx.projects.report.revise(p["id"], "discord:1", "w", None) in ("ok", "bad_state")
    ctx.projects.repo.open_version = boom
    await ctx.projects.report._staff(p["id"])  # never raises


async def test_usage_of_a_staff_run_counts_in_the_project_budget(db):
    ctx, ad, repo, st, _ = await world(db)
    p = await close_meeting(ctx)
    assert await ctx.projects.repo.begin_run("a" * 32, p["id"], "staff")
    await db.execute("INSERT INTO usage_events (day, agent_id, provider, model, purpose, input_tokens, output_tokens,"
                     " cost_micro_usd, ref) VALUES ('2026-12-27','thara','x','y','chat',1,1,7000,?1)", "a" * 32)
    assert await ctx.projects.cost.spent(p["id"]) == 7000


async def test_the_step_line_shows_a_head_name_as_text(db):  # G2T098A-02: S13
    ctx, ad, repo, st, _ = await world(db, heads=["thara"])
    await close_meeting(ctx)
    await repo.update_request(1, status="refused", code="dept_full", **NEED)
    ctx.personas._by_id["thara"] = dataclasses.replace(ctx.personas.get("thara"), name="[x](http://a.example) ||s||")
    await st.tick(clock())
    line = next(s for s in ctx.projects.surface.said if "Staffing is done" in s)
    assert "\\[x\\]" in line and "[x]" not in line and "||s||" not in line and "a.example" in line


async def test_a_real_ask_run_that_hangs_is_cut_at_600_seconds_and_its_row_ends(db):  # D2, one place
    import asyncio
    ctx, ad, repo, st, reports = await world(db, heads=["thara"])
    p = await close_meeting(ctx)

    async def hang(req):
        await asyncio.Event().wait()
    ctx.engine.run = hang
    r = ctx.projects.runner
    r.clock = lambda: clock(seconds=30)
    await r.tick()
    assert r.flight and not reports
    r.clock = lambda: clock(seconds=601)
    await r.tick()
    await asyncio.sleep(0.2)
    assert set(reports) == {p["id"]} and not st.flying
    assert await db.fetchval("SELECT count(*) FROM project_runs WHERE status='running'") == 0
    assert await reqs(repo) == [("thara", 1, "dropped", "timeout")]


async def test_a_profile_run_that_hangs_is_cut_at_600_seconds_and_its_row_ends(db):  # D2
    import asyncio
    ctx, ad, repo, st, reports = await world(db, heads=["thara"])
    p = await close_meeting(ctx)
    await repo.update_request(1, status="writing", **NEED)

    async def hang(req):
        await asyncio.Event().wait()
    ctx.engine.run = hang
    r = ctx.projects.runner
    r.clock = lambda: clock(seconds=30)
    await r.tick()
    await asyncio.sleep(0.05)
    assert r.flight and not reports
    r.clock = lambda: clock(seconds=601)
    await r.tick()
    await asyncio.sleep(0.2)
    await r.tick()
    await asyncio.sleep(0.2)
    assert set(reports) == {p["id"]} and not st.flying
    assert await db.fetchval("SELECT count(*) FROM project_runs WHERE status='running'") == 0
    assert [x[2] for x in await reqs(repo)] == ["dropped"]
