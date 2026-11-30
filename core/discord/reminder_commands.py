"""/remind list|cancel (TASK-066 spec 3.8): guild-only, ephemeral. list shows the caller's own rows only. cancel allows the owner or a
fresh approver; not found and not allowed give the same DENIED reply, and any failure of the check fails closed."""
import discord

from core.discord.commands import DENIED, _deny_log, _say, _start
from core.functions.logs.masking import mask_secrets
from core.discord.split import split_message
from core.reminders.service import CODE_RE

CODE_MAX = 24


async def remind_list(app, interaction) -> None:
    actor = await _start(app, interaction, "remind_list")
    if actor is None:
        return
    svc = app.ctx.reminders
    rows = await svc.list_rows(int(actor.user_id))
    parts = split_message(mask_secrets("\n".join(svc.line(r) for r in rows)) or "No active reminders. / ไม่มีนัดหมาย")
    await _say(interaction, parts[0])
    for p in parts[1:]:
        await interaction.followup.send(p, ephemeral=True)


async def remind_cancel(app, interaction, code: str) -> None:
    actor = await _start(app, interaction, "remind_cancel")
    if actor is None:
        return
    svc, rid, row = app.ctx.reminders, None, None
    m = CODE_RE.fullmatch((code or "").strip().upper()) if len(code or "") <= CODE_MAX else None
    if m:
        rid = int(m.group(1))
        row = await app.ctx.db.fetchrow("SELECT id, owner_user_id FROM reminders WHERE id=?1", rid)
    if row is None:
        _deny_log(app, "remind_cancel", actor, "not_found")
        return await _say(interaction, DENIED)
    try:
        own = str(row["owner_user_id"]) == actor.user_id
        ok = own or await app.ctx.approver_policy.is_approver(actor)
    except Exception:  # fail closed, same reply
        ok, own = False, False
    if not ok:
        _deny_log(app, "remind_cancel", actor, "not_allowed")
        return await _say(interaction, DENIED)
    n = await svc.cancel_row(rid, actor.ref, None)
    if n == 0:
        return await _say(interaction, "Already closed. / ปิดไปแล้ว")
    app.log.write_log("reminders", "reminder.cancelled", "INFO", code=f"RM-{rid:04d}", by=actor.ref, reason="owner" if own else "approver")
    await _say(interaction, f"RM-{rid:04d} cancelled. / ยกเลิกแล้ว")
    if not own:  # OQ-6: one DM to the owner; a failure is only logged
        await svc.notify_cancelled(int(row["owner_user_id"]), rid)


def register_reminder_commands(app) -> None:
    g = discord.SlashCommandGroup("remind", "Reminders and appointments")

    @g.command(name="list", description="List your active reminders")
    async def _l(ctx):
        await remind_list(app, ctx.interaction)

    @g.command(name="cancel", description="Cancel a reminder by code (yours, or any as approver)")
    async def _c(ctx, code: discord.Option(str, "RM code", max_length=CODE_MAX)):  # noqa: F821
        await remind_cancel(app, ctx.interaction, code)

    app.intake.add_application_command(g)
