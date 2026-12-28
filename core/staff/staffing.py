"""TASK-098 (spec 3.4, 6.1): after a meeting each head is asked once before the report. The runner starts the runs
(`jobs`) in its shared places; `tick` ends steps and hires stored answers. Logs carry ids and codes only."""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.approvals.depts import HQ_ONLY, code_of
from core.config import PROJECT_ROOT
from core.interfaces import AgentRequest
from core.projects.render import esc_card
from core.projects.report import NOT_STARTED, TRANSIENT
from core.staff.hire import REASONS, end_request
from core.staff.members import can_work
from core.staff.profile import FAILS_MAX, TRIES_MAX, WAIT_S, staff_list
from core.staff.repo import OPEN, StaffRepo
from core.staff.request import stamp

WAIT = timedelta(seconds=600)  # the runner holds the report for the same time
HANG_S = 600  # a tick is given up then, so that staffing works again without a restart
OTHER = ("refused", "failed", "dropped")
ASKING = ("Asking the department heads which skill is missing, at most 10 minutes. The report comes after that. / "
          "กำลังถามหัวหน้าแผนกว่าขาดทักษะใด ไม่เกิน 10 นาที แล้วจะเขียนรายงานต่อ")
TOO_LONG = ("Staffing took over 10 minutes; the report uses the staff there is. / "
            "จัดคนเกิน 10 นาที รายงานจะใช้พนักงานที่มีอยู่")


class Staffing:
    def __init__(self, ctx, profiles, hire):
        self.ctx, self.profiles, self.hire = ctx, profiles, hire
        self.lock, self.flying = asyncio.Lock(), set()
        if ctx.projects is not None:
            ctx.projects.staffing = self  # report.py and runner.py find it here

    @property
    def repo(self) -> StaffRepo:
        return StaffRepo(self.ctx.db)

    async def _say(self, pid: int, text: str) -> None:
        px = self.ctx.projects
        try:
            if px.surface is not None:
                await px.surface.say((await px.repo.get(pid))["thread_id"], text)
        except Exception as e:  # noqa: BLE001
            self.ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="say", error=type(e).__name__)

    # ---- the step opens (report.py, after a new version) ----------------------------------------------------------
    async def _is_head(self, pid: str) -> bool:
        p = self.ctx.personas.get(pid)
        return (p is not None and not p.member and p.dept not in HQ_ONLY and can_work(self.ctx, pid)
                and await self.ctx.settings.head(code_of(p.dept)) == pid)

    async def _heads(self, p: dict) -> list[str]:
        """Q-4: the meeting's participants who head a department now; else the makers of the last plan who do."""
        db = self.ctx.db
        met = await db.fetchval("SELECT participants FROM brainstorm_threads WHERE thread_id=?1", p["thread_id"])
        out = [i for i in dict.fromkeys(met or []) if await self._is_head(i)]
        if not out:
            made = await db.fetch("SELECT maker FROM project_tasks WHERE project_id=?1 AND version=?2 ORDER BY num",
                                  p["id"], p["version"])
            out = [i for i in dict.fromkeys(r["maker"] for r in made) if await self._is_head(i)]
        return out

    async def open(self, pid: int, n: int) -> None:
        """Never raises: a failure means a report without staffing."""
        ctx, px, repo = self.ctx, self.ctx.projects, self.repo
        try:
            if not await px.enabled() or await ctx.settings.get("staff.auto_hire") != "on" or pid in px.report.busy:
                return
            p = await px.repo.get(pid)
            heads = await self._heads(p)
            async with ctx.db.transaction() as tx:
                if not await repo.open_step(pid, n, tx=tx):
                    return
                if not heads:
                    await repo.end_step(pid, n, "no_heads", tx=tx)
                for head in heads:
                    await repo.add_request(tx=tx, origin="project", project_id=pid, version=n, head=head,
                                           dept=ctx.personas.get(head).dept, channel_id=p["thread_id"], status="asking")
            if heads:
                await self._say(pid, ASKING)
        except Exception as e:  # noqa: BLE001
            ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="open", error=type(e).__name__)

    # ---- the runs (runner.py) -------------------------------------------------------------------------------------
    async def _rows(self) -> list[dict]:
        """Open project requests: all first seats in the order of the heads, then the second seats (Q-5)."""
        repo = self.repo
        rows = [r for r in await repo.requests(status=OPEN) if r["origin"] == "project"]
        first = {}
        for r in await repo.requests() if rows else ():
            if r["origin"] == "project" and r["seat"] == 1:
                first[(r["project_id"], r["version"], r["head"])] = r["id"]
        return sorted(rows, key=lambda r: (r["project_id"] or 0, r["version"] or 0, r["seat"],
                                           first.get((r["project_id"], r["version"], r["head"]), 0)))

    async def jobs(self) -> list[tuple]:
        """(flight key, project id, function, request id, row with `next_at`), asks first."""
        open_ = {(s["project_id"], s["version"]) for s in await self.repo.open_steps()}
        rows = [r for r in await self._rows() if (r["project_id"], r["version"]) in open_ and not r["answer"]]
        return [(("staff", r["id"]), r["project_id"], self.ask if r["status"] == "asking" else self.profile, r["id"], r)
                for r in sorted(rows, key=lambda r: r["status"] != "asking")]

    async def _start(self, rid: int, status: str) -> tuple[dict, str] | None:
        """The run row is written first: its usage counts in the project budget."""
        r = await self.repo.request(rid)
        if not r or r["status"] != status or r["answer"] or rid in self.flying:
            return None
        if r["next_at"] and r["next_at"] > stamp(datetime.now(timezone.utc)):
            return None
        run_id = uuid.uuid4().hex
        if not await self.ctx.projects.repo.begin_run(run_id, r["project_id"], "staff"):
            return None
        self.flying.add(rid)
        return r, run_id

    async def _finish(self, rid: int, run_id: str, ok: bool) -> None:
        self.flying.discard(rid)
        async with self.ctx.db.transaction() as tx:
            await self.ctx.projects.repo.end_run(tx, run_id, "ok" if ok else "failed")

    async def ask(self, rid: int) -> None:
        ctx, repo = self.ctx, self.repo
        if not (got := await self._start(rid, "asking")):
            return
        r, run_id = got
        err = "exception"
        try:
            p = await ctx.projects.repo.get(r["project_id"])
            root = Path(ctx.config.prompts_dir)
            prompt = ((root if root.is_absolute() else PROJECT_ROOT / root) / "_system" / "staff-ask.md").read_text(encoding="utf-8")
            await repo.update_request(rid, run_ref=run_id)
            res = await ctx.engine.run(AgentRequest(  # the engine wraps `text` and `context` as untrusted
                agent_id=r["head"], trigger="staff", guild_id=p["guild_id"], channel_id=p["thread_id"],
                thread_id=p["thread_id"], human_user_id=None, origin=ctx.surface, human_actor=None,
                text=f"Topic: {p['topic']}\n\nCurrent staff (id | name | role | department):\n{staff_list(ctx)}",
                context=await ctx.threads.history(p["thread_id"], 50), sink=ctx.sinks.null(), human_context=(),
                tools_override=("staff_need",), last_tool="staff_need", system_extra=prompt, start_tainted=True,
                max_output_tokens=4096, run_id=run_id, timeout_s=420))
            err = None if res.ok else res.error or "run_failed"
        except Exception as e:  # noqa: BLE001
            ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="ask", error=type(e).__name__)
        finally:
            await self._finish(rid, run_id, err is None)
        r2 = await repo.request(rid)
        if not r2 or r2["status"] != "asking" or err in NOT_STARTED:
            return
        if err in TRANSIENT or err == "run_timeout":
            fails = r2["fails"] + 1
            if fails < FAILS_MAX:
                await repo.update_request(rid, fails=fails,
                                          next_at=stamp(datetime.now(timezone.utc) + timedelta(seconds=WAIT_S[fails - 1])))
                return
        elif r2["tries"] + 1 < TRIES_MAX:  # it ended without an accepted answer
            await repo.update_request(rid, tries=r2["tries"] + 1)
            return
        await end_request(ctx, r2, "dropped", "run_failed")

    async def profile(self, rid: int) -> None:
        if not (got := await self._start(rid, "writing")):
            return
        row = None
        try:
            row = await self.profiles.run(rid, got[1])
        finally:
            await self._finish(rid, got[1], bool(row and (row["answer"] or row["status"] != "writing")))
        await self._hire()

    # ---- 3.4: the step ends ---------------------------------------------------------------------------------------
    async def _hire(self) -> None:
        """Stored answers in seat order, so the places go in that order; it waits for an earlier one."""
        waiting = set()
        for r in await self._rows():
            key = (r["project_id"], r["version"])
            if key in waiting:
                continue
            if r["answer"]:
                try:
                    await self.hire.create(r["id"])
                except Exception as e:  # noqa: BLE001  one bad row must not stop the others
                    self.ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="hire", error=type(e).__name__)
            else:
                waiting.add(key)

    async def _over(self, s: dict, now: datetime) -> str | None:
        """Why this open step ends without all its requests, or None."""
        ctx, px = self.ctx, self.ctx.projects
        p = await px.repo.get(s["project_id"])
        v = await px.repo.version(s["project_id"], s["version"])
        if not p or not v or v["status"] != "drafting" or p["status"] == "cancelled":
            return "cancelled"
        if await ctx.settings.get("staff.auto_hire") != "on":
            return "switch_off"
        if s["started_at"] <= stamp(now - WAIT):
            return "timeout"
        why = await px.cost.can_start(None, "staff")
        if (why and why != "pressure") or await px.cost.spent(p["id"]) >= v["budget_micro"]:  # pressure only waits
            return "gate"
        return None

    async def _end(self, s: dict, reason: str) -> None:
        repo, pid, n = self.repo, s["project_id"], s["version"]
        if not await repo.end_step(pid, n, reason):
            return
        await self._sweep()
        rows = await repo.requests(project_id=pid, version=n)
        self.ctx.log.write_log("staff", "staff.step", project=pid, version=n, status=reason)
        if reason == "timeout":
            await self._say(pid, TOO_LONG)
        elif reason != "cancelled" and rows:
            new, covered = (sum(r["status"] == x for r in rows) for x in ("hired", "covered"))
            other = [r for r in rows if r["status"] in OTHER]
            codes = ""
            for r in other:
                head = self.ctx.personas.get(r["head"])
                en, th = REASONS.get(r["code"], REASONS["profile_refused"])
                codes += f"; {esc_card(head.name if head else r['head'], 160)}: {en} / {th}"
            await self._say(pid, f"Staffing is done: {new} new, {covered} already covered, {len(other)} not made"
                                 f"{codes[:1500]}. / จัดคนเสร็จแล้ว: ใหม่ {new} มีคนทำได้อยู่แล้ว {covered} "
                                 f"ไม่ได้สร้าง {len(other)}{codes[:1500]}"[:2000])

    async def _sweep(self) -> None:
        """Rows that nothing will run any more: an ended or vanished step, or a head that was replaced."""
        repo = self.repo
        for r in await self._rows():
            step = await repo.step(r["project_id"], r["version"]) if r["project_id"] else None
            if step and not step["end_reason"]:
                if r["status"] == "asking" and not await self._is_head(r["head"]):
                    await end_request(self.ctx, r, "dropped", "wrong_head")
                continue
            code = step["end_reason"] if step else "cancelled"
            if r["status"] == "asking" or not r["answer"] and r["id"] not in self.flying:  # a profile in flight finishes
                await end_request(self.ctx, r, "dropped", code if code in REASONS else "timeout")

    async def tick(self, now: datetime) -> None:
        """`now` is aware UTC."""
        if self.ctx.projects is None or self.lock.locked():
            return
        async with self.lock, asyncio.timeout(HANG_S):  # both loops call this
            repo = self.repo
            for s in await repo.open_steps():
                if reason := await self._over(s, now):
                    await self._end(s, reason)
            await self._sweep()
            await self._hire()
            busy = {(r["project_id"], r["version"]) for r in await self._rows()}
            for s in await repo.open_steps():
                if (s["project_id"], s["version"]) not in busy:
                    await self._end(s, "complete")
