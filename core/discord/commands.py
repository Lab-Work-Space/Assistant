"""Slash commands /task, /approval (spec R8) and /setting (R9). Registered on the intake client next to /budget; the
global cmd_gate check runs first. No listeners here (T031-08). Codes are bounded (24) and never autocompleted, the requester
match comes from the DB before any fresh approver lookup, and every denial is one enumeration-safe ephemeral line."""
import asyncio
import os
import re
import signal
import socket
import threading

import discord

from core.agents.messages import SPEND_CEILING
from core.approvals.service import is_owner
from core.discord import strings
from core.discord.allowlist import refuse
from core.discord.approver import actor_from_interaction
from core.discord.client import RESTART_COOLDOWN_S, RESTART_DEADLINE_S, RESTART_EXIT
from core.discord.notifier import _origin_ok
from core.discord.split import split_message
from core.functions.logs.masking import mask_secrets
from core.settings.service import KEYS, SettingsError
from core.tasks.access import CODE_MAX, TASK_CODE_RE, is_task_creator
from core.tasks.brainstorm import ThreadError
from core.tasks.repo import Repo

DENIED = "Not found or not allowed. / ไม่พบหรือไม่มีสิทธิ์"
_TASK = TASK_CODE_RE
_APR = re.compile(r"^APR-[A-Z]{2,4}-[0-9]{4,}$")
VALUE_MAX = 256
FIELDS = ("title", "description", "priority", "due", "value_thb")
_SETTING_ERR = {"wrong_channel": "Use the settings channel. / ใช้ห้อง setting เท่านั้น",
                "settings_channel_unset": "Settings channel is not configured. / ยังไม่ได้ตั้งห้อง setting",
                "not_approver": "Only the approver role can change settings. / เฉพาะผู้อนุมัติเท่านั้น",
                "unknown_key": "Unknown setting key. / ไม่พบคีย์การตั้งค่า",
                "invalid_value": "Invalid value. / ค่าไม่ถูกต้อง"}
OWNER_ONLY = ("spend.daily_ceiling_cents",)  # G2T090-08: any change, set or reset
OWNER_ONLY_DENIED = "Only founders can change {key}. / เฉพาะ Founder เท่านั้นที่เปลี่ยน {key} ได้"
OWNER_ON = ("growth.self_grow.enabled", "code.self_enabled", "tools.self.enabled", "fixes.enabled", "projects.enabled", "qa.lenses", "staff.auto_hire", "fixes.auto_merge", "docs.enabled", "docs.in_projects")  # RT-B-01: only a Founder turns these on
GROW_ON_DENIED = "Only founders can turn on growth.self_grow.enabled. / เฉพาะ Founder เท่านั้นที่เปิด growth.self_grow.enabled ได้"  # G17
RESTART_OK = "Restarting now; back in about a minute. / กำลังรีสตาร์ท จะกลับมาในราว 1 นาที"
RESTART_DENIED = "Only founders can restart the bot. / เฉพาะ Founder เท่านั้นที่รีสตาร์ทบอทได้"
RESTART_COOLDOWN = "The bot restarted less than 5 minutes ago; try later. / เพิ่งรีสตาร์ทไปไม่ถึง 5 นาที โปรดรอสักครู่"
RESTART_IN_PROGRESS = "A restart is already in progress. / กำลังรีสตาร์ทอยู่แล้ว"
RESTART_UNAVAILABLE = "Restart unavailable; check the log. / ยังรีสตาร์ทไม่ได้ โปรดดู log"
RESTART_UNCONFIRMED = "Pick confirm: restart. / โปรดเลือก confirm: restart"
RESTART_PAUSED = "Paused by the loop breaker; resume it first. / ถูกหยุดโดยตัวกันลูปอยู่ โปรด resume ก่อน"
# Only Discord actors arm the cooldown (an agent/tool audit row cannot); one interval source: RESTART_COOLDOWN_S.
RESTART_SQL = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
               "SELECT 'tool','bot_restart','call','restart',NULL,NULL,?1 WHERE NOT EXISTS (SELECT 1 FROM audit_log "
               "WHERE scope='tool' AND ref='bot_restart' AND action='call' AND actor GLOB 'discord:*' "
               f"AND at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-{int(RESTART_COOLDOWN_S)} seconds')) RETURNING id")
_hard_exit = os._exit  # injectable for tests


def _deadline(app, exit_fn=None) -> None:
    """G2T081-03: worker process groups (start_new_session) would outlive os._exit; kill them first.
    exit_fn is bound when the timer is armed, so a test's patched _hard_exit stays in force after teardown."""
    for proc in list(getattr(getattr(app.ctx, "jobs", None), "_procs", {}).values()):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
    (exit_fn or _hard_exit)(RESTART_EXIT)


async def _say(interaction, text: str) -> None:
    await interaction.response.send_message(mask_secrets(text)[:2000], ephemeral=True)


def _by(actor) -> str:
    return actor.ref if actor is not None else "unknown"


def _deny_log(app, cmd: str, actor, reason: str) -> None:
    app.log.write_log("commands", "command.denied", "WARNING", kind=cmd, by=_by(actor), reason=reason)  # fixed tokens only


async def _start(app, interaction, cmd: str):
    """Origin + actor checks. Returns the Actor, or None after replying."""
    actor = actor_from_interaction(app, interaction) if _origin_ok(app, interaction) else None
    if actor is None:
        _deny_log(app, cmd, None, "origin")
        await refuse(interaction)
    return actor


async def _lookup(app, interaction, cmd: str, code: str, rx, table: str, creator):
    """-> (actor, row) when the caller may act on the row, else None after one ephemeral denial."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    code = (code or "").strip().upper()
    row = await app.ctx.db.fetchrow(f"SELECT * FROM {table} WHERE code=?1", code) if len(code) <= CODE_MAX and rx.fullmatch(code) else None
    if row is None:
        _deny_log(app, cmd, actor, "not_found")
    else:
        try:  # requester match first: no fetch_member
            ok, why = creator(row, actor) or await app.ctx.approver_policy.is_approver(actor), "not_allowed"
        except Exception:  # fail closed, same ephemeral reply (G2T031-04)
            ok, why = False, "approver_check_failed"
        if ok:
            return actor, row
        _deny_log(app, cmd, actor, why)
    await _say(interaction, DENIED)
    return None


def _task_creator(t, actor) -> bool:
    return is_task_creator(t, actor.user_id)


def _apr_creator(a, actor) -> bool:
    return a["human_user_id"] is not None and str(a["human_user_id"]) == actor.user_id


def _v(x) -> str:
    return "-" if x is None or x == "" else str(x)


async def task_show(app, interaction, code: str) -> None:
    got = await _lookup(app, interaction, "task_show", code, _TASK, "tasks", _task_creator)
    if got:
        t = got[1]
        v = t["value_thb"]
        await _say(interaction, f"{t['code']} {t['title']}\nStatus: {t['status']} | Dept: {_v(t['dept'])} | Assignee: "
                   f"{t['assignee_agent']}\nPriority: {_v(t['priority'])} | Due: {_v(t['due'])} | Value: "
                   f"{'-' if v is None else f'{v:,} THB'}\n{t['description'][:1200]}")


async def task_edit(app, interaction, code: str, field: str, value: str) -> None:
    got = await _lookup(app, interaction, "task_edit", code, _TASK, "tasks", _task_creator)
    if not got:
        return
    actor, t = got
    if field not in FIELDS or len(value or "") > VALUE_MAX:
        return await _say(interaction, "Invalid input. / ข้อมูลไม่ถูกต้อง")
    try:
        n = await app.ctx.task_service.edit(t, field, value, actor.ref)
    except ThreadError as e:
        return await _say(interaction, f"Invalid: {e.code}")
    await _say(interaction, f"{n['code']} updated: {field}. / แก้ไขแล้ว" if n else "Task is closed. / งานปิดแล้ว")


async def task_cancel(app, interaction, code: str, reason: str | None = None) -> None:
    got = await _lookup(app, interaction, "task_cancel", code, _TASK, "tasks", _task_creator)
    if got:
        n = await app.ctx.task_service.cancel(got[1], got[0].ref, (reason or "")[:200])
        await _say(interaction, f"{n['code']} cancelled. / ยกเลิกแล้ว" if n else "Task is closed. / งานปิดแล้ว")


async def approval_show(app, interaction, code: str) -> None:
    got = await _lookup(app, interaction, "approval_show", code, _APR, "approvals", _apr_creator)
    if got:
        a = got[1]
        v = a["value_thb"]
        await _say(interaction, f"{a['code']} {a['title']}\nStatus: {a['status']} | Level: {a['level']} | Dept: {a['dept']}\n"
                   f"Requested by: {a['requested_by']} | Priority: {_v(a['priority'])} | Due: {_v(a['due'])} | Value: "
                   f"{'-' if v is None else f'{v:,} THB'}\nRouting: {a['route_reason']} | Decided by: {_v(a['decided_by'])}\n"
                   f"{a['summary'][:1000]}")


async def approval_cancel(app, interaction, code: str, reason: str | None = None) -> None:
    got = await _lookup(app, interaction, "approval_cancel", code, _APR, "approvals", _apr_creator)
    if got:
        n = await app.ctx.approvals.cancel(got[1]["code"], got[0], (reason or "")[:200])
        await _say(interaction, f"{n['code']} cancelled. / ยกเลิกแล้ว" if n else "Nothing to cancel. / ไม่มีรายการให้ยกเลิก")


# -- /setting ------------------------------------------------------------------------------------------------
async def _setting_gate(app, interaction, cmd: str, key: str | None):
    """Settings channel exactly (no threads), fresh approver, known key. Returns the Actor or None after replying."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    sid = getattr(app.cfg, "settings_channel_id", None)
    reason = ("settings_channel_unset" if sid is None else "wrong_channel" if interaction.channel_id != sid else
              "not_approver" if not await app.ctx.approver_policy.is_approver(actor) else
              "unknown_key" if key is not None and key not in KEYS else None)
    if reason:
        app.log.write_log("settings", "settings.denied", "WARNING", id=key if key in KEYS else "unknown", by=actor.ref, reason=reason)
        await _say(interaction, _SETTING_ERR[reason])
        return None
    return actor


async def setting_view(app, interaction, key: str | None = None) -> None:
    if await _setting_gate(app, interaction, "setting_view", key):
        rows = await app.ctx.settings.view(key)
        parts = split_message(mask_secrets("\n".join(f"{k} = {v} ({src})" for k, v, src in rows)))
        await _say(interaction, parts[0] if parts else "")
        for p in parts[1:]:  # the full list passed Discord's 2000-char cap once tools.* grew; nothing is cut
            await interaction.followup.send(p, ephemeral=True)


async def _owner_only_ok(app, interaction, key: str, actor) -> bool:
    if key not in OWNER_ONLY or await is_owner(app.cfg, app.ctx.approver_policy, actor):
        return True
    app.log.write_log("settings", "settings.denied", "WARNING", id=key, by=actor.ref, reason="not_owner")
    await _say(interaction, OWNER_ONLY_DENIED.format(key=key))
    return False


async def setting_set(app, interaction, key: str, value: str) -> None:
    actor = await _setting_gate(app, interaction, "setting_set", key)
    if actor:
        if not await _owner_only_ok(app, interaction, key, actor):
            return
        value = (value or "")[:VALUE_MAX]  # RT-A-02: check the value that is stored
        if key in OWNER_ON and value.strip().lower() == "on" \
                and not await is_owner(app.cfg, app.ctx.approver_policy, actor):  # G1T089-07: only a Founder turns growth on
            app.log.write_log("settings", "settings.denied", "WARNING", id=key, by=actor.ref, reason="not_owner")
            return await _say(interaction, GROW_ON_DENIED.replace("growth.self_grow.enabled", key))
        try:
            old, new = await app.ctx.settings.set(key, value, actor.ref)
        except SettingsError as e:
            app.log.write_log("settings", "settings.denied", "WARNING", id=key, by=actor.ref, reason=e.code)
            return await _say(interaction, _SETTING_ERR[e.code])
        await _say(interaction, f"{key}: {old} -> {new}")


async def setting_reset(app, interaction, key: str) -> None:
    actor = await _setting_gate(app, interaction, "setting_reset", key)
    if actor and await _owner_only_ok(app, interaction, key, actor):
        await _say(interaction, f"{key} reset to {await app.ctx.settings.reset(key, actor.ref)}")


async def _over_ceiling(app, actor) -> bool:
    """Daily spend ceiling reached and the actor is not a Founder; fails open like Engine._over_ceiling."""
    fn = getattr(getattr(app.ctx, "budget", None), "over_ceiling", None)
    try:
        return bool(fn is not None and await fn() and not await is_owner(app.cfg, app.ctx.approver_policy, actor))
    except Exception:
        return False


async def huddle_start(app, interaction, topic: str, extra: str | None = None, extra2: str | None = None) -> None:
    actor = await _start(app, interaction, "huddle_start")
    if actor is None:
        return
    if await _over_ceiling(app, actor):  # G2T090-09: a huddle starts agent turns, so the RT-B-06 ceiling applies
        _deny_log(app, "huddle_start", actor, "spend_ceiling")
        return await _say(interaction, SPEND_CEILING)
    st, topic = app.ctx.settings, (topic or "").strip()[:200]
    code = await st.dept_for_channel(interaction.channel_id) if topic else None  # a thread id never matches
    if code is None:
        _deny_log(app, "huddle_start", actor, "not_dept_channel")
        return await _say(interaction, strings.huddle_reply("not_dept_channel"))
    await interaction.response.defer(ephemeral=True)  # thread creation can pass Discord's 3 s reply window

    async def say(text: str) -> None:
        await interaction.followup.send(mask_secrets(text)[:2000], ephemeral=True)
    try:
        r = await app.ctx.task_service.orch.start_huddle(
            guild_id=app.cfg.discord_guild_id, code=code, topic=topic, kind="human", by_id=actor.user_id,
            channel_id=interaction.channel_id, extras=[x.strip().lower() for x in (extra, extra2) if x and x.strip()])
    except ThreadError as e:
        _deny_log(app, "huddle_start", actor, e.code)
        link = f"<#{e.data['thread_id']}>" if e.data.get("thread_id") else ""
        return await say(strings.huddle_reply(e.code, n=e.data.get("fit", 0), link=link,
                                          persona=e.data.get("persona", ""), perm=e.data.get("perm", "")))
    await say(strings.huddle_reply("ok_start", link=f"<#{r['thread_id']}>"))


async def huddle_end(app, interaction) -> None:
    actor = await _start(app, interaction, "huddle_end")
    if actor is None:
        return
    orch = app.ctx.task_service.orch
    row = await orch.repo.by_thread(interaction.channel_id)
    if row is None or row["kind"] != "brainstorm":  # a task thread is never closed this way (G068-08)
        _deny_log(app, "huddle_end", actor, "not_in_huddle")
        return await _say(interaction, strings.huddle_reply("not_in_huddle"))
    await interaction.response.defer(ephemeral=True)  # a pause path cancels and posts the closed embed (G2T068-05)

    async def say(text: str) -> None:
        await interaction.followup.send(mask_secrets(text)[:2000], ephemeral=True)
    try:
        await orch.end_by_human(row, actor.ref)
    except ThreadError as e:
        return await say(strings.huddle_reply(e.code))
    await say(strings.huddle_reply("ok_end"))


async def restart(app, interaction, confirm: str) -> None:
    """TASK-081: founders only. Audit row first (atomic cooldown), then the SIGTERM shutdown path; supervisor relaunches on exit 75."""
    actor = await _start(app, interaction, "restart")
    if actor is None:
        return
    if confirm != "restart":
        _deny_log(app, "restart", actor, "unconfirmed")
        return await _say(interaction, RESTART_UNCONFIRMED)
    if not await is_owner(app.cfg, app.ctx.approver_policy, actor):
        _deny_log(app, "restart", actor, "not_owner")
        return await _say(interaction, RESTART_DENIED)
    lg = getattr(app.ctx, "loopguard", None)
    if lg is not None and getattr(lg, "global_rule", None) is not None:  # G2T081-02: a restart would clear the in-memory pause
        _deny_log(app, "restart", actor, "loop_paused")
        return await _say(interaction, RESTART_PAUSED)
    if getattr(app, "restarting", False) or getattr(app, "_closing", False):
        _deny_log(app, "restart", actor, "in_progress")
        return await _say(interaction, RESTART_IN_PROGRESS)
    app.restarting = True  # no await between the test and the set
    try:
        row = await app.ctx.db.fetchrow(RESTART_SQL, actor.ref)
    except Exception:
        app.restarting = False
        _deny_log(app, "restart", actor, "audit_failed")
        return await _say(interaction, RESTART_UNAVAILABLE)
    if row is None:
        app.restarting = False
        _deny_log(app, "restart", actor, "cooldown")
        return await _say(interaction, RESTART_COOLDOWN)
    try:  # the audit row exists: shutdown must run whatever happens below
        app.exit_code = RESTART_EXIT
        try:
            await _say(interaction, RESTART_OK)
        except Exception:
            pass
        app.log.write_log("commands", "bot.restart", "NOTICE", by=actor.ref, exit=RESTART_EXIT)
        await app._admin_line(f"restart: by {actor.ref} on {socket.gethostname()}")
    finally:
        t = threading.Timer(RESTART_DEADLINE_S, _deadline, (app, _hard_exit))  # a hung shutdown must not leave the bot offline
        t.daemon = True
        t.start()
        app._restart_task = asyncio.ensure_future(app.shutdown())


def register_commands(app) -> None:
    """Guild-scoped on the intake client only. Also injects the channel resolver into the settings service."""
    st = getattr(app.ctx, "settings", None)
    if st is not None:
        def channel_ok(cid: int) -> bool:
            g = app.intake.get_guild(app.cfg.discord_guild_id)
            ch = g.get_channel(cid) if g is not None else None
            return ch is not None and getattr(ch, "type", None) == discord.ChannelType.text and app.gate.channel_ok(ch)
        st.channel_ok, st.is_disabled = channel_ok, lambda pid: pid in app.disabled or pid not in app.bots

    Code = lambda: discord.Option(str, "work code", max_length=CODE_MAX)  # noqa: E731
    Why = lambda: discord.Option(str, "reason", required=False, max_length=200)  # noqa: E731
    t, a, s = (discord.SlashCommandGroup(n, d) for n, d in (("task", "Task codes"), ("approval", "Approval codes"),
                                                            ("setting", "Runtime settings")))

    @t.command(name="show", description="Show a task by code")
    async def _ts(ctx, code: Code()):  # noqa: F821
        await task_show(app, ctx.interaction, code)

    @t.command(name="edit", description="Edit an open task")
    async def _te(ctx, code: Code(), field: discord.Option(str, "field", choices=list(FIELDS)),  # noqa: F821
                  value: discord.Option(str, "new value", max_length=VALUE_MAX)):  # noqa: F821
        await task_edit(app, ctx.interaction, code, field, value)

    @t.command(name="cancel", description="Cancel a task (soft)")
    async def _tc(ctx, code: Code(), reason: Why() = None):  # noqa: F821
        await task_cancel(app, ctx.interaction, code, reason)

    @a.command(name="show", description="Show an approval by code")
    async def _as(ctx, code: Code()):  # noqa: F821
        await approval_show(app, ctx.interaction, code)

    @a.command(name="cancel", description="Cancel a pending approval (soft)")
    async def _ac(ctx, code: Code(), reason: Why() = None):  # noqa: F821
        await approval_cancel(app, ctx.interaction, code, reason)

    @s.command(name="view", description="View settings (settings channel, approver role)")
    async def _sv(ctx, key: discord.Option(str, "key", required=False, max_length=64) = None):  # noqa: F821
        await setting_view(app, ctx.interaction, key)

    @s.command(name="set", description="Change a setting (settings channel, approver role)")
    async def _ss(ctx, key: discord.Option(str, "key", max_length=64),  # noqa: F821
                  value: discord.Option(str, "value", max_length=VALUE_MAX)):  # noqa: F821
        await setting_set(app, ctx.interaction, key, value)

    @s.command(name="reset", description="Reset a setting to its default")
    async def _sr(ctx, key: discord.Option(str, "key", max_length=64)):  # noqa: F821
        await setting_reset(app, ctx.interaction, key)

    h = discord.SlashCommandGroup("huddle", "Department huddles")

    @h.command(name="start", description="Start an AI huddle in this department channel")
    async def _hs(ctx, topic: discord.Option(str, "topic", min_length=1, max_length=200),  # noqa: F821
                  extra: discord.Option(str, "extra persona id", required=False, max_length=32) = None,  # noqa: F821
                  extra2: discord.Option(str, "second extra persona id", required=False, max_length=32) = None):  # noqa: F821
        await huddle_start(app, ctx.interaction, topic, extra, extra2)

    @h.command(name="end", description="End the huddle in this thread")
    async def _he(ctx):
        await huddle_end(app, ctx.interaction)

    for g in (t, a, s, h):
        app.intake.add_application_command(g)

    @discord.slash_command(name="restart", description="Restart the bot (founders only)",
                           default_member_permissions=discord.Permissions(administrator=True))  # UI hint only; the handler decides
    async def _rs(ctx, confirm: discord.Option(str, "pick restart to confirm", choices=["restart"])):  # noqa: F821
        await restart(app, ctx.interaction, confirm)
    app.intake.add_application_command(_rs)

    from core.discord.growth_commands import register_growth_commands  # late: it imports this module
    register_growth_commands(app)
    from core.discord.mcp_commands import register_mcp_commands
    register_mcp_commands(app)
    from core.discord.artifact_commands import register_artifact_commands
    register_artifact_commands(app)
    from core.discord.code_commands import register_code_commands
    register_code_commands(app)
    from core.discord.gap_commands import register_gap_commands
    register_gap_commands(app)
    from core.discord.fix_commands import register_fix_commands
    register_fix_commands(app)
    from core.discord.project_commands import register_project_commands
    register_project_commands(app)
    from core.discord.docs_commands import register_docs_commands
    register_docs_commands(app)
