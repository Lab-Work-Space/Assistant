"""brainstorm_start inside a closed brainstorm thread continues it: same thread, starting from its last summary."""
import asyncio

import pytest

from tests.test_brainstorm_memory import setup
from tests.test_tasks import CH, GUILD, TASKS_CH, call, pool, tctx  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def closed(e, parts=("praw", "dev")):
    """One finished brainstorm; the port can read its summary back like Discord does."""
    async def summary_text(tid, mid):
        return f"SUMMARY-{mid}"
    e.port.summary_text = summary_text
    r = await e.orch.start(guild_id=GUILD, channel_id=CH, topic="first", participants=list(parts), caller=parts[0],
                           kind="human", by_id="1")
    await e.orch.wait_idle()
    row = await e.orch.repo.by_thread(r["thread_id"])
    assert row["status"] == "closed" and row["summary_message_id"]
    e.engine.reqs.clear()
    return row


def ends(r, n):
    return "end"


async def test_continues_in_the_same_thread_from_the_last_summary(pool):
    e = setup(pool, ends)
    row = await closed(e)
    r = await call(e, tctx(e, thread=row["thread_id"]), "brainstorm_start", {"topic": "second"})
    assert r.ok and r.data["thread_id"] == row["thread_id"] and "praw, dev" in r.content
    await e.orch.wait_idle()
    turn, summary = e.engine.reqs[0], e.engine.reqs[-1]
    want = f"SUMMARY-{row['summary_message_id']}"
    for q in (turn, summary):  # both build on the earlier summary, always as untrusted data
        assert q.channel_id == row["thread_id"] and "Topic: second" in q.text
        assert '<untrusted source="earlier_summary"' in q.text and want in q.text
    assert turn.start_tainted
    assert next(f for ev, f in e.ctx.log.recs if ev == "brainstorm.continued")["by"] == "12345"  # G2BC-04
    new = await e.orch.repo.get(row["id"])
    assert (new["status"], new["topic"], new["owner_agent"]) == ("closed", "second", "praw")
    assert new["turns_used"] > row["turns_used"] and new["summary_message_id"] != row["summary_message_id"]


async def test_participants_can_change_and_a_short_list_names_the_previous_ones(pool):
    e = setup(pool, ends)
    row = await closed(e)
    c = tctx(e, thread=row["thread_id"])
    r = await call(e, c, "brainstorm_start", {"topic": "x", "participants": ["qa"]})
    assert r.error == "invalid_participants" and "praw, dev" in r.content  # the model can retry with the full list
    assert (await e.orch.repo.get(row["id"]))["status"] == "closed"
    r = await call(e, c, "brainstorm_start", {"topic": "x", "participants": ["dev", "qa"]})
    assert r.ok
    await e.orch.wait_idle()
    new = await e.orch.repo.get(row["id"])
    assert new["participants"] == ["dev", "qa"] and new["owner_agent"] == "dev"  # praw (caller, old owner) is out


async def test_missing_summary_still_continues_and_is_said(pool):
    e = setup(pool, ends)
    row = await closed(e)

    async def boom(tid, mid):
        raise RuntimeError("LEAK")
    e.port.summary_text = boom
    r = await call(e, tctx(e, thread=row["thread_id"]), "brainstorm_start", {"topic": "x"})
    assert r.ok and "no earlier summary was found" in r.content
    await e.orch.wait_idle()
    assert "earlier_summary" not in e.engine.reqs[0].text and "LEAK" not in repr(e.ctx.log.recs)


async def test_open_thread_is_refused_and_two_calls_start_one_session(pool):
    e = setup(pool, ends)
    row = await closed(e)
    c = tctx(e, thread=row["thread_id"])
    res = await asyncio.gather(*(call(e, c, "brainstorm_start", {"topic": "x"}) for _ in range(2)))
    assert sorted(r.ok for r in res) == [False, True] and {r.error for r in res if not r.ok} == {"huddle_open"}
    await e.orch.wait_idle()


async def test_taint_and_brainstorm_turn_cannot_continue(pool):
    e = setup(pool, ends)
    row = await closed(e)
    c = tctx(e, thread=row["thread_id"])
    c.tainted = True
    assert (await call(e, c, "brainstorm_start", {"topic": "x"})).error == "tainted_run"
    c = tctx(e, thread=row["thread_id"], trigger="brainstorm_turn")
    assert not (await call(e, c, "brainstorm_start", {"topic": "x"})).ok
    assert (await e.orch.repo.get(row["id"]))["status"] == "closed"


async def test_failed_post_closes_the_row_again_and_keeps_the_summary(pool):
    e = setup(pool, ends)
    row = await closed(e)
    real = e.port.sink_for

    def broken(cid, p):
        s = real(cid, p)

        async def no(*a, **k):
            raise RuntimeError("locked")
        s.send_embed = no
        return s
    e.port.sink_for = broken
    c = tctx(e, thread=row["thread_id"])
    assert (await call(e, c, "brainstorm_start", {"topic": "x"})).error == "discord_error"
    new = await e.orch.repo.get(row["id"])
    assert new["status"] == "aborted" and new["summary_message_id"] == row["summary_message_id"]
    e.port.sink_for = real  # an aborted session can be continued too
    assert (await call(e, c, "brainstorm_start", {"topic": "x"})).ok
    await e.orch.wait_idle()


async def test_timeout_while_posting_does_not_leave_the_thread_open(pool):
    e = setup(pool, ends)
    row = await closed(e)
    real = e.port.sink_for

    def slow(cid, p):
        s = real(cid, p)
        s.send_embed = lambda *a, **k: asyncio.sleep(60)
        return s
    e.port.sink_for = slow
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(e.orch.resume(row["id"], topic="x", participants=[], caller="praw", kind="human", by_id="1"), 0.2)
    assert (await e.orch.repo.get(row["id"]))["status"] == "aborted"


async def test_timeout_during_the_reopen_does_not_leave_the_thread_open(pool, monkeypatch):  # G2BC-01
    e = setup(pool, ends)
    row = await closed(e)
    real = e.orch.repo.reopen_brainstorm

    async def slow(*a, **k):
        r = await real(*a, **k)  # committed, then the caller is cancelled before it sees the result
        await asyncio.sleep(0.3)
        return r
    monkeypatch.setattr(e.orch.repo, "reopen_brainstorm", slow)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(e.orch.resume(row["id"], topic="x", participants=[], caller="praw", kind="human", by_id="1"), 0.1)
    assert (await e.orch.repo.get(row["id"]))["status"] == "aborted" and not e.orch._lock.locked()


async def test_a_replaced_loop_stops_instead_of_running_twice(pool):  # G2BC-02
    class LG:
        global_rule = "spend"
        def blocked(self, s): return self.global_rule is not None
        def clear(self, *a): pass
        async def wait(self, s):
            while self.blocked(s):
                await asyncio.sleep(0.01)
    e = setup(pool, ends)
    row = await closed(e)
    e.ctx.loopguard = lg = LG()
    k = dict(topic="x", participants=[], caller="praw", kind="human", by_id="1")
    await e.orch.resume(row["id"], **k)
    await e.orch.repo.abort(row["id"], "cancelled")  # ended while the first loop still waits on the pause
    await e.orch.resume(row["id"], **k)
    lg.global_rule = None
    await asyncio.wait_for(e.orch.wait_idle(), 10)
    await asyncio.sleep(0.2)
    assert [q.trigger for q in e.engine.reqs].count("brainstorm_summary") == 1


async def test_start_timeout_while_creating_the_thread_closes_the_row(pool):  # G2BC-03
    e = setup(pool, ends)
    e.port.create_thread = lambda *a: asyncio.sleep(60)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(e.orch.start(guild_id=GUILD, channel_id=987, topic="x", participants=["praw", "dev"],
                                            caller="praw", kind="human", by_id="1"), 0.2)
    assert await e.orch.repo.open_in_channel(987) is None


async def test_start_elsewhere_still_makes_a_new_thread(pool):
    e = setup(pool, ends)
    row = await closed(e)
    r = await call(e, tctx(e), "brainstorm_start", {"topic": "x", "participants": ["praw", "dev"]})
    assert r.ok and r.data["thread_id"] != row["thread_id"]
    r = await call(e, tctx(e, thread=4242), "brainstorm_start", {"topic": "x", "participants": ["praw", "dev"]})
    assert r.ok and (await e.orch.repo.by_thread(r.data["thread_id"]))["parent_channel_id"] == TASKS_CH  # not a brainstorm thread
    await e.orch.wait_idle()


async def test_an_old_job_ending_late_does_not_drop_the_new_one(pool):
    e = setup(pool, ends)
    gate = asyncio.Event()

    async def old():
        await asyncio.sleep(0)
    e.orch.spawn("k", old())
    e.orch.spawn("k", gate.wait())
    await asyncio.sleep(0.01)
    assert "k" in e.orch._jobs
    gate.set()
    await e.orch.wait_idle()
    assert not e.orch._jobs
