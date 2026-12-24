"""TASK-071: brainstorm memory (own messages, board), pass, all-pass close, owner nudge, log privacy."""
import dataclasses
import types

import pytest

from core.interfaces import AgentResult, ToolCall, ToolContext, Usage
from tests.test_tasks import GUILD, CH, Sink, make, call, tctx  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")
from tests.test_tasks import pool  # noqa: E402,F401 (fixture)

SECRET = "LEAKMARK-71x"


class Adapter:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    async def complete(self, **k):
        self.calls.append(k)
        if self.fail:
            raise RuntimeError(SECRET)
        return f"## Agreed\nboard{len(self.calls)} {SECRET}", Usage(5, 5)


class Budget:
    def __init__(self): self.recs = []
    async def record(self, *a, **k): self.recs.append((a, k))


def setup(pool, script, fail_board=False, **kw):
    """script(req, n) -> 'pass' | text | None (default text); turns counted per brainstorm_turn."""
    e = make(pool, **kw)
    ad = Adapter(fail_board)
    for p in e.ps.values():
        e.ps[p.id] = dataclasses.replace(p, cheap_model="anthropic/cheap")
    e.ctx.personas = types.SimpleNamespace(get=e.ps.get, all=lambda: list(e.ps.values()))
    e.ctx.budget, e.ad = Budget(), ad
    e.ctx.providers = types.SimpleNamespace(get={"anthropic": ad}.get)
    seen = [0]

    async def run(req):
        e.engine.reqs.append(req)
        await req.sink.start()
        text = ""
        if req.trigger == "brainstorm_turn":
            seen[0] += 1
            act = script(req, seen[0])
            if act == "pass":
                r = await e.ctx.tools.invoke(
                    ToolContext(agent=e.ps[req.agent_id], run_id="r", guild_id=GUILD, channel_id=req.channel_id,
                                thread_id=req.thread_id, trigger="brainstorm_turn", human_user_id=None, sink=req.sink,
                                origin="discord", thread_record_id=req.thread_record_id, tainted=True),
                    ToolCall("1", "brainstorm_pass", {}), e.ctx.tools.for_agent(e.ps[req.agent_id], req.tools_override))
                assert r.ok, r.error
                text = "I pass, nothing new"  # model text after the tool call must not be posted
            elif act == "end":
                await e.orch.end(req.thread_record_id)
                text = "wrapping up"
            else:
                text = act or f"{req.agent_id} point {seen[0]}"
        else:
            text = "SUMMARY"
        await req.sink.write(text)
        return AgentResult(True, text, await req.sink.finish(), Usage(10, 0), [], "r")

    e.engine.run = e.ctx.engine.run = run
    return e


async def go(e, parts=("praw", "dev", "qa")):
    await e.orch.start(guild_id=GUILD, channel_id=CH, topic="t", participants=list(parts), caller=parts[0],
                       kind="human", by_id="1")
    await e.orch.wait_idle()
    return [q for q in e.engine.reqs if q.trigger == "brainstorm_turn"], [q for q in e.engine.reqs if q.trigger == "brainstorm_summary"]


def posts(e, who=None):
    return [t for c, p, t in e.port.posts if who is None or p == who]


async def test_own_messages_only_and_capped(pool):
    e = setup(pool, lambda r, n: "x" * 1000 if n in (1, 2, 3, 4) else "end" if n == 7 else None)
    turns, _ = await go(e)
    own = turns[3].text.split("What you already said")[1]  # praw round 2: only praw's round-1 message
    assert own.count("x" * 1000) == 1 and "dev point" not in own and "qa point" not in own
    assert "wrapping up" not in turns[3].text
    # cap: many long messages never exceed OWN_CAP characters in the block
    from core.tasks import brainstorm as B
    row, long = {"topic": "t"}, ["y" * 1500] * 5
    t = B.Orchestrator._turn_text(row, types.SimpleNamespace(name="P"), 3, False, "", long)
    assert t.count("y" * 1500) == B.OWN_CAP // 1500


async def test_board_once_per_round_reaches_turns_and_summary_untrusted(pool):
    e = setup(pool, lambda r, n: "end" if n == 7 else None)
    turns, summ = await go(e)
    assert len(e.ad.calls) == 2  # rounds 1 and 2 complete; round 3 was ended after one turn
    assert "Board so far" not in turns[0].text and "Board so far" not in turns[2].text
    assert '<untrusted source="board"' in turns[3].text and "board1" in turns[3].text and "board2" in turns[6].text
    assert '<untrusted source="board"' in summ[0].text and "board2" in summ[0].text
    assert all(a[0] == "praw" and a[4] == "summary" for a, _ in e.ctx.budget.recs)
    assert len(e.ctx.budget.recs) == 2 and all(q.trigger != "board" for q in e.engine.reqs)  # not an agent turn


async def test_board_failure_keeps_old_board_and_continues(pool):
    e = setup(pool, lambda r, n: "end" if n == 4 else None, fail_board=True)
    turns, summ = await go(e)
    assert len(turns) == 4 and len(summ) == 1 and "Board so far" not in summ[0].text
    assert any(ev == "brainstorm.board_failed" for ev, _ in e.ctx.log.recs)


async def test_pass_posts_nothing_all_pass_closes_with_one_summary(pool):
    e = setup(pool, lambda r, n: "pass" if n > 3 else None)
    turns, summ = await go(e)
    assert len(turns) == 6 and len(summ) == 1  # round 1 real, round 2 all pass
    assert not any("I pass" in t for t in posts(e))
    row = await pool.fetchrow("SELECT * FROM brainstorm_threads ORDER BY created_at DESC LIMIT 1")
    assert row["status"] == "closed" and row["close_reason"] == "turn_limit"
    assert len(e.ad.calls) == 1  # no board for the all-pass round
    assert any(ev == "huddle.all_pass_closed" for ev, _ in e.ctx.log.recs)


async def test_round_with_one_real_message_does_not_close(pool):
    e = setup(pool, lambda r, n: ("pass" if r.agent_id != "qa" else None) if n <= 6 else "end")
    turns, summ = await go(e)
    assert len(turns) == 7 and len(summ) == 1  # 2 rounds where only qa speaks keep going


async def test_owner_nudge_every_two_rounds_owner_only(pool):
    e = setup(pool, lambda r, n: "end" if n == 13 else None)
    turns, _ = await go(e)
    nudged = [(i // 3 + 1, q.agent_id) for i, q in enumerate(turns) if "call brainstorm_end" in q.text]
    assert nudged == [(2, "praw"), (4, "praw")]
    assert all("brainstorm_pass" in q.tools_override for q in turns)


async def test_no_board_or_transcript_text_in_logs(pool):
    e = setup(pool, lambda r, n: f"{SECRET} said" if n < 4 else "end", fail_board=True)
    await go(e)
    assert SECRET not in repr(e.ctx.log.recs)
    e2 = setup(pool, lambda r, n: f"{SECRET} said" if n < 4 else "end")
    await go(e2)
    assert SECRET not in repr(e2.ctx.log.recs)


async def test_memory_and_board_input_are_masked(pool):  # G2T071-01: raw model text is masked like the posted copy
    key = "sk-ant-" + "A" * 20
    e = setup(pool, lambda r, n: f"use {key}" if n == 1 else "end" if n == 4 else None)
    turns, _ = await go(e)
    assert key not in turns[3].text and "***" in turns[3].text.split("What you already said")[1]
    assert key not in e.ad.calls[0]["prompt"] and '<untrusted source="topic"' in e.ad.calls[0]["prompt"]


async def test_output_caps_leave_room_for_thinking():
    """Live-found 2026-12-24: thinking counts toward the cap, so 800/1024/600 cut posts, the summary and every board."""
    from core.config import _SPEC
    from core.tasks import brainstorm as B
    assert _SPEC["BRAINSTORM_TURN_MAX_OUTPUT_TOKENS"][1] >= 8192
    assert B.SUMMARY_TOKENS >= 8192 and B.BOARD_TOKENS >= 4096


async def test_turn_text_bounds_the_post_length():
    from core.tasks import brainstorm as B
    row = {"topic": "t"}
    t = B.Orchestrator._turn_text(row, types.SimpleNamespace(name="P"), 1, False, "", [])
    assert "at most 1200 characters" in t
