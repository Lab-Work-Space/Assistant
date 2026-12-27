"""TASK-098 (spec 6.1 to 6.3): the request tool of a chat, the hand-in tool of a head's staffing run and that of the HR profile run. The host checks; the tool hires nobody.
A refused word is model text: it goes in `content`, never in `error`, which is logged (G1T098-09)."""
import json

from core.approvals.depts import HQ_ONLY
from core.growth import GrowthError
from core.growth.personas import resolve_dept
from core.projects.render import esc_card
from core.interfaces import ToolResult, ToolSpec
from core.staff.check import HAND_IN_FIELDS, LIMITS, REQUEST_FIELDS, Refusal, check, fold, render_profile
from core.staff.hire import DROPPED, end_request, project_cancelled
from core.staff.members import can_work
from core.staff.repo import StaffRepo
from core.staff.request import ASKERS, may_ask

_T = {"type": "string", "maxLength": 8000}
_PROFILE = {"type": "object", "additionalProperties": False,
            "properties": {"covered_by": {"type": "string", "maxLength": 32}, **{k: _T for k in HAND_IN_FIELDS}}}
_REQUEST = {"type": "object", "additionalProperties": False, "required": list(REQUEST_FIELDS),
            "properties": {**{k: _T for k in REQUEST_FIELDS}, "dept": {"type": "string", "maxLength": 32}}}
CHAT_OPEN_MAX = 3
NEEDS_MAX = 3
_NEEDS = {"type": "object", "additionalProperties": False, "required": ["needs"], "properties": {
    "needs": {"type": "array", "maxItems": 20, "items": {"type": "object", "additionalProperties": False,
              "required": list(REQUEST_FIELDS), "properties": {k: _T for k in REQUEST_FIELDS}}}}}
# refusals HR can fix: they use a try. Any other code ends the request.
_FIXABLE = frozenset({"field_length", "hidden_character", "secret", "personal_data", "link_or_mention",
                      "forbidden_text", "name_invalid", "name_taken", "unknown_persona"})
TRIES_MAX = 3
DROPPED_OR_FAILED = ("dropped", "failed", "refused")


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
        word = f"word={bad.word} " if bad.word and bad.code == "forbidden_text" else ""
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

    async def request(tctx, a):
        def no(code, field=""):
            return _no(f"staff_request_refused:{code}" + (f" field={field}" if field else ""))
        if tctx.trigger != "human_message" or tctx.human_actor is None:
            return no("needs_human")
        persona = tctx.agent
        if tctx.origin != "discord" or not await may_ask(ctx, persona):
            return no("not_allowed_here")
        dept = (a.get("dept") or "").strip()
        if persona.id not in ASKERS:
            try:
                if dept and resolve_dept(dept) != persona.dept:
                    return no("wrong_head")
            except GrowthError:
                return no("wrong_head")
            dept = persona.dept
        elif not dept:
            return no("dept_unknown")
        fields = {k: a[k].strip() for k in REQUEST_FIELDS}
        bad, dept, head = await check(ctx, dept=dept, asker=persona.id, fields=fields)
        if bad and bad.code == "skill_covered":
            who = ctx.personas.get(bad.word)
            return ToolResult(ok=False, error="staff_request_refused:skill_covered",  # the name is model text: content only
                              content=f"{esc_card(who.name if who else bad.word, 160)} (`{bad.word}`) already has this skill. "
                                      "Tell the person; nobody new is made.")
        if bad:
            return no(bad.code, bad.field)
        by = f"discord:{tctx.human_actor.user_id}"
        repo = StaffRepo(ctx.db)
        async with ctx.db.transaction() as tx:  # counted inside: two runs cannot both take the third place
            open_ = await tx.fetch("SELECT dept, skill FROM staff_requests WHERE origin='chat' AND ended_at IS NULL")
            if any(r["dept"] == dept and fold(r["skill"]) == fold(fields["skill"]) for r in open_):
                return no("already_asked")
            if len(open_) >= CHAT_OPEN_MAX:
                return no("busy")
            row = await repo.add_request(tx=tx, origin="chat", dept=dept, head=head, asked_by=by, status="writing",
                                         channel_id=tctx.thread_id or tctx.channel_id,
                                         outside_text=int(tctx.tainted), **fields)
            await repo.audit(f"R-{row['id']}", "request", dept, by, tx=tx)
        ctx.log.write_log("staff", "staff.request", request=row["id"], dept=dept, status="writing")
        return ToolResult(ok=True, content="HR is working on it. Tell the person; the result comes as a notice here.")

    async def need(tctx, a):
        repo = StaffRepo(ctx.db)
        req = await repo.by_run(tctx.run_id) if tctx.trigger == "staff" else None
        if req is None or req["status"] in DROPPED_OR_FAILED:
            return _no("staff_need_refused:not_in_request")
        if req["status"] != "asking":
            return _no("staff_need_refused:already_called")
        needs = [{k: n[k].strip() for k in REQUEST_FIELDS} for n in a["needs"]]
        if len(needs) > NEEDS_MAX:
            return _no(f"staff_need_refused:too_many max={NEEDS_MAX}")
        for i, fields in enumerate(needs, 1):
            bad, _, _ = await check(ctx, dept=req["dept"], asker=req["head"], fields=fields)
            if bad:
                return _no(f"staff_need_refused:{bad.code} item={i}" + (f" field={bad.field}" if bad.field else ""))
        if not needs:
            await end_request(ctx, req, "none")
        else:
            async with ctx.db.transaction() as tx:
                if not await repo.update_request(req["id"], tx=tx, status="writing", tries=0, fails=0, next_at=None,
                                                 **needs[0]):
                    return _no("staff_need_refused:not_in_request")
                for seat, fields in enumerate(needs[1:], 2):
                    await repo.add_request(tx=tx, origin="project", seat=seat, status="writing", **fields,
                                           **{k: req[k] for k in ("project_id", "version", "dept", "head", "channel_id")})
        return ToolResult(ok=True, content="Recorded. Stop now.")

    return [ToolSpec("staff_need", "Hand in the skills your department lacks for this work, 0 to 3, with exactly one "
                     "call.", _NEEDS, need, timeout_s=10, override_only=True),
            ToolSpec("staff_request", "Ask HR to create a specialist for a department. Use it only when a person asks for "
                     "new staff. HR checks first whether somebody already has the skill.", _REQUEST, request,
                     timeout_s=10, override_only=True),
            ToolSpec("staff_profile", "Hand in the working profile, or covered_by when somebody already has the skill. "
                     "Fix a refusal and call again.", _PROFILE, profile, timeout_s=10, override_only=True)]


def init(ctx) -> None:
    for spec in make_staff_tools(ctx):
        ctx.tools.register(spec)
