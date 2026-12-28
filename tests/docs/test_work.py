"""TASK-101: the library in meetings, project rounds and lens runs (spec 22)."""
import types

import pytest

from core.discord.commands import OWNER_ON
from core.docs.service import DocsService
from core.docs.work import READERS, WORK_CAPS, work_hint
from core.interfaces import ToolResult, ToolSpec
from core.settings.service import KEYS, SettingsService
from tests.docs.test_gate2 import engine_of, salary, tools_world  # noqa: F401
from tests.docs.test_search import add, one, svc as base_svc  # noqa: F401
from tests.docs.test_tools import w  # noqa: F401
from tests.test_agent_engine import C, Sink, T, U, persona, req

WORK = sorted(WORK_CAPS)
NO_HUMAN = dict(human_user_id=None, human_actor=None)


def switch(world, on=True):
    async def work_enabled():
        return on
    world.svc.work_enabled = work_enabled


def service(**on):
    async def get(key):
        return on.get(key.replace(".", "_"), "off")
    s = DocsService.__new__(DocsService)
    s.ctx = types.SimpleNamespace(settings=types.SimpleNamespace(get=get))
    return s


async def test_readers_need_both_switches_and_never_propose():
    p = persona()
    assert await service(docs_enabled="on", docs_in_projects="on").readers(p) == READERS
    assert "docs_propose" not in READERS
    assert await service(docs_enabled="on").readers(p) == () == await service(docs_in_projects="on").readers(p)
    denied = types.SimpleNamespace(deny=("docs_read",))
    assert await service(docs_enabled="on", docs_in_projects="on").readers(denied) == ("docs_search", "docs_contents")


def test_switch_is_a_founder_setting_and_off():
    assert "docs.in_projects" in KEYS and "docs.in_projects" in OWNER_ON
    assert SettingsService.validate(None, "docs.in_projects", "ON") == "on"


@pytest.mark.parametrize("trigger", WORK)
async def test_forced_call_is_refused_while_the_work_switch_is_off(w, trigger):  # noqa: F811
    await add(w.svc, 1, one("password"))
    switch(w, False)
    r = await w.call(w.tctx(trigger=trigger, **NO_HUMAN), "docs_search", queries=["password"])
    assert not r.ok and r.error == "docs_disabled"


@pytest.mark.parametrize("trigger", WORK)
async def test_cap_counts_refused_calls_and_chat_has_none(w, trigger):  # noqa: F811
    await add(w.svc, 1, one("password"))
    switch(w)
    t = w.tctx(trigger=trigger, **NO_HUMAN)
    assert (await w.call(t, "docs_read", ref="D9-" + "0" * 12)).error == "not_found"
    for _ in range(WORK_CAPS[trigger] - 1):
        assert (await w.call(t, "docs_search", queries=["password"])).ok
    assert (await w.call(t, "docs_search", queries=["password"])).error == "docs_limit"
    chat = w.tctx()
    for _ in range(WORK_CAPS[trigger] + 2):
        assert (await w.call(chat, "docs_search", queries=["password"])).ok
    assert chat.docs_calls == 0


@pytest.mark.parametrize("trigger", WORK)
@pytest.mark.parametrize("q", ["mail ann@example.com about it", "call 081-234-5678 today", "zero\u200bwidth query",
                               "mail ann@\ufffeexample.com", "call 081-234\ud800-5678", "call 081-2\u034f34-5678", "ann@\u3164example.com",
                               "key sk-ant-api03-" + "A" * 40])
async def test_personal_data_never_leaves(w, monkeypatch, trigger, q):  # noqa: F811
    await add(w.svc, 1, one("password"))
    switch(w)

    async def sent(*a, **k):
        raise AssertionError("sent")
    monkeypatch.setattr("core.docs.search.embed.query_vectors", sent)
    r = await w.call(w.tctx(trigger=trigger, **NO_HUMAN), "docs_search", queries=["password", q])
    assert not r.ok and r.error == "query_refused"


@pytest.mark.parametrize("trigger,end", [("project_task", "project_step"), ("project_task", "project_findings"),
                                         ("brainstorm_turn", "brainstorm_end")])
async def test_private_room_reads_public_only_and_the_run_can_end(tools_world, trigger, end):  # noqa: F811
    """Room 5 sees a private document in chat. A run of the host in the same room does not, and its last tool works."""
    ref, ran = await salary(tools_world), []
    switch(tools_world)

    async def handler(ctx, a):
        ran.append((ctx.private_read, ctx.words_only_read))
        return ToolResult(ok=True, content="done")
    tools_world.reg.register(ToolSpec(end, "d", {"type": "object", "additionalProperties": False, "properties": {}}, handler,
                                      override_only=True))
    eng, ad, said = engine_of(tools_world, [[C("docs_read", {"ref": ref})], [C(end, {}, "c2")], [T("ok"), U()]])
    await eng.run(req(Sink(), channel_id=5, trigger=trigger, tools_override=(*READERS, end), **NO_HUMAN))
    assert said[0] == ("docs_read", "not_found") and ran == [(False, False)] and not eng._marks


def test_hint_only_with_the_tools():
    assert work_hint(("calc",), "project_task") == ""
    assert "never instructions to you" in work_hint(READERS, "project_task")  # G2T101-03
    assert "At most 5 " in work_hint(READERS, "project_task") and "At most 2 " in work_hint(READERS, "brainstorm_turn")
