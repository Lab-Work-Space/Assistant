"""TASK-098 (spec 3.5, 6.6, 6.8): sends the rows of staff_notices through the intake client, and the `staff` button that
removes a member. Model text goes through esc_card; logs carry ids and codes only."""
import io
import re
from datetime import datetime, timedelta

import discord

from core.approvals.service import is_owner
from core.db.sqlite import utc_text
from core.discord import strings
from core.discord.approver import actor_from_interaction
from core.discord.buttons import build_view, make_custom_id
from core.discord.commands import _deny_log
from core.discord.project_cards import NONE, DiscordSurface
from core.discord.sinks import _can_post
from core.functions.logs.masking import mask_secrets
from core.growth import GrowthError
from core.projects.render import esc_card
from core.staff.idle import last_work
from core.staff.members import MEMBER_TOOLS, STAFF_MODEL
from core.staff.remove import open_work, takeover
from core.staff.repo import StaffRepo

WAIT_S, WAIT_MAX_S, ANSWER_TRIES = 60, 3600, 8
POST_ALSO = ("attach_files",)  # the profile is always a file
S2 = ("The request came after reading outside text (web pages, files or a meeting). Check the profile with care. / "
      "คำขอนี้เกิดหลังอ่านข้อความภายนอก โปรดตรวจโปรไฟล์ให้ดี",
      "The request came from a person's own words. / คำขอนี้มาจากข้อความของคนโดยตรง")
S3 = "This member was removed before the notice arrived. / พนักงานคนนี้ถูกถอดไปก่อนที่ประกาศจะส่งถึง"
S4 = "Remove / นำออก"
S8 = "This member is already gone. / พนักงานคนนี้ถูกถอดไปแล้ว"
S9 = "Only founders can do this. / เฉพาะ Founder เท่านั้นที่ทำได้"


class Notices:
    _chan = DiscordSurface._chan  # the gate check, as project cards

    def __init__(self, app):
        self.app = app

    @property
    def repo(self) -> StaffRepo:
        return StaffRepo(self.app.ctx.db)

    async def can_post(self) -> bool:
        """6.4 step 2: nobody is hired when the owner cannot be told."""
        try:
            return _can_post(await self._chan(self.app.cfg.approval_channel_id), *POST_ALSO)
        except Exception:  # noqa: BLE001  fail closed
            return False

    def register(self) -> None:
        self.app.router.register("staff", self.click, frozenset({"remove"}))

    async def tick(self, now: datetime) -> None:
        """Every due row. A row that fails waits, and does not stop the others."""
        months = set()
        for r in await self.repo.due_notices(utc_text(now)):
            rows = [r]
            if r["kind"] == "idle":  # one post carries every row of its month
                if r["month"] in months:
                    continue
                months.add(r["month"])
                rows = await self.app.ctx.db.fetch(
                    "SELECT * FROM staff_notices WHERE kind='idle' AND month=?1 AND status='unsent' ORDER BY rowid", r["month"])
            try:
                await self._post(rows)
            except Exception as e:  # noqa: BLE001
                await self._failed(rows, e, now)

    async def _failed(self, rows: list[dict], e: Exception, now: datetime) -> None:
        for r in rows:
            self.app.log.write_log("staff", "staff.notice_failed", "WARNING", notice=r["id"], kind=r["kind"],
                                   error=type(e).__name__)
            if r["kind"] == "answer" and r["tries"] + 1 >= ANSWER_TRIES:
                await self.repo.close_notice(r["id"])
            else:
                wait = min(WAIT_S * 2 ** min(r["tries"], 10), WAIT_MAX_S)
                await self.repo.retry_notice(r["id"], utc_text(now + timedelta(seconds=wait)))

    async def _post(self, rows: list[dict]) -> None:
        r = rows[0]
        if r["kind"] == "answer":  # escaped when it was written
            channel, text, buttons, file = r["channel_id"], r["text"], [], None
        else:
            channel, file = self.app.cfg.approval_channel_id, None
            if r["kind"] == "hired":
                text, buttons, file = await self._hired(r)
            else:
                text, buttons, rows = await self._idle(rows)
                if not rows:
                    return
        ch = await self._chan(channel)
        # shortcut: a crash after the send and before the row is written posts twice after some minutes (spec 3.5: accepted)
        kw = dict(allowed_mentions=NONE, nonce=r["id"].replace("-", "")[:25], enforce_nonce=True)
        if buttons:
            kw["view"] = self._view(buttons)
        if file:
            kw["file"] = discord.File(io.BytesIO(file[1]), filename=file[0])
        mid = (await ch.send(mask_secrets(text)[:2000], **kw)).id
        for row in rows:
            await self.repo.sent(row["id"], mid)
            self.app.log.write_log("staff", "staff.notice", "NOTICE", notice=row["id"], kind=row["kind"], status="sent")

    @staticmethod
    def _view(buttons):
        """buttons: (label, notice id)."""
        return build_view([(label[:80], make_custom_id("staff", "remove", nid), None, discord.ButtonStyle.danger)
                           for label, nid in buttons])

    def _name(self, pid: str) -> str:
        p = self.app.ctx.personas.get(pid)
        return p.name if p else pid

    async def _hired(self, r: dict):
        """(text, buttons, (file name, bytes)) of the post about a new member."""
        ctx = self.app.ctx
        pid = r["persona"]
        m = await self.repo.member(pid)
        role = await ctx.db.fetchval("SELECT role FROM personas_runtime WHERE id=?1", pid)
        name, head = esc_card(m["name"], 80), esc_card(self._name(m["head"]), 80)
        who = re.search(r"\d{5,}", m["asked_by"] or "") if m["source"] == "chat" else None
        person = f" (<@{who[0]}>)" if who else ""
        gone = m["status"] != "active"
        mark = S2[0] if m["outside_text"] else S2[1]
        if gone:
            mark += "\n" + S3
        text = (f"New staff member **{name}** (`{pid}`) in {m['dept']}.\nAsked by: {head}{person}. Source: {m['source']}.\n"
                f"Skill: {esc_card(m['skill'], 160)}\nWhy: {esc_card(m['why'], 420)}\nFirst job: {esc_card(m['first_job'], 420)}\n"
                f"{mark}\nHR created this member without a click. Read the attached profile. Remove takes the member away and "
                f"gives open work to the department head.\n/ พนักงานใหม่ **{name}** (`{pid}`) แผนก {m['dept']} ผู้ขอ: {head}{person} "
                "HR สร้างให้อัตโนมัติ โปรดอ่านโปรไฟล์ในไฟล์แนบ กดนำออกเพื่อถอดพนักงานและส่งงานที่ค้างให้หัวหน้าแผนก")
        p = ctx.personas.get(pid)
        tools = MEMBER_TOOLS
        if p is not None:
            deny = (await ctx.hr.cut(p)).deny
            tools = [t for t in MEMBER_TOOLS if t not in deny]
        md = (f"# {m['name']}\n\n- id: {pid}\n- role: {role}\n- department: {m['dept']}\n- model: {STAFF_MODEL}\n"
              f"- tools: {', '.join(tools)}\n\n{m['profile']}\n")
        return text, [] if gone else [(S4, r["id"])], (f"{pid}.md", mask_secrets(md).encode("utf-8"))

    async def _idle(self, rows: list[dict]):
        """(text, buttons, rows posted). A row of a member that is gone is closed here."""
        lines, buttons, kept = [], [], []
        for r in rows:
            m = await self.repo.member(r["persona"])
            if m["status"] != "active":
                await self.repo.close_notice(r["id"])
                continue
            day = await last_work(self.app.ctx.db, m["persona"], m["day"])
            lines.append(f"- {esc_card(m['name'], 60)} (`{m['persona']}`), {m['dept']}, last work / งานล่าสุด {day}"[:140])
            buttons.append((f"{S4} {m['name']}", r["id"]))
            kept.append(r)
        month = rows[0]["month"]
        text = (f"Staff without work for 30 days ({month}):\n" + "\n".join(lines)
                + f"\nNothing is removed by itself. / พนักงานที่ไม่มีงาน 30 วัน ({month}) ระบบจะไม่ถอดใครเอง")
        return text, buttons, kept

    # ---- Remove ---------------------------------------------------------------------------------------------------
    async def click(self, interaction, action: str, nid: str) -> None:
        """Not deferred (spec X6). The form is the second press; its submit is the check that counts."""
        if action == "remove":
            await interaction.response.send_modal(_RemoveForm(self, nid))

    async def remove(self, interaction, nid: str, reason: str) -> None:
        app, ctx = self.app, self.app.ctx

        async def say(text):
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=NONE)
        actor = actor_from_interaction(app, interaction)
        if actor is None or not await is_owner(app.cfg, ctx.approver_policy, actor):
            _deny_log(app, "staff_remove", actor, "origin" if actor is None else "not_owner")
            return await say(S9)
        n = await self.repo.notice(nid)
        m = await self.repo.member(n["persona"]) if n and n["persona"] else None
        if not m or m["status"] != "active":
            return await say(S8)
        pid = m["persona"]
        open_ = await open_work(ctx.db, pid)  # counted before: the 15 s sweep may move it first
        try:
            await ctx.growth.staff.fire(pid, reason[:200], actor)
        except GrowthError as e:
            return await say(S8 if str(e) == "already_fired" else strings.INTERNAL_ERROR)
        try:
            moved, to = await takeover(ctx, pid, actor.ref)
            moved = max(moved, open_)
        except Exception as e:  # noqa: BLE001  the staff loop takes the work over later
            ctx.log.write_log("staff", "staff.tick_failed", "ERROR", step="takeover", error=type(e).__name__)
            moved, to = 0, "praw"
        to = self._name(to)
        await say(f"{esc_card(m['name'], 80)} is removed. {moved} open tasks went to {esc_card(to, 80)}. / "
                  f"ถอด {esc_card(m['name'], 80)} แล้ว ส่งงานที่ค้าง {moved} งานให้ {esc_card(to, 80)}")
        try:
            await self._buttons_off(interaction.message)
        except Exception as e:  # noqa: BLE001  best effort: a second press answers S8
            app.log.write_log("staff", "staff.notice_failed", "WARNING", notice=nid, error=type(e).__name__)

    async def _buttons_off(self, message) -> None:
        """An idle post keeps the buttons of the members that stay."""
        rows = await self.app.ctx.db.fetch(
            "SELECT n.id, n.kind, r.name FROM staff_notices n JOIN personas_runtime r ON r.id = n.persona "
            "WHERE n.message_id=?1 AND r.status='active' ORDER BY n.rowid", message.id)
        buttons = [(S4 if x["kind"] == "hired" else f"{S4} {x['name']}", x["id"]) for x in rows]
        await message.edit(view=self._view(buttons) if buttons else None, allowed_mentions=NONE)


class _RemoveForm(discord.ui.Modal):
    def __init__(self, notices: Notices, nid: str):
        super().__init__(title="Remove member? / นำออกหรือไม่")
        self.notices, self.nid = notices, nid
        self.add_item(discord.ui.InputText(label="Reason (optional) / เหตุผล (ไม่บังคับ)", style=discord.InputTextStyle.paragraph,
                                           required=False, max_length=200))

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True)
        try:  # a submit does not pass the router's own catch
            await self.notices.remove(interaction, self.nid, self.children[0].value or "")
        except Exception as e:  # noqa: BLE001
            self.notices.app.log.write_log("buttons", "button.handler_failed", "ERROR", kind="staff", error=type(e).__name__)
            try:
                await interaction.followup.send(strings.INTERNAL_ERROR, ephemeral=True)
            except Exception:  # noqa: BLE001
                pass

