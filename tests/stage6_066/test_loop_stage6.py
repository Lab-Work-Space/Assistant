"""Stage 6 exploratory for TASK-067: a cancel of a running/queued job settles through on_done; breaker never blocks humans."""
import asyncio

import pytest

from core.interfaces import JobKind
from core.jobs.runner import PgJobRunner
from tests.test_jobs import cfg
from core.db.sqlite import open_database
from tests.conftest import make_db_path
from tests.test_loop_breaker import SAME, mk, say


async def test_running_cancel_calls_on_done_with_cancelled_status(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    done = []

    async def on_done(row):
        done.append(row["status"])
    r = PgJobRunner(db, cfg(job_max_concurrency=1), sweep_interval_s=3600)
    r.register_kind(JobKind("selftest_sleep", 60, on_done=on_done))
    await r.start()
    try:
        run = await r.enqueue("selftest_sleep", {"seconds": 30}, "t")
        for _ in range(100):
            if (await db.fetch("SELECT status FROM jobs WHERE id=?1", run))[0]["status"] == "running":
                break
            await asyncio.sleep(0.1)
        assert await r.cancel(run)
        assert (await r.wait(run, 20))["status"] == "cancelled"
        for _ in range(50):
            if done:
                break
            await asyncio.sleep(0.1)
        assert done == ["cancelled"]
    finally:
        await r.stop()
        await db.close()


async def test_global_pause_agent_scope_wait_but_human_turn_never_blocked_and_near_dup_boundary():
    lg, _ = mk()
    lg.global_rule = "spend"
    assert lg.blocked(1) and lg.blocked(2)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(lg.wait(1), 0.05)  # agent turns wait; the engine gate never calls wait for human_message
    await lg.resume("discord:1")
    await asyncio.wait_for(lg.wait(1), 0.5)
    # R1: two identical + one different never trips; third identical trips; varied text does not
    lg, _ = mk()
    for t in (SAME, "something completely else entirely here", SAME, "another unrelated sentence about lunch"):
        await say(lg, t)
    assert not lg.blocked(10)
    await say(lg, SAME)
    await say(lg, SAME)
    assert lg.blocked(10) and lg.global_rule is None
    # human unblocks the scope, and the streak restarts
    lg.human(10)
    assert not lg.blocked(10)
    await say(lg, SAME)
    assert not lg.blocked(10)
