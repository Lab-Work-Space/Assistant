import types

import discord
import pytest

from core.discord import reminder_commands as RC
from core.discord.commands import DENIED
from core.discord.sinks import DiscordReplySink, NullSink
from core.settings.service import KEYS, SettingsError
from tests.discord_fakes import ADMIN, ALLOWED, APPROVAL, TASKS, Channel, G
from tests.reminders.conftest import DIGEST_CH, FRIEND, OWNER, SETTINGS_CH, T0, create, rows, set_setting, tctx

MARK = "PLANTEDMARKER"


async def task(env, code, due, title="t", thread=None, kind="human", by=str(OWNER)):
    await env.db.execute(
        "INSERT INTO tasks (guild_id, origin_channel_id, thread_id, title, created_by_kind, created_by_id, assignee_agent, code, due) "
        "VALUES (1,2,?1,?2,?3,?4,'tek',?5,?6)", thread, title, kind, by, code, due)


# -- task due (3.6) --------------------------------------------------------------------------------------
async def test_task_due_labels_once_per_day_and_creator_ping(env):
    await task(env, "TSK-0001", "2026-12-02", "tomorrow job")
    await task(env, "TSK-0002", "2026-12-01", "today job")
    await task(env, "TSK-0003", "2026-11-29", "late job", kind="agent", by="tek")
    await task(env, "TSK-0004", "2026-12-03", "not yet")
    await env.svc.tick(env.clock())
    texts = [m.content for m in env.sinks.out]
    assert len(texts) == 3 and all(m.target == TASKS for m in env.sinks.out)
    assert "overdue by 2 days / เลยกำหนด 2 วัน" in texts[0] and "today / วันนี้" in texts[1] and "tomorrow / พรุ่งนี้" in texts[2]  # by due date
    assert env.sinks.out[2].users == (OWNER,) and env.sinks.out[0].users == ()  # human creator pinged, agent creator not
    env.clock.advance(minutes=10)
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) == 3  # one note per task per day
    env.clock.advance(days=1)
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) > 3  # next day: again


async def test_task_due_thread_falls_back_to_tasks_channel(env):
    th = Channel(777000000000000009, parent=env.chans[TASKS])
    env.chans[th.id] = th
    await task(env, "TSK-0001", "2026-12-01", thread=th.id)
    orig = env.sinks.for_channel

    def for_channel(ch, persona):
        s = orig(ch, persona)
        if ch.id == th.id:
            async def boom(*a, **k):
                raise discord.Forbidden(types.SimpleNamespace(status=403, reason=""), "x")
            s.send_notice = boom
        return s
    env.sinks.for_channel = for_channel
    await env.svc.tick(env.clock())
    assert [m.target for m in env.sinks.out] == [TASKS]


async def test_task_due_window_edges_and_switch(env):
    await task(env, "TSK-0001", "2026-12-01")
    env.clock.now = T0.replace(hour=1, minute=59)  # 08:59 local
    await env.svc.tick(env.clock())
    assert not env.sinks.out
    env.clock.now = T0.replace(hour=14, minute=0)  # 21:00 local
    await env.svc.tick(env.clock())
    assert not env.sinks.out
    env.clock.now = T0.replace(hour=13, minute=59)  # 20:59 local
    await set_setting(env.db, "reminders.task_due", "off")
    await env.svc.tick(env.clock())
    assert not env.sinks.out
    await set_setting(env.db, "reminders.task_due", "on")
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) == 1


async def test_task_due_batch_bound_two_ticks(env):  # G066-03c
    for i in range(30):
        await task(env, f"TSK-{i + 1:04d}", "2026-12-01")
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) == 25
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) == 30


# -- digest (3.7) ----------------------------------------------------------------------------------------
async def test_digest(env):
    await env.svc.tick(env.clock())
    assert not env.sinks.out  # digest_channel none
    await set_setting(env.db, "reminders.digest_channel", str(DIGEST_CH))
    th = Channel(777000000000000010, parent=env.chans[DIGEST_CH])
    env.chans[th.id] = th
    await create(env, tctx(env, channel_id=DIGEST_CH), text="in digest channel")
    await create(env, tctx(env, channel_id=DIGEST_CH, thread_id=th.id), text="PRIVATE THREAD TEXT")  # G066-04
    await create(env, tctx(env), text="other channel text")
    await create(env, tctx(env, guild_id=None), text="dm text")
    await create(env, tctx(env, channel_id=DIGEST_CH), text="tomorrow", at="2026-12-02T13:30")
    await env.svc.tick(env.clock())
    (d,) = env.sinks.out
    assert d.target == DIGEST_CH and d.users == ()
    assert "in digest channel" in d.content and "PRIVATE" not in d.content and "other channel text" not in d.content
    assert "dm text" not in d.content and "tomorrow" not in d.content and "+2 more in other channels" in d.content
    env.clock.advance(minutes=30)
    await env.svc.tick(env.clock())
    assert len(env.sinks.out) == 1  # once per day


async def test_digest_empty_and_window(env):
    await set_setting(env.db, "reminders.digest_channel", str(DIGEST_CH))
    env.clock.now = T0.replace(hour=5)  # 12:00 local: outside 08:00-11:59
    await env.svc.tick(env.clock())
    assert not env.sinks.out
    env.clock.now = T0.replace(hour=4, minute=59)  # 11:59
    await env.svc.tick(env.clock())
    assert "No reminders today" in env.sinks.out[0].content


# -- settings (5.6) --------------------------------------------------------------------------------------
async def test_settings(env):
    s = env.ctx.settings
    assert all(k in KEYS for k in ("reminders.enabled", "reminders.task_due", "reminders.digest_channel"))
    assert (s.seed("reminders.enabled"), s.seed("reminders.task_due"), s.seed("reminders.digest_channel")) == ("off", "on", "none")
    s.channel_ok = lambda cid: cid in (ALLOWED, DIGEST_CH, APPROVAL, SETTINGS_CH, ADMIN)
    assert s.validate("reminders.digest_channel", "none") == "none" and s.validate("reminders.digest_channel", str(DIGEST_CH)) == str(DIGEST_CH)
    for bad in ("hq", str(APPROVAL), str(SETTINGS_CH), str(ADMIN), "999999999999999999", "x"):
        with pytest.raises(SettingsError):
            s.validate("reminders.digest_channel", bad)
    assert s.validate("reminders.enabled", "ON") == "on"
    with pytest.raises(SettingsError):
        s.validate("reminders.task_due", "maybe")


# -- sink (5.4) ------------------------------------------------------------------------------------------
async def test_send_notice_pings_only_listed_users():
    ch = Channel(ALLOWED)

    async def open_():
        return None, ch, "**Tek:** "
    sink = DiscordReplySink(open_, types.SimpleNamespace())
    await sink.send_notice("hi @everyone", (OWNER, FRIEND))
    m = ch.sent[0]
    am = m.mentions
    assert am.everyone is False and am.roles is False and am.replied_user is False
    assert {u.id for u in am.users} == {OWNER, FRIEND} and m.suppress_embeds is True and m.content.startswith("**Tek:** ")
    assert await NullSink().send_notice("x", (1,)) == 0


# -- /remind (3.8) ---------------------------------------------------------------------------------------
class Resp:
    def __init__(self):
        self.said = []
        self.followup = types.SimpleNamespace(send=self._f)

    async def _f(self, t, ephemeral=False):
        self.said.append((t, ephemeral))

    async def send_message(self, t, ephemeral=False):
        self.said.append((t, ephemeral))


def inter(env, uid):
    r = Resp()
    return types.SimpleNamespace(type=discord.InteractionType.application_command, user=types.SimpleNamespace(id=uid, bot=False, display_name="x"),
                                 guild_id=G, channel=env.chans[ALLOWED], channel_id=ALLOWED, response=r, followup=r.followup)


class Policy:
    surface = "discord"

    def __init__(self, approvers=(), boom=False):
        self.approvers, self.boom = approvers, boom

    async def is_approver(self, a):
        if self.boom:
            raise RuntimeError("x")
        return int(a.user_id) in self.approvers


APPROVER, STRANGER = 444444444444444410, 444444444444444411


def cmd_env(env, **kw):
    env.ctx.approver_policy = Policy(**kw)
    env.app.cfg = types.SimpleNamespace(discord_guild_id=G)


async def test_remind_list_own_only(env):
    cmd_env(env)
    await create(env, text="mine")
    await create(env, tctx(env, human_user_id=FRIEND), text="theirs")
    i = inter(env, OWNER)
    await RC.remind_list(env.app, i)
    txt = i.response.said[0][0]
    assert "mine" in txt and "theirs" not in txt and i.response.said[0][1] is True


async def test_remind_cancel_paths(env):
    cmd_env(env, approvers=(APPROVER,))
    for _ in range(3):
        await create(env)
    i = inter(env, OWNER)
    await RC.remind_cancel(env.app, i, "rm-0001")
    assert i.response.said[0][0].startswith("RM-0001 cancelled") and not env.sinks.out  # owner cancel: no DM
    i = inter(env, STRANGER)
    await RC.remind_cancel(env.app, i, "RM-0002")
    j = inter(env, STRANGER)
    await RC.remind_cancel(env.app, j, "RM-0099")
    assert i.response.said[0][0] == DENIED == j.response.said[0][0]
    i = inter(env, APPROVER)
    await RC.remind_cancel(env.app, i, "RM-0002")
    assert i.response.said[0][0].startswith("RM-0002 cancelled")
    (dm,) = env.sinks.out
    assert dm.kind == "dm" and dm.target == OWNER and dm.content == "RM-0002 was cancelled by an approver"
    assert (await rows(env, "id=2"))[0]["cancelled_by"] == f"discord:{APPROVER}"
    i = inter(env, APPROVER)
    await RC.remind_cancel(env.app, i, "RM-0002")
    assert i.response.said[0][0].startswith("Already closed")
    env.sinks.target_error = Exception("x")  # a failed owner DM is only logged
    i = inter(env, APPROVER)
    await RC.remind_cancel(env.app, i, "RM-0003")
    assert i.response.said[0][0].startswith("RM-0003 cancelled") and env.log.events("reminder.cancel_notice_failed")
    cmd_env(env, boom=True)
    await create(env)
    i = inter(env, STRANGER)
    await RC.remind_cancel(env.app, i, "RM-0004")
    assert i.response.said[0][0] == DENIED and (await rows(env, "id=4"))[0]["status"] == "active"


# -- logs (G066-11, rule 16) -----------------------------------------------------------------------------
async def test_no_marker_in_any_log(env):
    await set_setting(env.db, "reminders.digest_channel", str(DIGEST_CH))
    await task(env, "TSK-0001", "2026-12-01", title=MARK + "title")
    await create(env, tctx(env, channel_id=DIGEST_CH), text=MARK + " digest")
    await create(env, text=MARK + " a")
    await create(env, text=MARK + " b", at="2026-12-01T13:31")
    await create(env, text=MARK + " c", repeat="daily")
    await create(env, text=MARK + " d", at="2026-12-01T13:32")
    await env.svc.handle(tctx(env), {"action": "cancel", "code": "RM-0003"})
    await env.svc.tick(env.clock())  # digest + task_due
    env.clock.now = T0.replace(hour=6, minute=30)
    await env.svc.tick(env.clock())  # sent
    env.sinks.fail = discord.HTTPException(types.SimpleNamespace(status=503, reason=MARK), MARK)
    env.clock.now = T0.replace(hour=6, minute=32)
    await env.svc.tick(env.clock())  # retry
    env.clock.advance(seconds=60)
    await env.svc.tick(env.clock())
    env.clock.advance(seconds=300)
    await env.svc.tick(env.clock())  # failed
    env.sinks.fail = None
    await create(env, text=MARK + " e", at="2026-12-02T13:30")
    env.clock.advance(days=3)
    env.sinks.target_error = TargetError_()
    await env.svc.tick(env.clock())  # missed + missed_notice_failed
    env.sinks.target_error = None

    async def boom(now):
        raise RuntimeError(MARK)
    env.svc.tick = boom
    env.app.ready.set()
    env.svc.start()
    import asyncio
    await asyncio.sleep(0.05)
    await env.svc.stop()
    seen = {m for m, _ in env.log.rows}
    assert {"reminder.created", "reminder.sent", "reminder.retry", "reminder.failed", "reminder.missed", "reminder.cancelled",
            "reminder.task_due", "reminder.digest", "reminder.tick_failed", "reminder.missed_notice_failed"} <= seen
    assert MARK not in repr(env.log.rows)


def TargetError_():
    from core.interfaces import TargetError
    return TargetError("target_not_allowed")


# -- wiring ----------------------------------------------------------------------------------------------
def test_extension_registered():
    from core.extensions import DISCORD_ONLY, EXTENSIONS
    assert EXTENSIONS.index("core.reminders.ext") == EXTENSIONS.index("core.tasks.ext") + 1 and "core.reminders.ext" in DISCORD_ONLY


# -- G2T066-02: delivery re-check ------------------------------------------------------------------------
async def test_digest_and_task_due_refuse_barred_channels_at_delivery(env):
    await set_setting(env.db, "reminders.digest_channel", str(DIGEST_CH))
    await create(env, tctx(env, channel_id=DIGEST_CH), text="in digest channel")
    env.allowed.discard(DIGEST_CH)  # allowlist changed after the setting was saved
    th = Channel(777000000000000011, parent=env.chans[SETTINGS_CH])
    env.chans[th.id] = th
    await task(env, "TSK-0001", "2026-12-01", thread=th.id)  # thread under the settings channel
    await env.svc.tick(env.clock())
    assert [m.target for m in env.sinks.out] == [TASKS]  # digest posted nowhere; task fell back to the tasks channel
    th.parent_id = APPROVAL
    assert env.svc._barred(th) and env.svc._barred(env.chans[SETTINGS_CH]) and not env.svc._barred(env.chans[TASKS])
