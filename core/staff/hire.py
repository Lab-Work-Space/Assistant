"""TASK-098 (spec 6.4, 6.5): the hire that makes a usable member, the cut to the head, and the end of a request.
Logs carry ids and codes only."""
import asyncio
import dataclasses
import hashlib
import json

from core.agent_tools.registry import _allows
from core.approvals.depts import code_of
from core.functions.logs.masking import mask_secrets
from core.growth.personas import _ID, RESERVED_IDS, _suffix
from core.interfaces import Persona
from core.projects.render import esc_card
from core.staff.check import check, covering, render_profile, today
from core.staff.members import MEMBER_BUILTIN, MEMBER_LISTED, MEMBER_TURN, STAFF_MODEL, DenyAllBut
from core.staff.repo import StaffRepo

ACTOR = "agent:fahsai"
DROPPED = frozenset({"switch_off", "wrong_head", "cancelled"})  # the request ends `dropped`, not `refused`
# spec 9.3: code -> (English, Thai); a code that is not here is told as profile_refused
_STORE = ("the new member could not be stored", "บันทึกพนักงานใหม่ไม่สำเร็จ")
_EARLY = ("the request ended before HR finished", "คำขอจบก่อนที่ HR จะทำเสร็จ")
_NOHEAD = ("the department has no head", "แผนกนี้ยังไม่มีหัวหน้า")
REASONS = {
    "dept_full": ("the department already has 3 members made by HR", "แผนกนี้มีพนักงานที่ HR สร้างครบ 3 คนแล้ว"),
    "company_full": ("the company already has 12 members made by HR", "บริษัทมีพนักงานที่ HR สร้างครบ 12 คนแล้ว"),
    "day_full": ("3 members were already made today", "วันนี้สร้างครบ 3 คนแล้ว"),
    "no_head": _NOHEAD, "dept_unknown": _NOHEAD, "dept_not_allowed": _NOHEAD,
    "hr_unavailable": ("HR is not available", "HR ยังไม่พร้อม"),
    "notice_blocked": ("the notice to the owner cannot be posted", "ส่งประกาศถึงเจ้าของไม่ได้"),
    "switch_off": ("staff.auto_hire is off", "ปิดการสร้างพนักงานอัตโนมัติอยู่"),
    "profile_refused": ("the profile did not pass the check three times", "โปรไฟล์ไม่ผ่านการตรวจ 3 ครั้ง"),
    "run_failed": ("the model service did not answer", "บริการโมเดลไม่ตอบ"),
    "skill_covered": ("somebody in the department already has this skill", "มีคนในแผนกที่ทำเรื่องนี้ได้อยู่แล้ว"),
    "id_taken": _STORE, "name_taken": _STORE, "template_invalid": _STORE,
    "wrong_head": _EARLY, "timeout": _EARLY, "cancelled": _EARLY,
    "gate": ("the budget or the daily limit stopped it", "หยุดเพราะงบหรือเพดานรายวัน"),
}


async def project_cancelled(ctx, req: dict) -> bool:
    """A request of a project that was cancelled or deleted creates nobody."""
    if req["origin"] != "project":
        return False
    status = await ctx.db.fetchval("SELECT status FROM projects WHERE id=?1", req["project_id"]) \
        if req["project_id"] else None
    return status in (None, "cancelled")


def answer_text(ctx, req: dict, status: str, code: str | None = None, persona: str | None = None,
                name: str | None = None) -> str:
    """The answer to the asker of a chat request (9.2 A1 to A3). Model text is escaped here: post it as it is."""
    skill = esc_card(req["skill"] or "", 160)
    if status in ("hired", "covered"):
        p = ctx.personas.get(persona)
        name = esc_card(name or (p.name if p else persona), 160)
        if status == "covered":
            return (f'{name} (`{persona}`) already covers "{skill}"; nobody new was made. / '
                    f'{name} ทำเรื่อง "{skill}" ได้อยู่แล้ว จึงไม่สร้างคนใหม่')
        head = ctx.personas.get(req["head"])
        return (f'{esc_card(head.name if head else req["head"], 160)}: {name} (`{persona}`) is ready for "{skill}". '
                f'Write that id, or give the work to the department head. / {name} พร้อมช่วยเรื่อง "{skill}" แล้ว '
                "เรียกด้วยรหัสนี้หรือส่งงานผ่านหัวหน้าแผนกได้เลย")
    en, th = REASONS.get(code, REASONS["profile_refused"])
    if code == "skill_covered" and persona:  # plan SL-4: the one who has the skill is named
        p = ctx.personas.get(persona)
        who = f"{esc_card(p.name if p else persona, 160)} (`{persona}`)"
        en, th = f"{who} already has this skill", f"{who} ทำเรื่องนี้ได้อยู่แล้ว"
    return f'No new staff for "{skill}": {en} / ไม่ได้สร้างพนักงานสำหรับ "{skill}": {th}'


async def end_request(ctx, req: dict, status: str, code: str | None = None, *, persona: str | None = None,
                      told: str | None = None, **values) -> bool:
    """Ends an open request without a hire: audit of a refusal, answer to a chat asker. False: it had ended already.
    `told` is the reason the asker reads when it differs from the stored code."""
    repo = StaffRepo(ctx.db)
    who = await covering(ctx, req["dept"], req["skill"]) if code == "skill_covered" and req["skill"] else None
    async with ctx.db.transaction() as tx:
        if code:
            values["code"] = code
        if persona:
            values["persona"] = persona
        if not await repo.update_request(req["id"], tx=tx, status=status, **values):
            return False
        if status in ("refused", "failed"):
            await repo.audit(f"R-{req['id']}", "refuse", code, ACTOR, tx=tx)
        if req["origin"] == "chat" and req["skill"]:
            await repo.add_notice("answer", channel_id=req["channel_id"], tx=tx,
                                  text=answer_text(ctx, req, status, told or code, persona or who))
    ctx.log.write_log("staff", "staff.request", request=req["id"], dept=req["dept"], status=status, code=code)
    return True


async def _no_channel() -> bool:
    return False  # fail closed: T98-27 gives the check of the approvals channel


class Hire:
    """`ctx.hr` needs `cut`. `can_post` says whether the approvals channel can be posted to by the intake client."""

    def __init__(self, ctx, can_post=None):
        self.ctx, self.can_post = ctx, can_post or _no_channel

    async def cut(self, persona: Persona) -> Persona:
        """6.5: the member narrowed to what the head of its department may use now. The caller handles errors."""
        ctx = self.ctx
        head_id = await ctx.settings.head(code_of(persona.dept))
        head = ctx.personas.get(head_id) if head_id else None
        keep = {"respond", *MEMBER_TURN}
        if head is not None:
            keep |= {t for t in MEMBER_LISTED if t not in head.deny and any(_allows(e, t) for e in head.tools)}
            keep |= {t for t in MEMBER_BUILTIN if t not in head.deny}
        return dataclasses.replace(persona, deny=DenyAllBut(tuple(persona.deny), keep))

    async def create(self, request_id: int) -> str:
        """Hires from the stored answer of a `writing` request -> "hired", the code that ended it, or "not_ready"."""
        staff = getattr(self.ctx.growth, "staff", None) if self.ctx.growth else None
        if staff is None:
            return "not_ready"
        async with staff.lock:  # a manual /hire cannot run between check and write
            return await self._create(request_id)

    async def _end(self, req, code: str) -> str:
        await end_request(self.ctx, req, "dropped" if code in DROPPED else "refused", code)
        return code

    async def _create(self, rid: int) -> str:
        ctx, repo = self.ctx, StaffRepo(self.ctx.db)
        req = await repo.request(rid)
        if req and req["status"] != "writing":
            return "hired" if req["status"] == "hired" else req["code"] or req["status"]
        if not req or not req["answer"]:
            return "not_ready"
        if await project_cancelled(ctx, req):
            return await self._end(req, "cancelled")
        fields = {**{k: req[k] for k in ("skill", "why", "first_job")}, **json.loads(req["answer"])}
        day = today(ctx.config)
        bad, dept, head = await check(ctx, dept=req["dept"], asker=req["head"], fields=fields, profile=True, day=day)
        if bad:
            return await self._end(req, bad.code)
        if not await self.can_post():
            return await self._end(req, "notice_blocked")
        reg, pid = ctx.personas, f"{dept}-s{rid}"
        known = reg.known_ids()
        if not _ID.fullmatch(pid) or pid in known | RESERVED_IDS or _suffix(pid) in {"SYSTEM", *map(_suffix, known)}:
            return await self._end(req, "id_taken")
        if not reg.member_template_ok:
            return await self._end(req, "template_invalid")
        name, role, profile = fields["name"], fields["role"], render_profile(fields)
        if not reg.member_fits(pid, name, role, dept, req["skill"], profile):  # G1T098-05
            return await self._end(req, "secret")
        source = "chat" if req["origin"] == "chat" else f"P-{req['project_id']}"
        answer = None
        async with ctx.db.transaction() as tx:
            if not await repo.update_request(rid, tx=tx, status="hired", persona=pid, code=None):
                return "not_ready"  # it ended meanwhile; nothing else was written
            await tx.execute("INSERT INTO personas_runtime (id, kind, name, aliases, role, model, dept, updated_by) "
                             "VALUES (?1,'hired',?2,?3,?4,?5,?6,'cli:system')",
                             pid, name, json.dumps([pid]), role, STAFF_MODEL, dept)
            await repo.add_member(tx=tx, persona=pid, request_id=rid, dept=dept, head=head, asked_by=req["asked_by"],
                                  source=source, skill=req["skill"], why=req["why"], first_job=req["first_job"],
                                  outside_text=req["outside_text"], profile=profile, day=day)
            await repo.add_notice("hired", persona=pid, tx=tx)
            if req["origin"] == "chat":
                answer = await repo.add_notice("answer", channel_id=req["channel_id"], tx=tx,
                                               text=answer_text(ctx, req, "hired", persona=pid, name=name))
            await repo.audit(pid, "hire", mask_secrets(json.dumps(
                {"request": rid, "source": source, "department": dept, "skill": req["skill"],
                 "sha256": hashlib.sha256(profile.encode()).hexdigest()}, ensure_ascii=False)), ACTOR, tx=tx)
        await asyncio.shield(reg.reload())  # the member is committed: a time limit must not leave it unloaded
        if reg.get(pid) is None:
            await self._undo(req, pid, answer)
            return "name_taken"
        if vm := getattr(ctx, "voice_manager", None):
            vm.personas_changed()
        ctx.log.write_log("staff", "staff.hired", "NOTICE", persona=pid, request=rid)
        return "hired"

    async def _undo(self, req: dict, pid: str, answer: dict | None) -> None:
        """The registry refused the row after the commit: the member is fired and the request is refused."""
        ctx, repo = self.ctx, StaffRepo(self.ctx.db)
        async with ctx.db.transaction() as tx:
            await tx.execute("UPDATE personas_runtime SET status='fired', updated_by='cli:system' WHERE id=?1", pid)
            await tx.execute("UPDATE staff_notices SET status='closed' WHERE persona=?1", pid)
            await tx.execute("UPDATE staff_requests SET status='refused', code='name_taken' WHERE id=?1", req["id"])
            if answer:
                await repo.close_notice(answer["id"], tx=tx)
                await repo.add_notice("answer", channel_id=req["channel_id"], tx=tx,
                                      text=answer_text(ctx, req, "refused", "name_taken"))
            await repo.audit(f"R-{req['id']}", "refuse", "name_taken", ACTOR, tx=tx)
        await ctx.personas.reload()
