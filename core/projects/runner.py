"""The in-process loop that keeps projects moving (spec 5, 3.6, 9.11). One asyncio task, a non-blocking lock, a tick every
`TICK_S` seconds or when `px.event` is set. A step that raises is logged and the next step still runs."""
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone

from core.projects.closing import DONE
from core.projects.plan import _repo_key
from core.projects.render import GATE, esc_card

TICK_S, MAX_SLOTS, MAX_SERVED, GAP_S = 15, 3, 2, 2
STAFF_TICK_S = 1  # how long a tick waits for the staffing step before it goes on without it
STAFF_HANG_S = 600  # then the step is given up, so that staffing works again without a restart
DAY = timedelta(hours=24)
# TASK-098: a young open staffing step holds its report. The age is here, so a missing or raising staff module can
# delay a report by 10 minutes at most.
HELD = (" AND NOT EXISTS (SELECT 1 FROM staff_steps s WHERE s.project_id=v.project_id AND s.version=v.n"
        " AND s.ended_at IS NULL AND s.started_at>?1)")
STAFF_WAIT = timedelta(seconds=600)
LIVE = ("active", "paused")


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


class Runner:
    def __init__(self, px):
        self.px, self.flight, self.ended, self.shown = px, {}, {}, {}  # flight: key -> (project id, asyncio task)
        self.clock = lambda: datetime.now(timezone.utc)  # aware UTC; tests replace it
        self._lock, self._task = asyncio.Lock(), None
        self.staff_tick = None  # its own flight: a step that hangs costs nothing else
        self.told = set()  # (project, version, why) already said while a report is written
        self.busy, self.broke = set(), set()  # per tick: repositories with a code task under way, projects without budget

    # ---- start, restart (3.6) -------------------------------------------------------------------------------
    async def cancel_orphans(self) -> None:
        """G1T094-10: code jobs of cancelled project tasks, before CodeService.recover. Never raises."""
        px = self.px
        try:
            if codes := await px.repo.orphan_code():
                await px.codewatch.cancel(codes)
        except Exception as e:
            px.log("project.init_failed", "ERROR", step="orphans", error=type(e).__name__)

    async def recover(self) -> None:
        px = self.px
        for ref in await px.repo.recover():  # a failure here must reach the caller: no button handler then
            try:
                await px.rounds.settle(ref, None, "")  # a run with a saved step ends as if it had finished
            except Exception as e:
                px.log("project.tick_failed", "ERROR", step="recover", error=type(e).__name__)

    async def start(self) -> None:
        await self.recover()
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._loop())

    async def _loop(self) -> None:
        px = self.px
        while True:
            px.event.clear()  # a wake during the tick keeps the event set
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                px.log("project.tick_failed", "ERROR", step="tick", error=type(e).__name__)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(px.event.wait(), TICK_S)

    # ---- runs in flight -------------------------------------------------------------------------------------
    def live(self, pid: int) -> int:
        return sum(1 for p, _ in self.flight.values() if p == pid)

    def stop_project(self, pid: int) -> None:
        for p, t in list(self.flight.values()):
            if p == pid:
                t.cancel()  # the run row stays `running` until the next restart's recover

    def _slots(self) -> int:
        return max(1, min(MAX_SLOTS, self.px.ctx.config.agent_max_concurrency - 1))

    def _launch(self, key, pid, coro) -> None:
        self.flight[key] = (pid, asyncio.ensure_future(self._go(key, coro)))

    async def _go(self, key, coro) -> None:
        px = self.px
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:
            px.log("project.tick_failed", "ERROR", step=key[0], error=type(e).__name__)
        finally:
            self.flight.pop(key, None)
            self.ended[key] = self.clock()
            # a run that changed nothing must not spin: the same key waits GAP_S, then this wake lets it try again
            asyncio.get_running_loop().call_later(GAP_S, px.wake)
            px.wake()

    # ---- tick (5.1) -----------------------------------------------------------------------------------------
    async def tick(self) -> None:
        px = self.px
        if px.surface is None or self._lock.locked():
            return
        async with self._lock:
            try:
                for pid in {p for p, _ in self.flight.values()}:
                    if (p := await px.repo.get(pid)) and p["status"] == "cancelled":
                        self.stop_project(pid)
                for key, (_, run) in list(self.flight.items()):  # a new approved version does not call stop_project
                    if key[0] == "lens" and (not (t := await px.repo.task(key[1])) or t["status"] == "cancelled"):
                        run.cancel()
                act = [(p, await px.repo.tasks(p["id"])) for p in await px.ctx.db.fetch(
                    "SELECT * FROM projects WHERE status IN ('active','paused') ORDER BY approved_at, id")]
            except Exception as e:
                px.log("project.tick_failed", "ERROR", step="load", error=type(e).__name__)
                act = []
            for step in (self._limits, self._lost, self._post_cards, self._poll, self._remind, self._needed, self._staffing, self._cut_staff, self._reports, self._close_passes, self._start, self._status):
                try:
                    await step(act)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    px.log("project.tick_failed", "ERROR", step=step.__name__, error=type(e).__name__)

    async def _limits(self, act) -> None:
        self.busy = {_repo_key(t["repo"]) for _, ts in act for t in ts
                     if t["kind"] == "code" and t["code"] and t["status"] in ("running", "waiting_owner")}
        self.broke = {p["id"] for p, _ in act if await self.px.cost.spent(p["id"]) >= p["budget_micro"]}

    async def _lost(self, act) -> None:
        """A round whose settling failed (a database error) leaves its row `running` with nobody working on it: settle it now,
        or the task would stand still until the next restart."""
        for r in await self.px.ctx.db.fetch("SELECT ref, task_id, kind, lens FROM project_runs WHERE status='running'"
                                            " AND kind IN ('round','check','lens')"):
            key = ("lens", r["task_id"], r["lens"]) if r["kind"] == "lens" else ("task", r["task_id"])
            if key not in self.flight:
                try:
                    await self.px.rounds.settle(r["ref"], "exception", "")
                except Exception as e:  # one run that cannot be settled (unreadable switch) must not hold back the rest
                    self.px.log("project.tick_failed", "ERROR", step="lost", error=type(e).__name__)

    async def _staffing(self, act) -> None:
        st = getattr(self.px, "staffing", None)
        if st and (self.staff_tick is None or self.staff_tick.done()):
            self.staff_tick = asyncio.ensure_future(self._staff_tick(st))
            await asyncio.wait({self.staff_tick}, timeout=STAFF_TICK_S)  # does not cancel

    async def _staff_tick(self, st) -> None:
        try:
            async with asyncio.timeout(STAFF_HANG_S):
                await st.tick(self.clock())
        except Exception as e:
            self.px.log("project.tick_failed", "ERROR", step="_staffing", error=type(e).__name__)

    async def _young(self) -> set:
        """Projects whose staffing step may still run something."""
        return {r["project_id"] for r in await self.px.ctx.db.fetch(
            "SELECT project_id FROM staff_steps WHERE started_at>?1", _iso(self.clock() - STAFF_WAIT))}

    async def _cut_staff(self, act) -> None:
        """A staffing run does not outlive its step's 600 s: it would keep a place the report waits for."""
        young = await self._young()
        for key, (pid, run) in list(self.flight.items()):
            if key[0] == "staff" and pid not in young:
                run.cancel()
                del self.flight[key]  # the place is free in this tick

    async def _close_passes(self, act) -> None:
        """4.6: a pass with every verdict set that no lens run is going to close (restart, Accept unchecked)."""
        for _, tasks in act:
            for t in tasks:
                if t["status"] == "reviewing" and t["lens_open"] and all(
                        r["verdict"] for r in await self.px.repo.lens_rows(t["id"], t["lens_pass"])):
                    await self.px.lensflow.close(t["id"])

    async def _poll(self, act) -> None:
        await self.px.codewatch.poll()
        if self.px.toolbuild:
            await self.px.toolbuild.poll()

    def _moves(self, p: dict, tasks: list) -> bool:
        """Something runs or can start without a person. A code task behind another one's open pull request cannot, nor can
        anything new when the budget is used up."""
        return bool(self.live(p["id"])) or any(
            t["status"] == "running" or (p["id"] not in self.broke and (t["status"] == "reviewing" or (
                t["status"] == "ready" and not (t["kind"] == "code" and _repo_key(t["repo"]) in self.busy)))) for t in tasks)

    def _served(self, act) -> list:
        """The first two active projects that have something to run or are running; others are in line (a project that
        only waits for people gives its place away)."""
        return [(p, t) for p, t in act if p["status"] == "active" and self._moves(p, t)][:MAX_SERVED]

    def _due(self, row: dict, now: str, key=None) -> bool:
        if row["next_at"] is not None and row["next_at"] > now:
            return False
        end = self.ended.get(key)
        return key not in self.flight and (end is None or self.clock() - end >= timedelta(seconds=GAP_S))

    async def _post_cards(self, act) -> None:
        px = self.px
        for c in await px.repo.unposted():
            try:
                await px.repo.set_message(c["id"], await px.surface.post_card(c))
            except Exception as e:  # one bad card must not hold back the next
                px.log("project.post_failed", "WARNING", project=c["project_id"], error=type(e).__name__)

    async def _remind(self, act) -> None:
        px, now = self.px, self.clock()
        for c in await px.ctx.db.fetch(
                "SELECT c.id, c.project_id, p.thread_id FROM project_cards c JOIN projects p ON p.id=c.project_id WHERE c.kind='approve'"
                " AND c.status='open' AND c.message_id IS NOT NULL AND c.reminded_at IS NULL AND c.created_at<=?1", _iso(now - DAY)):
            if await px.ctx.db.fetchval("UPDATE project_cards SET reminded_at=?2 WHERE id=?1 AND reminded_at IS NULL RETURNING 1",
                                        c["id"], _iso(now)):  # claimed first: once
                n = c["project_id"]
                if await px.surface.say(c["thread_id"], f"Reminder: the report of P-{n} waits for your approval. / "
                                                        f"เตือน: รายงาน P-{n} รอคุณอนุมัติ", True) is False:
                    await px.ctx.db.execute("UPDATE project_cards SET reminded_at=NULL WHERE id=?1", c["id"])  # not sent: next tick

    async def _needed(self, act) -> None:
        """5.1 step 5: nothing can move and a person must act: say what, once a day."""
        px, now = self.px, self.clock()
        for p, tasks in act:
            if p["status"] != "active":
                continue
            stuck = not self._moves(p, tasks) and any(t["status"] not in ("done", "skipped", "cancelled") for t in tasks)
            if not stuck:
                if p["needed_at"] is not None:
                    await px.ctx.db.execute("UPDATE projects SET needed_at=NULL WHERE id=?1", p["id"])
                continue
            who = ", ".join([*(f"T{t['num']} {esc_card(t['title'], 60)} ({t['status']})" for t in tasks if t["status"] in ("waiting_owner", "stuck")),
                             *(["budget / งบ"] if p["id"] in self.broke else [])])
            if who and await px.ctx.db.fetchval(
                    "UPDATE projects SET needed_at=?2 WHERE id=?1 AND (needed_at IS NULL OR needed_at<=?3) RETURNING 1",
                    p["id"], _iso(now), _iso(now - DAY)):
                if await px.surface.say(p["thread_id"], f"P-{p['id']} waits for you: {who}. Nothing else can move. / "
                                                        f"P-{p['id']} รอคุณอยู่: {who} งานอื่นไปต่อไม่ได้", True) is False:
                    await px.ctx.db.execute("UPDATE projects SET needed_at=NULL WHERE id=?1", p["id"])

    async def _reports(self, act) -> None:
        """T1: no other card or status speaks while a report is written or held back. Each line once per version."""
        px, now = self.px, _iso(self.clock())
        for r in await px.ctx.db.fetch("SELECT p.id, p.thread_id, p.next_at, v.n FROM project_versions v JOIN projects p ON p.id=v.project_id"
                                       " WHERE v.status='drafting' AND p.status IN ('reporting','paused')" + HELD, _iso(self.clock() - STAFF_WAIT)):
            why = await px.cost.can_start(None, "report") or ("retry" if r["next_at"] and r["next_at"] > now else None)
            if (r["id"], r["n"], why) in self.told:
                continue
            self.told.add((r["id"], r["n"], why))
            said = await px.surface.say(r["thread_id"], "Writing the project report. / กำลังเขียนรายงานโปรเจค" if why is None else
                                 "The model service does not answer; the report is tried again. / บริการโมเดลไม่ตอบ กำลังลองเขียนรายงานใหม่"
                                 if why == "retry" else f"The project report waits. / รายงานโปรเจคกำลังรอ: {GATE.get(why, why)}")
            if said is False:
                self.told.discard((r["id"], r["n"], why))

    # ---- pick and start (5.2) -------------------------------------------------------------------------------
    async def _start(self, act) -> None:
        px, db = self.px, self.px.ctx.db
        if getattr(px.ctx.engine, "_draining", False) or not await px.enabled():
            return
        now, free = _iso(self.clock()), self._slots() - len(self.flight)
        st = getattr(px, "staffing", None)  # (0) staffing runs, before the reports
        try:
            young = await self._young()  # a step past 600 s starts nothing, or it would take the report's place
            jobs = [(key, pid, fn, arg) for key, pid, fn, arg, r in (await st.jobs() if st else ())
                    if pid in young and self._due(r, now, key)]
        except Exception as e:  # staffing must never block a report, a check or a round
            px.log("project.tick_failed", "ERROR", step="staffing", error=type(e).__name__)
            jobs = []
        jobs += [(("report", r["id"]), r["id"], px.report.run, r["id"]) for r in await db.fetch(  # (1) reports, oldest version first
            "SELECT p.id, p.next_at FROM project_versions v JOIN projects p ON p.id=v.project_id WHERE v.status='drafting'"
            " AND p.status IN ('reporting','paused')" + HELD + " ORDER BY v.created_at, v.n", _iso(self.clock() - STAFF_WAIT))
            if self._due(r, now, ("report", r["id"]))]
        jobs += [(("closing", r["id"]), r["id"], px.closing.run, r["id"]) for r in await db.fetch(  # (2) closings
            f"SELECT id, next_at FROM projects WHERE status='active' AND {DONE} ORDER BY approved_at, id")
            if self._due(r, now, ("closing", r["id"]))]
        for key, pid, fn, arg in jobs:
            if free <= 0 or await px.cost.can_start(None, key[0]):
                continue
            self._launch(key, pid, fn(arg))
            free -= 1
        served = self._served(act)  # (3) checks and rounds
        q = {}  # per project: lenses, then checks, then rounds; (kind, task id, lens)
        for p, ts in served:
            q[p["id"]] = [("lens", t["id"], r["lens"]) for t in ts if t["status"] == "reviewing" and t["lens_open"]
                          for r in await px.repo.lens_rows(t["id"], t["lens_pass"])
                          if r["verdict"] is None and self._due(r, now, ("lens", t["id"], r["lens"]))]
            q[p["id"]] += [(kind, t["id"], None) for kind, status in (("check", "reviewing"), ("round", "ready")) for t in ts
                           if t["kind"] == "work" and t["status"] == status and not (kind == "check" and t["lens_open"])
                           and self._due(t, now, ("task", t["id"]))]
        while free > 0 and (ps := [p for p, _ in served if q[p["id"]]]):
            p = min(ps, key=lambda x: self.live(x["id"]))  # fewest runs in flight, then approved_at (stable)
            kind, tid, lens = q[p["id"]].pop(0)
            if reason := await px.cost.can_start(p, "check" if lens else kind):  # a lens is a check for the gate
                if reason != "budget":
                    break  # a global gate stops everything; the next tick looks again
                continue
            if lens:
                self._launch(("lens", tid, lens), p["id"], px.lensflow.run(tid, lens))
            else:
                self._launch(("task", tid), p["id"], px.rounds.run(tid, kind))
            free -= 1
        for p, ts in served:  # a code task holds no slot
            for t in ts:
                if t["kind"] == "code" and t["status"] == "ready" and self._due(t, now):
                    await px.codewatch.start(t["id"])

    # ---- status cards (5.1 step 7) --------------------------------------------------------------------------
    async def _status(self, act) -> None:
        px = self.px
        served = {p['id'] for p, _ in self._served(act)}
        for p, tasks in act:
            gate = await px.cost.can_start(p, "round") if p["status"] == "active" else None
            sig = (p["status"], p["pause_reason"], gate, p["id"] in served, await px.cost.spent(p["id"]),
                   tuple((t["num"], t["status"], t["pr_url"], t["next_at"]) for t in tasks))
            if self.shown.get(p["id"]) != sig:
                try:
                    await px.surface.status(p["id"])
                    self.shown[p["id"]] = sig
                except Exception as e:
                    px.log("project.post_failed", "WARNING", project=p["id"], error=type(e).__name__)
