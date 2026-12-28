"""/docs add|list|remove|refresh|test (TASK-100 spec 10.1). Anybody proposes; the service lets only a Founder remove or
refresh. Every reply is ephemeral, after a defer: a fetch takes longer than Discord's 3 s."""
import re
import types

import discord

from core.approvals.service import is_owner
from core.discord.commands import _deny_log, _start
from core.docs import measure
from core.functions.logs.masking import mask_secrets
from core.interfaces import AttachmentRef
from core.projects.render import esc_card
from core.tools_builtin.service import ToolErr

CLOSED = "ระบบคลังเอกสารยังปิดอยู่"
FOUNDER = "เฉพาะ Founder เท่านั้นที่ทำได้"
ONE = "โปรดเลือกแหล่งเอกสารเพียงอย่างเดียว: link, file, library หรือ collection"
PROPOSED = "ส่งคำขอเพิ่ม D{id} แล้ว รอ Founder อนุมัติ ยังค้นหาไม่ได้จนกว่าจะอนุมัติ"
EXISTS = "เอกสารนี้มีอยู่ในคลังแล้ว"
FULL = "มีคำขอรออนุมัติครบ 20 รายการแล้ว โปรดรอ Founder ตัดสินก่อน"
DAILY = "วันนี้เสนอเอกสารครบ 5 รายการแล้ว"
FAILED = "เพิ่มเอกสารไม่ได้ ({token})"
EMPTY = "ยังไม่มีเอกสารในคลัง"
LIST_CAP = 100  # the newest; a longer answer is too many messages
MORE = "และเอกสารเก่ากว่าอีก {n} รายการที่ไม่ได้แสดง"
LINE = "D{id} {title} | {state} | {parts} ส่วน | เวกเตอร์ {have}/{want} | สำเนา {date}"
NONE = "ไม่พบ D{id}"
REMOVED = "ลบ D{id} แล้ว"
REFRESHING = "กำลังตรวจ D{id}"
SAME = "D{id} ไม่มีการเปลี่ยนแปลง"
NOT_READY = "ดัชนีเอกสารยังไม่พร้อม"
# the spec has no text for these two
HELD_REPLY = "D{id} มีเวอร์ชันใหม่รออนุมัติ"
REFRESH_FAILED = "ตรวจ D{id} ไม่สำเร็จ ({token})"
STATE = {"proposed": "รออนุมัติ", "indexing": "กำลังทำดัชนี", "live": "ใช้งานได้", "failed": "ล้มเหลว"}
HELD = " (มีเวอร์ชันใหม่รออนุมัติ)"
_REFUSED = {"already_in_library": EXISTS, "too_many_open": FULL, "daily_limit": DAILY, "docs_disabled": CLOSED}


def _code(token: str) -> str:
    """An error token as a reply shows it: part of it can come from a child process."""
    return re.sub(r"[^\w:.-]", "?", token)[:60]


async def _say(interaction, text: str) -> None:
    await interaction.followup.send(mask_secrets(text)[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def _say_lines(interaction, lines: list[str]) -> None:
    """As many messages as it takes; no line is cut in two."""
    out = ""
    for line in lines:
        if out and len(out) + 1 + len(line) > 2000:
            await _say(interaction, out)
            out = ""
        out = f"{out}\n{line}" if out else line
    await _say(interaction, out)


async def _open(app, interaction, cmd: str):
    """-> (actor, DocsService) or None after one reply."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    await interaction.response.defer(ephemeral=True)
    svc = getattr(app.ctx, "docs", None)
    if svc is None:
        await _say(interaction, NOT_READY)
        return None
    return actor, svc


async def _is_founder(app, actor) -> bool:
    return await is_owner(app.cfg, app.ctx.approver_policy, actor)


def _room(app, interaction):
    """What `room_scope` and the library need of a run (spec 10.1)."""
    cid = interaction.channel_id
    return types.SimpleNamespace(origin="discord", guild_id=interaction.guild_id, channel_id=cid,
                                 sink=types.SimpleNamespace(channel_id=cid), agent=app.ctx.personas.get(app.intake_persona))


async def docs_add(app, interaction, link=None, file=None, library=None, collection=None, title=None) -> None:
    got = await _open(app, interaction, "docs_add")
    if got is None:
        return
    actor, svc = got
    if not await svc.enabled() and not await _is_founder(app, actor):
        return await _say(interaction, CLOSED)
    if sum(bool(x) for x in (link, file, library, collection)) != 1:
        return await _say(interaction, ONE)
    attachment = None if not file else AttachmentRef("a1", str(file.filename or "")[:120],
                                                     str(file.content_type or "")[:100], int(file.size or 0), str(file.url))
    try:
        sid = await svc.propose(_room(app, interaction), "page" if link else collection or "file", actor=actor, url=link,
                                attachment=attachment, library_id=library, title=title)
    except ToolErr as e:
        return await _say(interaction, _REFUSED.get(e.token) or FAILED.format(token=_code(e.token)))
    await _say(interaction, PROPOSED.format(id=sid))


async def docs_list(app, interaction) -> None:
    got = await _open(app, interaction, "docs_list")
    if got is None:
        return
    actor, svc = got
    founder = await _is_founder(app, actor)
    if not founder and not await svc.enabled():
        return await _say(interaction, CLOSED)
    scopes = None
    if not (founder and interaction.channel_id == app.cfg.approval_channel_id):
        library = app.ctx.library
        try:
            scopes = library.visible((await library.room_scope(_room(app, interaction)))[0])
        except ToolErr:
            scopes = ("public",)
    lines = [LINE.format(id=d["id"], title=esc_card(d["title"], 200), state=STATE[d["state"]], parts=d["parts"],
                         have=d["have"], want=d["want"], date=d["date"]) + (HELD if d["held"] else "")
             for d in await svc.listing(scopes)]
    if len(lines) > LIST_CAP:
        lines = [*lines[-LIST_CAP:], MORE.format(n=len(lines) - LIST_CAP)]
    await _say_lines(interaction, lines or [EMPTY])


async def docs_remove(app, interaction, source_id: int) -> None:
    got = await _open(app, interaction, "docs_remove")
    if got is None:
        return
    actor, svc = got
    try:
        found = await svc.remove(source_id, actor)
    except ToolErr:  # not_allowed: the only token `remove` raises
        _deny_log(app, "docs_remove", actor, "not_owner")
        return await _say(interaction, FOUNDER)
    await _say(interaction, (REMOVED if found else NONE).format(id=source_id))


async def docs_refresh(app, interaction, source_id: int) -> None:
    got = await _open(app, interaction, "docs_refresh")
    if got is None:
        return
    actor, svc = got
    try:
        out = await svc.refresh(source_id, actor)
    except ToolErr as e:
        if e.token == "not_allowed":
            _deny_log(app, "docs_refresh", actor, "not_owner")
            return await _say(interaction, FOUNDER)
        return await _say(interaction, (NONE if e.token == "not_found" else REFRESH_FAILED).format(id=source_id, token=_code(e.token)))
    await _say(interaction, {"same": SAME, "held": HELD_REPLY}.get(out, REFRESHING).format(id=source_id))


async def docs_test(app, interaction, mode: str) -> None:
    got = await _open(app, interaction, "docs_test")
    if got is None:
        return
    actor, svc = got
    if not await _is_founder(app, actor):
        _deny_log(app, "docs_test", actor, "not_owner")
        return await _say(interaction, FOUNDER)
    if svc.index is None:
        return await _say(interaction, NOT_READY)
    await _say_lines(interaction, (await measure.run(svc, mode)).split("\n"))


def register_docs_commands(app) -> None:
    g = discord.SlashCommandGroup("docs", "Documents the team learns from")
    Id = lambda: discord.Option(int, "n of D-n", min_value=1)  # noqa: E731
    Link = lambda: discord.Option(str, "https address of a page", required=False, max_length=500)  # noqa: E731
    File = lambda: discord.Option(discord.Attachment, "a document", required=False)  # noqa: E731
    Lib = lambda: discord.Option(str, "a saved file, F00042", required=False, max_length=12)  # noqa: E731
    Coll = lambda: discord.Option(str, "a fixed collection", choices=["owasp", "claude"], required=False)  # noqa: E731
    Title = lambda: discord.Option(str, "title", required=False, max_length=120)  # noqa: E731
    Mode = lambda: discord.Option(str, "words or full", choices=["words", "full"])  # noqa: E731

    @g.command(name="add", description="Propose a document; a Founder approves it")
    async def _add(ctx, link: Link(), file: File(), library: Lib(), collection: Coll(), title: Title()):  # noqa: F821
        await docs_add(app, ctx.interaction, link, file, library, collection, title)

    @g.command(name="list", description="Documents this room may see")
    async def _list(ctx):
        await docs_list(app, ctx.interaction)

    @g.command(name="remove", description="Remove a document (founders)")
    async def _rm(ctx, id: Id()):  # noqa: F821
        await docs_remove(app, ctx.interaction, id)

    @g.command(name="refresh", description="Check or index a document again (founders)")
    async def _rf(ctx, id: Id()):  # noqa: F821
        await docs_refresh(app, ctx.interaction, id)

    @g.command(name="test", description="Run the question set (founders)")
    async def _test(ctx, mode: Mode()):  # noqa: F821
        await docs_test(app, ctx.interaction, mode)

    app.intake.add_application_command(g)
