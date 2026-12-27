"""Closing (spec 6.9, 9.9): the result report that ends a project. Costs and links come from the database, never from the model.
Nothing here logs project text: ids, states and counts only."""
import json
import uuid
from datetime import datetime
from pathlib import Path

from core.agents.untrusted import wrap_untrusted
from core.functions.logs.masking import mask_secrets
from core.interfaces import AgentRequest
from core.projects.render import result_md
from core.projects.repo import NOW
from core.projects.report import NOT_STARTED
from core.tasks.brainstorm import PROJECT_ROOT

TRIES = 3
EACH, ALL = 12000, 60000
MISSING = "The result text could not be written. Read the task list above. / เขียนข้อความสรุปผลไม่สำเร็จ ดูรายการงานด้านบน"
# every task of the current version is done or skipped; a project without tasks never closes here
DONE = ("NOT EXISTS (SELECT 1 FROM project_tasks t WHERE t.project_id=projects.id AND t.version=projects.version"
        " AND t.status NOT IN ('done','skipped')) AND EXISTS (SELECT 1 FROM project_tasks t WHERE t.project_id=projects.id"
        " AND t.version=projects.version)")


class Closing:
    def __init__(self, px):
        self.px, self.busy = px, set()

    async def run(self, pid: int) -> None:
        px = self.px
        if pid in self.busy:
            return
        self.busy.add(pid)
        try:
            p = await px.repo.get(pid)
            if not p or p["status"] != "active" or not await px.ctx.db.fetchval(f"SELECT 1 FROM projects WHERE id=?1 AND {DONE}", pid):
                return
            text = None
            if p["fails"] < TRIES:
                text = await self._engine(p)
                if text is None and (await px.repo.get(pid))["fails"] < TRIES:
                    return  # tried again later; after the third failure the host part stands alone
            tasks = await px.repo.tasks(pid)
            md = mask_secrets(result_md(p, tasks, await px.cost.spent(pid), text or MISSING, await self._reviews(pid)))
            name = f"P-{pid} result.md"
            link = await px.docs.save(p, name, md)
            if not await px.ctx.db.fetchval(
                    f"UPDATE projects SET status='finished', result_link=?2, fails=0, next_at=NULL, updated_at={NOW}"
                    f" WHERE id=?1 AND status='active' AND {DONE} RETURNING 1", pid, link):
                return  # another caller won; only the winner posts
            px.log("project.finished", project=pid, doc=bool(link), text=bool(text))
            await self._post(p, name, md, link)
            px.wake()
        finally:
            self.busy.discard(pid)

    async def _reviews(self, pid) -> dict:
        """{task number: {lens: last verdict}} of done tasks. By number, over all versions: a carried task is a new row
        without the lens rows. Not tied to the switch: what was accepted unchecked stays named."""
        out = {}
        for r in await self.px.ctx.db.fetch(
                "SELECT t.num, l.lens, l.verdict FROM project_lenses l JOIN project_tasks t ON t.id=l.task_id"
                " WHERE t.project_id=?1 AND t.status='done' ORDER BY t.version, l.pass", pid):
            out.setdefault(r["num"], {})[r["lens"]] = r["verdict"]
        return out

    async def _post(self, p: dict, name: str, md: str, link: str | None) -> None:
        px, pid = self.px, p["id"]
        words = f"P-{pid} is finished. Result report: {link or name} / P-{pid} เสร็จแล้ว รายงานผล: {link or name}"
        try:
            if link:
                await px.surface.say(p["thread_id"], words)
            else:
                await px.surface.say_file(p["thread_id"], name, md.encode("utf-8"), words)
            await px.surface.status(pid)
        except Exception as e:
            px.log("project.post_failed", "WARNING", project=pid, error=type(e).__name__)

    async def _engine(self, p: dict) -> str | None:
        """One engine run. The text when it wrote some; otherwise the failure is counted here (nothing counts if it never started)."""
        px, ctx, pid = self.px, self.px.ctx, p["id"]
        run_id = uuid.uuid4().hex
        if not await px.repo.begin_run(run_id, pid, "closing"):
            return None
        err, text = None, ""
        try:
            res = await ctx.engine.run(await self._request(p, run_id))
            err, text = (None, (res.text or "").strip()) if res.ok else (res.error or "run_failed", "")
        except Exception as e:
            err = "exception"
            px.log("project.state", "ERROR", project=pid, error=type(e).__name__)
        err = err or (None if text else "no_text")
        async with ctx.db.transaction() as tx:
            await px.repo.end_run(tx, run_id, "ok" if not err else "cut" if err in NOT_STARTED else "failed")
        if err in NOT_STARTED:
            return None
        if err:  # same back-off as the report job (4.2)
            await ctx.db.execute(
                "UPDATE projects SET fails=MIN(fails + 1, 8), next_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','+' ||"
                " MIN(60 * (1 << MIN(fails, 4)), 900) || ' seconds') WHERE id=?1", pid)
            return None
        return text[:20000]

    async def _request(self, p: dict, run_id: str) -> AgentRequest:
        ctx, repo = self.px.ctx, self.px.repo
        owner = p["owner_agent"] if ctx.personas.get(p["owner_agent"]) and not ctx.settings.is_disabled(p["owner_agent"]) else "praw"
        plan = json.loads((await repo.version(p["id"], p["version"]))["plan"])
        body, left = [f"Topic: {p['topic']}", f"Language: {'Thai' if p['lang'] == 'th' else 'English'}",
                      f"Date: {datetime.now().date().isoformat()}", f"What finished means: {plan.get('finished', '')}"], ALL
        for t in await repo.tasks(p["id"]):
            full = (f"T{t['num']} {t['status']}: {t['title']}\nDone when: {t['done_when']}\n"
                    + (f"The founder said: {t['owner_words'][-1000:]}\n" if t["owner_words"] else "")
                    + f"Result: {t['result_text'] or t['result_title'] or t['reason'] or '-'}")
            s = full[:min(EACH, max(left, 0))]
            body.append(s + ("\n[cut]" if len(s) < len(full) else ""))
            left -= len(s)
        root = Path(ctx.config.prompts_dir)
        prompt = ((root if root.is_absolute() else PROJECT_ROOT / root) / "_system" / "project-closing.md").read_text(encoding="utf-8")
        return AgentRequest(
            agent_id=owner, trigger="project_report", guild_id=p["guild_id"], channel_id=p["thread_id"], thread_id=p["thread_id"],
            human_user_id=None, text=wrap_untrusted("\n\n".join(body), "project"), origin=ctx.surface, human_actor=None,
            context=[], sink=ctx.sinks.null(), tools_override=(), system_extra=prompt, start_tainted=True,
            max_output_tokens=8192, run_id=run_id, timeout_s=420)
