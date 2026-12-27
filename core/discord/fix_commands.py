"""/fix status|stop|resume|retry|dismiss (spec 15.3). Founders only, one ephemeral reply, denials via _deny_log.
stop and resume never read the switch."""
from zoneinfo import ZoneInfo

import discord

from core.approvals.service import is_owner
from core.code.service import fix_stopped
from core.discord.commands import _deny_log, _start
from core.discord.fix_notices import FixSurface
from core.functions.logs.masking import mask_secrets
from core.growth.fixes import FIX_DAY_MAX, SWITCH, revert_pending
from core.projects.render import esc_card

NOT_FOUNDER = "เฉพาะ Founder เท่านั้นที่ทำได้"
NOT_READY = "ระบบแก้ข้อผิดพลาดยังไม่พร้อม"
UNKNOWN = "ไม่พบ FG-{id}"
BUSY = "FG-{id} กำลังทำงานอยู่ ใช้ /code cancel ก่อน"
REVERTING = "FG-{id} กำลังย้อนโค้ดอยู่ รอให้ PR ที่ย้อนกลับถูก merge หรือปิดก่อน"
STATE = "FG-{id} อยู่ในสถานะ {status} แล้ว"  # spec 15.3 has no text for this: the pattern of /gap
STOPPED, ALREADY_STOPPED = "หยุดการแก้อัตโนมัติแล้ว", "หยุดอยู่แล้ว"
RESUMED, NOT_STOPPED = "เปิดการแก้อัตโนมัติแล้ว", "ไม่ได้หยุดอยู่"
RETRY, DISMISSED = "FG-{id} จะถูกตรวจใหม่", "ปิด FG-{id} แล้ว"
STATUS = "สถานะ: {on} หยุดอยู่: {stop} วันนี้แก้ {n}/{max} ใช้ไป ${usd:.2f}"
UNKNOWN_REASON = "ไม่ทราบสาเหตุ"
STOP_TH = {"recurred": "ข้อผิดพลาดเดิมกลับมาภายใน 7 วัน", "new_error": "มีข้อผิดพลาดใหม่ภายใน 30 นาทีหลังอัปเดต",
           "rolled_back": "ระบบย้อนเวอร์ชันหลังอัปเดต", "ci_failed": "CI บน master ไม่ผ่าน", "not_live": "แก้แล้วแต่ไม่ขึ้นระบบ",
           "founder": "Founder สั่งหยุด"}
_LINE = 110  # 15 lines and the header stay inside Discord's 2000
_IN_FIX = ("building", "review", "pr")  # a task runs, also in review_wait, where the code task reads "failed"
# a revert, or a task not yet cancelled, can run for a group in any state
_RUNNING = ("SELECT t.kind FROM fix_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.group_id=?1 "
            "AND c.status IN ('cloning','running','shipping','open') ORDER BY t.kind LIMIT 1")
_AUDIT = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
          "VALUES ('code',?1,?2,?3,?4,?5,?6)")


def _today(ctx) -> str:
    return ctx.fixes.now().astimezone(ZoneInfo(ctx.config.app_timezone)).date().isoformat()  # the day of FixService._fix


async def _say(interaction, text: str) -> None:
    await interaction.followup.send(mask_secrets(text)[:2000], ephemeral=True)


async def _founder(app, interaction, cmd: str):
    """-> (actor, FixService) or None after one reply."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    await interaction.response.defer(ephemeral=True)  # the Founder lookup and stop() can pass Discord's 3 s reply window
    svc = getattr(app.ctx, "fixes", None)
    if svc is None:
        why, text = "fixes_unavailable", NOT_READY
    elif not await is_owner(app.cfg, app.ctx.approver_policy, actor):
        why, text = "not_owner", NOT_FOUNDER
    else:
        return actor, svc
    _deny_log(app, cmd, actor, why)
    await _say(interaction, text)
    return None


async def fix_status(app, interaction) -> None:
    got = await _founder(app, interaction, "fix_status")
    if got is None:
        return
    svc, ctx, db = got[1], app.ctx, app.ctx.db
    stop = "ไม่"
    if await fix_stopped(db):
        try:  # why, never whether
            why = await db.fetchrow("SELECT reason, group_id FROM fix_state WHERE id=1")
        except Exception:
            why = None
        stop = STOP_TH.get(why and why["reason"], UNKNOWN_REASON)
        if why and why["group_id"]:
            stop += f" (FG-{why['group_id']})"
    n = await db.fetchval("SELECT count(*) FROM fix_tasks WHERE kind='fix' AND day=?1", _today(ctx))
    out = [STATUS.format(on="on" if await ctx.settings.self_enabled(SWITCH) else "off", stop=stop, n=n, max=FIX_DAY_MAX,
                         usd=await svc.spent_micro() / 1_000_000)]
    # only columns whose CHECK allows no "@", "<" or backtick; model text and log lines stay out
    for g in await db.fetch("SELECT id, status, park_reason, system, event, token, hits FROM fix_groups WHERE status != 'settled' "
                            "ORDER BY last_at DESC, id DESC LIMIT 15"):
        state = f"{g['status']}/{g['park_reason']}" if g["park_reason"] else g["status"]
        out.append(esc_card(f"FG-{g['id']} {state} x{g['hits']} {g['system']} {g['event']} ({g['token']})", _LINE))
    await _say(interaction, "\n".join(out))


async def _audit(app, ref, action, field, old, new, actor) -> None:
    async with app.ctx.db.transaction() as tx:
        await tx.execute(_AUDIT, ref, action, field, old, new, actor.ref)


async def fix_stop(app, interaction) -> None:
    got = await _founder(app, interaction, "fix_stop")
    if got is None:
        return
    actor, svc = got
    did = await svc.stop("founder", None, actor.ref)
    if did:
        await _audit(app, "fix", "set", "fix.stopped", "0", "1", actor)
    await _say(interaction, STOPPED if did else ALREADY_STOPPED)


async def fix_resume(app, interaction) -> None:
    got = await _founder(app, interaction, "fix_resume")
    if got is None:
        return
    actor, svc = got
    did = await svc.resume(actor.ref)
    if did:
        await _audit(app, "fix", "set", "fix.stopped", "1", "0", actor)
    await _say(interaction, RESUMED if did else NOT_STOPPED)


async def _move(app, interaction, cmd: str, gid: int, allowed, sql: str, action: str, new: str, done: str) -> None:
    """One compare-and-set on the status read in the same transaction, with its audit row."""
    got = await _founder(app, interaction, cmd)
    if got is None:
        return
    actor = got[0]
    async with app.ctx.db.transaction() as tx:
        old = await tx.fetchval("SELECT status FROM fix_groups WHERE id=?1", gid)
        if old is None:
            why, text = "group_unknown", UNKNOWN.format(id=gid)
        elif old in _IN_FIX or (kind := await tx.fetchval(_RUNNING, gid)) == "fix":
            why, text = "group_busy", BUSY.format(id=gid)
        elif kind or await revert_pending(tx, gid):  # leaving `parked` now would drop the revert, or fix code that is about to go
            why, text = "group_reverting", REVERTING.format(id=gid)
        elif old not in allowed:
            why, text = "group_state", STATE.format(id=gid, status=old)
        elif not await tx.fetchval(sql, gid, old):
            why, text = "group_busy", BUSY.format(id=gid)
        else:
            why, text = None, done.format(id=gid)
            await tx.execute(_AUDIT, f"FG-{gid}", action, "fix", old, new, actor.ref)
    if why:
        _deny_log(app, cmd, actor, why)
    await _say(interaction, text)


_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_TO_NEW = ("UPDATE fix_groups SET status='new', attempts=0, cause=NULL, park_reason=NULL, verdict=NULL, settled_by=NULL, "
           f"reason=NULL, next_at=NULL, updated_at={_NOW} WHERE id=?1 AND status=?2 RETURNING 1")
_TO_DISMISSED = (f"UPDATE fix_groups SET status='dismissed', park_reason=NULL, next_at=NULL, updated_at={_NOW} "
                 "WHERE id=?1 AND status=?2 RETURNING 1")
_DISMISSABLE = ("new", "settled", "fault", "cause", "merged", "live", "parked")


async def fix_retry(app, interaction, gid: int) -> None:
    await _move(app, interaction, "fix_retry", gid, ("parked", "settled"), _TO_NEW, "request", "new", RETRY)


async def fix_dismiss(app, interaction, gid: int) -> None:
    await _move(app, interaction, "fix_dismiss", gid, _DISMISSABLE, _TO_DISMISSED, "cancel", "dismissed", DISMISSED)


def register_fix_commands(app) -> None:
    if getattr(app.ctx, "fixes", None) is not None:
        app.ctx.fixes.surface = FixSurface(app)
    g = discord.SlashCommandGroup("fix", "Fixes from the logs (founders only)")
    Id = lambda: discord.Option(int, "n of FG-n", min_value=1)  # noqa: E731

    @g.command(name="status", description="Switch, stop, today's fixes and the open fault groups")
    async def _st(ctx):
        await fix_status(app, ctx.interaction)

    @g.command(name="stop", description="Stop automatic fixing")
    async def _sp(ctx):
        await fix_stop(app, ctx.interaction)

    @g.command(name="resume", description="Allow automatic fixing again")
    async def _rs(ctx):
        await fix_resume(app, ctx.interaction)

    @g.command(name="retry", description="Look at a parked or settled group again")
    async def _rt(ctx, id: Id()):  # noqa: F821
        await fix_retry(app, ctx.interaction, id)

    @g.command(name="dismiss", description="Close a fault group")
    async def _d(ctx, id: Id()):  # noqa: F821
        await fix_dismiss(app, ctx.interaction, id)

    app.intake.add_application_command(g)
