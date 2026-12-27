"""TASK-098 T98-26 (spec 6.7; AS-8): the department head takes over the open work of a removed member."""
import asyncio
import types

import pytest

from core.projects.repo import ProjectRepo
from core.projects.rounds import Rounds
from core.staff.remove import takeover
from core.tasks.repo import Repo as TaskRepo
from tests.staff.test_hire import ADMIN, hired, rows
from tests.staff.test_staffing import world as staffing_world

USER = "discord:123456789012345678"


async def world(db):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    return ctx, f"legal-s{rid}"


async def project(db, *tasks, status="active"):
    """tasks: (maker, checker, status)."""
    await db.execute("INSERT INTO projects (guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro,"
                     " version, approved_at) VALUES (1,2,3,'praw','t','en',?1,10000000,1,'2026-12-27T00:00:00.000Z')", status)
    await db.execute("INSERT INTO project_versions (project_id, n, budget_micro, status, plan, plan_sha256,"
                     " approved_by, approved_at) VALUES (1,1,10000000,'approved','{\"tasks\":[]}',?1,'discord:1',"
                     "'2026-12-27T00:00:00.000Z')", "a" * 64)
    for num, (maker, checker, st) in enumerate(tasks, 1):
        await db.execute("INSERT INTO project_tasks (project_id, version, num, kind, title, what, done_when, maker, checker,"
                         " status, done_at, result_title, result_text) VALUES (1,1,?1,'work','Task','Do the work properly','it is done',?2,?3,?4,"
                         " CASE ?4 WHEN 'done' THEN '2026-12-27T00:00:00.000Z' END, CASE ?4 WHEN 'done' THEN 'Result' END, CASE ?4 WHEN 'done' THEN 'x' END)",
                         num, maker, checker, st)


async def people(db):
    return [(r["maker"], r["checker"], r["status"]) for r in await db.fetch("SELECT * FROM project_tasks ORDER BY num")]


async def test_the_head_takes_the_open_work_and_never_checks_it(db):
    ctx, m = await world(db)
    await project(db, (m, "thara", "ready"), (m, "anan", "waiting"), ("somo", m, "reviewing"), (m, "somo", "done"))
    await ctx.growth.staff.fire(m, "no longer needed", ADMIN)
    assert await takeover(ctx, m) == (3, "thara")
    assert await people(db) == [("thara", "praw", "ready"), ("thara", "anan", "waiting"), ("somo", "praw", "reviewing"),
                                (m, "somo", "done")]
    audit = await db.fetch("SELECT * FROM audit_log WHERE scope='task' AND action='edit' ORDER BY ref, field")
    assert [(a["ref"], a["field"], a["new_value"], a["actor"]) for a in audit] == [
        ("P-1:T1", "checker", "praw", ADMIN.ref), ("P-1:T1", "maker", "thara", ADMIN.ref),
        ("P-1:T2", "maker", "thara", ADMIN.ref), ("P-1:T3", "checker", "praw", ADMIN.ref)]
    assert await takeover(ctx, m) == (0, "thara")  # AS-8 restart: once
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE scope='task' AND action='edit'") == 4


async def test_chat_tasks_and_their_threads_move(db):
    ctx, m = await world(db)
    repo = TaskRepo(db)
    task = await repo.insert_task(guild_id=1, channel_id=2, title="t", description="d", kind="human", by_id="1",
                                  assignee=m, dept="LEG")
    await repo.link_task_thread(task, thread_id=55, embed_message_id=None, kind="human", by_id="1")
    await ctx.growth.staff.fire(m, "x", ADMIN)
    assert await takeover(ctx, m, USER) == (1, "thara")
    assert (await repo.task_by_id(task["id"]))["assignee_agent"] == "thara"
    thread = await repo.by_thread(55)
    assert (thread["owner_agent"], thread["participants"]) == ("thara", ["thara"])
    a = await db.fetchrow("SELECT * FROM audit_log WHERE field='assignee'")
    assert (a["ref"], a["actor"], a["new_value"]) == (task["code"], USER, "thara")


async def test_as8_orphan_without_a_head_the_work_goes_to_praw(db):
    ctx, m = await world(db)
    await project(db, (m, "praw", "ready"))
    await ctx.growth.staff.fire(m, "x", ADMIN)
    await ctx.settings.set("approval.head.leg", "none", "cli:test")
    assert await takeover(ctx, m) == (1, "praw")
    ((maker, checker, _),) = await people(db)
    assert maker == "praw" != checker


async def test_as8_cancel_final_tasks_stay(db):
    ctx, m = await world(db)
    await project(db, (m, "praw", "cancelled"), (m, "praw", "skipped"), status="cancelled")
    await ctx.growth.staff.fire(m, "x", ADMIN)
    assert (await takeover(ctx, m))[0] == 0


async def test_a_persona_that_is_no_member_moves_nothing(db):
    ctx, m = await world(db)
    await project(db, ("somo", "praw", "ready"))
    assert await takeover(ctx, "somo") == (0, "praw") and await people(db) == [("somo", "praw", "ready")]


async def test_a_plan_approved_after_the_removal_is_taken_over_before_a_round(db):
    ctx, m = await world(db)
    await ctx.growth.staff.fire(m, "x", ADMIN)
    await project(db, (m, "praw", "ready"))
    px = types.SimpleNamespace(ctx=ctx, repo=ProjectRepo(db, 30), wake=lambda: None,
                                             log=lambda *a, **k: None, busy=set())
    await Rounds(px).run(1, "round")
    assert await people(db) == [("thara", "praw", "ready")] and await rows(db, "project_runs") == []


def test_members_can_make_and_check(db):
    persona = types.SimpleNamespace(member=True)
    ctx = types.SimpleNamespace(personas=types.SimpleNamespace(get=lambda i: persona if i == "legal-s1" else None),
                                settings=types.SimpleNamespace(is_disabled=lambda i: True))
    r = Rounds(types.SimpleNamespace(ctx=ctx))
    assert r._who({"owner_agent": "praw"}, {"maker": "legal-s1", "checker": "x"}, "round") == "legal-s1"


async def test_members_of_one_department_run_at_the_same_time(db):
    ctx, ad, repo, st, _ = await staffing_world(db, heads=[])
    ctx.config.agent_max_concurrency = 4
    await project(db, ("legal-s1", "thara", "ready"), ("legal-s2", "thara", "ready"))
    gate, running = asyncio.Event(), []

    async def run(tid, kind):
        running.append(tid)
        await gate.wait()
    ctx.projects.rounds = types.SimpleNamespace(run=run)
    ctx.projects.lensflow = None
    r = ctx.projects.runner
    await r.tick()
    await asyncio.sleep(0.05)
    assert sorted(running) == [1, 2] and len(r.flight) == 2
    gate.set()
    await asyncio.gather(*[t for _, t in r.flight.values()])


@pytest.mark.parametrize("off,checker", [((), "somo"), (("somo",), "praw"), (("somo", "praw"), "bass")])
async def test_the_next_checker_when_a_candidate_is_missing(db, off, checker):
    ctx, m = await world(db)
    await project(db, (m, "thara", "reviewing"))  # the new maker is its own checker
    await db.execute("UPDATE projects SET owner_agent='somo'")
    await ctx.settings.set("approval.head.sal", "bass", "cli:test")
    await ctx.settings.set("approval.head.mkt", "somo", "cli:test")
    await ctx.growth.staff.fire(m, "x", ADMIN)
    ctx.settings.is_disabled = lambda i: i in off
    assert await takeover(ctx, m) == (1, "thara")
    assert await people(db) == [("thara", checker, "reviewing")]


async def test_nobody_to_check_ends_persona_unavailable(db):
    ctx, m = await world(db)
    await project(db, (m, "thara", "reviewing"))
    await ctx.growth.staff.fire(m, "x", ADMIN)
    ctx.settings.is_disabled = lambda i: i != "thara"
    assert await takeover(ctx, m) == (1, "thara")
    ((maker, checker, _),) = await people(db)
    assert checker != maker

    async def free(p, kind):
        return None
    px = types.SimpleNamespace(ctx=ctx, repo=ProjectRepo(db, 30), wake=lambda: None, log=lambda *a, **k: None,
                               busy=set(), cost=types.SimpleNamespace(can_start=free))
    await Rounds(px).run(1, "check")
    assert await db.fetchrow("SELECT status, reason FROM project_tasks") == {"status": "stuck", "reason": "persona_unavailable"}


@pytest.mark.parametrize("kind,status,step", [
    ("check", "reviewing", {"action": "accept"}), ("round", "running", {"action": "done", "result": "their work"})])
async def test_a_running_run_of_a_removed_member_settles_nothing(db, kind, status, step):  # G2T098A-03
    ctx, m = await world(db)
    maker, checker = (m, "praw") if kind == "round" else ("somo", m)
    await project(db, (maker, checker, status))
    repo = ProjectRepo(db, 30)
    assert await repo.begin_run("a" * 32, 1, kind, 1) and await repo.set_step("a" * 32, step)
    await ctx.growth.staff.fire(m, "x", ADMIN)
    assert (await takeover(ctx, m))[0] == 1
    px = types.SimpleNamespace(ctx=ctx, repo=repo)
    await Rounds(px).settle("a" * 32, None, "")
    t = await db.fetchrow("SELECT status, result_text FROM project_tasks")
    assert t == {"status": "ready" if kind == "round" else "reviewing", "result_text": None}
    assert (await repo.run("a" * 32))["status"] == "cut"


async def test_a_removal_between_the_run_row_and_the_move_starts_no_run(db):  # G2T098A-09
    ctx, m = await world(db)
    await project(db, (m, "praw", "ready"))
    repo = ProjectRepo(db, 30)
    begin = repo.begin_run

    async def begin_then_remove(*a, **k):
        ok = await begin(*a, **k)
        await ctx.growth.staff.fire(m, "x", ADMIN)
        await takeover(ctx, m)
        return ok

    async def can_start(p, kind):
        return None

    async def request(*a):
        return None

    async def engine_run(req):
        raise AssertionError("the run was cut")

    repo.begin_run = begin_then_remove
    ctx.engine = types.SimpleNamespace(run=engine_run)
    px = types.SimpleNamespace(ctx=ctx, repo=repo, cost=types.SimpleNamespace(can_start=can_start),
                               log=lambda *a, **k: None, wake=lambda: None)
    rounds = Rounds(px)
    rounds._request = request
    await rounds._run(1, "round")
    assert (await people(db))[0][2] == "ready"
    assert [r["status"] for r in await rows(db, "project_runs")] == ["cut"]
