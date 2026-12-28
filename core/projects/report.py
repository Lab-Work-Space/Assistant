"""Report job (spec 4.1, 4.2, 4.8, 9.9): a closed meeting to a stored plan, a rendered file, a document and an approve card.
Nothing here logs meeting or plan text: ids, states and tokens only."""
import json
import uuid
from datetime import datetime
from pathlib import Path

from core.functions.logs.masking import mask_secrets
from core.interfaces import AgentRequest
from core.projects.render import report_md
from core.staff.members import can_work
from core.tasks.brainstorm import PROJECT_ROOT

WORDS = "The meeting was continued. Use its new conclusions."
NOT_STARTED = frozenset({"loop_paused", "restarting"})
TRANSIENT = frozenset({"provider_timeout", "provider_unavailable", "rate_limited", "auth", "model_not_found", "no_sink",
                       "unknown_agent", "exception"})  # 6.6; every other error is a run that ended without a plan
FAILS_MAX, TRIES_MAX = 8, 3
USD_MICRO = (1_000_000, 1_000_000_000)


# the greatest a member may have: ids 32, name 40, role 100, skill 80, and the separators
MEMBER_LINE = 303


def _staff_line(x) -> str:
    """A member adds its field; its name, role and field are model text, so the line is masked and at most MEMBER_LINE."""
    line = f"{x.id} | {x.name} | {x.role} | {x.dept}"
    return mask_secrets(f"{line} | field: {x.skill}")[:MEMBER_LINE] if getattr(x, "member", False) else line


class Report:
    def __init__(self, px):
        self.px, self.busy = px, set()

    # ---- 4.1: entry from a closed meeting ---------------------------------------------------------------------
    async def meeting_closed(self, row: dict, normal: bool) -> None:
        px, db = self.px, self.px.ctx.db
        if not await px.enabled():
            return
        key = f"{row['id']}@{row.get('closed_at')}"  # one report per close, also for a second call of the hook
        if await db.fetchval("SELECT 1 FROM audit_log WHERE scope='task' AND field='meeting' AND new_value=?1", key):
            return
        p = await px.repo.live_by_thread(row["thread_id"])
        if p is None:
            topic = mask_secrets(row["topic"])[:200]  # stored masked: the Drive folder name and the prompts use it as it is
            p = await px.repo.create(
                guild_id=row["guild_id"], channel_id=row["parent_channel_id"], thread_id=row["thread_id"],
                owner_agent=row["owner_agent"], topic=topic, lang="th" if any("\u0e00" <= c <= "\u0e7f" for c in topic) else "en",
                status="reporting" if normal else "report_failed", budget_micro=await self._default_budget())
            px.log("project.created", project=p["id"], status=p["status"])
            if normal:
                await self._staff(p["id"])
        else:
            words = WORDS if p["status"] in ("active", "paused") else None
            if asked := (await px.repo.open_version(p["id"]) or {}).get("change_request"):  # the founder's open request stays
                words = asked if not words or words in asked else f"{asked[:2000 - len(words) - 1]}\n{words}"  # the column holds 2000
            if not normal or await self._new(p["id"], "agent:praw", words, None, staff=True) != "ok":
                return
        await db.execute("INSERT INTO audit_log (scope, ref, action, field, new_value, actor)"
                         " VALUES ('task', ?1, 'set', 'meeting', ?2, 'agent:praw')", f"P-{p['id']}", key)
        px.wake()

    async def _staff(self, pid) -> None:
        """TASK-098 6.1: a meeting or a new report asks the heads first. Before the wake, so that the runner sees the step."""
        try:
            if (st := getattr(self.px, "staffing", None)) is not None:
                if (v := await self.px.repo.open_version(pid)) and v["status"] == "drafting":
                    await st.open(pid, v["n"])
        except Exception as e:  # a failure means a report without staffing
            self.px.log("project.tick_failed", "ERROR", project=pid, step="staffing", error=type(e).__name__)

    async def _default_budget(self) -> int:
        return int(await self.px.ctx.settings.get("projects.default_budget_usd")) * 1_000_000

    async def _last_n(self, pid) -> int:
        return await self.px.ctx.db.fetchval("SELECT max(n) FROM project_versions WHERE project_id=?1", pid)

    async def _plan_cards(self, pid) -> list[dict]:
        return await self.px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND status='open' AND task_id IS NULL"
                                          " AND kind IN ('approve','report') AND message_id IS NOT NULL", pid)

    async def _close_buttons(self, pid, cards) -> None:
        """Best effort, after the database closed them: take the buttons off the replaced plan cards."""
        px = self.px
        for c in cards:
            try:
                await px.surface.close_card(c)
            except Exception as e:
                px.log("project.post_failed", "WARNING", project=pid, error=type(e).__name__)

    # ---- 4.2: the run -----------------------------------------------------------------------------------------
    async def run(self, pid: int) -> None:
        px = self.px
        if pid in self.busy:
            return
        self.busy.add(pid)
        try:
            p, v = await px.repo.get(pid), await px.repo.open_version(pid)
            if not p or not v or v["status"] != "drafting":
                return
            if v["plan"] is None and not await self._engine(p, v):
                return
            v = await px.repo.version(pid, v["n"])
            if v["status"] != "drafting" or v["plan"] is None:
                return
            if not v["doc_link"]:
                link = await px.docs.save(p, f"P-{pid}-v{v['n']}.md", (await self.file(pid, v["n"]))[1].decode())
                if link:
                    await px.ctx.db.execute("UPDATE project_versions SET doc_link=?3 WHERE project_id=?1 AND n=?2", pid, v["n"], link)
            if await px.repo.publish(pid, v["n"]):
                px.log("project.state", project=pid, version=v["n"], status="waiting")
                px.wake()
        finally:
            self.busy.discard(pid)

    async def _engine(self, p: dict, v: dict) -> bool:
        """One engine run. True when it stored a plan; otherwise the try, or the failed run, is counted here."""
        px, ctx, pid, n = self.px, self.px.ctx, p["id"], v["n"]
        run_id = uuid.uuid4().hex
        if not await px.repo.begin_run(run_id, pid, "report"):
            return False
        err = None
        try:
            res = await ctx.engine.run(await self._request(p, v, run_id))
            err = None if res.ok else (res.error or "run_failed")
        except Exception as e:
            err = "exception"
            px.log("project.state", "ERROR", project=pid, version=n, error=type(e).__name__)
        stored = (await px.repo.version(pid, n))["plan"] is not None
        transient = not stored and (err in TRANSIENT or err == "run_timeout")
        async with ctx.db.transaction() as tx:
            await px.repo.end_run(tx, run_id, "cut" if not stored and err in NOT_STARTED else "failed" if transient else "ok")
        if stored:
            await self._ok(pid)
        elif err in NOT_STARTED:
            pass  # nothing was spent and nothing counts
        elif transient:
            await self._transient(pid, n)
        else:
            await self._ok(pid)
            now = await px.repo.version(pid, n)
            error = now["error"] or "no_plan"  # a refused plan was counted by the tool; only a run without one counts here
            tries = now["tries"] if now["tries"] > v["tries"] else await px.repo.plan_failed_try(pid, n, error)
            if tries >= TRIES_MAX:
                await px.repo.fail_version(pid, n)
                px.log("project.report_failed", "WARNING", project=pid, version=n, error=error[:40])
                px.wake()
        return stored

    async def _ok(self, pid) -> None:
        await self.px.ctx.db.execute("UPDATE projects SET fails=0, next_at=NULL WHERE id=?1", pid)

    async def _transient(self, pid, n) -> None:
        """Provider trouble uses no try (4.2, 6.6); the eighth in a row fails the version."""
        db = self.px.ctx.db
        fails = await db.fetchval(
            "UPDATE projects SET fails=MIN(fails + 1, ?2), next_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','+' ||"
            " MIN(60 * (1 << MIN(fails, 4)), 900) || ' seconds') WHERE id=?1 RETURNING fails", pid, FAILS_MAX)
        if fails >= FAILS_MAX:
            await db.execute("UPDATE project_versions SET error='run_failed' WHERE project_id=?1 AND n=?2 AND status='drafting'", pid, n)
            await self.px.repo.fail_version(pid, n)
            await self._ok(pid)
            self.px.log("project.report_failed", "WARNING", project=pid, version=n, error="run_failed")
            self.px.wake()

    async def _request(self, p: dict, v: dict, run_id: str) -> AgentRequest:
        ctx, repo = self.px.ctx, self.px.repo
        owner = p["owner_agent"] if ctx.personas.get(p["owner_agent"]) and not ctx.settings.is_disabled(p["owner_agent"]) else "praw"
        lines = [f"Topic: {p['topic']}", f"Language: {'Thai' if p['lang'] == 'th' else 'English'}",
                 f"Date: {datetime.now().date().isoformat()}", "Personas (id | name | role | department):",
                 *(_staff_line(x) for x in ctx.personas.all() if can_work(ctx, x.id))]
        if v["n"] > 1 and (prev := await ctx.db.fetchval(
                "SELECT plan FROM project_versions WHERE project_id=?1 AND n<?2 AND plan IS NOT NULL ORDER BY n DESC LIMIT 1", p["id"], v["n"])):
            lines += ["Previous plan:", prev]
        if v["change_request"]:
            lines += ["Change requested by the founder:", v["change_request"]]
        if p["status"] == "paused":  # a revise: finished tasks keep their numbers
            done = [t for t in await repo.tasks(p["id"]) if t["status"] == "done"]
            lines += ["Finished tasks (number, title, link). These numbers are taken; do not repeat them:",
                      *(f"{t['num']}, {t['title']}, {t['result_link'] or '-'}" for t in done)]
        if p["version"] and (now := await repo.tasks(p["id"])):  # what the founder already answered or dropped must reach the new plan
            lines += ["Tasks of the approved plan (number, status, reason) and what the founder said about them:",
                      *(f"{t['num']}, {t['status']}, {t['reason'] or '-'}" + (f"; founder: {' '.join(t['owner_words'].split())[-1500:]}" if t["owner_words"] else "")
                        for t in now)]
        if await self.no_summary(p["thread_id"]):
            lines += ["The closing summary of the meeting is missing. Read the messages and the notes; what they do not settle goes into unknowns."]
        if v["error"]:
            lines += [f"Error of the last try: {v['error']}"]
        root = Path(ctx.config.prompts_dir)
        prompt = ((root if root.is_absolute() else PROJECT_ROOT / root) / "_system" / "project-report.md").read_text(encoding="utf-8")
        return AgentRequest(
            agent_id=owner, trigger="project_report", guild_id=p["guild_id"], channel_id=p["thread_id"], thread_id=p["thread_id"],
            human_user_id=None, text="\n".join(lines), origin=ctx.surface, human_actor=None,
            context=await ctx.threads.history(p["thread_id"], 100), sink=ctx.sinks.null(), tools_override=("project_plan",),
            system_extra=prompt, start_tainted=True, max_output_tokens=32000, run_id=run_id, timeout_s=420)

    async def no_summary(self, thread_id) -> bool:
        """The last meeting in this thread closed without its summary."""
        r = await self.px.ctx.db.fetchrow("SELECT status, (SELECT new_value FROM audit_log WHERE scope='task' AND field='summary' AND ref=b.id"
                                          " ORDER BY id DESC LIMIT 1) AS summary FROM brainstorm_threads b WHERE thread_id=?1", thread_id)
        return bool(r and r["status"] == "closed" and r["summary"] == "missing")

    async def file(self, pid: int, n: int) -> tuple[str, bytes]:
        """The report of version n, rendered from the stored plan now (G1T094-01); the card always carries it."""
        px = self.px
        p, v = await px.repo.get(pid), await px.repo.version(pid, n)
        plan = json.loads(v["plan"])
        md = report_md(p, v, plan, plan.get("carried") or [], await px.cost.estimate(plan["tasks"]), await px.cost.spent(pid),
                       await px.cost.review_text(plan["tasks"], p["lang"]))
        return f"P-{pid}-v{n}.md", md.encode("utf-8")

    # ---- 4.8: owner actions, each returns a token of 10.4 -----------------------------------------------------
    async def _new(self, pid, by, words, budget_micro, cid=None, outcome=None, staff=False) -> str:
        px, repo = self.px, self.px.repo
        if budget_micro is not None and not USD_MICRO[0] <= budget_micro <= USD_MICRO[1]:
            return "bad_usd"
        p = await repo.get(pid)
        if not p:
            return "not_found"
        if budget_micro is None:  # the running budget in a revise, else what the last version asked for
            n = await self._last_n(pid)
            budget_micro = (p if p["status"] in ("active", "paused") or n is None else await repo.version(pid, n))["budget_micro"]
        old = await self._plan_cards(pid)
        v = await repo.new_version(pid, words=words, budget_micro=budget_micro, by=by, card=(cid, outcome) if cid else None)
        if v is None:
            return "old_card" if cid else "bad_state"  # another click won, or the project is final (its cards are closed too)
        if staff:
            await self._staff(pid)
        await self._close_buttons(pid, old)
        px.log("project.version", project=pid, version=v["n"])
        px.wake()
        return "ok"

    async def change(self, cid: str, by: str, words: str, budget_micro: int | None) -> str:
        c = await self.px.repo.card(cid)
        if not c or c["kind"] != "approve" or c["status"] != "open":
            return "old_card"
        return await self._new(c["project_id"], by, (words or "").strip()[:2000] or None, budget_micro, cid, "changes")

    async def make(self, cid: str, by: str) -> str:
        c = await self.px.repo.card(cid)
        if not c or c["kind"] != "report" or c["status"] != "open":
            return "old_card"
        last = await self.px.ctx.db.fetchval("SELECT change_request FROM project_versions WHERE project_id=?1 ORDER BY n DESC LIMIT 1",
                                             c["project_id"])  # the founder's words of the failed version are kept
        return await self._new(c["project_id"], by, last, None, cid, "made", staff=True)

    async def revise(self, pid: int, by: str, words: str, budget_micro: int | None) -> str:
        p = await self.px.repo.get(pid)
        if not p:
            return "not_found"
        if p["status"] not in ("active", "paused"):
            return "bad_state"
        return await self._new(pid, by, (words or "").strip()[:2000] or None, budget_micro, staff=True)

    async def keep(self, pid: int, by: str) -> str:
        old = await self._plan_cards(pid)
        r = await self.px.repo.keep(pid, by)
        if r == "ok":
            await self._close_buttons(pid, old)
        self.px.wake()
        return r
