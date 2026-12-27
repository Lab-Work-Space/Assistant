"""TASK-078: prompt caching and the tool catalog (G1T078-01..08, spec T1-T14)."""
import asyncio
import dataclasses
import math
import shutil
import sqlite3
import types
from datetime import datetime
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest

from core.agent_tools.registry import Registry
from core.agents import prompt_builder as pb
from core.approvals.depts import DEPT_CODES
from core.budget import guard as G, prices, repo
from core.config import PROJECT_ROOT
from core.db.sqlite import VERSIONS_DIR, connect
from core.functions.logs.masking import mask_secrets
from core.interfaces import ChatMessage, StreamEvent, ToolCall, ToolResult, ToolSpec, Usage
from core.migration.runner import migrate
from core.provider.anthropic.adapter import AnthropicAdapter
from core.provider.google.adapter import GoogleAdapter, _usage
from core.tools_builtin import access, loader, service
from tests.test_agent_engine import C, Sink, T, U, make as make_engine, persona, req
from tests.tools_builtin.test_tb_framework import ALL_ON, DEV, OTHER_DEPT, mk

CATALOG = {"data_analyze", "doc_create", "calc", "compression", "browser_chrome", "security_code", "screen_capture", "cmd",
           "analysis_video", "analysis_security", "analysis_audio", "security_site", "file_library"}
EPH = {"type": "ephemeral"}


# ---- T1 / T2 Anthropic
class _Stream:
    def __init__(self, usage):
        self.usage = usage

    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def __aiter__(self): return self
    async def __anext__(self): raise StopAsyncIteration
    async def get_final_message(self): return NS(content=[], usage=self.usage, stop_reason="end_turn")


def _anthropic(usage=None):
    seen = {}

    class Messages:
        def stream(self, **kw):
            seen.update(kw)
            return _Stream(usage or NS(input_tokens=1, output_tokens=2))

    return AnthropicAdapter(client=NS(messages=Messages())), seen


def _spec(n, d="Does n. More."):
    return ToolSpec(n, d, {"type": "object", "additionalProperties": False}, None)


async def _drain(it):
    return [e async for e in it]


def _markers(kw):
    out = []
    for t in kw.get("tools", []):
        out.append(("tool", t.get("cache_control")))
    s = kw["system"]
    for b in s if isinstance(s, list) else []:
        out.append(("system", b.get("cache_control")))
    for m in kw["messages"]:
        for b in m["content"] if isinstance(m["content"], list) else []:
            out.append(("msg", b.get("cache_control")))
    return [(w, c) for w, c in out if c]


async def test_anthropic_three_markers_and_shapes():
    a, kw = _anthropic()
    msgs = [ChatMessage("user", "hello")]
    await _drain(a.stream(model="m", system="STABLE\nTAIL", messages=msgs, tools=[_spec("a"), _spec("b"), _spec("c")],
                          max_output_tokens=10, effort="low", timeout_s=1, stable_chars=7, stable_tools=2))
    assert [b["text"] for b in kw["system"]] == ["STABLE\n", "TAIL"]
    assert "cache_control" in kw["system"][0] and "cache_control" not in kw["system"][1]
    assert [("cache_control" in t) for t in kw["tools"]] == [False, True, False]
    assert kw["messages"][-1]["content"] == [{"type": "text", "text": "hello", "cache_control": EPH}]
    assert msgs[0].content == "hello"  # engine objects untouched
    mk_ = _markers(kw)
    assert len(mk_) == 3 and all(c == EPH for _, c in mk_)


async def test_anthropic_no_tools_no_bp1_and_clamp_and_zero():
    a, kw = _anthropic()
    await _drain(a.stream(model="m", system="ab", messages=[ChatMessage("user", "x")], tools=[], max_output_tokens=1,
                          effort="low", timeout_s=1, stable_chars=99, stable_tools=5))
    assert "tools" not in kw and kw["system"] == [{"type": "text", "text": "ab", "cache_control": EPH}]  # clamped: one block, no empty tail
    a, kw = _anthropic()
    await _drain(a.stream(model="m", system="ab", messages=[ChatMessage("user", "x")], tools=[_spec("a")], max_output_tokens=1,
                          effort="low", timeout_s=1))
    assert kw["system"] == "ab" and "cache_control" not in kw["tools"][0]  # 0 = no marker


async def test_anthropic_bp3_on_tool_result_block():
    a, kw = _anthropic()
    msgs = [ChatMessage("user", "q"), ChatMessage("assistant", "", [ToolCall("t1", "x", {})]),
            ChatMessage("tool", "r1", tool_call_id="t1", name="x"), ChatMessage("tool", "r2", tool_call_id="t2", name="y")]
    await _drain(a.stream(model="m", system="S", messages=msgs, tools=[], max_output_tokens=1, effort="low", timeout_s=1))
    blocks = kw["messages"][-1]["content"]
    assert "cache_control" not in blocks[0] and blocks[-1]["cache_control"] == EPH
    assert len([1 for m in kw["messages"] for b in (m["content"] if isinstance(m["content"], list) else []) if "cache_control" in b]) == 1


async def test_anthropic_usage_mapping_and_none_to_zero():
    a, _ = _anthropic(NS(input_tokens=3, output_tokens=4, cache_read_input_tokens=50, cache_creation_input_tokens=60))
    ev = [e for e in await _drain(a.stream(model="m", system="S", messages=[ChatMessage("user", "x")], tools=[],
                                           max_output_tokens=1, effort="low", timeout_s=1)) if e.kind == "usage"][0]
    assert ev.usage == Usage(3, 4, 50, 60)
    a, _ = _anthropic(NS(input_tokens=3, output_tokens=4, cache_read_input_tokens=None, cache_creation_input_tokens=None))
    ev = [e for e in await _drain(a.stream(model="m", system="S", messages=[ChatMessage("user", "x")], tools=[],
                                           max_output_tokens=1, effort="low", timeout_s=1)) if e.kind == "usage"][0]
    assert ev.usage == Usage(3, 4, 0, 0)


# ---- T2 / T3 Gemini
def test_google_usage_mapping_floor_and_none():
    md = NS(prompt_token_count=1000, candidates_token_count=10, thoughts_token_count=None, cached_content_token_count=800)
    assert _usage(md) == Usage(200, 10, 800, 0)
    md = NS(prompt_token_count=100, candidates_token_count=10, thoughts_token_count=0, cached_content_token_count=500)
    assert _usage(md).input_tokens == 0  # G1T078-06 floor
    md = NS(prompt_token_count=100, candidates_token_count=10, thoughts_token_count=0, cached_content_token_count=None)
    assert _usage(md) == Usage(100, 10, 0, 0)


async def test_google_stable_in_system_instruction_tail_first_part():
    seen = {}

    class Models:
        async def generate_content_stream(self, model, contents, config):
            seen.update(contents=contents, config=config)

            async def it():
                yield NS(usage_metadata=None, candidates=[NS(finish_reason="STOP", content=None)])
            return it()

    g = GoogleAdapter(client=NS(aio=NS(models=Models())), tts_client=object())
    await _drain(g.stream(model="m", system="STABLE\nTAIL", messages=[ChatMessage("user", "hello")], tools=[], max_output_tokens=5,
                          effort="low", timeout_s=1, stable_chars=7, stable_tools=0))
    assert seen["config"].system_instruction == "STABLE\n"
    parts = seen["contents"][0].parts
    assert parts[0].text == "TAIL" and parts[1].text == "hello"
    await _drain(g.stream(model="m", system="ALL", messages=[ChatMessage("user", "hello")], tools=[], max_output_tokens=5,
                          effort="low", timeout_s=1))
    assert seen["config"].system_instruction == "ALL" and len(seen["contents"][0].parts) == 1


# ---- T4 / T14 prompt order
CFG = NS(prompts_dir=str(PROJECT_ROOT / "prompts"), app_timezone="Asia/Bangkok")
R = NS(system_extra="", origin="discord", guild_id=1, thread_id=None)


def _p(extra=""):
    return NS(system_extra=extra, origin="discord", guild_id=1, thread_id=None)


def test_stable_block_byte_equal_across_now_and_text():
    p = persona()
    t1, n1 = pb.build_system(p, [p], CFG, _p(), now=datetime(2026, 1, 1, 1, 1, tzinfo=ZoneInfo("UTC")), catalog=[_spec("zz"), _spec("aa")],
                             voice_note="V")
    t2, n2 = pb.build_system(p, [p], CFG, _p(), now=datetime(2027, 5, 5, 5, 5, tzinfo=ZoneInfo("UTC")), catalog=[_spec("aa"), _spec("zz")],
                             voice_note="V")
    assert n1 == n2 and t1[:n1] == t2[:n2] and t1 != t2
    assert t1[n1:].startswith("Now: ") and t1.endswith("Channel: channel") and t1[:n1].endswith("\n")
    assert t1.index("- aa:") < t1.index("- zz:") and t1.index("## Tool catalog") < t1.index("V") < n1


def test_no_catalog_section_when_empty():
    p = persona()
    t, n = pb.build_system(p, [p], CFG, _p())
    assert "Tool catalog" not in t and "tool_use" not in t


def test_secret_in_system_extra_raises_and_overlay_drop_rule():
    p = persona()
    with pytest.raises(pb.PromptError) as e:
        pb.build_system(p, [p], CFG, _p("key sk-ant-SUPERSECRETVALUE123456"))
    assert e.value.code == "prompt_contains_secret"
    t, n = pb.build_system(p, [p], CFG, _p(), overlay="has sk-ant-SUPERSECRETVALUE123456")
    assert "SUPERSECRET" not in t
    t, n = pb.build_system(p, [p], CFG, _p(), overlay="LESSON")
    assert "LESSON" in t[:n]  # overlay ends the stable block


def test_catalog_line_format():
    assert pb.catalog_line(_spec("x", "First   sentence here. Second one.")) == "- x: First sentence here."
    assert len(pb.catalog_line(_spec("x", "y" * 500))) == len("- x: ") + 120


# ---- T5 cost
class _Log:
    def __init__(self): self.rows = []
    def write_log(self, s, e, level="INFO", **f): self.rows.append((e, level, f))


def _guard():
    return G.Guard(NS(log=_Log(), config=NS(app_timezone="Asia/Bangkok"), db=None))


def test_cost_exact_cache_tokens_and_unknown():
    g = _guard()
    assert g._cost("claude-opus-5-5", Usage(100, 0, 1000, 500), "chat", 0) == 3100  # G1T078-06 worked case
    assert g._cost("claude-sonnet-5-5", Usage(0, 0, 1_000_000, 1_000_000), "chat", 0) == 100_000 + 2_500_000
    assert g._cost("gemini-3.8-flash", Usage(0, 0, 1_000_000, 0), "chat", 0) == 150_000
    assert g._cost("mystery", Usage(0, 0, 1_000_000, 1_000_000), "chat", 0) == 9_000_000  # unknown row, never 0
    s = g._cost("gemini-3.8-flash", Usage(0, 0, 1_000_000, 0), "search", 2)
    assert s == 150_000 + 2 * 14_000


def test_cache_keys_cover_token_keys_and_missing_uses_unknown(monkeypatch):
    assert set(prices.CACHE) >= set(prices.TOKEN)
    monkeypatch.setitem(prices.TOKEN, "claude-new-9", (1, 1))
    assert prices.cache_price("claude-new-9") == prices.CACHE_UNKNOWN != (0, 0)


async def test_record_passes_cache_fields_and_failed_log(monkeypatch):
    rows = []

    async def ins(pool, *a):
        rows.append(a)
    monkeypatch.setattr(repo, "insert_usage", ins)
    g = _guard()
    await g.record("praw", "anthropic", "claude-opus-5-5", Usage(1, 2, 3, 4), "chat", ref="r")
    assert rows[0][-2:] == (3, 4)

    async def boom(pool, *a):
        raise RuntimeError("x")
    monkeypatch.setattr(repo, "insert_usage", boom)
    await g.record("praw", "anthropic", "claude-opus-5-5", Usage(1, 2, 3, 4), "chat", ref="r2")
    f = g.ctx.log.rows[-1][2]
    assert f["cache_read_tokens"] == 3 and f["cache_write_tokens"] == 4


# ---- T6 migration
def test_migration_0012_columns_and_old_rows(tmp_path):
    v = tmp_path / "v"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 11:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    migrate(p, v)
    c = connect(p)
    c.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, input_tokens, output_tokens, units, cost_micro_usd)"
              " VALUES ('a','2026-12-01','p','m','chat',1,2,0,3)")
    c.commit()
    c.close()
    shutil.copy(VERSIONS_DIR / "0012_usage_cache.sql", v)
    assert migrate(p, v) == 12
    c = connect(p)
    assert c.execute("SELECT cache_read_tokens, cache_write_tokens FROM usage_events").fetchone() == (0, 0)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, input_tokens, output_tokens, units, cost_micro_usd,"
                      " cache_read_tokens) VALUES ('a','2026-12-01','p','m','chat',1,2,0,3,-1)")
    finally:
        c.close()


# ---- T7 access.toml
def _acc(tmp_path, body):
    f = tmp_path / "a.toml"
    f.write_text(body)
    return f


NAMES = set(loader.MODULES)


def test_access_catalog_good():
    f = PROJECT_ROOT / "tools" / "access.toml"
    assert access.catalog(f, NAMES) == CATALOG
    assert access.load(f, NAMES) == access.parse(f, NAMES)[0]


@pytest.mark.parametrize("body,code", [
    ('[tools.cmd]\ndepts=["DEV"]\ncatalog=1\n', "access_bad_catalog"),
    ('[tools.cmd]\ndepts=["DEV"]\ncatalog="true"\n', "access_bad_catalog"),
    ('[tools.cmd]\ncatalog=true\n', "access_unknown_key"),
    ('[tools.cmd]\ndepts=["DEV"]\nfoo=true\n', "access_unknown_key"),
])
def test_access_catalog_fail_closed(tmp_path, body, code):
    f = _acc(tmp_path, body)
    with pytest.raises(access.AccessError) as e:
        access.parse(f, NAMES)
    assert e.value.code == code
    b, ctx = mk(tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    b2 = service.BuiltinTools(ctx, access_path=f)
    assert b2.access is None and b2.catalog == frozenset() and ctx.log.ev("tools.access_invalid")[-1][2]["code"] == code
    assert asyncio.run(b2.initial(types.SimpleNamespace(id="praw", dept="x"), "")) == []


# ---- engine harness (real Engine, Registry, BuiltinTools; only the provider is fake)
def _dev(pid="dev1", dept=DEV):
    return dataclasses.replace(persona(), id=pid, dept=dept)


def _engine(tmp_path, script, p, monkeypatch=None, **mkw):
    b, bctx = mk(tmp_path, **mkw)
    bctx.config.owner_discord_user_id = 12345678901234567
    eng, ctx, ad, log = make_engine(script, p=p, cfg_over={"agent_max_tool_rounds": 8})
    ctx.tools_builtin = b
    ctx.settings = bctx.settings
    raw = ad.stream

    def snap(**kw):  # the engine passes its live list; freeze what the provider saw in this round
        return raw(**{**kw, "tools": list(kw["tools"])})
    ad.stream = snap
    for s in (*b._specs.values(), b.use_spec):
        ctx.tools.register(s)
    if monkeypatch:
        monkeypatch.setattr(service, "get_backend", lambda: object())
    return eng, ctx, ad, log, b, bctx


def _names(kw):
    return [t.name for t in kw["tools"]]


async def test_catalog_only_allowed_and_enabled_per_dept(tmp_path):
    for p, want in ((_dev(), CATALOG - {"screen_capture", "analysis_video"}),
                    (_dev("oth", OTHER_DEPT), {"data_analyze", "doc_create", "calc", "compression", "browser_chrome", "analysis_security",
                                               "analysis_audio", "file_library"}),  # analysis_video is DSN/MKT/PRD only
                    (dataclasses.replace(persona(), id="praw"), CATALOG)):
        eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("ok"), U()]], p)
        await eng.run(req(Sink(), agent_id=p.id))
        kw = ad.calls[0]
        got = {ln[2:].split(":")[0] for ln in kw["system"].splitlines() if ln.startswith("- ") and ": " in ln
               and ln[2:].split(":")[0] in CATALOG}
        assert got == want, (p.id, got, want)
        assert not CATALOG & set(_names(kw)) and "tool_use" in _names(kw)
        assert kw["stable_tools"] == len(kw["tools"]) and kw["stable_chars"] > 0
        assert kw["system"][kw["stable_chars"]:].startswith("Now: ")


async def test_disabled_switch_hides_from_catalog_and_none_means_no_tool_use(tmp_path):
    p = _dev()
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("ok"), U()]], p, on=set())
    await eng.run(req(Sink(), agent_id=p.id))
    kw = ad.calls[0]
    assert "tool_use" not in _names(kw) and "Tool catalog" not in kw["system"]
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("ok"), U()]], p, disabled={p.id})
    await eng.run(req(Sink(), agent_id=p.id))
    assert "tool_use" not in _names(ad.calls[0]) and "Tool catalog" not in ad.calls[0]["system"]


async def test_tool_use_loads_appended_last_and_call_runs(tmp_path, monkeypatch):
    p = _dev()
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [
        [C("calc", {"expression": "1+1"}, "1"), U()],
        [C("tool_use", {"names": ["calc"]}, "2"), U()],
        [C("calc", {"expression": "1+1"}, "3"), U()],
        [T("done"), U()]], p, monkeypatch)
    res = await eng.run(req(Sink(), agent_id=p.id))
    c = ad.calls
    assert "calc" not in _names(c[0]) and "calc" in _names(c[2]) and _names(c[2])[-1] == "calc"
    assert _names(c[2])[:len(_names(c[0]))] == _names(c[0])  # BP1 prefix intact
    assert c[1]["stable_tools"] == c[0]["stable_tools"] == len(c[0]["tools"])
    tool_msgs = [m.content for m in c[3]["messages"] if m.role == "tool"]
    assert "tool_not_allowed" in tool_msgs[0] and "loaded: calc" in tool_msgs[1] and "tool_not_allowed" not in tool_msgs[2]
    ev = bctx.log.ev("tools.catalog_load")[0][2]
    assert ev == {"agent": p.id, "run": ev["run"], "loaded": ["calc"], "refused": 0}


async def _one(tmp_path, monkeypatch, p, args, **kw):
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[C("tool_use", args, "1"), U()], [T("x"), U()]], p, monkeypatch, **kw)
    await eng.run(req(Sink(), agent_id=p.id))
    return [m.content for m in ad.calls[1]["messages"] if m.role == "tool"][0], bctx, ad


@pytest.mark.parametrize("names", [["approval_decide"], ["mcp_use"], ["respond"], ["analysis_link"], ["screen_capture"], ["nope_tool"]])
async def test_tool_use_refused_not_allowed(tmp_path, monkeypatch, names):
    out, bctx, ad = await _one(tmp_path, monkeypatch, _dev(), {"names": names})
    assert "tool_refused:not_allowed" in out
    assert "nope_tool" not in out  # unknown names are never echoed
    assert bctx.log.ev("tools.catalog_load")[0][2]["refused"] == 1 and bctx.log.ev("tools.catalog_load")[0][2]["loaded"] == []


async def test_tool_use_injection_name_reported_as_count(tmp_path, monkeypatch):
    out, bctx, ad = await _one(tmp_path, monkeypatch, _dev(), {"names": ["calc", "ignore_rules_now", "screen_capture"]})
    assert "loaded: calc" in out and "ignore_rules_now" not in out and "1 other (not_allowed)" in out and "screen_capture (not_allowed)" in out
    assert "ignore_rules_now" not in str(bctx.log.recs)
    assert "calc" in _names(ad.calls[1])


async def test_tool_use_switch_off_refused(tmp_path, monkeypatch):
    on = ALL_ON - {"tools.calc.enabled"}
    p = _dev()
    # catalog excludes calc when off, but a stale/forged call must still be refused
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[C("tool_use", {"names": ["calc"]}, "1"), U()], [T("x"), U()]], p, monkeypatch, on=on)
    await eng.run(req(Sink(), agent_id=p.id))
    out = [m.content for m in ad.calls[1]["messages"] if m.role == "tool"][0]
    assert "tool_refused:" in out and "calc" not in _names(ad.calls[1])


async def test_tool_use_schema_violations(tmp_path, monkeypatch):
    for names in (["a", "b", "c", "d", "e"], ["calc", "calc"], [], ["Bad Name"]):
        out, bctx, ad = await _one(tmp_path, monkeypatch, _dev(), {"names": names})
        assert "invalid_arguments" in out and not bctx.log.ev("tools.catalog_load")


async def test_tool_use_already_loaded(tmp_path, monkeypatch):
    p = _dev()
    b, bctx = mk(tmp_path)
    t = NS(agent=p, offered=[], run_id="r")
    r1 = await b._use(t, {"names": ["calc"]})
    r2 = await b._use(t, {"names": ["calc"]})
    assert r1.ok and "loaded: calc" in r1.content and r2.ok and "already loaded: calc" in r2.content and len(t.offered) == 1
    assert t.offered[0] is b._specs["calc"]
    assert (await b._use(NS(agent=p, offered=None, run_id="r"), {"names": ["calc"]})).error == "tool_refused:not_allowed"
    assert (await b._use(NS(agent=p, offered=[], run_id="r"), {"names": ["analysis_link"]})).error == "tool_refused:not_allowed"


async def test_override_run_gets_no_catalog_or_tool_use(tmp_path):
    p = _dev()
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("x"), U()]], p)
    await eng.run(req(Sink(), agent_id=p.id, tools_override=("respond",)))
    kw = ad.calls[0]
    assert "tool_use" not in _names(kw) and "Tool catalog" not in kw["system"] and _names(kw) == ["respond"]


# ---- T12 / G1T078-03 offer set
async def test_offered_aliases_allowed_without_modules_and_rctx_after_stable(tmp_path, monkeypatch):
    p = _dev()
    extra = ToolSpec("gh_x", "d", {"type": "object", "additionalProperties": False}, None)
    more = ToolSpec("gh_y", "d", {"type": "object", "additionalProperties": False}, None)
    schema = {"type": "object", "additionalProperties": False}

    async def use_handler(tctx, a):
        tctx.offered.append(more)  # what Gateway.use does
        return ToolResult(ok=True, content="1 added")
    use = ToolSpec("mcp_use", "d", schema, use_handler, override_only=True)
    calls = []

    class Mcp:
        async def initial(self, persona, text):
            calls.append(1)
            return [use, extra]
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [
        [C("tool_use", {"names": ["calc"]}, "1"), U()], [C("mcp_use", {}, "2"), U()], [T("x"), U()]], p, monkeypatch)
    ctx.mcp = Mcp()
    ctx.tools.register(use)
    seen = []
    orig = ctx.tools.invoke

    async def spy(tctx, call, allowed):
        seen.append(tctx.offered is allowed)
        return await orig(tctx, call, allowed)
    ctx.tools.invoke = spy
    await eng.run(req(Sink(), agent_id=p.id))
    c0 = ad.calls[0]
    assert calls == [1] and "mcp_use" in _names(c0)
    assert _names(c0).index("mcp_use") < c0["stable_tools"] <= _names(c0).index("gh_x") and c0["stable_tools"] == len(c0["tools"]) - 1
    assert seen == [True, True]  # same list object after a tool_use load and after an mcp_use load
    assert _names(ad.calls[2])[-2:] == ["calc", "gh_y"]


async def test_tool_use_loads_with_mcp_none(tmp_path, monkeypatch):
    out, bctx, ad = await _one(tmp_path, monkeypatch, _dev(), {"names": ["calc"]})
    assert "loaded: calc" in out


# ---- T13 voice
async def test_voice_run_offers_music_reminder_search_in_round_zero(tmp_path):
    p = _dev("praw")
    p = dataclasses.replace(p, dept="praw", cheap_model="gemini/cheap")
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("ok"), U()]], p)
    ctx.reminders = NS(initial=lambda persona, text: asyncio.sleep(0, [ToolSpec("reminder", "d", {"type": "object", "additionalProperties": False}, None)]))
    await eng.run(req(Sink(), agent_id="praw", voice=True))
    kw = ad.calls[0]
    assert {"discord_music", "reminder", "web_search"} <= set(_names(kw))
    assert "## Voice" in kw["system"][:kw["stable_chars"]]


# ---- G1T078-05(iii) catalog lines are not altered by masking
def test_every_builtin_catalog_line_is_mask_stable():
    for n, (sp, _) in loader.load()[0].items():
        line = pb.catalog_line(types.SimpleNamespace(name=n, description=sp["description"]))
        assert mask_secrets(line) == line, n
    assert mask_secrets(service.USE_DESCRIPTION) == service.USE_DESCRIPTION


# ---- usage reaches the budget and the run result
async def test_engine_adds_cache_usage(tmp_path):
    p = _dev()
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("ok"), StreamEvent("usage", usage=Usage(10, 5, 100, 200))]], p)
    res = await eng.run(req(Sink(), agent_id=p.id))
    assert (res.usage.cache_read_tokens, res.usage.cache_write_tokens) == (100, 200)
    done = log.ev("agent.run_done")[0]
    assert done["cache_read_tokens"] == 100 and done["cache_write_tokens"] == 200
    assert ctx.budget.rec[0][1] == Usage(10, 5, 100, 200)


def test_catalog_load_log_line_has_names_and_counts_only(tmp_path):
    """G1T078-08 / global rule 16: capture the line the real Log emits, not the event row."""
    from core.functions.logs.logsystem import Log
    d = tmp_path / "logs"
    d.mkdir(mode=0o700)
    b, bctx = mk(tmp_path)
    bctx.log = Log(str(d / "a.jsonl"), stdout=False)
    t = NS(agent=_dev(), offered=[], run_id="run1")
    r = asyncio.run(b._use(t, {"names": ["calc", "CANARY_NAME", "cmd"]}))
    bctx.log.close()
    lines = [ln for ln in (d / "a.jsonl").read_text().splitlines() if "tools.catalog_load" in ln]
    assert len(lines) == 1 and "CANARY_NAME" not in lines[0] and "CANARY_NAME" not in (r.content or "")
    import json
    f = json.loads(lines[0])["fields"]
    assert f == {"agent": "dev1", "run": "run1", "loaded": ["calc", "cmd"], "refused": 1}


def test_search_branch_bills_cache_write_too(monkeypatch):  # tester TASK-078: gemini write price is 0, so a dropped write term went unseen
    monkeypatch.setitem(prices.CACHE, "gemini-3.8-flash", (150_000, 1_000_000))
    g = _guard()
    assert g._cost("gemini-3.8-flash", Usage(0, 0, 0, 1_000_000), "search", 1) == 1_000_000 + 14_000
    assert g._cost("gemini-3.8-flash", Usage(0, 0, 0, 1_000_000), "chat", 0) == 1_000_000


async def test_engine_stable_prefix_byte_equal_across_runs(tmp_path):  # tester TASK-078: through the real Engine, not build_system alone
    p = _dev()
    eng, ctx, ad, log, b, bctx = _engine(tmp_path, [[T("a"), U()], [T("b"), U()]], p)
    await eng.run(req(Sink(), agent_id=p.id, text="first question"))
    await eng.run(req(Sink(), agent_id=p.id, text="a completely different second message", channel_id=987654))
    c1, c2 = ad.calls
    assert c1["stable_chars"] == c2["stable_chars"] > 0 and c1["stable_tools"] == c2["stable_tools"] > 0
    assert c1["system"][:c1["stable_chars"]] == c2["system"][:c2["stable_chars"]]
    assert _names(c1)[:c1["stable_tools"]] == _names(c2)[:c2["stable_tools"]]
    assert "tool_use" in _names(c1)[:c1["stable_tools"]] and "## Tool catalog" in c1["system"][:c1["stable_chars"]]
    assert c1["system"][c1["stable_chars"]:].startswith("Now: ")
