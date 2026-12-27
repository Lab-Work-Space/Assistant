"""Cards, notices and the button handler of the document library (TASK-100 spec 10; G1T100-02, 03). Everything goes through
the intake client; nothing pings, and nothing here logs a title, address or text.

Contract with core.docs.service (the runner calls these):
- `send(row)`: `row` is a `docs_posts` row. True: sent. False: no access, the row becomes `gone`. An exception: tried again.
- `close(version)`: the system ended an open proposal. `version` is the joined row of `svc.version`."""
import asyncio
import io

import discord

from core.approvals.service import is_owner
from core.discord.approver import actor_from_interaction
from core.discord.buttons import build_view, make_custom_id
from core.discord.commands import _deny_log
from core.discord.embeds import build_embed
from core.discord.project_cards import NONE, DiscordSurface
from core.docs import embed
from core.docs.service import COLLECTIONS
from core.docs.split import clean
from core.library.service import human_size
from core.projects.render import esc_card
from core.tools_builtin.service import ToolErr

TITLE_NEW = "New document D{id}: {title} / ขอเพิ่มเอกสารในคลัง"
TITLE_HELD = "D{id} changed by {pct}%: {title} / เอกสารเปลี่ยนไปมาก"
BODY = """Source / แหล่งที่มา: {address}
Size / ขนาด: {size}, {pages} pages / หน้า, {parts} parts / ส่วน
Cost once / ค่าใช้จ่ายครั้งเดียว: about / ประมาณ ${usd}
Proposed by / เสนอโดย: {who}
Can be found by / ผู้ที่ค้นเจอ: {seen}
Licence / สัญญาอนุญาต: {licence}
Code / รหัส: {sha12}
First lines, not checked / บรรทัดแรก ยังไม่ได้ตรวจ:
{first}"""
SEEN_PUBLIC = "everyone in the server / ทุกคนในเซิร์ฟเวอร์"
SEEN_PRIVATE = "only the private room <#{room}> / เฉพาะห้องส่วนตัว <#{room}>"
SEEN_GROUP = "the private category of <#{room}> / หมวดส่วนตัวของ <#{room}>"
HELD = "The old copy stays in use until you decide. / ระบบยังใช้สำเนาเดิมจนกว่าคุณจะตัดสิน"
LATER = ("Approval also covers later versions from this address when half or less changes. / "
         "การอนุมัตินี้ครอบคลุมเวอร์ชันต่อไปจากที่อยู่เดิม หากเปลี่ยนไม่เกินครึ่ง")
# the text of Gate 1 (G1T100-03), which replaces the one of spec 10.2
PRIV = ("Approve: words only, the document is not sent to Google to make vectors. Approve with vectors: the whole text is sent to Google. In both cases a persona that answers from it sends the parts it reads to its own AI provider (Anthropic or Google), and an encrypted backup of an uploaded file is kept in Google Drive. Its answers are ordinary chat: short parts of them can also go to the bot's other AI models (Anthropic or Google), for example to see who is meant. / "
        "อนุมัติ: ค้นด้วยคำเท่านั้น ไม่ส่งเอกสารให้ Google ทำเวกเตอร์ อนุมัติพร้อมเวกเตอร์: ส่งข้อความทั้งหมดให้ Google ทั้งสองแบบ พนักงาน AI ที่ตอบจากเอกสารนี้จะส่งส่วนที่อ่านให้ผู้ให้บริการ AI ของตน (Anthropic หรือ Google) และไฟล์ที่อัปโหลดมีสำเนาสำรองแบบเข้ารหัสใน Google Drive คำตอบถือเป็นข้อความแชตปกติ บางส่วนอาจถูกส่งให้โมเดล AI อื่นของบอต (Anthropic หรือ Google) ด้วย เช่น เพื่อดูว่ากำลังพูดถึงใคร")
NO_PREVIEW = "Press Read / กดปุ่มอ่าน"
NO_ADDRESS = "uploaded file / ไฟล์ที่อัปโหลด"  # an upload has no address; the words of spec 9
S, D, P = discord.ButtonStyle.success, discord.ButtonStyle.danger, discord.ButtonStyle.secondary
BUTTONS = (("Approve / อนุมัติ", "approve", S), ("Approve with vectors / อนุมัติพร้อมเวกเตอร์", "vectors", P),
           ("Refuse / ไม่อนุมัติ", "refuse", D), ("Read / อ่านข้อความ", "read", P))
OK_APPROVED = "Approved. Indexing starts now. / อนุมัติแล้ว กำลังทำดัชนี"
OK_REFUSED = "Refused. / ไม่อนุมัติแล้ว"
OLD_CARD = "This card is old or already decided. / การ์ดนี้เก่าแล้วหรือถูกตัดสินไปแล้ว"
CHANGED = "The stored copy no longer matches this card. Nothing was approved. / สำเนาที่เก็บไว้ไม่ตรงกับการ์ดนี้ ยังไม่ได้อนุมัติอะไร"
FOUNDER = "Only founders can do this. / เฉพาะ Founder เท่านั้นที่ทำได้"
NOT_DECIDED = "Not approved ({token}). / ยังไม่ได้อนุมัติ ({token})"
READ_MAX = 8 * 1024 * 1024
CUT = "\n\n[Cut at 8 MiB / ตัดที่ 8 MiB]"
NOTHING_NEW = "[No new text; parts were only removed. / ไม่มีข้อความใหม่ มีเพียงส่วนที่ถูกลบออก]"


class DocsSurface:
    _chan, _ping = DiscordSurface._chan, DiscordSurface._ping  # the gate check, as project cards

    def __init__(self, app):
        self.app = app

    def _log(self, ident, error: Exception) -> None:
        self.app.log.write_log("docs", "docs.post_failed", "WARNING", id=ident, error=type(error).__name__)

    async def send(self, row) -> bool:
        # shortcut: Discord drops a repeated nonce for some minutes only; a process that dies right after a send and stays
        # down longer posts that one row again
        once = dict(nonce=row["nonce"], enforce_nonce=True)
        try:
            if row["place"] == "card":
                return await self._card(row["version_id"], once)
            ch = await self._chan(row["channel_id"])
            await ch.send(**self._ping(row["text"], False), suppress_embeds=True, **once)
            return True
        except (discord.Forbidden, discord.NotFound) as e:
            self._log(row["version_id"], e)
        except RuntimeError as e:
            if str(e) != "channel_not_allowed":
                raise
            self._log(row["version_id"], e)
        return False

    async def _card(self, version_id: int, once: dict) -> bool:
        svc, db = self.app.ctx.docs, self.app.ctx.db
        v = await svc.version(id=version_id)
        if v is None:
            return False
        held = bool(await db.fetchval("SELECT 1 FROM docs_versions WHERE source_id = ?1 AND status = 'live'", v["source_id"]))
        private = v["scope"] != "public"
        if private:  # G1T100-02: no document text in the approval channel
            first = NO_PREVIEW
        else:  # a slice: masking a whole document takes seconds
            pages = await svc.pages(v)
            first = esc_card(await asyncio.to_thread(clean, pages[0].text[:2000]), 300)
        kind, _, uid = v["proposed_by"].partition(":")
        who = f"<@{uid}>" if kind == "discord" else esc_card(v["proposed_by"], 40)
        if v["agent_id"]:
            persona = self.app.ctx.personas.get(v["agent_id"])
            who += f" ({persona.name if persona else v['agent_id']})"
        # a thread has the scope of its channel, so a `ch-` scope names the room that really finds it
        room = v["scope"][3:] if v["scope"].startswith("ch-") else v["room_id"]
        seen = SEEN_PUBLIC if not private else (SEEN_GROUP if v["scope"].startswith("cat-") else SEEN_PRIVATE).format(room=room)
        # a code span: the exact address, which no character in it can turn into a link with another text
        address = f"`{v['address'].replace('`', '%60')}`" if v["address"] else NO_ADDRESS
        lines = [BODY.format(address=address, size=human_size(v["bytes"]), pages=v["pages"], parts=v["parts"],
                             usd=f"{embed.cost_micro(v['est_tokens']) / 1e6:.4f}", who=who, seen=seen,
                             licence=esc_card(v["licence"] or "-", 100), sha12=v["sha256"][:12], first=first)]
        if held:
            lines.append(HELD)
        if v["kind"] != "file":
            lines.append(LATER)
        if private and not held:
            lines.append(PRIV)
        # G2T100-04: a title can be the first line of the document; the Read button gives the rest
        title = "private document" if private else esc_card(v["title"], 180)  # the embed title holds 256
        title = (TITLE_HELD.format(id=v["source_id"], pct=v["changed_pct"], title=title) if held and v["changed_pct"] is not None
                 else TITLE_NEW.format(id=v["source_id"], title=title))
        hidden = set()
        if held or not private:
            hidden.add("vectors")
        if v["kind"] in COLLECTIONS and not held:
            hidden.add("read")
        view = build_view([(label, make_custom_id("docs", action, v["card_id"]), None, style)
                           for label, action, style in BUTTONS if action not in hidden])
        ch = await self._chan(self.app.cfg.approval_channel_id)
        msg = await ch.send(embeds=[build_embed(title, "\n".join(lines))], view=view, allowed_mentions=NONE, **once)
        await db.execute("UPDATE docs_versions SET message_id = ?2 WHERE card_id = ?1", v["card_id"], msg.id)
        return True

    async def retire(self, message_id: int | None, outcome: str) -> None:
        """Takes the buttons off a card. Best effort: a click on a dead card is refused anyway."""
        if not message_id:
            return
        try:
            ch = await self._chan(self.app.cfg.approval_channel_id)
            await ch.get_partial_message(message_id).edit(content=outcome, view=None, allowed_mentions=NONE)
        except Exception as e:  # noqa: BLE001
            self._log(None, e)

    async def close(self, version) -> None:
        await self.retire(version["message_id"], OLD_CARD)


def _file(text: str) -> bytes:
    data = (text or NOTHING_NEW).encode("utf-8")
    if len(data) > READ_MAX:
        data = data[:READ_MAX].decode("utf-8", "ignore").encode("utf-8") + CUT.encode("utf-8")
    return data


def make_docs_handler(app):
    surface = DocsSurface(app)

    async def handler(interaction, action: str, card_id: str) -> None:
        async def say(text=None, **kw):
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=NONE, **kw)

        actor = actor_from_interaction(app, interaction)
        if actor is None or not await is_owner(app.cfg, app.ctx.approver_policy, actor):
            _deny_log(app, f"docs_{action}", actor, "origin" if actor is None else "not_owner")
            return await say(FOUNDER)
        svc = app.ctx.docs
        v = await svc.version(card_id=card_id)  # before `decide`: a refusal deletes the row
        if v is None or v["status"] != "proposed":
            return await say(OLD_CARD)
        if action == "read":
            try:
                text = await svc.read_text(v)
            except ToolErr:
                return await say(CHANGED)
            data = await asyncio.to_thread(_file, text)
            return await say(file=discord.File(io.BytesIO(data), filename=f"D{v['source_id']}.txt"))
        try:
            out = await svc.decide(card_id, action, actor)
        except ToolErr as e:
            return await say(FOUNDER if e.token == "not_allowed" else NOT_DECIDED.format(token=e.token))
        text = {"approved": OK_APPROVED, "refused": OK_REFUSED, "old": OLD_CARD, "changed": CHANGED}[out]
        await say(text)
        if out in ("approved", "refused"):
            await surface.retire(v["message_id"], f"{text} <@{actor.user_id}>")

    return handler
