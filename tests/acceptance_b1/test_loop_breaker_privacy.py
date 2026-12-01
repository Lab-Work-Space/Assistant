"""TASK-067 G067-07 / G067-01 on the real app: a repeat trip leaks no persona text into logs or notices; the live feed runs."""
import asyncio

from tests.acceptance_b1.harness import ADMIN, ALLOWED, APPROVER_ROLE, G, HUMAN, launch

MARK = "LOOPMARKER-9f3a41"


async def test_repeat_trip_posts_constant_notices_and_logs_no_persona_text(tmp_path, monkeypatch):
    r = await launch(tmp_path, monkeypatch, ["praw", "tek"], DISCORD_BOT_TOKEN_SYSTEM="tok-system-dddddddddddddddd", DISCORD_APP_ID_SYSTEM=4242)
    lg = r.ctx.loopguard
    assert lg._task is not None and lg.notifier is not None  # live job feed running, notifier attached
    orch = r.ctx.task_service.orch
    res = await orch.start(guild_id=G, channel_id=ALLOWED, topic="MARKQ", participants=["praw", "tek"],
                           caller="praw", kind="human", by_id=str(HUMAN))
    th = res["thread_id"]
    for _ in range(200):
        if r.log_events("loop.tripped"):
            break
        await asyncio.sleep(0.05)
    await orch.wait_idle()  # since 1d9ea96 a repeat trip in a brainstorm closes it with the owner's summary
    row = await r.ctx.db.fetchrow("SELECT status, close_reason FROM brainstorm_threads WHERE thread_id=?1", th)
    assert (row["status"], row["close_reason"]) == ("closed", "turn_limit")
    assert not lg.blocked(th) and lg.status()["scopes"] == {}  # the scope pause is lifted for the summary
    admin = [m for m in r.system_client.get_channel(ADMIN).sent if "loop breaker" in (m.content or "")]
    assert [m.content for m in admin] == [f"<@&{APPROVER_ROLE}> loop breaker: repeat in <#{th}>"]
    notices = [m for _, c, m in r.world.all if m.content and m.content.startswith("Agents paused here")]
    assert len(notices) == 1 and "loop breaker: repeat" in notices[0].content and notices[0].mentions.roles is False
    assert MARK not in r.log_text() and not any(MARK in (m.content or "") for m in r.system_client.get_channel(ADMIN).sent)
    assert not any(MARK in m.content for m in notices)
    ev = r.log_events("loop.tripped")
    assert len(ev) == 1 and ev[0]["rule"] == "repeat" and isinstance(ev[0]["value"], int)
    await r.stop()
