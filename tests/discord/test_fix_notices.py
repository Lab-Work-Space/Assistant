"""TASK-099 T99-11 (spec 15.1): FixSurface sends the fix_posts rows. Fake Discord, real database, rows written by fixes._post."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import discord
import pytest

from core.discord.fix_notices import FixSurface
from core.growth.fixes import _post
from tests.discord_fakes import FakeLog

HQ, ROLE = 555, 777
NOW = "2026-12-27T00:00:00.000Z"


def error(cls=discord.HTTPException, status=500, code=0):
    return cls(NS(status=status, reason=""), {"code": code, "message": "x"})


FORBIDDEN, NOT_FOUND = error(discord.Forbidden, 403), error(discord.NotFound, 404)


class Chan:
    def __init__(self, world, cid):
        self.world, self.id, self.sent, self.fail, self.lost = world, cid, [], [], []

    async def send(self, **kw):
        await asyncio.sleep(0)
        if self.fail:
            raise self.fail.pop(0)
        assert kw["enforce_nonce"] is True
        old = next((i for i, m in enumerate(self.sent) if m["nonce"] == kw["nonce"]), None)
        if old is None:
            self.sent.append(kw)
        if self.lost:  # delivered, but the reply never arrived
            raise self.lost.pop(0)
        return NS(id=self.id * 10_000 + (len(self.sent) - 1 if old is None else old))

    async def create_thread(self, name, message):
        await asyncio.sleep(0)
        if self.world.thread_fail:
            raise self.world.thread_fail.pop(0)
        if message.id in self.world.threads:
            raise error(status=400, code=160004)  # "a thread has already been created for this message"
        self.world.threads[message.id] = name
        return NS(id=message.id)


class World:
    """Discord: it outlives a restart of the bot."""
    def __init__(self):
        self.chans, self.threads, self.thread_fail, self.closed = {}, {}, [], set()

    def chan(self, cid):
        return self.chans.setdefault(cid, Chan(self, cid))

    def texts(self, cid):
        return [m["content"] for m in self.chan(cid).sent]


class Clock:
    def __init__(self):
        self.t = datetime.now(timezone.utc)

    def __call__(self):
        return self.t

    def add(self, seconds):
        self.t += timedelta(seconds=seconds)


def surface(db, world, clock=None):
    async def fetch_channel(cid):
        return world.chan(cid)
    app = NS(ctx=NS(db=db), log=FakeLog(), cfg=NS(approval_channel_id=HQ),
             gate=NS(channel_ok=lambda ch: ch.id not in world.closed, approver_role_id=ROLE),
             intake=NS(get_channel=lambda cid: None, fetch_channel=fetch_channel))
    s = FixSurface(app)
    if clock:
        s.now = clock
    return s


async def group(db, gid, event="boom"):
    await db.execute("INSERT INTO fix_groups (id, system, event, token, level, first_at, last_at) "
                     "VALUES (?1,'tools',?2,'E' || ?1,'ERROR',?3,?3)", gid, event, NOW)


async def post(db, key, gid, place, text, ping=False):
    await _post(db, key, gid, place, text, ping)


async def fault(db, gid):
    await group(db, gid)
    await post(db, f"{gid}:open", gid, "open", f"open {gid}")
    await post(db, f"{gid}:triage:1", gid, "thread", f"triage {gid}")
    await post(db, f"{gid}:cause:1", gid, "thread", f"cause {gid}")


async def status(db, key):
    return await db.fetchval("SELECT status FROM fix_posts WHERE key=?1", key)


async def thread_of(db, gid):
    return await db.fetchval("SELECT thread_id FROM fix_groups WHERE id=?1", gid)


async def test_open_goes_to_hq_and_thread_rows_follow_in_order(db):
    w = World()
    await fault(db, 12)
    await post(db, "12:live:1", 12, "hq", "live")
    await surface(db, w).drain()
    tid = await thread_of(db, 12)
    assert w.texts(HQ) == ["open 12", "live"]
    assert w.threads == {tid: "FG-12 tools boom"}
    assert await db.fetchval("SELECT message_id FROM fix_groups WHERE id=12") == tid
    assert w.texts(tid) == ["triage 12", "cause 12"]
    assert [r["status"] for r in await db.fetch("SELECT status FROM fix_posts")] == ["sent"] * 4
    assert w.chan(HQ).sent[0]["nonce"] == await db.fetchval("SELECT nonce FROM fix_posts WHERE key='12:open'")


async def test_thread_name_at_most_90(db):
    w = World()
    await group(db, 1, "e" * 64)
    await db.execute("UPDATE fix_groups SET system=?1", "s" * 60)
    await post(db, "1:open", 1, "open", "open")
    await surface(db, w).drain()
    (name,) = w.threads.values()
    assert name == f"FG-1 {'s' * 60} {'e' * 64}"[:90]


async def test_thread_rows_wait_for_the_thread(db):
    w, clock = World(), Clock()
    await fault(db, 1)
    w.thread_fail = [error()]
    s = surface(db, w, clock)
    await s.drain()
    assert w.texts(HQ) == ["open 1"] and len(w.chans) == 1 and await status(db, "1:triage:1") == "unsent"
    clock.add(61)
    await s.drain()
    assert w.texts(HQ) == ["open 1"]  # the stored message is used, not sent again
    assert w.texts(await thread_of(db, 1)) == ["triage 1", "cause 1"]


async def test_thread_row_without_an_open_row_waits(db):
    w = World()
    await group(db, 1)
    await post(db, "1:pr:1", 1, "thread", "pr")
    await surface(db, w).drain()
    assert not w.chans and await status(db, "1:pr:1") == "unsent"


async def test_a_failing_post_holds_only_its_own_group(db):
    w, clock = World(), Clock()
    await fault(db, 1)
    await fault(db, 2)
    s = surface(db, w, clock)
    w.thread_fail = [error()]  # group 1 fails
    await s.drain()
    two = await thread_of(db, 2)
    assert w.texts(two) == ["triage 2", "cause 2"] and await thread_of(db, 1) is None
    await post(db, "stop:hq", 1, "hq", "stopped")  # an HQ row does not wait for the thread of its group
    await s.drain()
    assert w.texts(HQ)[-1] == "stopped"


async def test_order_is_kept_after_a_failed_thread_post(db):
    w, clock = World(), Clock()
    await group(db, 1)
    await post(db, "1:open", 1, "open", "open")
    s = surface(db, w, clock)
    await s.drain()
    tid = await thread_of(db, 1)
    await post(db, "1:a", 1, "thread", "a")
    await post(db, "1:b", 1, "thread", "b")
    w.chan(tid).fail = [error()]
    await s.drain()
    await s.drain()  # "a" is not due yet: "b" must not overtake it
    assert w.texts(tid) == []
    clock.add(61)
    await s.drain()
    assert w.texts(tid) == ["a", "b"]


async def test_retry_60s_5min_then_hourly(db):
    w, clock = World(), Clock()
    await post(db, "code_off:x", None, "hq", "waiting")
    s = surface(db, w, clock)
    w.chan(HQ).fail = [error() for _ in range(5)]
    await s.drain()
    for n, wait in enumerate((60, 300, 3600, 3600, 3600), 1):
        assert await db.fetchval("SELECT tries FROM fix_posts") == n
        clock.add(wait - 1)
        await s.drain()
        assert await db.fetchval("SELECT tries FROM fix_posts") == n and not w.texts(HQ)
        clock.add(2)
        await s.drain()
    assert w.texts(HQ) == ["waiting"] and await status(db, "code_off:x") == "sent"
    assert s.app.log.events("fix.post_failed")[0] == {"key": "code_off:x", "error": "HTTPException"}


@pytest.mark.parametrize("exc", [FORBIDDEN, NOT_FOUND], ids=["forbidden", "not_found"])
async def test_no_access_is_gone_and_never_raises(db, exc):
    w = World()
    await group(db, 1)
    await post(db, "1:open", 1, "open", "open")
    await post(db, "1:a", 1, "thread", "a")
    await post(db, "stop", None, "hq", "stopped")
    w.chan(HQ).fail = [exc]
    s = surface(db, w)
    await s.drain()
    assert [await status(db, k) for k in ("1:open", "1:a", "stop")] == ["gone", "gone", "sent"]
    assert await db.fetchval("SELECT status FROM fix_groups WHERE id=1") == "new"


async def test_a_deleted_thread_does_not_stop_the_later_rows(db):
    w = World()
    await group(db, 1)
    await post(db, "1:open", 1, "open", "open")
    s = surface(db, w)
    await s.drain()
    tid = await thread_of(db, 1)
    await post(db, "1:a", 1, "thread", "a")
    await post(db, "1:b", 1, "thread", "b")
    w.chan(tid).fail = [NOT_FOUND]
    await s.drain()
    assert [await status(db, k) for k in ("1:a", "1:b")] == ["gone", "sent"]


@pytest.mark.parametrize("made", [False, True], ids=["no_thread", "deleted_thread"])
async def test_a_founder_ping_goes_to_hq_when_the_thread_is_gone(db, made):
    w = World()
    await group(db, 1)
    await post(db, "1:open", 1, "open", "open")
    s = surface(db, w)
    if made:
        await s.drain()
        w.chan(await thread_of(db, 1)).fail = [NOT_FOUND, NOT_FOUND]
    else:
        w.chan(HQ).fail = [FORBIDDEN]
    await post(db, "1:a", 1, "thread", "a")
    await post(db, "1:parked:1", 1, "thread", "parked", True)
    await s.drain()
    await s.drain()
    assert [await status(db, k) for k in ("1:a", "1:parked:1")] == ["gone", "sent"]
    assert [t for t in w.texts(HQ) if "parked" in t] == [f"<@&{ROLE}> parked"]


async def test_two_drains_and_a_restart_post_once(db):
    w = World()
    await fault(db, 1)
    s = surface(db, w)
    await asyncio.gather(s.drain(), s.drain())
    await surface(db, w).drain()
    assert w.texts(HQ) == ["open 1"] and len(w.threads) == 1
    assert w.texts(await thread_of(db, 1)) == ["triage 1", "cause 1"]


async def test_lost_reply_keeps_the_nonce(db):
    w, clock = World(), Clock()
    await post(db, "stop", None, "hq", "stopped")
    w.chan(HQ).lost = [error()]
    await surface(db, w, clock).drain()
    clock.add(61)
    await surface(db, w, clock).drain()
    assert w.texts(HQ) == ["stopped"] and await status(db, "stop") == "sent"


async def test_restart_between_open_send_and_thread_id_makes_one_thread(db):
    w = World()
    await fault(db, 1)
    mid = HQ * 10_000
    w.chan(HQ).sent.append({"content": "open 1", "nonce": "old"})
    w.threads[mid] = "FG-1 tools boom"  # sent and threaded, then the process died
    await db.execute("UPDATE fix_groups SET message_id=?1", mid)
    await surface(db, w).drain()
    assert w.texts(HQ) == ["open 1"] and len(w.threads) == 1 and await thread_of(db, 1) == mid
    assert w.texts(mid) == ["triage 1", "cause 1"] and await status(db, "1:open") == "sent"


async def test_another_thread_error_is_retried_not_taken_as_made(db):
    w = World()
    await fault(db, 1)
    w.thread_fail = [error(status=400, code=50035)]
    await surface(db, w).drain()
    assert await thread_of(db, 1) is None and await status(db, "1:open") == "unsent"


async def test_log_values_cannot_mention_and_only_ping_1_pings(db):
    bad = f"@everyone @here <@444444444444444401> <@&{ROLE}> https://discord.com/users/444444444444444401"
    w = World()
    await post(db, "quiet", None, "hq", bad)
    await post(db, "loud", None, "hq", bad, ping=True)
    await surface(db, w).drain()
    quiet, loud = w.chan(HQ).sent
    assert quiet["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()
    am = loud["allowed_mentions"].to_dict()
    assert am["parse"] == [] and am["roles"] == [ROLE] and not am.get("users") and not am.get("replied_user")
    assert loud["content"].startswith(f"<@&{ROLE}> ") and not quiet["content"].startswith(f"<@&{ROLE}>")


async def test_text_is_masked_and_cut(db):
    w = World()
    await post(db, "sss", None, "hq", "key sk-proj-abcdefghijklmnopqrstuvwxyz123456 " + "x" * 1800, ping=True)
    await surface(db, w).drain()
    (text,) = w.texts(HQ)
    assert "abcdefghijklmnop" not in text and len(text) <= 2000


async def test_a_channel_the_gate_refuses_gets_nothing(db):
    w, clock = World(), Clock()
    await post(db, "stop", None, "hq", "stopped")
    w.closed.add(HQ)
    s = surface(db, w, clock)
    await s.drain()
    assert w.texts(HQ) == [] and await status(db, "stop") == "unsent"
    w.closed.clear()
    clock.add(61)
    await s.drain()
    assert w.texts(HQ) == ["stopped"]


async def test_lost_reply_on_the_open_post_makes_one_message_and_one_thread(db):
    w, clock = World(), Clock()
    await fault(db, 1)
    w.chan(HQ).lost = [error()]
    await surface(db, w, clock).drain()
    assert await db.fetchval("SELECT message_id FROM fix_groups") is None
    clock.add(61)
    await surface(db, w, clock).drain()
    assert w.texts(HQ) == ["open 1"] and len(w.threads) == 1
    assert w.texts(await thread_of(db, 1)) == ["triage 1", "cause 1"]
