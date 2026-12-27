"""TASK-098 (spec 6.1): a person asks for staff in chat. The offer rule of `staff_request` and the chat half of the
staff loop. Project modules import nothing from here at module top (profile.py imports them)."""
import asyncio
from datetime import datetime, timedelta

from core.approvals.depts import HQ_ONLY, code_of
from core.staff.hire import end_request
from core.staff.repo import StaffRepo

ASKERS = ("fahsai", "praw")  # may name any department
MAX_AGE = timedelta(hours=24)


async def may_ask(ctx, persona) -> bool:
    """Never a member; a head of its department now, or Fahsai or Praw."""
    if persona.member:
        return False
    if persona.id in ASKERS:
        return True
    return persona.dept not in HQ_ONLY and await ctx.settings.head(code_of(persona.dept)) == persona.id


async def offer(ctx, persona) -> list:
    """The specs for a human-message run, fail closed. The handler checks everything again."""
    try:
        if await ctx.settings.get("staff.auto_hire") != "on" or not await may_ask(ctx, persona):
            return []
        return ctx.tools.for_agent(persona, ("staff_request",))
    except Exception as e:  # noqa: BLE001
        ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="offer", error=type(e).__name__)
        return []


def stamp(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


class Requests:
    def __init__(self, ctx, profiles, hire):
        self.ctx, self.profiles, self.hire, self.lock = ctx, profiles, hire, asyncio.Lock()

    async def _gated(self) -> bool:
        ctx, lg = self.ctx, self.ctx.loopguard
        if getattr(ctx.engine, "_draining", False) or (lg is not None and lg.global_rule is not None):
            return True
        over = getattr(ctx.budget, "over_ceiling", None)
        return bool(over and await over()) or (lg is not None and bool(await lg.pressure()))

    async def _open(self) -> list[dict]:
        return [r for r in await StaffRepo(self.ctx.db).requests(status=("writing",)) if r["origin"] == "chat"]

    async def _create(self, rid: int) -> None:
        try:
            await self.hire.create(rid)
        except Exception as e:  # noqa: BLE001  one bad row must not stop the others
            self.ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="hire", error=type(e).__name__)

    async def tick(self, now: datetime) -> None:
        """Hires stored answers, ends requests older than 24 h, then one profile run. `now` is aware UTC."""
        if self.lock.locked():
            return
        async with self.lock:
            for r in await self._open():
                if r["answer"]:
                    await self._create(r["id"])
            for r in await self._open():
                if r["created_at"] < stamp(now - MAX_AGE):
                    await end_request(self.ctx, r, "dropped", "gate")
            due = next((r for r in await self._open()
                        if not r["answer"] and not (r["next_at"] and r["next_at"] > stamp(now))), None)
            if due is None or await self._gated():
                return
            row = await self.profiles.run(due["id"])
            if row and row["status"] == "writing" and row["answer"]:
                await self._create(row["id"])
