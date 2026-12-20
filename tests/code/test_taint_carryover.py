"""TASK-088 G1T088-12 / spec 3.4: taint carry-over. T-TC1 and T-TC2 (T-TC3..5 belong to T88-40)."""
import pytest

from core.agent_tools.task import make_tools
from tests.artifacts.envhelp import PS, tctx
from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures used by s)
from tests.code.test_self_request import GOAL, ask, founder, s  # noqa: F401  (fixtures)


@pytest.mark.parametrize("trigger", ["task_assigned", "approval_decided", "brainstorm_turn", "voice_note"])
async def test_tc1_reminder_fire_cannot_start_self_task(s, trigger):
    # a tainted run may create one reminder; it fires with no human message, so a self task is refused
    assert (await ask(s, founder(trigger=trigger, actor=None))).error == "code_refused:not_founder"
    assert await s.db.fetchval("SELECT count(*) FROM code_tasks") == 0


async def test_tc2_tainted_run_cannot_create_task():
    calls = []

    class Svc:
        async def create(self, ctx, a):
            calls.append(a)
            return {"task": "T-1"}

    create = make_tools(Svc())[0].handler
    r = await create(tctx(PS["praw"], tainted=True), {"assignee_agent_id": "tek", "title": "t"})
    assert (r.ok, r.error) == (False, "tainted_run") and calls == []
