"""TASK-098 (spec 4.3, 4.11): the request of one lens run. The model and the openable addresses are set here by the host."""
import json
from pathlib import Path

from core.agents.untrusted import wrap_untrusted
from core.interfaces import AgentRequest
from core.projects.lenses import LENSES
from core.tasks.brainstorm import PROJECT_ROOT
from core.tools_builtin import net

MODEL = "anthropic/claude-sonnet-5-5"  # Q-2
_TOOLS = ("web_search", "calc", "analysis_link", "analysis_pdf")
OPEN_MAX = 20


class LensUnavailable(Exception):
    """The try fails without an engine run. reason: praw_unavailable | checklist_missing | search_off."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class LensFlow:
    def __init__(self, px):
        self.px = px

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
        offered = {s.name for s in await ctx.tools_builtin.initial(praw, "")} if ctx.tools_builtin else set()
        tools = tuple(n for n in _TOOLS if n in offered and n not in getattr(praw, "deny", ()))
        if lens == "facts" and "web_search" not in tools:
            raise LensUnavailable("search_off")
        # checklist first: the title is filled last, so a placeholder inside it stays as written
        system = prompt.replace("{checklist}", checklist).replace("{title}", t["title"])
        block = (f"## Approved task\n{t['title']}\n{t['what']}\nDone when: {t['done_when']}"
                 + (f"\nPlanned outside step ({t['step_kind']}): {t['step_what']}" if t["step_kind"] else ""))
        link = f"\nLinks: {t['result_link']}" if t["result_link"] else ""
        text = wrap_untrusted(f"{t['result_title'] or ''}\n{(t['result_text'] or '')[:20000]}{link}", "project")
        if last := await self._last_findings(t, lens):
            text += "\n\n" + wrap_untrusted(f"Your findings of the last pass; check these first:\n{last}", "project")
        return AgentRequest(
            agent_id="praw", model=MODEL, trigger="project_task", guild_id=p["guild_id"], channel_id=p["thread_id"],
            thread_id=p["thread_id"], human_user_id=None, text=text, origin=ctx.surface, human_actor=None, context=[],
            sink=ctx.sinks.null(), human_context=(), tools_override=(*tools, "project_findings"),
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
