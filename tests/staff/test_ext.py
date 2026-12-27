"""TASK-098: core.staff.ext wires the staff services; one failing step never stops the others."""
import asyncio
import types
from datetime import datetime, timezone

from core.extensions import DISCORD_ONLY, EXTENSIONS, REQUIRED
from core.staff import ext
from core.staff.hire import Hire
from core.staff.ext import Loop
from tests.discord.test_staff_notices import mk as discord_world
from tests.discord_fakes import FakeLog
from tests.staff.test_hire import hired

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


class Leveled(FakeLog):
    def __init__(self):
        super().__init__()
        self.levels = {}

    def write_log(self, system, message, level="INFO", **f):
        self.levels[message] = level
        super().write_log(system, message, level, **f)


def test_extension_order():
    assert EXTENSIONS.index("core.staff.ext") == EXTENSIONS.index("core.projects.ext") + 1
    assert "core.staff.ext" in DISCORD_ONLY and "core.staff.ext" not in REQUIRED
    assert "core.agent_tools.staff" in EXTENSIONS


def mk(**over):
    async def recover():
        pass
    tools = []
    base = dict(hr=None, projects=None, tools=types.SimpleNamespace(register=tools.append), settings=object(), db=object(),
                engine=object(), growth=object(), approvals=types.SimpleNamespace(recover=recover), jobs=None,
                surface="discord", log=FakeLog(), config=types.SimpleNamespace(tasks_retention_days=90), sinks=None)
    base.update(over)
    return types.SimpleNamespace(**base), recover


async def test_hr_can_cut_and_cannot_post_before_discord_is_ready():
    ctx, orig = mk()
    ext.init(ctx)
    assert isinstance(ctx.hr, Hire) and ctx.approvals.recover is not orig
    assert await ctx.hr.can_post() is False


def test_missing_services_leave_no_hr():
    ctx, orig = mk(engine=None)
    ext.init(ctx)
    assert ctx.hr is None and ctx.approvals.recover is orig


async def test_one_failing_step_does_not_stop_the_others_and_a_slow_one_is_not_started_twice(db):
    ctx, ad, repo, rid = await hired(db)
    ctx.log = Leveled()
    ran, gate = [], asyncio.Event()

    async def boom(now):
        raise RuntimeError("secret text")

    async def slow(now):
        ran.append("slow")
        await gate.wait()

    async def ok(now):
        ran.append("ok")
    loop = Loop(ctx, types.SimpleNamespace(tick=boom), types.SimpleNamespace(tick=slow), types.SimpleNamespace(tick=ok))
    for _ in range(2):
        loop.tick(NOW)
        await asyncio.gather(*(t for n, t in loop.running.items() if n != "staffing"))
    assert ran.count("slow") == 1 and ran.count("ok") == 2
    assert ctx.log.events("staff.tick_failed")[0] == {"step": "requests", "error": "RuntimeError"}
    assert ctx.log.levels["staff.tick_failed"] == "ERROR"
    gate.set()
    await asyncio.gather(*loop.running.values())


async def test_the_sweep_takes_over_the_work_of_fired_members(db, monkeypatch):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    got = []

    async def take(c, pid):
        got.append(pid)
        return 0
    monkeypatch.setattr(ext, "takeover", take)
    loop = Loop(ctx, *[types.SimpleNamespace(tick=None)] * 3)
    await loop.takeovers(NOW)
    assert got == []
    await db.execute("UPDATE personas_runtime SET status='fired' WHERE id=?1", f"legal-s{rid}")
    await loop.takeovers(NOW)
    assert got == [f"legal-s{rid}"]


async def test_the_recovery_starts_the_loop_and_the_button_once(db):
    ctx, ad, repo, rid = await hired(db)
    app, _ = discord_world(ctx)
    app.router._h.clear()
    ctx.hr, ctx.jobs, ctx.surface, ctx.sinks = None, None, "discord", types.SimpleNamespace(app=app, null=ctx.sinks.null)

    async def recover():
        pass
    ctx.approvals = types.SimpleNamespace(recover=recover)
    ext.init(ctx)
    before = asyncio.all_tasks()
    await ctx.approvals.recover()
    await ctx.approvals.recover()  # a Discord reconnect
    (task,) = [t for t in asyncio.all_tasks() - before if t.get_coro().__name__ == "run"]
    assert "staff" in app.router._h and await ctx.hr.can_post() is True
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_failed_cut_is_an_error_and_the_member_only_answers(db):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    ctx.log = Leveled()

    async def boom(p):
        raise RuntimeError("x")
    ctx.hr.cut = boom
    p = ctx.personas.get(f"legal-s{rid}")
    cut = await ctx.engine._cut(p)
    assert "calc" in cut.deny and "respond" not in cut.deny and ctx.log.levels["agent.member_cut_failed"] == "ERROR"
