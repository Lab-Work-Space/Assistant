"""/code list|show|cancel (spec 3.11): settings channel + fresh approver via _setting_gate, ephemeral, <= 1900 chars.
Output is code, status, owner/repo, branch, PR, cost, error, runs and dates only; never goal, summary or args."""
import re

import discord

from core.discord.commands import _deny_log, _say, _setting_gate

_MAX = 1900
_CODE = re.compile(r"^CT-[A-Z]{2,4}-[0-9]{4,}$")
_UNAVAILABLE = "Code tasks are not configured. / ยังไม่ได้ตั้งค่า code task"
_BAD = "Invalid input. / ข้อมูลไม่ถูกต้อง"
_NOT_FOUND = "Not found. / ไม่พบ"
_CANCEL = {"ok": "Cancelled. / ยกเลิกแล้ว", "busy": "Task is busy; try again shortly. / งานกำลังทำอยู่ ลองใหม่ภายหลัง",
           "not_found": _NOT_FOUND, "closed": "Task is already closed. / งานปิดไปแล้ว",
           "ok_pr_open": "Cancelled, but the pull request is still open; close it on GitHub. / ยกเลิกแล้ว แต่ PR ยังเปิดอยู่ ให้ปิดบน GitHub"}  # S13
_TOKEN = re.compile(r"^self_[a-z_]{1,35}$")  # a SelfPrError.code from the PR close or branch delete: the task is cancelled anyway


def _cancel_text(r) -> str:
    if r in _CANCEL:
        return _CANCEL[r]
    return f"Cancelled, but GitHub cleanup failed ({r}); check the PR and the fork branch. / ยกเลิกแล้ว แต่ล้างบน GitHub ไม่สำเร็จ ({r})" if isinstance(r, str) and _TOKEN.fullmatch(r) else _BAD


def _line(r: dict) -> str:
    pr = f"#{r['pr_number']}" if r.get("pr_number") else "-"
    return (f"{r.get('code')} {r.get('status', '-')} {r.get('owner')}/{r.get('repo')} {r.get('branch') or '-'} {pr} "
            f"${(r.get('cost_micro_usd') or 0) / 1_000_000:.4f}")


def _detail(r: dict) -> str:
    return (_line(r) + f"\nError: {r.get('error') or 'none'}\nRuns: {r.get('runs', 0)}"
            f"\nTarget: {r.get('target') or 'repo'}\nTier: {r.get('tier') or '-'}\nDeploy: {r.get('deploy') or '-'}"
            f"\nTaint: {'tainted' if r.get('tainted') else 'clean'}\nCreated: {r.get('created_at', '-')}\nUpdated: {r.get('updated_at', '-')}\nActivity: {r.get('activity_at', '-')}")[:_MAX]


async def _svc(app, interaction, cmd: str):
    """Gate, then the service. -> (actor, service) or None after replying."""
    actor = await _setting_gate(app, interaction, cmd, None)
    if actor is None:
        return None
    svc = getattr(app.ctx, "code", None)
    if svc is None:
        _deny_log(app, cmd, actor, "code_unavailable")
        await _say(interaction, _UNAVAILABLE)
        return None
    return actor, svc


async def code_list(app, interaction) -> None:
    got = await _svc(app, interaction, "code_list")
    if got:
        rows = await got[1].list_rows(limit=20)
        await _say(interaction, "\n".join(_line(r) for r in rows)[:_MAX] if rows else "No code tasks. / ยังไม่มี code task")


async def code_show(app, interaction, code: str) -> None:
    got = await _svc(app, interaction, "code_show")
    if got is None:
        return
    if not _CODE.fullmatch(code or ""):
        return await _say(interaction, _BAD)
    r = await got[1].show_row(code)
    await _say(interaction, _detail(r) if r else _NOT_FOUND)


async def code_cancel(app, interaction, code: str) -> None:
    got = await _svc(app, interaction, "code_cancel")
    if got is None:
        return
    if not _CODE.fullmatch(code or ""):
        return await _say(interaction, _BAD)
    await _say(interaction, _cancel_text(await got[1].cancel(code, got[0].ref)))


def register_code_commands(app) -> None:
    g = discord.SlashCommandGroup("code", "AI code tasks")
    cd = lambda: discord.Option(str, "CT code", max_length=24)  # noqa: E731

    @g.command(name="list", description="List recent code tasks (settings channel, approver role)")
    async def _l(ctx):
        await code_list(app, ctx.interaction)

    @g.command(name="show", description="Show one code task")
    async def _s(ctx, code: cd()):  # noqa: F821
        await code_show(app, ctx.interaction, code)

    @g.command(name="cancel", description="Cancel a code task")
    async def _c(ctx, code: cd()):  # noqa: F821
        await code_cancel(app, ctx.interaction, code)

    app.intake.add_application_command(g)
