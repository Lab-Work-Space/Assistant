"""TASK-098 (spec 6.8): the monthly list of members without work. It writes notice rows only; nobody is removed."""
from datetime import date

from core.staff.repo import StaffRepo

IDLE_DAYS = 30


async def last_work(db, persona: str, made: str) -> str:
    """The day of the newest run of a member, else the day it was made."""
    return await db.fetchval("SELECT max(day) FROM usage_events WHERE agent_id=?1", persona) or made


async def idle_pass(ctx, today: str) -> int:
    """`today` is YYYY-MM-DD in app_timezone -> rows written. One post a month: a month with a row is done."""
    db, month = ctx.db, today[:7]
    if await db.fetchval("SELECT 1 FROM staff_notices WHERE kind='idle' AND month=?1 LIMIT 1", month):
        return 0
    repo = StaffRepo(db)
    due = [m["persona"] for m in await repo.members()
           if (date.fromisoformat(today) - date.fromisoformat(await last_work(db, m["persona"], m["day"]))).days >= IDLE_DAYS]
    async with db.transaction() as tx:
        for pid in due:
            await repo.add_notice("idle", persona=pid, month=month, tx=tx)
    return len(due)
