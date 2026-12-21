"""TASK-089 T89-09: engine offering, untainted rules, Trigger (#05, #10, #19, #48)."""
import dataclasses
import typing

from core.agents.engine import UNTAINTED, _SOURCE, untainted
from core.budget.loop import AGENT_TRIGGERS
from core.interfaces import ToolResult, ToolSpec, Trigger
from tests.test_agent_engine import C, Sink, StreamEvent, T, U, make, persona, req

END = StreamEvent("done", stop_reason="end")
CALL = StreamEvent("done", stop_reason="tool_use")


def spec(name, h=None, **kw):
    async def ok(ctx, a):
        return ToolResult(True, "x")
    return ToolSpec(name, "d", {"type": "object", "additionalProperties": False, "properties": {}}, h or ok, **kw)


class FakeGaps:
    def __init__(self, specs):
        self.specs = specs

    async def initial(self, persona, text):
        return list(self.specs)


def rig(script, p=None, names=("gap_report",), probe=None):
    specs = [spec(n, override_only=True) for n in names]
    extra = [spec("probe", probe)] if probe else []
    eng, ctx, ad, log = make(script, p=p, tools=specs + extra)
    ctx.gaps = FakeGaps(specs)
    return eng, ctx, ad


def offered(ad, i=0):
    return {t.name for t in ad.calls[i]["tools"]}


def test_untainted_rules():  # #05, #19
    assert {"gap_report", "gap_list", "gap_group"} <= UNTAINTED
    assert untainted("code_task", {"target": "self", "gap_group": "x"})
    assert not untainted("code_task", {"task": "a", "goal": "b"}) and not untainted("code_task", {"target": "self"})
    assert not untainted("code_task", {"target": "self", "gap_group": "x", "task": "t"}) and not untainted("code_task", None)


def test_trigger_self_grow():  # #48
    assert "self_grow" in typing.get_args(Trigger) and _SOURCE["self_grow"] == "self_grow" and "self_grow" not in AGENT_TRIGGERS


async def test_offered_to_every_persona_and_deny_removes():  # #10
    eng, ctx, ad = rig([[T("ok"), U(), END]], p=persona(("respond",)))
    await eng.run(req(Sink()))
    assert "gap_report" in offered(ad)
    eng, ctx, ad = rig([[T("ok"), U(), END]], p=dataclasses.replace(persona(), deny=("gap_report",)))
    await eng.run(req(Sink()))
    assert "gap_report" not in offered(ad)


async def test_absent_with_tools_override():  # #10
    eng, ctx, ad = rig([[T("ok"), U(), END]])
    await eng.run(req(Sink(), tools_override=("respond",)))
    assert "gap_report" not in offered(ad)


async def test_no_gaps_service_no_change():
    eng, ctx, ad, log = make([[T("ok"), U(), END]])
    await eng.run(req(Sink()))
    assert "gap_report" not in offered(ad)


async def test_grow_run_stays_untainted_after_three_tool_kinds():  # #19
    seen = []

    async def probe(ctx, a):
        seen.append(ctx.tainted)
        return ToolResult(True, "x")

    async def grow(ctx, a):
        return ToolResult(True, "x")
    names = ("gap_report", "gap_list", "gap_group")
    specs = [spec(n, override_only=True) for n in names]
    code = ToolSpec("code_task", "d", {"type": "object", "additionalProperties": False, "properties": {"target": {"type": "string"}, "gap_group": {"type": "string"}}}, grow, override_only=True)
    eng, ctx, ad, log = make([[C("gap_list", {}, "1"), C("gap_group", {}, "2"), C("gap_report", {}, "3"),
                               C("code_task", {"target": "self", "gap_group": "g"}, "4"), U(), CALL],
                              [C("probe", {}), U(), CALL], [T("done"), U(), END]], tools=specs + [code, spec("probe", probe)])
    ctx.gaps = FakeGaps(specs + [code])
    await eng.run(req(Sink(), trigger="self_grow", human_user_id=None, human_actor=None))
    assert seen == [False]
