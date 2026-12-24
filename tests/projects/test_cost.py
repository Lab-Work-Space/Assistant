"""T94-11: Cost on a real migrated database (spec 2.4, 5.3, 5.4, 9.7)."""
import itertools
from types import SimpleNamespace as NS

import pytest

from core.projects.cost import Cost
from core.projects.render import usd
from core.projects.repo import ProjectRepo
from core.projects.service import Projects

_t = itertools.count(500)
_r = itertools.count(1)


class Settings:
    def __init__(self, on=True):
        self.on = on

    async def get(self, key):
        return "on" if self.on else "off"


class Budget:
    def __init__(self):
        self.over = False

    async def over_ceiling(self):
        return self.over


class Guard:
    def __init__(self):
        self.global_rule, self.hot = None, False

    async def pressure(self):
        return self.hot


class Surface:
    def __init__(self):
        self.said = []

    async def say(self, thread_id, text, mention=False):
        self.said.append((thread_id, text))


@pytest.fixture
def env(db):
    ctx = NS(db=db, settings=Settings(), budget=Budget(), loopguard=Guard(), log=NS(write_log=lambda *a, **k: None))
    px = Projects(ctx)
    px.repo, px.surface = ProjectRepo(db, 30), Surface()
    px.cost = Cost(px)
    return px


async def project(px, budget=10_000_000, status="active"):
    p = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="T", lang="en",
                             status="reporting", budget_micro=budget)
    await px.ctx.db.execute("UPDATE project_versions SET status='approved', plan='{\"tasks\":[]}', plan_sha256=?2,"
                            " approved_by='discord:1', approved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE project_id=?1", p["id"], "a" * 64)
    await px.ctx.db.execute("UPDATE projects SET status=?2, version=1, approved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?1", p["id"], status)
    return p["id"]


async def task(px, pid, num, kind="work", status="done"):
    repo = "r" if kind == "code" else None
    chk = None if kind == "code" else "ton"
    return await px.ctx.db.fetchval(
        "INSERT INTO project_tasks (project_id, version, num, kind, title, what, done_when, maker, checker, repo, status,"
        " result_title, done_at) VALUES (?1,1,?2,?3,'Title','Do the work well','it is done','mali',?4,?5,?6,"
        " CASE WHEN ?6='done' THEN 'r' END, CASE WHEN ?6='done' THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') END) RETURNING id",
        pid, num, kind, chk, repo, status)


async def run(px, pid, ref, kind="report", tid=None, secs=0):
    await px.ctx.db.execute(
        "INSERT INTO project_runs (ref, project_id, task_id, kind, status, started_at, finished_at) VALUES"
        " (?1,?2,?3,?4,'ok','2026-01-01T00:00:00.000Z', strftime('%Y-%m-%dT%H:%M:%fZ', julianday('2026-01-01T00:00:00.000Z') + ?5 / 86400.0))",
        ref, pid, tid, kind, secs)


async def use(px, ref, micro):
    await px.ctx.db.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, cost_micro_usd, ref)"
                            " VALUES ('a','2026-01-01','p','m','chat',?1,?2)", micro, ref)


def rid():
    return f"{next(_r):032x}"


async def test_spent_sums_runs_tools_code_without_double_count(env):
    pid, other = await project(env), await project(env)
    t = await task(env, pid, 1)
    a, b, rp = rid(), rid(), rid()
    await run(env, pid, rp, "report")
    await run(env, pid, a, "round", t)
    await run(env, pid, b, "check", t)
    await run(env, pid, "CT-HQ-1000", "code", t)
    await run(env, other, "CT-HQ-10000", "code", await task(env, other, 1))
    for ref, m in [(rp, 1), (f"{a}:1", 10), (f"{a}:est", 100), (a, 1000), (f"{b}:1", 10_000), ("CT-HQ-1000", 100_000),
                   ("CT-HQ-10000", 1_000_000), (a + "x", 7), (None, 9)]:
        await use(env, ref, m)
    assert await env.cost.spent(pid) == 111_111  # CT-HQ-10000 and a lookalike ref are not ours
    assert await env.cost.spent(other) == 1_000_000
    assert await env.cost.spent(await project(env)) == 0


async def test_cut_run_counts(env):
    pid = await project(env)
    a = rid()
    await env.ctx.db.execute("INSERT INTO project_runs (ref, project_id, kind) VALUES (?1,?2,'report')", a, pid)  # still running
    await use(env, f"{a}:est", 5)
    assert await env.cost.spent(pid) == 5


@pytest.mark.parametrize("spent,budget,notice,posted", [
    (7_999_999, 10_000_000, 0, False), (8_000_000, 10_000_000, 80, True), (9_999_999, 10_000_000, 80, True)])
async def test_notice_80_boundary_once(env, spent, budget, notice, posted):
    pid = await project(env, budget)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, spent)
    await env.cost.notices(pid)
    await env.cost.notices(pid)
    assert (await env.repo.get(pid))["notice"] == notice
    assert len(env.surface.said) == (1 if posted else 0)
    assert not await env.ctx.db.fetch("SELECT 1 FROM project_cards WHERE project_id=?1", pid)
    if posted:
        assert "P-%d used 80%%" % pid in env.surface.said[0][1] and f"({usd(spent)} of $10.00)" in env.surface.said[0][1]


async def test_notice_100_boundary_once_and_after_restart(env):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 9_999_999)
    await env.cost.notices(pid)
    assert (await env.repo.get(pid))["notice"] == 80
    await use(env, ref, 1)
    await env.cost.notices(pid)
    again = Cost(env)  # a new process: the state is in the database
    await again.notices(pid)
    assert (await env.repo.get(pid))["notice"] == 100
    cards = await env.ctx.db.fetch("SELECT kind, status FROM project_cards WHERE project_id=?1", pid)
    assert [(c["kind"], c["status"]) for c in cards] == [("budget", "open")]
    assert len(env.surface.said) == 1  # T4 only once; 100 is a card, not a message


async def test_notices_skip_finished(env):
    pid = await project(env, 10_000_000, "finished")
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 10_000_000)
    await env.cost.notices(pid)
    assert (await env.repo.get(pid))["notice"] == 0


async def test_add_budget(env):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 10_000_000)
    await env.cost.notices(pid)
    cid = (await env.ctx.db.fetchrow("SELECT id FROM project_cards WHERE project_id=?1 AND status='open'", pid))["id"]
    assert await env.cost.add_budget(cid, "discord:1", 999_999) == "bad_usd"
    assert await env.cost.add_budget(cid, "discord:1", 1_000_000_001) == "bad_usd"
    assert await env.cost.add_budget(cid, "discord:1", 1_000_000) == "ok"  # still at 100 %: a new card
    p = await env.repo.get(pid)
    assert (p["budget_micro"], p["notice"]) == (11_000_000, 80)  # 10 of 11 = 90 %
    assert await env.cost.add_budget(cid, "discord:1", 1_000_000) == "old_card"
    assert (await env.repo.get(pid))["budget_micro"] == 11_000_000
    assert await env.cost.add_budget("nope", "discord:1", 1_000_000) == "old_card"
    assert await env.cost.can_start(p, "round") is None


async def test_add_budget_still_100_posts_new_card_and_cancelled_refused(env):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 30_000_000)
    await env.cost.notices(pid)
    cid = (await env.ctx.db.fetchrow("SELECT id FROM project_cards WHERE project_id=?1", pid))["id"]
    assert await env.cost.add_budget(cid, "discord:1", 5_000_000) == "ok"
    assert (await env.repo.get(pid))["notice"] == 100
    rows = await env.ctx.db.fetch("SELECT status FROM project_cards WHERE project_id=?1 ORDER BY status", pid)
    assert [r["status"] for r in rows] == ["done", "open"]
    new = (await env.ctx.db.fetchrow("SELECT id FROM project_cards WHERE project_id=?1 AND status='open'", pid))["id"]
    await env.ctx.db.execute("UPDATE projects SET status='cancelled' WHERE id=?1", pid)
    assert await env.cost.add_budget(new, "discord:1", 5_000_000) == "bad_state"


async def test_gate_each_token_and_order(env):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 10_000_000)  # at 100 %
    p = await env.repo.get(pid)
    g = env.cost.can_start
    assert await g(p, "round") == "budget"
    env.ctx.loopguard.hot = True
    assert await g(p, "round") == "pressure"
    env.ctx.budget.over = True
    assert await g(p, "round") == "ceiling"
    env.ctx.loopguard.global_rule = "spend"
    assert await g(p, "round") == "loop_paused"
    env.ctx.settings.on = False
    assert await g(p, "round") == "disabled"
    env.ctx.settings.on = True
    env.ctx.loopguard.global_rule, env.ctx.budget.over, env.ctx.loopguard.hot = None, False, False
    assert await g(p, "round") == "budget"


@pytest.mark.parametrize("kind,want", [("round", "budget"), ("check", "budget"), ("code", "budget"),
                                       ("report", None), ("closing", None)])
async def test_budget_applies_to_round_check_code_only(env, kind, want):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 10_000_000)
    assert await env.cost.can_start(await env.repo.get(pid), kind) == want


async def test_budget_boundary_exact(env):
    pid = await project(env, 10_000_000)
    ref = rid()
    await run(env, pid, ref)
    await use(env, ref, 9_999_999)
    assert await env.cost.can_start(await env.repo.get(pid), "round") is None
    await use(env, ref, 1)
    assert await env.cost.can_start(await env.repo.get(pid), "round") == "budget"


async def test_gate_without_project(env):
    assert await env.cost.can_start(None, "report") is None
    env.ctx.budget.over = True
    assert await env.cost.can_start(None, "report") == "ceiling"


async def done_tasks(env, kind, n, cost, secs):
    pid = await project(env, 10**9)
    for i in range(n):
        t = await task(env, pid, i + 1, kind)
        ref = rid()
        await run(env, pid, ref, "round", t, secs)
        await use(env, f"{ref}:1", cost)
    return pid


async def test_estimate_none_without_data_and_with_two(env):
    assert await env.cost.estimate([{"kind": "work"}]) is None
    await done_tasks(env, "work", 2, 1000, 60)
    assert await env.cost.estimate([{"kind": "work"}]) is None


async def test_estimate_from_past_and_missing_kind(env):
    await done_tasks(env, "work", 3, 1000, 60)
    assert await env.cost.estimate([{"kind": "work"}, {"kind": "work"}]) == (2000, 120)
    assert await env.cost.estimate([{"kind": "work"}, {"kind": "code"}]) is None  # no invented number for code
    await done_tasks(env, "code", 3, 5000, 600)
    assert await env.cost.estimate([{"kind": "work"}, {"kind": "code"}]) == (6000, 660)
    assert await env.cost.estimate([]) == (0, 0)
