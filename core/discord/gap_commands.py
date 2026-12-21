"""/gap list|build|ungroup|dismiss (spec 3.10). Every handler: _start, G15 when ctx.gaps is None, ephemeral _say, denials via _deny_log.
Output carries gap ids, kinds, statuses and masked needs only; never person ids."""
import discord

from core.approvals.service import is_owner
from core.discord.commands import _deny_log, _say, _start

G9 = "Only founders can do this. / เฉพาะ Founder เท่านั้นที่ทำได้"
G10 = "Run /gap list in your department channel, or ask a founder. / ใช้ /gap list ในช่องของแผนกคุณ หรือให้ Founder ดู"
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


def register_gap_commands(app) -> None:
    g = discord.SlashCommandGroup("gap", "Capability gaps")

    @g.command(name="list", description="List capability gaps")
    async def _l(ctx, status: discord.Option(str, "status", choices=STATUS, required=False) = "active"):  # noqa: F821
        await gap_list(app, ctx.interaction, status)

    app.intake.add_application_command(g)
