"""Fakes for TASK-066: fake clock, fake Discord app/gate/sinks, real SQLite (migrated), real ReminderService."""
import asyncio
import types
from datetime import datetime, timedelta, timezone

import discord
import pytest_asyncio

from core.db.sqlite import open_database
from core.interfaces import ToolContext
from core.reminders.service import ReminderService
from core.settings.service import SettingsService
from tests.conftest import make_db_path
from tests.discord_fakes import ADMIN, ALLOWED, APPROVAL, HUMAN, TASKS, Channel, FakeLog, Member, persona

SETTINGS_CH, DIGEST_CH = 222222222222222206, 222222222222222207
OWNER, FRIEND, BOT = HUMAN, 444444444444444402, 444444444444444403
T0 = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)  # Tue 2026-12-01 10:00 Asia/Bangkok


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Sink:
    def __init__(self, box, kind, target):
        self.box, self.kind, self.target = box, kind, target

    async def send_notice(self, content, user_ids=()):
        if self.box.hook:
            await self.box.hook(self, content, user_ids)
        if self.box.fail:
            raise self.box.fail
        self.box.out.append(types.SimpleNamespace(kind=self.kind, target=self.target, content=content, users=tuple(user_ids)))
        return 1


class Sinks:
    def __init__(self):
        self.out, self.fail, self.target_error, self.hook, self.calls = [], None, None, None, []

    async def for_target(self, kind, tid, persona, c):
        self.calls.append((kind, tid, c.human_user_id))
        if self.target_error:
            raise self.target_error
        return Sink(self, kind, tid)

    def for_channel(self, ch, persona):
        return Sink(self, "channel", ch.id)


class Intake:
    def __init__(self, chans):
        self.chans, self.closed, self.ready = chans, False, True

    def is_closed(self): return self.closed
    def is_ready(self): return self.ready
    def get_channel(self, i): return self.chans.get(i)

    async def fetch_channel(self, i):
        raise discord.NotFound(types.SimpleNamespace(status=404, reason=""), "x")


class Gate:
    def __init__(self, env):
        self.env = env

    def channel_ok(self, ch):
        return ch.id in self.env.allowed or getattr(ch, "parent_id", None) in self.env.allowed

    async def member(self, uid):
        if self.env.member_error:
            raise self.env.member_error
        return self.env.members.get(uid)

    async def dm_ok(self, uid):
        return uid in self.env.members and not self.env.members[uid].bot


class Personas:
    def __init__(self):
        self.fired = set()

    def get(self, pid): return persona(pid, pid.title()) if pid in ("praw", "tek") else None
    def is_fired(self, pid): return pid in self.fired


class Env:
    pass


def _build(db, clock=None, sinks=None, log=None):
    e = Env()
    e.db, e.clock, e.sinks, e.log = db, clock or Clock(), sinks or Sinks(), log or FakeLog()
    e.allowed = {ALLOWED, TASKS, DIGEST_CH}
    e.members = {OWNER: Member(OWNER), FRIEND: Member(FRIEND), BOT: Member(BOT, bot=True)}
    e.member_error = None
    e.chans = {c.id: c for c in (Channel(ALLOWED), Channel(TASKS), Channel(DIGEST_CH), Channel(APPROVAL), Channel(ADMIN),
                                 Channel(SETTINGS_CH))}
    cfg = types.SimpleNamespace(intake_persona="praw", approval_channel_id=APPROVAL, admin_notify_channel_id=ADMIN,
                                settings_channel_id=SETTINGS_CH, tasks_channel_id=TASKS, discord_guild_id=111111111111111111)
    e.cfg = cfg
    e.personas = Personas()
    ctx = types.SimpleNamespace(config=cfg, log=e.log, db=db, personas=e.personas, sinks=e.sinks, reminders=None)
    ctx.settings = SettingsService(db, cfg, e.log, e.personas)
    e.ctx = ctx
    e.svc = ReminderService(ctx, clock=e.clock)
    e.app = types.SimpleNamespace(intake=Intake(e.chans), gate=Gate(e), ready=asyncio.Event(), ctx=ctx, log=e.log, cfg=cfg)
    e.svc.app = e.app
    ctx.reminders = e.svc
    return e


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    e = _build(db)
    await set_setting(db, "reminders.enabled", "on")
    yield e
    await db.close()


async def set_setting(db, key, value):
    await db.execute("INSERT INTO settings (key, value, updated_by) VALUES (?1,?2,'cli:admin') ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)


def tctx(env, **over):
    kw = dict(agent=persona("praw", "Praw"), run_id="r1", guild_id=111111111111111111, channel_id=ALLOWED, thread_id=None,
              trigger="human_message", human_user_id=OWNER, sink=None, origin="discord")
    kw.update(over)
    return ToolContext(**kw)


async def create(env, ctx=None, **a):
    a = {"action": "create", "at": "2026-12-01T13:30", "text": "ประชุม", **a}
    return await env.svc.handle(ctx or tctx(env), a)


async def rows(env, where="1=1"):
    return await env.db.fetch(f"SELECT * FROM reminders WHERE {where} ORDER BY id")
