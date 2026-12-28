"""TASK-098 (spec 4.3, 4.11): the request of one lens run. The model and the openable addresses are set here by the host."""
import json
import uuid
from pathlib import Path

from core.agents.untrusted import wrap_untrusted
from core.docs.work import work_hint
from core.interfaces import AgentRequest
from core.projects.lenses import LENSES, choose, task_block
from core.projects.repo import NOW
from core.projects.report import NOT_STARTED, TRANSIENT
from core.projects.rounds import _at, digest, must_fix
from core.projects.service import RETURNS_MAX, ROUNDS_MAX
from core.staff.members import STAFF_MODEL as MODEL  # Q-2
from core.tasks.brainstorm import PROJECT_ROOT
from core.tools_builtin import net

_TOOLS = ("web_search", "calc", "analysis_link", "analysis_pdf")
OPEN_MAX = 20
TRIES_MAX, WAIT_S = 3, (60, 300)  # 4.5


class LensUnavailable(Exception):
    """The try fails without an engine run. reason: praw_unavailable | checklist_missing | search_off."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class LensFlow:
    def __init__(self, px):
        self.px, self.busy, self.closing = px, set(), set()

    async def next_lenses(self, t: dict) -> tuple[str, ...]:
        """4.7: the first pass is the choice rule; later ones are facts, every objector and what the rule picks that never accepted."""
        rows = await self.px.repo.lens_rows(t["id"])
        picked = choose(t["title"], t["what"], t["done_when"], t["result_title"], t["result_text"])
        if not rows:
            return picked
        again = {r["lens"] for r in rows if r["pass"] == t["lens_pass"] and r["verdict"] != "accept"}
        want = {"facts"} | again | (set(picked) - {r["lens"] for r in rows if r["verdict"] == "accept"})
        return tuple(k for k in LENSES if k in want)

    # ---- one run ----------------------------------------------------------------------------------------------
    async def run(self, tid: int, lens: str) -> None:
        if (tid, lens) in self.busy:
            return
        self.busy.add((tid, lens))
        try:
            await self._run(tid, lens)
        except Exception as e:
            self.px.log("project.tick_failed", "ERROR", task=tid, lens=lens, error=type(e).__name__)
        finally:
            self.busy.discard((tid, lens))

    async def _run(self, tid: int, lens: str) -> None:
        px, repo = self.px, self.px.repo
        t = await repo.task(tid)
        p = await repo.get(t["project_id"]) if t else None
        if not (p and p["status"] == "active" and t["version"] == p["version"] and t["status"] == "reviewing" and t["lens_open"]):
            return
        r = next((r for r in await repo.lens_rows(tid, t["lens_pass"]) if r["lens"] == lens), None)
        if not r or r["verdict"] or (r["next_at"] and r["next_at"] > _at(0)) or await px.cost.can_start(p, "check"):
            return  # the gate uses no try
        run_id, req, err = uuid.uuid4().hex, None, None
        try:
            req = await self.request(p, t, lens, run_id)
        except LensUnavailable as e:  # a try that fails without an engine run
            err = e.reason
        if not await repo.begin_run(run_id, p["id"], "lens", tid, lens, t["lens_pass"]):
            return
        if req:
            try:
                res = await px.ctx.engine.run(req)
                err = None if res.ok else res.error or "run_failed"
            except Exception as e:
                err = "exception"
                px.log("project.state", "ERROR", project=p["id"], task=tid, error=type(e).__name__)
        await self.settle(run_id, err)

    async def settle(self, run_id: str, error: str | None) -> None:
        """4.5: the run row ends first (one winner); the lens row changes only while its pass is still the open one."""
        px, repo, db = self.px, self.px.repo, self.px.ctx.db
        r = await repo.run(run_id)
        if not r or r["status"] != "running" or r["kind"] != "lens":
            return
        tid, step = r["task_id"], r["step"]
        status = "ok" if step else "cut" if error in NOT_STARTED else "failed" if error in TRANSIENT else "ok"
        async with db.transaction() as tx:
            if not await repo.end_run(tx, run_id, status):
                return
            row = await tx.fetchrow(
                "SELECT l.tries FROM project_lenses l JOIN project_tasks t ON t.id=l.task_id WHERE l.task_id=?1 AND l.pass=?2"
                " AND l.lens=?3 AND l.verdict IS NULL AND t.status='reviewing' AND t.lens_open=1 AND t.lens_pass=l.pass",
                tid, r["pass"], r["lens"])
            if row:
                tries, verdict, at, findings = row["tries"], None, None, []
                if step:
                    findings = step["findings"]
                    verdict = "return" if any(f["level"] == "must_fix" for f in findings) else "accept"
                elif error not in NOT_STARTED:
                    tries += 1
                    if tries >= TRIES_MAX:
                        verdict = "unchecked"
                    else:
                        at = _at(WAIT_S[tries - 1])
                if step or error not in NOT_STARTED:
                    await tx.execute(f"UPDATE project_lenses SET tries=?4, verdict=?5, next_at=?6, findings=?7, updated_at={NOW}"
                                     " WHERE task_id=?1 AND pass=?2 AND lens=?3", tid, r["pass"], r["lens"], tries, verdict, at,
                                     json.dumps(findings, ensure_ascii=False))
        px.log("project.lens", project=r["project_id"], task=tid, n=r["pass"], lens=r["lens"], status=status)
        await self.close(tid)
        try:
            await px.cost.notices(r["project_id"])
        except Exception as e:
            px.log("project.tick_failed", "ERROR", project=r["project_id"], error=type(e).__name__)
        px.wake()

    # ---- 4.6: close a pass ------------------------------------------------------------------------------------
    async def close(self, tid: int) -> None:
        """No model call, safe to run twice."""
        if tid in self.closing:
            return
        self.closing.add(tid)
        try:
            await self._close(tid)
        finally:
            self.closing.discard(tid)

    async def _close(self, tid: int) -> None:
        px, repo, rounds = self.px, self.px.repo, self.px.rounds
        t = await repo.task(tid)
        p = await repo.get(t["project_id"]) if t else None
        if not (p and p["status"] in ("active", "paused") and t["version"] == p["version"]
                and t["status"] == "reviewing" and t["lens_open"]):
            return
        n = t["lens_pass"]
        verdicts = {r["verdict"] for r in await repo.lens_rows(tid, n)}
        if not verdicts or None in verdicts:  # no rows is not "all accepted"
            return
        # the document goes before the transaction; `accept` and `waived` never change back
        extra = await rounds._document(p, t) if verdicts <= {"accept", "waived"} else None
        search_off = "facts" in {r["lens"] for r in await repo.lens_rows(tid, n) if r["verdict"] == "unchecked"} \
            and await self._search_off()
        async with px.ctx.db.transaction() as tx:
            t = await tx.fetchrow("SELECT * FROM project_tasks WHERE id=?1 AND status='reviewing' AND lens_open=1 AND lens_pass=?2", tid, n)
            if not t:
                return
            rows = await repo.lens_rows(tid, n, tx=tx)
            found, unchecked = must_fix(rows), [r["lens"] for r in rows if r["verdict"] == "unchecked"]
            if any(r["verdict"] is None for r in rows):
                return
            if found:
                c = dict(lens_open=0, feedback=digest(rows), stale=0, fails=0, next_at=None)
                if t["lens_returns"] >= RETURNS_MAX:
                    tag = "stuck" if await rounds._stick(tx, t, ("reviewing",), "lens_open", **c) else None
                elif t["rounds"] >= ROUNDS_MAX:
                    c["lens_returns"] = t["lens_returns"] + 1
                    tag = "stuck" if await rounds._stick(tx, t, ("reviewing",), "round_limit", **c) else None
                else:
                    c["lens_returns"] = t["lens_returns"] + 1
                    tag = "returned" if await repo.move(tx, tid, ("reviewing",), "ready", **c) else None
            elif unchecked:
                tag = "unchecked" if await repo.move(tx, tid, ("reviewing",), "waiting_owner") else None
                if tag:
                    await repo.add_card(tx, p["id"], "unchecked", tid=tid, version=t["version"],
                                        payload={"pass": n, "lenses": unchecked, "search_off": search_off})
            elif extra:
                tag = await rounds._finish(tx, t, extra, lens_open=0, stale=0, fails=0, next_at=None)
            else:
                return
        if not tag:
            return
        px.log("project.lens_closed", project=p["id"], task=tid, n=n, status=tag)
        if tag == "returned":
            num, count = t["num"], sum(len(fs) for _, fs in found)
            en, th = (", ".join(LENSES[k][i] for k, _ in found) for i in (0, 1))
            await rounds._say(p, t, f"T{num}: reviewers found {count} points to fix ({en}); it goes back once with all of them. / "
                                    f"T{num}: ผู้ตรวจพบ {count} จุดที่ต้องแก้ ({th}) ส่งกลับไปแก้พร้อมกันทีเดียว")
        else:
            await rounds._announce(p, t, tag, extra)
        px.wake()

    async def _search_off(self) -> bool:
        ctx = self.px.ctx
        praw = ctx.personas.get("praw")
        return praw is not None and "web_search" not in await self._offered(praw)

    async def _offered(self, praw) -> tuple[str, ...]:
        ctx = self.px.ctx
        offered = {s.name for s in await ctx.tools_builtin.initial(praw, "")} if ctx.tools_builtin else set()
        return tuple(n for n in _TOOLS if n in offered and n not in getattr(praw, "deny", ()))

    async def request(self, p: dict, t: dict, lens: str, run_id: str) -> AgentRequest:
        ctx = self.px.ctx
        if lens not in LENSES:  # it becomes part of a file name
            raise ValueError("lens")
        praw = ctx.personas.get("praw")
        if praw is None or ctx.settings.is_disabled("praw"):
            raise LensUnavailable("praw_unavailable")
        root = Path(ctx.config.prompts_dir)
        root = (root if root.is_absolute() else PROJECT_ROOT / root) / "_system"
        try:
            prompt = (root / "project-lens.md").read_text(encoding="utf-8")
            checklist = (root / f"qa-{lens}.md").read_text(encoding="utf-8").strip()
        except OSError:
            raise LensUnavailable("checklist_missing") from None
        tools = await self._offered(praw)
        if lens == "facts" and "web_search" not in tools:
            raise LensUnavailable("search_off")
        docs = await ctx.docs.readers(praw) if getattr(ctx, "docs", None) else ()
        # checklist first: the title is filled last, so a placeholder inside it stays as written
        system = prompt.replace("{checklist}", checklist).replace("{title}", t["title"])
        system = f"{system}\n\n{hint}" if (hint := work_hint(docs, "project_task")) else system
        block = task_block(t)
        link = f"\nLinks: {t['result_link']}" if t["result_link"] else ""
        text = wrap_untrusted(f"{t['result_title'] or ''}\n{(t['result_text'] or '')[:20000]}{link}", "project")
        if asked := await self.px.repo.asked(t["id"]):
            text += "\n\n" + wrap_untrusted(asked, "project")
        if last := await self._last_findings(t, lens):
            text += "\n\n" + wrap_untrusted(f"Your findings of the last pass; check these first:\n{last}", "project")
        return AgentRequest(
            agent_id="praw", model=MODEL, trigger="project_task", guild_id=p["guild_id"], channel_id=p["thread_id"],
            thread_id=p["thread_id"], human_user_id=None, text=text, origin=ctx.surface, human_actor=None, context=[],
            sink=ctx.sinks.null(), human_context=(), tools_override=(*tools, *docs, "project_findings"),
            open_urls=await self._open_urls(t) if lens == "facts" else (), system_extra=f"{system}\n\n{block}",
            start_tainted=True, max_output_tokens=8192, run_id=run_id, timeout_s=420, last_tool="project_findings")

    async def _last_findings(self, t: dict, lens: str) -> str:
        raw = await self.px.ctx.db.fetchval(
            "SELECT findings FROM project_lenses WHERE task_id=?1 AND lens=?2 AND pass<?3 ORDER BY pass DESC LIMIT 1",
            t["id"], lens, t["lens_pass"])
        return "\n".join(f"- [{f['level']}] {f['place']}: {f['problem']} (checked: {f['how']})" for f in json.loads(raw or "[]"))

    async def _open_urls(self, t: dict) -> tuple[str, ...]:
        """G1T098-01: only what the host recorded in rounds of this task and of the tasks in its needs, newest first."""
        rows = await self.px.ctx.db.fetch(
            "SELECT step FROM project_runs WHERE kind='round' AND step IS NOT NULL AND (task_id=?1 OR task_id IN"
            " (SELECT id FROM project_tasks WHERE project_id=?2 AND version=?3 AND num IN (SELECT value FROM json_each(?4))))"
            " ORDER BY rowid DESC", t["id"], t["project_id"], t["version"], t["deps"])
        out: dict[str, None] = {}
        for r in rows:
            for u in json.loads(r["step"]).get("seen", ()):
                try:
                    out[net.check_url(u)[0]] = None
                except ValueError:
                    pass
        return tuple(out)[:OPEN_MAX]
