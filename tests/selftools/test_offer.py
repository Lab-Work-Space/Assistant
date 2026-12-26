"""TASK-088 T88-23: self-tool offer classes, engine wiring, handler re-check, taint, reverse ops (T-R2, T-R3a/b/c)."""
import dataclasses
import sys
from types import SimpleNamespace

import pytest

from core.agent_tools.registry import Registry
from core.agents.engine import untainted
from core.interfaces import ToolContext, ToolResult, ToolSpec
from core.agents.untrusted import wrap_tool_result
from core.selftools import offer as O
from tests.test_agent_engine import Log, Sink, T, U, C, make, persona, req
from tests.test_persona_settings import OWNER, code, mk, stub



@pytest.fixture(autouse=True)
def _linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # the offer is Linux only; the darwin test flips it back
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


class Settings:
    def __init__(self, on=True, disabled=()):
        self.on, self.disabled = on, set(disabled)

    async def self_enabled(self, key): return self.on
    def is_disabled(self, pid): return pid in self.disabled


def spec(name="self_x"):
    async def h(ctx, a): return ToolResult(ok=True, content="ran")
    return ToolSpec(name, "[self-written tool] d", SCHEMA, h, 5.0, override_only=True)


def mkst(settings=None, backend=object(), names=("self_x",)):
    return O.SelfTools(settings or Settings(), lambda: backend, [spec(n) for n in names])


def pers(pid="mali", tools=("*",), deny=()):
    return dataclasses.replace(persona(tools), id=pid, deny=tuple(deny))


async def names(st, p): return [s.name for s in await st.initial(p, "hi")]


async def test_offer_classes():
    st = mkst()
    assert await names(st, pers("praw")) == ["self_x"]                      # Praw implicit
    assert await names(st, pers(tools=("respond",))) == []                  # nothing named
    assert await names(st, pers(tools=("*",))) == []                        # bare * does not count
    assert await names(st, pers(tools=("self_*",))) == ["self_x"]           # class self_*
    assert await names(st, pers(tools=("self_x",))) == ["self_x"]           # exact
    assert await names(st, pers(tools=("self_y",))) == []


async def test_not_offered_when_off_no_backend_disabled_denied():
    assert await names(mkst(Settings(on=False)), pers("praw")) == []
    assert await names(mkst(backend=None), pers("praw")) == []
    assert await names(mkst(Settings(disabled={"praw"})), pers("praw")) == []
    assert await names(mkst(), pers("praw", deny=("self_x",))) == []


async def test_darwin_not_offered(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert await names(mkst(), pers("praw")) == []


def tctx(p): return ToolContext(p, "r", 1, 1, None, "human_message", None, None, "discord")


async def test_handler_recheck():
    p = pers("praw")
    h = lambda st: st.specs[0].handler
    assert (await h(mkst())(tctx(p), {})).content == "ran"
    assert (await h(mkst(Settings(on=False)))(tctx(p), {})).error == "tool_disabled"
    assert (await h(mkst(backend=None))(tctx(p), {})).error == "sandbox_unavailable"
    assert (await h(mkst())(tctx(pers("mali", ("respond",))), {})).error == "tool_not_allowed"
    assert (await h(mkst())(tctx(pers("praw", deny=("self_x",))), {})).error == "tool_not_allowed"
    assert (await h(mkst(Settings(disabled={"praw"})))(tctx(p), {})).error == "tool_not_allowed"


async def test_in_flight_refused_after_switch_off():  # T-R2
    s = Settings()
    st = mkst(s)
    assert await names(st, pers("praw")) == ["self_x"]
    s.on = False
    assert (await st.specs[0].handler(tctx(pers("praw")), {})).error == "tool_disabled"
    assert await names(st, pers("praw")) == []


def test_self_result_taints():
    assert not untainted("self_x", {})


async def test_engine_offers_runs_taints_and_wraps():
    st = mkst()
    eng, ctx, ad, log = make([[C("self_x", {}), U()], [T("done"), U()]], persona(("respond",)))
    ctx.tools.register(st.specs[0])
    ctx.selftools = st
    res = await eng.run(req(Sink()))
    assert "self_x" in {t.name for t in ad.calls[0]["tools"]}
    assert res.tainted and res.tool_calls == ["self_x"]
    tool_msg = [m for m in ad.calls[1]["messages"] if m.role == "tool"][0]
    assert tool_msg.content == wrap_tool_result("self_x", True, "ran")


async def test_engine_deny_filters_self_tool():
    st = mkst()
    eng, ctx, ad, _ = make([[T("x"), U()]], dataclasses.replace(persona(("respond",)), deny=("self_x",)))
    ctx.tools.register(st.specs[0])
    ctx.selftools = st
    await eng.run(req(Sink()))
    assert "self_x" not in {t.name for t in ad.calls[0]["tools"]}


# -- T-R3: reverse ops through the TASK-087 persona tool setting ------------------------------------------
async def test_deny_and_plus_reverse(db):
    sv, ctx, _ = await mk(db)
    ctx.tools.register(spec("self_x"))
    await sv.persona_set("praw", "tools", "-self_x", OWNER)                 # T-R3a deny
    assert "self_x" in ctx.personas.get("praw").deny
    await sv.persona_set("praw", "tools", "+self_x", OWNER)                 # reverse
    assert "self_x" not in ctx.personas.get("praw").deny
    assert await code(sv.persona_set("praw", "tools", "+self_x", OWNER)) == "tool_not_persona"   # T-R3c: no prior deny
    await sv.persona_set("bank", "tools", "-self_x", OWNER)                 # T-R3b/c on a file persona
    assert "self_x" in ctx.personas.get("bank").deny
    await sv.persona_set("bank", "tools", "+self_x", OWNER)
    assert ctx.personas.get("bank").deny == ()


async def test_project_rounds_get_every_self_tool_but_a_block_and_a_disabled_persona_count():  # TASK-096
    st, run = mkst(), lambda p, trig: ToolContext(p, "r", 1, 1, None, trig, None, None, "discord")
    p = pers("mali", ("respond",))
    assert [s.name for s in await st.for_project(p)] == ["self_x"] and await names(st, p) == []
    assert (await st.specs[0].handler(run(p, "project_task"), {})).content == "ran"
    assert (await st.specs[0].handler(run(p, "scheduled"), {})).error == "tool_not_allowed"
    no = pers("mali", ("respond",), deny=("self_x",))
    assert await st.for_project(no) == [] and (await st.specs[0].handler(run(no, "project_task"), {})).error == "tool_not_allowed"
    off = mkst(Settings(disabled={"mali"}))
    assert await off.for_project(p) == [] and (await off.specs[0].handler(run(p, "project_task"), {})).error == "tool_not_allowed"


async def test_a_tool_built_for_a_project_is_not_offered_in_chats():  # G2T096-03
    st = mkst(names=("self_prj7",))
    assert await names(st, pers("praw")) == [] and await names(st, pers("mali", ("self_*",))) == []
    assert await names(st, pers("mali", ("self_prj7",))) == ["self_prj7"]
    assert [s.name for s in await st.for_project(pers("mali", ("respond",)))] == ["self_prj7"]
