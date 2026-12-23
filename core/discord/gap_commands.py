"""/gap list|build|ungroup|dismiss (spec 3.10). Every handler: _start, G15 when ctx.gaps is None, ephemeral _say, denials via _deny_log.
Output carries gap ids, kinds, statuses and masked needs only; never person ids."""
import hashlib
import io
import re

import discord

from core.approvals.service import is_owner
from core.code.service import GrowCtx
from core.discord.commands import _deny_log, _say, _start
from core.functions.logs.masking import mask_secrets

G9 = "Only founders can do this. / เฉพาะ Founder เท่านั้นที่ทำได้"
G10 = "Run /gap list in your department channel, or ask a founder. / ใช้ /gap list ในช่องของแผนกคุณ หรือให้ Founder ดู"
G4 = ("Goal for {gid} is attached as goal.txt{tool} (confirm code {h}). Read all of it, then run /gap build id:{gid} confirm:{h} to start. / "
      "เป้าหมายของ {gid} แนบเป็นไฟล์ goal.txt{tool} (รหัสยืนยัน {h}) อ่านให้ครบ แล้วสั่ง /gap build id:{gid} confirm:{h} เพื่อเริ่ม")
G5 = "Started {code} for {gid}. The pull request will be posted here. / เริ่ม {code} สำหรับ {gid} แล้ว จะโพสต์ pull request ที่นี่"
G6 = "Could not start: {token}. / เริ่มไม่ได้: {token}"
G7 = "The gaps changed since the card was shown. Check the new goal. / ข้อมูลเปลี่ยนไปหลังแสดงการ์ด โปรดตรวจเป้าหมายใหม่"
G11 = "No such gap or group. / ไม่พบรายการนี้"
G8 = "{gid} dismissed. / ปิด {gid} แล้ว"
G12 = "{gid} is being built or shipped; cancel the code task first. / {gid} กำลังสร้างหรือส่งมอบอยู่ ยกเลิกงานโค้ดก่อน"
G13 = "{gid} is already {status}. / {gid} อยู่ในสถานะ {status} แล้ว"
G14 = "Access gaps need a permission or secret, not code. / ช่องว่างด้านสิทธิ์ต้องให้สิทธิ์หรือรหัส ไม่ใช่เขียนโค้ด"
G18 = ("GAP-{n} cannot be moved out: it is ungrouped, a signal gap, or the only gap in its group. / "
       "ย้าย GAP-{n} ออกไม่ได้ เพราะยังไม่อยู่ในกลุ่ม เป็นรายการจากสัญญาณระบบ หรือเป็นรายการเดียวในกลุ่ม")
G19 = "GAP-{n} moved out of {gid} into {new}. / ย้าย GAP-{n} ออกจาก {gid} ไปที่ {new} แล้ว"
G15 = "Gap tracking is not available. / ระบบบันทึกช่องว่างยังไม่พร้อม"
G16 = "No gaps. / ไม่มีรายการ"
STATUS = ["active", "open", "building", "shipped", "live", "failed", "parked", "dismissed", "all"]
_ACTIVE = ("open", "failed", "building", "shipped")
_LINES = 20


async def _gate(app, interaction, cmd: str):
    """-> (actor, GapService) or None after one reply."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    svc = getattr(app.ctx, "gaps", None)
    if svc is None:
        _deny_log(app, cmd, actor, "gaps_unavailable")
        await _say(interaction, G15)
        return None
    return actor, svc


async def _founder(app, interaction, cmd: str):
    got = await _gate(app, interaction, cmd)
    if got and not await is_owner(app.cfg, app.ctx.approver_policy, got[0]):
        _deny_log(app, cmd, got[0], "not_owner")
        await _say(interaction, G9)
        return None
    return got


def _one(s) -> str:
    return " ".join(str(s or "").split())[:80]


async def gap_list(app, interaction, status: str = "active") -> None:
    got = await _gate(app, interaction, "gap_list")
    if got is None:
        return
    actor, st = got[0], app.ctx.settings
    founder, cur = await is_owner(app.cfg, app.ctx.approver_policy, actor), None
    if not founder:
        if not await app.ctx.approver_policy.is_approver(actor):
            _deny_log(app, "gap_list", actor, "not_allowed")
            return await _say(interaction, G9)
        cur = await st.dept_for_channel(getattr(interaction.channel, "parent_id", None) or interaction.channel_id)  # a thread uses its parent
        if cur is None:
            _deny_log(app, "gap_list", actor, "no_dept")
            return await _say(interaction, G10)
    status = status if status in STATUS else "active"
    cond = "1" if status == "all" else "status IN (%s)" % ",".join(f"'{x}'" for x in (_ACTIVE if status == "active" else (status,)))  # constants only
    cols = "id, group_id, kind, source, need, tainted, is_founder, channel_id, thread_id, requester_id"
    db = app.ctx.db
    groups = await db.fetch(f"SELECT p.*, t.pr_url FROM gap_groups p LEFT JOIN code_tasks t ON t.code = p.code WHERE {cond.replace('status', 'p.status')} ORDER BY p.id DESC LIMIT 200")
    gaps = await db.fetch(f"SELECT {cols} FROM gaps WHERE group_id IN (SELECT id FROM gap_groups WHERE {cond}) ORDER BY id DESC LIMIT 2000")  # shortcut: counts cap at 2000 rows
    loose = await db.fetch(f"SELECT {cols} FROM gaps WHERE group_id IS NULL ORDER BY id DESC LIMIT 200") if status in ("active", "open", "all") else []
    seen: dict = {}

    async def visible(g) -> bool:
        if founder:
            return True
        cid = g["channel_id"]
        ch = app.intake.get_channel(cid) if cid is not None and not g["is_founder"] else None
        if ch is None or isinstance(ch, discord.DMChannel):
            return False
        key = (cid, g["thread_id"])
        if key not in seen:
            d = await st.dept_for_channel(cid)
            if d is None and g["thread_id"]:
                t = app.intake.get_channel(g["thread_id"])
                d = await st.dept_for_channel(t.parent_id) if t is not None and getattr(t, "parent_id", None) else None
            seen[key] = d == cur
        return seen[key]

    out = []
    for p in groups:
        gs = [g for g in gaps if g["group_id"] == p["id"] and await visible(g)]
        if gs or founder:
            out.append((gs[0]["id"] if gs else 0, f"GG-{p['id']} {p['kind']} {p['status']} reports={len(gs)} "
                        f"people={len({g['requester_id'] for g in gs if g['requester_id']})} attempts={p['attempts']} PR={p['pr_url'] or '-'}"
                        f" need: {_one(gs[0]['need']) if gs else '-'}"))
    for g in loose:
        if await visible(g):
            out.append((g["id"], f"GAP-{g['id']} {g['kind']} {g['source']} tainted={'yes' if g['tainted'] else 'no'} need: {_one(g['need'])}"))
    out.sort(key=lambda x: -x[0])
    text = ""
    for _, t in out[:_LINES]:
        if len(text) + len(t) + 1 > 2000:  # drop whole lines, never cut one
            break
        text += t + "\n"
    await _say(interaction, text.rstrip() or G16)


async def gap_build(app, interaction, ref: str, confirm: str | None = None) -> None:
    got = await _founder(app, interaction, "gap_build")
    if got is None:
        return
    actor, svc = got
    gs = await svc.build_goal(ref)
    if isinstance(gs, str):
        _deny_log(app, "gap_build", actor, gs)
        return await _say(interaction, G11 if gs == "gap_unknown" else G14 if gs == "gap_access" else G6.format(token=gs))
    b = gs.goal.encode("utf-8")
    h, gid = hashlib.sha256(b).hexdigest()[:6], f"GG-{gs.group_id}"
    if confirm != h:  # first step, or the goal changed (or a malformed code): show the card again
        card = G4.format(gid=gid, h=h, tool=f" (tool: self_{gs.tool_name})" if gs.tool_name else "")
        await interaction.response.send_message(mask_secrets(card if confirm is None else G7 + "\n" + card)[:2000], ephemeral=True,
                                                file=discord.File(io.BytesIO(b), filename="goal.txt"))  # the bytes that would be dispatched
        return
    code, agent = getattr(app.ctx, "code", None), app.ctx.personas.get("praw") if getattr(app.ctx, "personas", None) else None
    if code is None or agent is None:
        _deny_log(app, "gap_build", actor, "not_configured")
        return await _say(interaction, G6.format(token="not_configured"))
    await interaction.response.defer(ephemeral=True)  # start_grow (claim, workspace, job) can pass Discord's 3 s reply window
    r = await code.start_grow(GrowCtx(agent, "human_message", actor, "discord", int(actor.user_id), interaction.channel_id, None),
                              {"target": "self", "goal": gs.goal}, gs)
    if not r.ok:
        _deny_log(app, "gap_build", actor, "start_refused")
    await interaction.followup.send(mask_secrets(G5.format(code=r.data["code"], gid=gid) if r.ok else G6.format(token=r.error))[:2000],
                                    ephemeral=True)


_REF = re.compile(r"(GG|GAP)-(\d{1,9})")


async def _group(db, ref: str):
    """-> (GG-<id>, status) of the group a GG-/GAP- ref points at; (ref, None) when there is none."""
    m = _REF.fullmatch((ref or "").strip().upper())
    r = m and await db.fetchrow("SELECT id, status FROM gap_groups WHERE id=?1" if m[1] == "GG" else
                                "SELECT p.id, p.status FROM gaps g JOIN gap_groups p ON p.id = g.group_id WHERE g.id=?1", int(m[2]))
    return (f"GG-{r['id']}", r["status"]) if r else (str(ref).strip().upper()[:24], None)


def _refusal(tok: str, gid, status) -> str:
    return (G12 if tok in ("group_busy", "slug_conflict") else G13 if tok == "group_closed" else G11).format(gid=gid, status=status)


async def gap_ungroup(app, interaction, ref: str) -> None:
    got = await _founder(app, interaction, "gap_ungroup")
    if got is None:
        return
    actor, svc = got
    m = re.fullmatch(r"GAP-(\d{1,9})", (ref or "").strip().upper())
    if m is None:
        return await _say(interaction, G11)
    n, db = int(m[1]), app.ctx.db
    old, _ = await _group(db, f"GAP-{n}")
    tok = await svc.ungroup(n, actor.user_id)
    if tok != "ok":
        _deny_log(app, "gap_ungroup", actor, tok)
        return await _say(interaction, G18.format(n=n) if tok == "cannot_move" else _refusal(tok, old, (await _group(db, f"GAP-{n}"))[1]))
    await _say(interaction, G19.format(n=n, gid=old, new=(await _group(db, f"GAP-{n}"))[0]))


async def gap_dismiss(app, interaction, ref: str, reason: str | None = None) -> None:
    got = await _founder(app, interaction, "gap_dismiss")
    if got is None:
        return
    actor, svc = got
    tok = await svc.dismiss(ref or "", (reason or "")[:200], actor.user_id)
    gid, status = await _group(app.ctx.db, ref or "")
    if tok != "ok":
        _deny_log(app, "gap_dismiss", actor, tok)
    await _say(interaction, G8.format(gid=gid) if tok == "ok" else _refusal(tok, gid, status))


def register_gap_commands(app) -> None:
    g = discord.SlashCommandGroup("gap", "Capability gaps")

    @g.command(name="list", description="List capability gaps")
    async def _l(ctx, status: discord.Option(str, "status", choices=STATUS, required=False) = "active"):  # noqa: F821
        await gap_list(app, ctx.interaction, status)

    @g.command(name="build", description="Start a self-grow code task for a gap or group (founders only)")
    async def _b(ctx, id: discord.Option(str, "GG-n or GAP-n", max_length=24),  # noqa: F821
                 confirm: discord.Option(str, "6-hex code from the card", required=False, max_length=16) = None):  # noqa: F821
        await gap_build(app, ctx.interaction, id, confirm)

    @g.command(name="ungroup", description="Move one gap out of its group (founders only)")
    async def _u(ctx, id: discord.Option(str, "GAP-n", max_length=24)):  # noqa: F821
        await gap_ungroup(app, ctx.interaction, id)

    @g.command(name="dismiss", description="Dismiss a gap or group (founders only)")
    async def _d(ctx, id: discord.Option(str, "GG-n or GAP-n", max_length=24),  # noqa: F821
                 reason: discord.Option(str, "reason", required=False, max_length=200) = None):  # noqa: F821
        await gap_dismiss(app, ctx.interaction, id, reason)

    app.intake.add_application_command(g)
