"""Money of projects (spec 2.4, 5.3, 5.4): cost from usage rows, the gate before a run, the 80/100 notices, Add budget."""
from core.projects.lenses import LENSES
from core.projects.repo import NOW, SPENT
from core.projects.render import review_text, usd

# last 50 done tasks of one kind, over all projects (spec 2.4)
_REF = ("FROM project_runs r JOIN usage_events u ON u.ref >= r.ref AND u.ref < r.ref || ';'"
        " AND (u.ref = r.ref OR substr(u.ref, length(r.ref) + 1, 1) = ':')")
_AVG = (f"SELECT count(*) AS n, avg(c) AS cost_micro, avg(s) AS secs FROM (SELECT"
        f" (SELECT coalesce(sum(u.cost_micro_usd), 0) {_REF} WHERE r.task_id = t.id AND r.kind <> 'lens') AS c,"
        " (SELECT coalesce(sum((julianday(r.finished_at) - julianday(r.started_at)) * 86400), 0) FROM project_runs r"
        " WHERE r.task_id = t.id AND r.kind IN ('round','check')) AS s"
        " FROM project_tasks t WHERE t.status = 'done' AND t.kind = ?1"
        " AND EXISTS (SELECT 1 FROM project_runs r WHERE r.task_id = t.id) ORDER BY t.done_at DESC LIMIT 50)")
# mean cost of the last 50 good runs of one lens, over all projects (spec 5)
_LENS = (f"SELECT count(*) AS n, avg(c) AS cost_micro FROM (SELECT (SELECT coalesce(sum(u.cost_micro_usd), 0) {_REF}"
         " WHERE r.ref = x.ref) AS c FROM project_runs x WHERE x.kind = 'lens' AND x.lens = ?1 AND x.status = 'ok'"
         " ORDER BY x.finished_at DESC LIMIT 50)")
MIN_PAST = 3
GATED = ("round", "check", "code")  # reports and the closing are not stopped by the project budget (5.3)


def level(spent: int, budget: int) -> int:
    """0, 80 or 100 by the ratio; integer maths so 80.0 % and 100.0 % are exact."""
    return 100 if spent >= budget else 80 if spent * 10 >= budget * 8 else 0


class Cost:
    def __init__(self, px):
        self.px = px

    async def spent(self, pid) -> int:
        return await self.px.ctx.db.fetchval(SPENT, pid)

    async def estimate(self, tasks: list[dict]) -> tuple[int, int] | None:
        """Micro USD and seconds from past runs; None when a needed kind has fewer than 3 done tasks. Never invented."""
        micro = secs = 0
        for kind in {t["kind"] for t in tasks}:
            r = await self.px.ctx.db.fetchrow(_AVG, kind)
            if r["n"] < MIN_PAST:
                return None
            k = sum(1 for t in tasks if t["kind"] == kind)
            micro, secs = micro + round(r["cost_micro"] * k), secs + round(r["secs"] * k)
        return micro, secs

    async def lens_range(self, n: int) -> tuple[int, int] | None:
        """Micro USD of one review pass over n work tasks: facts + user up to all lenses. None without data, never half invented."""
        avg = {}
        for lens in LENSES:
            r = await self.px.ctx.db.fetchrow(_LENS, lens)
            if not n or r["n"] < MIN_PAST:
                return None
            avg[lens] = r["cost_micro"]
        return round(n * (avg["facts"] + avg["user"])), round(n * sum(avg.values()))

    async def review_text(self, tasks: list[dict], lang: str | None = None) -> str | None:
        """The review cost of a plan: the report line of `lang`, or without it the approval card sentence. None with the switch off."""
        if await self.px.ctx.settings.get("qa.lenses") != "on":
            return None
        return review_text(await self.lens_range(sum(t["kind"] == "work" for t in tasks)), lang)

    async def can_start(self, project: dict | None, kind: str) -> str | None:
        """First reason not to start a run, or None (5.3). A run in progress is never cut by money."""
        px, ctx = self.px, self.px.ctx
        if not await px.enabled():
            return "disabled"
        lg = ctx.loopguard
        if lg is not None and lg.global_rule is not None:
            return "loop_paused"
        if await ctx.budget.over_ceiling():
            return "ceiling"
        if lg is not None and await lg.pressure():
            return "pressure"
        if project is not None and kind in GATED and await self.spent(project["id"]) >= project["budget_micro"]:
            return "budget"
        if project is not None and kind == "code" and await ctx.db.fetchval(  # G2T094-03: its cost is known only when it ends
                "SELECT 1 FROM project_tasks WHERE project_id=?1 AND kind='code' AND status='running' LIMIT 1", project["id"]):
            return "code_busy"
        return None

    async def notices(self, pid) -> None:
        """After a settled run or finished code job: each notice once, claimed in the database before it is sent."""
        p = await self.px.repo.get(pid)
        if not p or p["status"] not in ("active", "paused"):
            return
        spent = await self.spent(pid)
        lv = level(spent, p["budget_micro"])
        if lv == 100:
            async with self.px.ctx.db.transaction() as tx:
                if await tx.fetchval("UPDATE projects SET notice=100 WHERE id=?1 AND notice<100 RETURNING 1", pid):
                    await self.px.repo.add_card(tx, pid, "budget")
                    self.px.wake()
        elif lv == 80 and await self.px.ctx.db.fetchval("UPDATE projects SET notice=80 WHERE id=?1 AND notice<80 RETURNING 1", pid):
            b = usd(p["budget_micro"])
            if self.px.surface and await self.px.surface.say(p["thread_id"], f"P-{pid} used 80% of its budget ({usd(spent)} of {b}). / "
                                                           f"P-{pid} ใช้งบไปแล้ว 80% ({usd(spent)} จาก {b})") is False:
                await self.px.ctx.db.execute("UPDATE projects SET notice=0 WHERE id=?1 AND notice=80", pid)  # not sent: next time

    async def add_budget(self, cid, by, micro: int) -> str:
        """Add 1 to 1000 USD to the project of a `budget` card: ok | bad_usd | old_card | bad_state."""
        if not 1_000_000 <= micro <= 1_000_000_000:
            return "bad_usd"
        repo = self.px.repo
        async with self.px.ctx.db.transaction() as tx:
            c = await tx.fetchrow("SELECT * FROM project_cards WHERE id=?1", cid)
            if not c or c["kind"] != "budget" or c["status"] != "open":
                return "old_card"
            if await tx.fetchval("SELECT 1 FROM projects WHERE id=?1 AND pause_reason IN ('revise','revise_held')", c["project_id"]):
                return "revise_open"  # Approve writes the budget of the new version over it: the added money would be lost
            p = await tx.fetchrow("UPDATE projects SET budget_micro=budget_micro+?2, updated_at=" + NOW +
                                  " WHERE id=?1 AND status IN ('active','paused') RETURNING *", c["project_id"], micro)
            if not p:
                return "bad_state"
            await tx.execute("UPDATE project_cards SET status='done', outcome='added', decided_by=?2, decided_at=" + NOW +
                             " WHERE id=?1", cid, by)
            await repo._audit(tx, p["id"], "set", by, "budget", f"+{micro}")
            lv = level(await tx.fetchval(SPENT, p["id"]), p["budget_micro"])
            await tx.execute("UPDATE projects SET notice=?2 WHERE id=?1", p["id"], lv)
            if lv == 100:
                await repo.add_card(tx, p["id"], "budget")
        self.px.wake()
        return "ok"
