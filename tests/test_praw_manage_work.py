"""TASK-076 through the real ReplyGate and the real Engine (G1T076-04, -07): only the gate under test can fail."""
import dataclasses
import types

import pytest

from core.agent_tools.registry import Registry
from core.agents.engine import Engine
from core.interfaces import AppContext, ToolResult, ToolSpec
from tests.discord_fakes import ALLOWED, HUMAN, Channel
from tests.test_agent_engine import Adapter, C, Sink, StreamEvent, T, U
from tests.test_reply_gate import PRAW_BOT, TEK_BOT
from tests.test_reply_gate import M as GM
from tests.test_reply_gate import U as BotUser
from tests.test_reply_gate import make as gate_make
from tests.test_tasks import make as tasks_make
from tests.test_tasks import mk, task_card, tctx

MARK = "ZZMARK-9f3"
END = StreamEvent("done", stop_reason="end")


async def rig(tmp_path, db, script):
    e = tasks_make(db)
    g, app, gctx, prov, _ = gate_make(tmp_path, db)
    ps = [dataclasses.replace(p, tools=("*",), model="gemini/gemini-x", cheap_model="gemini/cheap") for p in gctx.personas.all()]
    reg = types.SimpleNamespace(all=lambda: ps, get=lambda i: next((p for p in ps if p.id == i), None))
    ad = Adapter(script)
    cfg = types.SimpleNamespace(agent_max_concurrency=2, agent_run_timeout_s=5, provider_idle_timeout_s=1, agent_max_tool_rounds=4,
                                agent_max_output_tokens=100, prompts_dir="prompts", app_timezone="Asia/Bangkok",
                                dm_max_per_hour_per_agent=20, anthropic_api_key=None, google_api_token=None)
    actx = AppContext(config=cfg, log=e.ctx.log, db=db, personas=reg, surface="discord", approver_policy=None,
                      budget=gctx.budget, providers={"google": ad}, sinks=None)
    actx.tools = e.ctx.tools
    async def knowledge_read(ctx, a): return ToolResult(True, "steering text")
    actx.tools.register(ToolSpec("knowledge_read", "d", {"type": "object", "additionalProperties": False}, knowledge_read))
    e.ps.update({p.id: p for p in ps})
    gctx.personas, gctx.engine, gctx.task_service = reg, Engine(actx), e.svc
    gctx.sinks = types.SimpleNamespace(for_channel=lambda ch, p: Sink())
    app.ctx, app.log, app.intake = gctx, e.ctx.log, types.SimpleNamespace(user=types.SimpleNamespace(id=PRAW_BOT))
    app.client_for = lambda pid: types.SimpleNamespace(user=types.SimpleNamespace(id={"praw": PRAW_BOT, "tek": TEK_BOT}[pid]))
    return e, g, app


def cancel_script(code):
    return [[C("task_cancel", {"code": code, "reason": MARK}), U(), StreamEvent("done", stop_reason="tool_use")],
            [T("ok"), U(), END]]


def last_tool_error(e):
    return [f["error"] for ev, f in e.ctx.log.recs if ev == "tool.call" and f["name"] == "task_cancel"]


async def status(db, code):
    return await db.fetchval("SELECT status FROM tasks WHERE code=?1", code)


def thread_msg(text, ch, mentions=()):
    return GM(text, ch=ch, mentions=mentions, attachments=[], embeds=[], stickers=[])


async def test_voice_turn_reaches_the_tool(tmp_path, db):  # OQ-1, G1T076-04 (4)
    e, g, app = await rig(tmp_path, db, [])
    code = await mk(e, human=HUMAN)
    e.ctx.log.recs.clear()
    ad = g.ctx.engine.ctx.providers["google"]
    ad.script[:] = cancel_script(code)
    await g.dispatch(app, GM(f"cancel {code}"), "praw", "voice_name", voice=True)
    assert last_tool_error(e) == [None] and await status(db, code) == "cancelled"


async def test_followup_in_task_thread_with_praw_assignee_is_refused(tmp_path, db):  # G1T076-04 (1)
    e, g, app = await rig(tmp_path, db, [])
    r = await e.ctx.tools.invoke(tctx(e, agent="dev", human=HUMAN), types.SimpleNamespace(id="1", name="task_create", arguments={
        "assignee_agent_id": "praw", "title": "T", **task_card()}), e.ctx.tools.for_agent(e.ps["dev"]))
    await e.orch.wait_idle()
    code, tid = r.data["task"], r.data["thread_id"]
    e.ctx.log.recs.clear()
    g.ctx.engine.ctx.providers["google"].script[:] = cancel_script(code)
    await g.handle(app, thread_msg(f"cancel {code}", Channel(tid, parent=Channel(ALLOWED))))
    assert last_tool_error(e) == ["not_allowed_here"] and await status(db, code) != "cancelled"


async def test_mention_praw_in_task_thread_owned_by_other_persona_reaches_the_tool(tmp_path, db):  # G1T076-04 (2)
    e, g, app = await rig(tmp_path, db, [])
    r = await e.ctx.tools.invoke(tctx(e, agent="praw", human=HUMAN), types.SimpleNamespace(id="1", name="task_create", arguments={
        "assignee_agent_id": "dev", "title": "T", **task_card()}), e.ctx.tools.for_agent(e.ps["praw"]))
    await e.orch.wait_idle()
    code, tid = r.data["task"], r.data["thread_id"]
    e.ctx.log.recs.clear()
    g.ctx.engine.ctx.providers["google"].script[:] = cancel_script(code)
    await g.handle(app, thread_msg(f"cancel {code}", Channel(tid, parent=Channel(ALLOWED)), mentions=[BotUser(PRAW_BOT)]))
    assert last_tool_error(e) == [None] and await status(db, code) == "cancelled"


async def test_real_engine_taint_chain_and_no_marker_in_logs(tmp_path, db):  # G1T076-07
    e, g, app = await rig(tmp_path, db, [])
    a, b = await mk(e, human=HUMAN), await mk(e, human=HUMAN)
    e.ctx.log.recs.clear()
    tc = lambda n, c: C("task_cancel", {"code": c, "reason": MARK}, id=n)  # noqa: E731
    g.ctx.engine.ctx.providers["google"].script[:] = [
        [tc("c1", a), U(), StreamEvent("done", stop_reason="tool_use")],
        [tc("c2", b), U(), StreamEvent("done", stop_reason="tool_use")], [T("ok"), U(), END]]
    await g.dispatch(app, GM("cancel both"), "praw", "name")
    assert last_tool_error(e) == [None, None]  # task_cancel then task_cancel stays untainted
    c = await mk(e, human=HUMAN)
    e.ctx.log.recs.clear()
    g.ctx.engine.ctx.providers["google"].script[:] = [
        [C("knowledge_read", {}, id="k"), U(), StreamEvent("done", stop_reason="tool_use")],
        [tc("c3", c), U(), StreamEvent("done", stop_reason="tool_use")], [T("ok"), U(), END]]
    await g.dispatch(app, GM("read then cancel"), "praw", "name")
    assert last_tool_error(e) == ["tainted_run"] and await status(db, c) != "cancelled"
    assert MARK not in repr(e.ctx.log.recs)


# ---- G1T076-01b: ToolContext.human_text is set by the engine from the human's own message only
async def _seen_human_text(**kw):
    from tests.test_agent_engine import C as CC, Sink as SK, T as TT, U as UU, make as emake, req as ereq, tool as etool
    seen = []

    async def spy(ctx, a):
        seen.append(ctx.human_text)
        return ToolResult(True, "r")
    eng, ctx, ad, log = emake([[TT("model said TIDLEAK123"), CC("spy", {}), UU(), StreamEvent("done", stop_reason="tool_use")],
                               [TT("done"), UU(), END]], tools=[etool("spy", spy)])
    await eng.run(ereq(SK(), **kw))
    return seen


async def test_engine_human_text_is_the_human_message_only():
    assert await _seen_human_text(text="close 86abc12xy") == ["close 86abc12xy"]  # model text "TIDLEAK123" never appears


@pytest.mark.parametrize("trig", ["task_assigned", "approval_decision", "voice_note", "brainstorm_turn"])
async def test_engine_human_text_empty_for_other_triggers(trig):
    seen = await _seen_human_text(trigger=trig, text="close 86abc12xy", human_user_id=None, human_actor=None)
    assert seen == [""]  # never the trigger text (a task body is third-party text)
