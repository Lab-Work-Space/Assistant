"""Extension entry (TASK-098): builds ctx.hr, and on Discord the Remove button and the staff loop. Fails soft (not REQUIRED)."""
import asyncio
from datetime import datetime, timezone

from core.staff.check import today
from core.staff.hire import Hire
from core.staff.idle import idle_pass
from core.staff.profile import Profiles
from core.staff.remove import takeover
from core.staff.repo import StaffRepo
from core.staff.request import Requests
from core.staff.staffing import Staffing

TICK_S = 15


class Loop:
    """One flight per step: a model run of one step never holds back the notices of another."""

    def __init__(self, ctx, requests, staffing, notices):
        self.ctx, self.running, self._looked = ctx, {}, None
        self.steps = (("requests", requests.tick), ("staffing", staffing.tick), ("notices", notices.tick),
                      ("idle", self.idle), ("takeover", self.takeovers))

    async def idle(self, now: datetime) -> None:
        day = today(self.ctx.config, now)
        if day != self._looked:  # once a day
            await idle_pass(self.ctx, day)
            self._looked = day

    async def takeovers(self, now: datetime) -> None:
        """6.7: a removal by /fire, or a crash after a removal."""
        for r in await self.ctx.db.fetch("SELECT m.persona FROM staff_members m JOIN personas_runtime r ON r.id = m.persona "
                                         "WHERE r.status = 'fired'"):
            await takeover(self.ctx, r["persona"])

    async def _step(self, name: str, fn, now: datetime) -> None:
        try:
            await fn(now)
        except Exception as e:  # noqa: BLE001
            self.ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step=name, error=type(e).__name__)

    def tick(self, now: datetime) -> None:
        for name, fn in self.steps:
            if name not in self.running or self.running[name].done():
                self.running[name] = asyncio.ensure_future(self._step(name, fn, now))

    async def run(self) -> None:
        while True:
            self.tick(datetime.now(timezone.utc))
            await asyncio.sleep(TICK_S)


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:  # noqa: BLE001
        ctx.hr = None  # members then only answer (G1T098-07)
        if ctx.log is not None:
            ctx.log.write_log("staff", "staff.init_failed", "ERROR", step="init", error=type(e).__name__)


def _init(ctx) -> None:
    if ctx.hr is not None or any(getattr(ctx, n) is None for n in ("tools", "settings", "db", "engine", "growth", "approvals")):
        return  # second init: hooks already installed
    async def can_post() -> bool:
        app = getattr(ctx.sinks, "app", None)  # no bot (yet): fail closed
        if app is None:
            return False
        from core.discord.staff_notices import Notices
        return await Notices(app).can_post()

    hire = Hire(ctx, can_post)
    profiles = Profiles(ctx, hire)
    requests, staffing = Requests(ctx, profiles, hire), Staffing(ctx, profiles, hire)
    if ctx.jobs is not None and hasattr(ctx.jobs, "add_sweep"):
        ctx.jobs.add_sweep(lambda: StaffRepo(ctx.db).purge(ctx.config.tasks_retention_days))  # spec 2.4
    ctx.hr = hire
    if ctx.surface != "discord":
        return
    orig, live = ctx.approvals.recover, {}

    async def recover():
        await orig()
        if live:  # a Discord reconnect runs this again
            return
        try:
            from core.discord.staff_notices import Notices
            notices = Notices(ctx.sinks.app)
            loop = Loop(ctx, requests, staffing, notices)
            live["task"] = asyncio.ensure_future(loop.run())
            notices.register()  # after the recovery, as the project buttons (F-48)
        except Exception as e:  # noqa: BLE001
            ctx.log.write_log("staff", "staff.init_failed", "ERROR", step="recover", error=type(e).__name__)

    ctx.approvals.recover = recover
