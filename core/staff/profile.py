"""TASK-098 (spec 6.2): the HR run that writes one working profile. The model is set here by the host.
The caller decides when a run may start (budget, ceiling, loop pause, pressure) and calls Hire.create afterwards."""
import uuid
from pathlib import Path

from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.interfaces import AgentRequest
from core.projects.report import NOT_STARTED, TRANSIENT
from core.projects.rounds import _at
from core.staff.check import REQUEST_FIELDS, check, today
from core.staff.hire import DROPPED, end_request, project_cancelled
from core.staff.members import STAFF_MODEL
from core.staff.repo import StaffRepo

HR = "fahsai"
TRIES_MAX, FAILS_MAX, WAIT_S = 3, 3, (60, 300)


def staff_list(ctx) -> str:
    """`id | name | role | department`, members with their skill. The text is model-made for members: untrusted."""
    return "\n".join(
        mask_secrets(f"{p.id} | {p.name} | {p.role} | {p.dept} | skill: {p.skill}") if p.member
        else f"{p.id} | {p.name} | {p.role} | {p.dept}" for p in ctx.personas.all())


class Profiles:
    def __init__(self, ctx, hire):
        self.ctx, self.hire, self.busy = ctx, hire, set()

    async def run(self, request_id: int, run_id: str | None = None) -> dict | None:
        """One try for a `writing` request -> its row afterwards. `writing` with an `answer`: ready for Hire.create;
        `writing` without: try again at `next_at`. A project caller writes its run row under `run_id` first."""
        repo = StaffRepo(self.ctx.db)
        if request_id not in self.busy:
            self.busy.add(request_id)
            try:
                await self._run(repo, request_id, run_id or uuid.uuid4().hex)
            finally:
                self.busy.discard(request_id)
        return await repo.request(request_id)

    async def _end(self, req: dict, code: str, **kw) -> None:
        status = "dropped" if code in DROPPED else "failed" if code == "run_failed" else "refused"
        await end_request(self.ctx, req, status, code, **kw)

    async def _blocked(self, repo, req: dict) -> str | None:
        """6.2: everything that would stop the hire is looked at before money is spent."""
        ctx = self.ctx
        if await project_cancelled(ctx, req):
            return "cancelled"
        bad, dept, _ = await check(ctx, dept=req["dept"], asker=req["head"], fields={k: req[k] for k in REQUEST_FIELDS})
        if bad:
            return bad.code
        if ctx.personas.get(HR) is None or ctx.settings.is_disabled(HR):
            return "hr_unavailable"
        if code := await repo.cap(dept, today(ctx.config)):
            return code
        return None if await self.hire.can_post() else "notice_blocked"

    async def _run(self, repo, rid: int, run_id: str) -> None:
        ctx = self.ctx
        req = await repo.request(rid)
        if not req or req["status"] != "writing" or req["answer"] or (req["next_at"] and req["next_at"] > _at(0)):
            return
        if code := await self._blocked(repo, req):
            return await self._end(req, code)
        root = Path(ctx.config.prompts_dir)
        try:
            prompt = ((root if root.is_absolute() else PROJECT_ROOT / root) / "_system" / "staff-profile.md").read_text(encoding="utf-8")
        except OSError:
            return await self._end(req, "template_invalid")
        if not await repo.update_request(rid, run_ref=run_id):
            return
        text = (f"Department: {req['dept']}\nSkill: {req['skill']}\nWhy: {req['why']}\nFirst job: {req['first_job']}\n\n"
                f"Current staff (id | name | role | department):\n{staff_list(ctx)}")
        if req["code"]:
            text += f"\n\nYour last profile was refused: {req['code']}"
        try:
            res = await ctx.engine.run(AgentRequest(  # the engine wraps `text` as untrusted
                agent_id=HR, model=STAFF_MODEL, trigger="staff", guild_id=None, channel_id=req["channel_id"],
                thread_id=None, human_user_id=None, text=text, origin=ctx.surface, human_actor=None, context=[],
                sink=ctx.sinks.null(), human_context=(), tools_override=("staff_profile",), system_extra=prompt,
                start_tainted=True, max_output_tokens=8192, run_id=run_id, timeout_s=420, last_tool="staff_profile"))
            error = None if res.ok else res.error or "run_failed"
        except Exception as e:
            error = "exception"
            ctx.log.write_log("staff", "staff.tick_failed", "WARNING", step="profile", error=type(e).__name__)
        await self._settle(repo, req["tries"], rid, error)

    async def _settle(self, repo, tries_before: int, rid: int, error: str | None) -> None:
        req = await repo.request(rid)
        if not req or req["status"] != "writing" or req["answer"] or error in NOT_STARTED:
            return
        if error in TRANSIENT:  # a provider fault uses no try
            fails = req["fails"] + 1
            if fails >= FAILS_MAX:
                return await self._end(req, "run_failed", fails=fails)
            await repo.update_request(rid, fails=fails, next_at=_at(WAIT_S[fails - 1]))
        elif req["tries"] == tries_before:  # it ended without a call; a refused call has used its try already
            tries = req["tries"] + 1
            if tries >= TRIES_MAX:
                return await self._end(req, req["code"] or "profile_refused", told="profile_refused", tries=tries)
            await repo.update_request(rid, tries=tries)
