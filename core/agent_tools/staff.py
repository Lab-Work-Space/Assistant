"""TASK-098 (spec 6.1 to 6.3): the hand-in tool of the HR profile run. The host checks; the tool hires nobody.
A refused word is model text: it goes in `content`, never in `error`, which is logged (G1T098-09)."""
import json

from core.approvals.depts import HQ_ONLY
from core.interfaces import ToolResult, ToolSpec
from core.staff.check import HAND_IN_FIELDS, LIMITS, REQUEST_FIELDS, Refusal, check, render_profile
from core.staff.hire import DROPPED, end_request, project_cancelled
from core.staff.members import can_work
from core.staff.repo import StaffRepo

_T = {"type": "string", "maxLength": 8000}
_PROFILE = {"type": "object", "additionalProperties": False,
            "properties": {"covered_by": {"type": "string", "maxLength": 32}, **{k: _T for k in HAND_IN_FIELDS}}}
# refusals HR can fix: they use a try. Any other code ends the request.
_FIXABLE = frozenset({"field_length", "hidden_character", "secret", "personal_data", "link_or_mention",
                      "forbidden_text", "name_invalid", "name_taken", "unknown_persona"})
TRIES_MAX = 3


def _no(error: str, content: str = "") -> ToolResult:
    return ToolResult(ok=False, error=error, content=content)


def make_staff_tools(ctx) -> list[ToolSpec]:
    async def end(req, code):
        await end_request(ctx, req, "dropped" if code in DROPPED else "refused", code)
        return _no(f"staff_profile_refused:{code}")

    async def refuse(req, bad: Refusal):
        tries = req["tries"] + 1
        if tries >= TRIES_MAX:
            await end_request(ctx, req, "refused", bad.code, told="profile_refused", tries=tries)
            return _no("staff_profile_failed")
        await StaffRepo(ctx.db).update_request(req["id"], tries=tries, code=bad.code)
        error = f"staff_profile_refused:{bad.code}"
        if bad.field:
            error += f" field={bad.field}"
        if bad.code == "field_length" and bad.field:
            error += " min={} max={}".format(*LIMITS[bad.field])
        word = f"word={bad.word} " if bad.word else ""
        return _no(error, f"{word}Tries left: {TRIES_MAX - tries}.")

    async def profile(tctx, a):
        repo = StaffRepo(ctx.db)
        req = await repo.by_run(tctx.run_id) if tctx.trigger == "staff" else None
        if req is None:
            return _no("staff_profile_refused:not_in_request")
        if req["status"] == "refused" and req["tries"] >= TRIES_MAX:
            return _no("staff_profile_failed")
        if req["status"] == "covered" or (req["status"] == "writing" and req["answer"]):
            return _no("staff_profile_refused:already_accepted")
        if req["status"] != "writing":
            return _no("staff_profile_refused:not_in_request")
        if await project_cancelled(ctx, req):
            return await end(req, "cancelled")
        asked = {k: req[k] for k in REQUEST_FIELDS}
        bad, _, _ = await check(ctx, dept=req["dept"], asker=req["head"], fields=asked)
        if bad:
            return await end(req, bad.code)
        a = {k: v.strip() for k, v in a.items()}
        if covered := a.get("covered_by"):
            p = ctx.personas.get(covered)
            if p is None or not can_work(ctx, covered) or covered in ("praw", req["head"]) or p.dept in HQ_ONLY:
                return await refuse(req, Refusal("unknown_persona"))
            await end_request(ctx, req, "covered", persona=covered)
            return ToolResult(ok=True, content="Recorded. Stop now.")
        fields = {**asked, **a}
        bad, dept, _ = await check(ctx, dept=req["dept"], asker=req["head"], fields=fields, profile=True)
        if not bad and not ctx.personas.member_fits(f"{dept}-s{req['id']}", a["name"], a["role"], dept, req["skill"],
                                                    render_profile(fields)):
            bad = Refusal("secret" if ctx.personas.member_template_ok else "template_invalid")  # G1T098-05
        if bad:
            return await (refuse(req, bad) if bad.code in _FIXABLE else end(req, bad.code))
        if not await repo.update_request(req["id"], answer=json.dumps({k: a[k] for k in HAND_IN_FIELDS}, ensure_ascii=False)):
            return _no("staff_profile_refused:not_in_request")
        return ToolResult(ok=True, content="Recorded. Stop now.")

    return [ToolSpec("staff_profile", "Hand in the working profile, or covered_by when somebody already has the skill. "
                     "Fix a refusal and call again.", _PROFILE, profile, timeout_s=10, override_only=True)]


def init(ctx) -> None:
    for spec in make_staff_tools(ctx):
        ctx.tools.register(spec)
