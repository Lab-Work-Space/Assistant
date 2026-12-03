"""Loop-breaker notifier + /budget view + /loop commands + weekly-scan alert (spec 3.11, 10.7.7, 12.5, OQ-8; TASK-018B, TASK-067).
Admin posts go to ADMIN_NOTIFY_CHANNEL_ID with fixed text; only the approver role may be pinged."""
import asyncio
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord

from core.budget import repo
from core.budget.guard import GATE
from core.budget.report import month_text, usd as _usd
from core.discord.allowlist import refuse
from core.functions.logs.masking import mask_secrets
from core.interfaces import Actor

_RULE_TEXT = {"repeat", "human_gap", "spend", "jobs_cancelled"}  # G067-05: notice text comes only from this fixed set
SCOPE_NOTICE = ("Agents paused here (loop breaker: {rule}). Post a text message to continue. / "
                "หยุดเอเจนต์ชั่วคราว พิมพ์ข้อความเพื่อให้ทำงานต่อ")
NOT_APPROVER = "Only the approver role can do this. / เฉพาะผู้อนุมัติเท่านั้น"
REFUSED = "Refused. / ปฏิเสธคำสั่ง"


def make_notifier(app):
    """LoopGuard.notifier: (scope|None, rule). Constant text only. The System channel pings the approver role; the
    scope notice (intake client) mentions nobody. Raises on failure; LoopGuard logs loop.notice_failed."""
    async def notify(scope: int | None, rule: str) -> None:
        if rule not in _RULE_TEXT:
            raise RuntimeError("notify_unavailable")
        err = None
        if scope is not None:  # the pause must be visible in the scope even when the System channel is down
            try:
                sc = app.intake.get_channel(int(scope)) or await app.intake.fetch_channel(int(scope))
                await sc.send(content=SCOPE_NOTICE.format(rule=rule), allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:
                err = e
        ch = app.system_channel  # 12.14.6: only System posts here; no Praw fallback
        rid = app.gate.approver_role_id
        if ch is None or rid is None:
            raise RuntimeError("notify_unavailable")
        where = f"<#{int(scope)}>" if scope is not None else "process-wide"
        await ch.send(content=f"<@&{rid}> loop breaker: {rule} in {where}",
                      allowed_mentions=discord.AllowedMentions(roles=[discord.Object(id=rid)], users=False,
                                                               everyone=False, replied_user=False))
        if err is not None:
            raise err
    return notify


# -- /budget, /loop ------------------------------------------------------------------------------------------
async def _say(interaction, text: str) -> None:
    await interaction.response.send_message(mask_secrets(text)[:2000], ephemeral=True)


def _origin_ok(app, interaction) -> bool:
    """G2-07: a real guild slash-command interaction, and the policy is the Discord one."""
    u = getattr(interaction, "user", None)
    return (getattr(interaction, "type", None) == discord.InteractionType.application_command
            and isinstance(getattr(u, "id", None), int) and not getattr(u, "bot", False)
            and getattr(interaction, "guild_id", None) == app.cfg.discord_guild_id
            and getattr(app.ctx.approver_policy, "surface", None) == "discord")


async def _approver(app, interaction):
    """Origin check plus a fresh approver check, fail closed. -> (actor, None) or (actor|None, 'origin'|'not_approver')."""
    if not _origin_ok(app, interaction):
        return None, "origin"
    u = interaction.user
    actor = Actor("discord", str(u.id), getattr(u, "display_name", ""))
    try:
        ok = await app.ctx.approver_policy.is_approver(actor)
    except Exception:
        ok = False
    return actor, (None if ok else "not_approver")


async def _budget_actor(app, interaction, cmd: str):
    """G1T082-02: /budget is approver-only; refusals log budget.command_refused. Returns the actor or None."""
    actor, why = await _approver(app, interaction)
    if why is None:
        return actor
    app.log.write_log("budget", "budget.command_refused", "WARNING", cmd=cmd, reason=why, **({"by": actor.ref} if actor else {}))
    if why == "origin":
        await refuse(interaction)
    else:
        await _say(interaction, NOT_APPROVER)
    return None


async def budget_view(app, interaction, agent: str | None = None) -> None:
    if not await _budget_actor(app, interaction, "view"):
        return
    ctx, c = app.ctx, app.cfg
    ids = [p.id for p in ctx.personas.all()] + [GATE]
    if agent is not None:
        if agent not in ids:
            return await _say(interaction, "Unknown agent. / ไม่พบเอเจนต์")
        ids = [agent]
    now = datetime.now(ZoneInfo(c.app_timezone))
    day = now.date()
    lines = [f"{a}: {_usd(await repo.spent(ctx.db, a, day))} today" for a in ids]
    reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    await _say(interaction, "\n".join(lines) + f"\nresets {reset:%Y-%m-%d %H:%M} {c.app_timezone}")


async def budget_month(app, interaction) -> None:
    if not await _budget_actor(app, interaction, "month"):
        return
    today = datetime.now(ZoneInfo(app.cfg.app_timezone)).date()
    await _say(interaction, await month_text(app.ctx.db, today.replace(day=1), today, f"{today:%Y-%m}"))


async def _loop_actor(app, interaction, cmd: str):
    """Origin check plus a fresh approver check (G2-07). Replies and returns None when refused."""
    actor, why = await _approver(app, interaction)
    if why == "origin":
        app.log.write_log("loop", "loop.command_refused", "WARNING", cmd=cmd, reason="origin")
        await refuse(interaction)
        return None
    if why or getattr(app.ctx, "loopguard", None) is None:
        app.log.write_log("loop", "loop.command_refused", "WARNING", cmd=cmd, by=actor.ref, reason="not_approver")
        await _say(interaction, NOT_APPROVER)
        return None
    return actor


async def loop_status(app, interaction) -> None:
    if await _loop_actor(app, interaction, "status"):
        st = app.ctx.loopguard.status()
        scopes = ", ".join(f"<#{k}>: {v}" for k, v in st["scopes"].items()) or "none"
        await _say(interaction, f"Global pause: {st['global'] or 'none'}\nPaused scopes: {scopes}\n"
                                f"Spend, last 10 min: {_usd(st['spent_micro'])}")


async def loop_resume(app, interaction) -> None:
    actor = await _loop_actor(app, interaction, "resume")
    if actor:
        await app.ctx.loopguard.resume(actor.ref)
        await _say(interaction, "Resumed. / ทำงานต่อแล้ว")


def register_budget(app) -> None:
    """Guild-scoped on the intake client only (12.2). Call once from setup_discord; attaches the loop notifier."""
    g = discord.SlashCommandGroup("budget", "Agent spend (approver role)")

    @g.command(name="view", description="Show spend today")
    async def view(ctx, agent: discord.Option(str, "agent id", required=False) = None):  # noqa: F821
        await budget_view(app, ctx.interaction, agent)

    @g.command(name="month", description="Show spend this month")
    async def month(ctx):
        await budget_month(app, ctx.interaction)

    lp = discord.SlashCommandGroup("loop", "Loop breaker (approver role)")

    @lp.command(name="status", description="Show loop breaker pauses")
    async def status(ctx):
        await loop_status(app, ctx.interaction)

    @lp.command(name="resume", description="Resume all paused agents")
    async def resume(ctx):
        await loop_resume(app, ctx.interaction)

    app.intake.add_application_command(g)
    app.intake.add_application_command(lp)
    if getattr(app.ctx, "loopguard", None) is not None:
        app.ctx.loopguard.notifier = make_notifier(app)
    if getattr(app.ctx, "spend", None) is not None:  # TASK-082: daily summary + alert loop
        app.ctx.spend.app = app
        app.ctx.spend.start()
    if getattr(app.ctx, "library", None) is not None:  # TASK-083: Drive copy loop; scope lookups need the live client
        app.ctx.library.app = app
        app.ctx.library.start()


# -- weekly scan alert (OQ-8) --------------------------------------------------------------------------------
_UNIT, _STATUS = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$"), re.compile(r"^[A-Za-z0-9_-]{1,16}$")


def scan_text(unit: str, status: str) -> str:
    """Only the unit name and exit status, validated; nothing else from scan output (10.4)."""
    if not _UNIT.fullmatch(unit or "") or not _STATUS.fullmatch(status or ""):
        raise ValueError("invalid_scan_alert")
    return f"weekly scan failed: {unit} (exit {status})"


def _http_post(token: str, channel_id: int, text: str) -> None:
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{channel_id}/messages", method="POST",
        data=json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode(),
        headers={"Authorization": f"Bot {token}", "Content-Type": "application/json", "User-Agent": "employee-audit (0)"})
    urllib.request.urlopen(req, timeout=10).close()


def post_scan_alert(config, unit: str, status: str, post=_http_post) -> None:
    token = config.system_token
    if not token:
        raise RuntimeError("missing_system_token")
    post(token, config.admin_notify_channel_id, scan_text(unit, status))


def main(argv=None) -> int:
    """python -m core.discord.notifier scan-failed <unit> <exit-status> --env-file PATH. Exit 0 sent, 1 failed (code only)."""
    from core.config import Config, parse_env_file
    a = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(a) != 5 or a[0] != "scan-failed" or a[3] != "--env-file":
            raise ValueError("usage")
        post_scan_alert(Config.load(parse_env_file(a[4])), a[1], a[2])
        return 0
    except Exception as e:
        print(f"scan_alert_failed:{type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
