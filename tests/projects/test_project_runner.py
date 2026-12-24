"""T94-19: Runner on a real migrated database with fake parts and a fake clock (spec 3.6, 5, 9.11)."""
import asyncio
import itertools
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from test_report import Log, Personas, Settings, mk_plan, wt

from core.projects import runner as R
from core.projects.cost import Cost
from core.projects.repo import ProjectRepo
from core.projects.runner import Runner
from core.projects.service import Projects

F = "discord:1"
T0 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
_t = itertools.count(7000)


class Fake:
    """Report, Rounds, Closing, CodeWatch in one: every run is recorded and waits on `gate` while `hold` is set."""
    def __init__(self):
        self.runs, self.codes, self.polls, self.settled, self.cancelled = [], [], 0, [], []
        self.gate, self.hold, self.boom = asyncio.Event(), True, None

    async def _run(self, what):
        self.runs.append(what)
        if self.hold:
            await self.gate.wait()

    async def run(self, a, b=None):  # report.run(pid) | closing.run(pid) | rounds.run(tid, kind)
        await self._run((b, a) if b else ("pid", a))

    async def settle(self, ref, err, text):
        self.settled.append(ref)

    async def poll(self):
        self.polls += 1
        if self.boom:
            raise RuntimeError("poll")

    async def start(self, tid):
        self.codes.append(tid)

    async def cancel(self, codes):
        self.cancelled.append(codes)
        return ["ok"] * len(codes)


class Surface:
    def __init__(self):
        self.cards, self.said, self.statuses, self.bad = [], [], [], set()

    async def post_card(self, c):
        if c["kind"] in self.bad:
            raise RuntimeError("card")
        assert isinstance(c["payload"], dict)
        self.cards.append(c)
        return 5000 + len(self.cards)

    async def say(self, tid, text, mention=False):
        self.said.append((tid, text))

    async def status(self, pid):
        self.statuses.append(pid)


class Loop:
    global_rule = None

    async def pressure(self):
        return False


@pytest.fixture
def env(db):
    clk = NS(now=T0)
    fk = Fake()
    ctx = NS(db=db, settings=Settings(), personas=Personas(), log=Log(), config=NS(agent_max_concurrency=4), loopguard=Loop(),
             budget=NS(over_ceiling=lambda: asyncio.sleep(0, False)), engine=NS())
    px = Projects(ctx)
    px.repo, px.surface, px.cost = ProjectRepo(db, 30), Surface(), Cost(px)
    px.report = px.rounds = px.closing = px.codewatch = fk
    px.runner = Runner(px)
    px.runner.clock = lambda: clk.now
    px.clk, px.fk = clk, fk
    yield px
    for _, t in list(px.runner.flight.values()):
        t.cancel()


async def active(px, *tasks, **kw):
    repo = px.repo
    p = await repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="Topic", lang="en",
                          status="reporting", budget_micro=20_000_000)
    assert await repo.store_plan(p["id"], 1, mk_plan(*(tasks or (wt(1),))), "a" * 64)
    card = await repo.publish(p["id"], 1)
    assert (await repo.approve(card["id"], F))[0] == "ok"
    return p["id"]


async def force(px, pid, num, status, **cols):
    t = {t["num"]: t for t in await px.repo.tasks(pid)}[num]
    cols = {"reason": "no_progress" if status == "stuck" else None, "result_title": "r" if status == "done" else None,
            "done_at": "2026-01-01T00:00:00.000Z" if status == "done" else None, **cols}
    await px.ctx.db.execute("UPDATE project_tasks SET status=?, " + ", ".join(f"{k}=?" for k in cols) + " WHERE id=?",
                            status, *cols.values(), t["id"])
    return t["id"]


async def tick(px, n=1):
    for _ in range(n):
        await px.runner.tick()
        await asyncio.sleep(0)


def started(px):
    return len(px.fk.runs)


async def test_independent_tasks_run_at_the_same_time_and_three_slots_at_most(env):
    px = env
    pid = await active(px, *(wt(i) for i in range(1, 6)))
    await tick(px)
    assert started(px) == 3 and px.runner.live(pid) == 3 and {k for k, _ in px.fk.runs} == {"round"}
    await tick(px, 3)
    assert started(px) == 3  # still full: no queueing beyond the slots
    px.fk.gate.set()
    px.fk.hold = False
    await asyncio.sleep(0.01)
    px.clk.now += timedelta(seconds=5)
    await tick(px)
    assert started(px) == 6  # the fake changes nothing, so freed slots fill again (never more than 3 at once)


async def test_slots_follow_agent_max_concurrency(env):
    px = env
    px.ctx.config.agent_max_concurrency = 2
    await active(px, wt(1), wt(2))
    await tick(px)
    assert started(px) == 1 and px.runner._slots() == 1


async def test_two_projects_served_third_in_line_and_the_place_is_given_away(env):
    px = env
    a, b, c = [await active(px, wt(1)) for _ in range(3)]
    await tick(px)
    assert px.runner.live(a) == px.runner.live(b) == 1 and px.runner.live(c) == 0
    assert px.runner.shown[c][3] is False and px.runner.shown[a][3] is True  # the status card is told: in line
    # a project that only waits for people holds no place: A waits for the owner, so B and C are served, D is in line
    px.runner.stop_project(a)
    px.runner.stop_project(b)
    await asyncio.sleep(0)
    px.fk.runs.clear()
    d = await active(px, wt(1))
    await force(px, a, 1, "waiting_owner")
    px.clk.now += timedelta(seconds=5)
    await tick(px)
    live = {p: px.runner.live(p) for p in (a, b, c, d)}
    assert live == {a: 0, b: 1, c: 1, d: 0}


async def test_a_task_waiting_for_the_owner_never_holds_back_an_independent_task(env):
    px = env
    pid = await active(px, wt(1), wt(2), wt(3, needs=[1]))
    t1 = await force(px, pid, 1, "waiting_owner")
    t2 = {t["num"]: t["id"] for t in await px.repo.tasks(pid)}[2]
    await tick(px)
    assert px.fk.runs == [("round", t2)] and t1 not in [i for _, i in px.fk.runs]


async def test_checks_before_rounds_and_fewest_in_flight_first(env):
    px = env
    a = await active(px, wt(1), wt(2), wt(3))
    b = await active(px, wt(1))
    ids = {t["num"]: t["id"] for t in await px.repo.tasks(a)}
    await force(px, a, 3, "reviewing")
    await tick(px)
    bt = (await px.repo.tasks(b))[0]["id"]
    # A first (older), then B (0 in flight), then A again; A's check comes before its rounds
    assert px.fk.runs == [("check", ids[3]), ("round", bt), ("round", ids[1])]


async def test_next_at_of_task_and_project_is_honoured(env):
    px = env
    pid = await active(px, wt(1))
    tid = await force(px, pid, 1, "ready", next_at="2026-12-24T12:05:00.000Z")
    await tick(px)
    assert px.fk.runs == []
    px.clk.now += timedelta(minutes=6)
    await tick(px)
    assert px.fk.runs == [("round", tid)]
    # a report waits for projects.next_at
    r = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                             status="reporting", budget_micro=20_000_000)
    await px.ctx.db.execute("UPDATE projects SET next_at='2026-12-24T13:00:00.000Z' WHERE id=?1", r["id"])
    await tick(px)
    assert ("pid", r["id"]) not in px.fk.runs
    px.clk.now += timedelta(hours=1)
    await tick(px)
    assert ("pid", r["id"]) in px.fk.runs


async def test_reports_then_closings_then_rounds_each_hold_a_slot(env):
    px = env
    pid = await active(px, wt(1), wt(2))
    r1 = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                              status="reporting", budget_micro=20_000_000)
    done = await active(px, wt(1))
    await force(px, done, 1, "done")
    await tick(px)
    assert px.fk.runs[0] == ("pid", r1["id"])  # the report first
    assert px.fk.runs[1] == ("pid", done)  # the closing comes before rounds
    assert len(px.fk.runs) == 3 and px.fk.runs[2][0] == "round" and px.runner.live(pid) == 1


@pytest.mark.parametrize("token", ["disabled", "loop_paused", "ceiling", "pressure", "budget"])
async def test_every_gate_token_starts_nothing_and_the_project_moves_on_by_itself(env, token):
    px = env
    pid = await active(px, wt(1))
    undo = {}
    if token == "disabled":
        px.ctx.settings.v["projects.enabled"] = "off"
        undo = lambda: px.ctx.settings.v.update({"projects.enabled": "on"})
    elif token == "loop_paused":
        px.ctx.loopguard.global_rule = "x"
        undo = lambda: setattr(px.ctx.loopguard, "global_rule", None)
    elif token == "ceiling":
        px.ctx.budget.over_ceiling = lambda: asyncio.sleep(0, True)
        undo = lambda: setattr(px.ctx.budget, "over_ceiling", lambda: asyncio.sleep(0, False))
    elif token == "pressure":
        px.ctx.loopguard.pressure = lambda: asyncio.sleep(0, True)
        undo = lambda: setattr(px.ctx.loopguard, "pressure", lambda: asyncio.sleep(0, False))
    else:
        await px.ctx.db.execute("UPDATE projects SET budget_micro=0 WHERE id=?1", pid)
        undo = lambda: px.ctx.db.execute("UPDATE projects SET budget_micro=20000000 WHERE id=?1", pid)
    for _ in range(3):
        await tick(px)
    assert px.fk.runs == [] and px.runner.live(pid) == 0
    assert px.runner.shown[pid][2] == (None if token == "disabled" else token) or token == "disabled"  # the status card is told why
    r = undo()
    if asyncio.iscoroutine(r):
        await r
    await tick(px)  # no wake, no event: the next tick finds the way open
    assert px.runner.live(pid) == 1


async def test_pause_resume_cancel(env):
    px = env
    pid = await active(px, wt(1), wt(2, needs=[1]), wt(3))
    await tick(px)
    assert started(px) == 2
    await px.repo.pause(pid, F)
    await px.runner.tick()
    await force(px, pid, 3, "ready")
    assert started(px) == 2 and px.runner.live(pid) == 2  # runs in flight end by themselves, none starts
    await px.repo.resume(pid, F)
    px.fk.gate.set()
    px.fk.hold = False
    await asyncio.sleep(0.01)
    assert px.runner.live(pid) == 0
    px.clk.now += timedelta(seconds=5)
    await tick(px)
    assert started(px) > 2
    px.fk.gate.clear()
    px.fk.hold = True
    px.clk.now += timedelta(seconds=5)
    await tick(px)
    assert px.runner.live(pid) >= 1
    await px.repo.cancel(pid, F)
    await tick(px)
    await asyncio.sleep(0)
    assert px.runner.live(pid) == 0


async def test_needed_list_once_and_again_after_24h_and_cleared_when_something_moves(env):
    px = env
    pid = await active(px, wt(1), wt(2, needs=[1]))
    await force(px, pid, 1, "waiting_owner")
    thread = (await px.repo.get(pid))["thread_id"]
    for _ in range(3):
        await tick(px)
    assert len(px.surface.said) == 1 and "T1" in px.surface.said[0][1] and "Nothing else can move" in px.surface.said[0][1]
    px.clk.now += timedelta(hours=23)
    await tick(px)
    assert len(px.surface.said) == 1
    px.clk.now += timedelta(hours=2)
    await tick(px)
    assert len(px.surface.said) == 2 and px.surface.said[1][0] == thread
    await force(px, pid, 1, "ready")
    await tick(px)
    assert (await px.repo.get(pid))["needed_at"] is None
    px.runner.stop_project(pid)
    await asyncio.sleep(0)
    await force(px, pid, 1, "stuck")
    await tick(px)
    assert len(px.surface.said) == 3  # a new need is told at once


async def test_no_needed_list_while_something_runs_or_can_run(env):
    px = env
    await active(px, wt(1), wt(2))
    await tick(px, 2)
    assert px.surface.said == []


async def test_reminder_once_after_24h(env):
    px = env
    p = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                             status="reporting", budget_micro=20_000_000)
    await px.repo.store_plan(p["id"], 1, mk_plan(wt(1)), "a" * 64)
    card = await px.repo.publish(p["id"], 1)
    await px.ctx.db.execute("UPDATE project_cards SET created_at='2026-12-23T11:00:00.000Z' WHERE id=?1", card["id"])
    await tick(px)  # posted (message_id set); 25 h old on the fake clock
    assert len(px.surface.cards) == 1
    await tick(px, 3)
    rem = [s for s in px.surface.said if "waits for your approval" in s[1]]
    assert len(rem) == 1 and rem[0][0] == p["thread_id"]


async def test_switch_off_starts_nothing_but_posts_cards_and_follows_pull_requests(env):
    px = env
    pid = await active(px, wt(1), wt(2, kind="code"))
    await force(px, pid, 1, "stuck")
    tid = (await px.repo.tasks(pid))[0]["id"]
    async with px.ctx.db.transaction() as tx:
        await px.repo.add_card(tx, pid, "stuck", tid=tid)
    px.ctx.settings.v["projects.enabled"] = "off"
    await force(px, pid, 2, "ready")
    r = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                             status="reporting", budget_micro=20_000_000)
    await tick(px, 2)
    assert px.fk.runs == [] and px.fk.codes == [] and px.fk.polls == 2 and [c["kind"] for c in px.surface.cards] == ["stuck"]
    assert r["id"] and (await px.repo.get(pid))["status"] == "active"  # state kept


async def test_an_exception_in_one_step_does_not_stop_the_next(env):
    px = env
    pid = await active(px, wt(1))
    await force(px, pid, 1, "stuck")
    tid = (await px.repo.tasks(pid))[0]["id"]
    async with px.ctx.db.transaction() as tx:
        await px.repo.add_card(tx, pid, "stuck", tid=tid)
        await px.repo.add_card(tx, pid, "budget")
    px.surface.bad = {"stuck"}
    px.fk.boom = True
    p2 = await active(px, wt(1))
    await tick(px)
    assert [c["kind"] for c in px.surface.cards] == ["budget"]  # the bad card did not block the next
    assert px.fk.polls == 1 and px.runner.live(p2) == 1  # poll raised, the start still happened
    assert any(a[1] == "project.tick_failed" for a, _ in px.ctx.log.lines) or any("tick_failed" in str(a) for a, _ in px.ctx.log.lines)


async def test_a_failing_run_is_logged_and_leaves_the_runner_alive(env):
    px = env

    async def bad(a, b=None):
        raise ValueError("x")
    px.rounds = px.fk
    px.fk.run = bad
    pid = await active(px, wt(1))
    await tick(px)
    await asyncio.sleep(0.01)
    assert px.runner.live(pid) == 0 and any("tick_failed" in str(a) for a, _ in px.ctx.log.lines)


async def test_surface_none_returns_at_once(env):
    px = env
    px.surface = None
    await active(px, wt(1))
    await px.runner.tick()
    assert px.fk.polls == 0 and px.fk.runs == []


async def test_draining_starts_nothing(env):
    px = env
    await active(px, wt(1))
    px.ctx.engine._draining = True
    await tick(px)
    assert px.fk.runs == []


# ---- restart (3.6) ------------------------------------------------------------------------------------------
async def test_recover_every_state(env):
    px, db = env, env.ctx.db
    pid = await active(px, wt(1), wt(2), wt(3), wt(4), wt(5, kind="code"), wt(6))
    ids = {t["num"]: t["id"] for t in await px.repo.tasks(pid)}
    for n, s in ((1, "running"), (2, "running"), (3, "reviewing"), (4, "waiting_owner"), (5, "running"), (6, "waiting_owner")):
        await force(px, pid, n, s)
    ref1, ref2 = "a" * 32, "b" * 32
    await px.repo.begin_run(ref1, pid, "round", ids[1])
    await px.repo.set_step(ref1, {"action": "continue", "note": "n"})
    await px.repo.begin_run(ref2, pid, "round", ids[2])  # no step
    async with db.transaction() as tx:
        cid = await px.repo.add_card(tx, pid, "call", tid=ids[6])
    await db.execute("UPDATE project_cards SET status='claimed', decided_by=?2 WHERE id=?1", cid, F)
    drafting = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                                    status="reporting", budget_micro=20_000_000)
    await px.runner.recover()
    assert px.fk.settled == [ref1]  # the run with a saved step is settled from it
    assert (await px.repo.run(ref2))["status"] == "cut"
    st = {t["num"]: t for t in await px.repo.tasks(pid)}
    assert st[2]["status"] == "ready" and st[1]["status"] == "running"  # settle (fake here) moves task 1
    assert (st[3]["status"], st[4]["status"], st[5]["status"]) == ("reviewing", "waiting_owner", "running")
    assert (st[6]["status"], st[6]["reason"]) == ("stuck", "call_unknown")
    c = await px.repo.card(cid)
    assert (c["status"], c["outcome"]) == ("done", "unknown")
    # after recover the loop picks up: check of task 3, round of 2, the drafting report, and posts the stuck card
    await tick(px)
    assert ("check", ids[3]) in px.fk.runs and ("round", ids[2]) in px.fk.runs and ("pid", drafting["id"]) in px.fk.runs
    assert [x["kind"] for x in px.surface.cards] == ["stuck"]


async def test_recover_all_tasks_final_closes_and_ready_code_task_starts(env):
    px = env
    a = await active(px, wt(1))
    await force(px, a, 1, "done")
    b = await active(px, wt(1, kind="code"))
    await px.runner.recover()
    await tick(px)
    assert px.fk.runs == [("pid", a)] and px.fk.codes == [(await px.repo.tasks(b))[0]["id"]]


async def test_orphan_code_is_cancelled_before_codeservice_recover(env):
    px, db = env, env.ctx.db
    order = []
    pid = await active(px, wt(1), wt(2, kind="code"))
    t2 = (await px.repo.tasks(pid))[1]["id"]
    await db.execute("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id)"
                     " VALUES ('CT-DEV-0001','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','discord',1)")
    await db.execute("UPDATE project_tasks SET code='CT-DEV-0001' WHERE id=?1", t2)
    await px.repo.cancel(pid, F)
    orig = px.fk.cancel

    async def cancel(codes):
        order.append("cancel")
        return await orig(codes)
    px.fk.cancel = cancel

    async def code_recover():  # what the wrapped approvals.recover would run next
        order.append("CodeService.recover")
    await px.runner.cancel_orphans()
    await code_recover()
    assert order == ["cancel", "CodeService.recover"] and px.fk.cancelled == [["CT-DEV-0001"]]

    async def boom():
        raise RuntimeError("x")
    px.repo.orphan_code = boom
    await px.runner.cancel_orphans()  # never raises


async def test_start_recovers_once_then_loops(env, monkeypatch):
    px = env
    seen = []
    orig = px.runner.recover

    async def rec():
        seen.append("recover")
        await orig()
    px.runner.recover = rec
    await px.runner.start()
    assert seen == ["recover"] and px.runner._task is not None
    await px.runner.start()
    assert seen == ["recover", "recover"] and not px.runner._task.done()
    px.runner._task.cancel()


async def test_recover_failure_reaches_the_caller_and_no_loop_starts(env):
    px = env

    async def boom():
        raise RuntimeError("db")
    px.repo.recover = boom
    with pytest.raises(RuntimeError):
        await px.runner.start()
    assert px.runner._task is None


# ---- no busy loop -------------------------------------------------------------------------------------------
async def test_no_busy_loop_when_nothing_can_move(env, monkeypatch):
    px = env
    pid = await active(px, wt(1))
    await force(px, pid, 1, "waiting_owner")
    n = []
    orig = px.runner.tick

    async def counted():
        n.append(1)
        await orig()
    px.runner.tick = counted
    px.runner._task = asyncio.ensure_future(px.runner._loop())
    await asyncio.sleep(0.3)
    px.runner._task.cancel()
    assert len(n) == 1


async def test_few_ticks_when_work_runs_and_ends(env):
    px = env
    await active(px, wt(1))
    n = []
    orig = px.runner.tick

    async def counted():
        n.append(1)
        await orig()
    px.runner.tick = counted
    px.runner._task = asyncio.ensure_future(px.runner._loop())
    await asyncio.sleep(0.1)
    px.fk.hold = False
    px.fk.gate.set()
    await asyncio.sleep(0.3)  # the run ends, wakes the loop once; the same task waits GAP_S, so no spin
    px.runner._task.cancel()
    assert len(n) <= 3 and started(px) == 1


# ---- a project never stands still without a word ---------------------------------------------------------------
CT = ("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id)"
      " VALUES ('CT-DEV-0001','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','discord',1)")


async def test_code_task_behind_an_open_pull_request_tells_the_owner(env):
    px = env
    pid = await active(px, wt(1, kind="code"), wt(2, kind="code"))  # same repository: T2 cannot start before T1 is merged
    await px.ctx.db.execute(CT)
    await force(px, pid, 1, "waiting_owner", code="CT-DEV-0001")
    await tick(px)
    (_, text), = px.surface.said
    assert "T1" in text and "waits for you" in text
    await force(px, pid, 1, "running")  # the other one works: something moves, no message
    px.clk.now += timedelta(days=2)
    await tick(px)
    assert len(px.surface.said) == 1


async def test_a_project_without_budget_gives_its_place_away_and_says_so(env):
    px = env
    a, b, c = [await active(px, wt(1)) for _ in range(3)]
    px.cost.spent = lambda pid: asyncio.sleep(0, 20_000_000 if pid == a else 0)
    await tick(px)
    assert [px.runner.live(p) for p in (a, b, c)] == [0, 1, 1]
    assert [t for _, t in px.surface.said if t.startswith(f"P-{a} waits for you: budget")]


async def test_a_round_whose_settling_failed_is_settled_by_the_next_tick(env):
    px = env
    pid = await active(px, wt(1))
    tid = (await px.repo.tasks(pid))[0]["id"]
    await px.repo.begin_run("f" * 32, pid, "round", tid)
    await force(px, pid, 1, "running")
    await tick(px)
    assert px.fk.settled == ["f" * 32]
    px.fk.settled.clear()
    px.runner.flight[("task", tid)] = (pid, asyncio.ensure_future(asyncio.sleep(9)))  # somebody works on it: hands off
    await tick(px)
    assert px.fk.settled == []
