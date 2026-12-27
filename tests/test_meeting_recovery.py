"""Audit 2026-12-27: a meeting, a task or a voice note survives one failed run."""
import pytest

from core.interfaces import AgentResult, Usage
from tests.test_brainstorm_memory import go, setup
from tests.conftest import task_card
from tests.test_tasks import call, make, pool, tctx  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")


class Hook:
    def __init__(self): self.calls, self.report = [], self
    async def meeting_closed(self, row, normal): self.calls.append((row["summary_message_id"], normal))


def broken(e, times, mode):
    orig, n = e.ctx.engine.run, [0]

    async def run(q):
        if q.trigger == "brainstorm_summary":
            n[0] += 1
            if n[0] <= times:
                if mode == "raise":
                    raise AssertionError()
                return AgentResult(mode == "empty", "", [], Usage(), [], "r", None if mode == "empty" else "provider_unavailable")
        return await orig(q)
    e.ctx.engine.run = run
    return n


@pytest.fixture
async def met(pool):  # noqa: F811
    await pool.execute("DELETE FROM brainstorm_threads")
    e = setup(pool, lambda r, n: "end" if n == 3 else None)
    e.ctx.projects = Hook()
    return e


@pytest.mark.parametrize("mode", ["raise", "fail", "empty"])
async def test_the_summary_gets_a_second_try(met, mode):
    n = broken(met, 1, mode)
    await go(met)
    ((mid, normal),) = met.ctx.projects.calls
    assert n[0] == 2 and mid and normal


@pytest.mark.parametrize("mode", ["raise", "fail", "empty"])
async def test_without_a_summary_the_thread_is_told_and_the_project_knows(met, mode):
    n = broken(met, 9, mode)
    await go(met)
    assert n[0] == 2 and met.ctx.projects.calls == [(None, True)]
    assert any("No summary" in x[2]["title"] for x in met.port.embeds)


async def test_one_failed_history_read_does_not_end_the_meeting(met):
    orig, n = met.port.history, [0]

    async def history(t, limit):
        n[0] += 1
        if n[0] == 2:
            raise RuntimeError("503")
        return await orig(t, limit)
    met.port.history = history
    await go(met)
    ((mid, normal),) = met.ctx.projects.calls
    assert mid and normal


@pytest.mark.parametrize("raises", [True, False])
async def test_a_task_whose_run_failed_is_open_again(pool, raises):  # noqa: F811
    await pool.execute("DELETE FROM tasks")
    e = make(pool, fail=True)
    if raises:
        async def run(q):
            raise AssertionError()
        e.ctx.engine.run = run
    assert (await call(e, tctx(e), "task_create", {"assignee_agent_id": "dev", "title": "t", **task_card()})).ok
    await e.orch.wait_idle()
    assert await pool.fetchval("SELECT status FROM tasks") == "open"
    assert any("open" in x[2]["title"] and "error" in x[2]["desc"] for x in e.port.embeds)
