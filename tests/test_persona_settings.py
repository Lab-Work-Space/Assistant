"""TASK-087: owner-only persona settings (StaffService.persona_*), tool deny list, reload merge (Gate 1 G1T087-01..05)."""
import ast
import dataclasses
import json
import sqlite3
import types
from pathlib import Path

import pytest

from core.agent_tools import registry as R
from core.agent_tools.registry import GRANTABLE, NOT_GRANTABLE, Registry
from core.agents.engine import Engine  # noqa: F401
from core.budget import prices
from core.functions.logs import masking
from core.growth import GrowthError
from core.growth.personas import RuntimePersonaRegistry, StaffService
from core.interfaces import Actor, ToolCall, ToolContext, ToolResult, ToolSpec
from tests.test_agent_engine import C, T, U, Sink, make, persona as eng_persona, req
from tests.test_approvals_routing import Log
from tests.test_growth_registry import PROMPTS, files

OWNER, FOUNDER, STRANGER, CLI = Actor("discord", "55500000000000000"), Actor("discord", "77700000000000000"), Actor("discord", "99900000000000000"), Actor("cli", "admin")
LISTED = sorted(GRANTABLE | {"approval_request"})
OVERRIDE_ONLY = ("web_search", "approval_decide", "approval_escalate", "code_task", "tool_use", "cmd")


def stub(name, override_only=False):
    async def h(ctx, a):
        return ToolResult(ok=True, content="ran")
    return ToolSpec(name, "d", {"type": "object", "properties": {}, "additionalProperties": False}, h, override_only=override_only)


class Policy:
    async def is_founder(self, actor):
        return actor.user_id == "77700000000000000"


class VM:
    def __init__(self):
        self.n = 0

    def personas_changed(self):
        self.n += 1


async def mk(db, providers=("anthropic", "google")):
    log = Log()
    reg = await RuntimePersonaRegistry.load(db, files(), PROMPTS, "google/cheap", log)
    cfg = types.SimpleNamespace(intake_persona="praw", default_agent_id="praw", approval_ttl_h=24, admin_notify_channel_id=3,
                                settings_channel_id=1, owner_discord_user_id=55500000000000000, persona_name_suffix="")
    tools = Registry(log)
    for n in LISTED:
        tools.register(stub(n))
    for n in OVERRIDE_ONLY:
        tools.register(stub(n, True))
    ctx = types.SimpleNamespace(db=db, config=cfg, log=log, personas=reg, settings=None, tools=tools,
                                providers={p: object() for p in providers}, approver_policy=Policy(), voice_manager=VM())
    return StaffService(ctx), ctx, log


async def code(coro):
    with pytest.raises(GrowthError) as e:
        await coro
    return e.value.code


async def row(db, pid):
    return await db.fetchrow("SELECT * FROM personas_runtime WHERE id=?1", pid)


async def audits(db):
    return await db.fetch("SELECT * FROM audit_log WHERE scope='persona' ORDER BY id")


# -- AG1 authorisation ------------------------------------------------------------------------------------
async def test_owner_gate_on_every_operation(db):
    sv, ctx, _ = await mk(db)
    for who in (STRANGER, CLI, types.SimpleNamespace(kind="agent", user_id="mali", ref="agent:mali")):
        assert await code(sv.persona_set("mali", "effort", "low", who)) == "not_owner"
        assert await code(sv.persona_reset("mali", "all", who)) == "not_owner"
        assert await code(sv.persona_view("mali", who)) == "not_owner"
    assert await row(db, "mali") is None and await audits(db) == []
    await sv.persona_set("mali", "effort", "low", OWNER)
    await sv.persona_set("kawin", "effort", "low", FOUNDER)  # a fresh Founder role counts
    assert (await sv.persona_view("mali", OWNER))["effective"]["effort"] == "low"


def _tool_specs():
    """(name, override_only) of every ToolSpec built with a literal name under core/."""
    out = []
    for f in Path(R.__file__).parents[1].rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "ToolSpec":
                nm = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "name"), None)
                oo = any(k.arg == "override_only" and isinstance(k.value, ast.Constant) and k.value.value is True for k in n.keywords)
                if isinstance(nm, ast.Constant):
                    out.append((nm.value, oo))
    return out


def test_no_persona_tool_and_grantable_is_an_allowlist():
    specs = _tool_specs()
    assert specs and not [n for n, _ in specs if "persona" in n]
    unknown = {n for n, oo in specs if not oo} - GRANTABLE - NOT_GRANTABLE  # G1T087-04: a new listed tool must be classified
    assert unknown == set()
    assert not GRANTABLE & NOT_GRANTABLE and not {n for n in GRANTABLE if n.startswith("approval_")}


# -- AG2 tools --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("val,exp", [
    ("+approval_decide", "tool_not_persona"), ("+approval_request", "tool_not_grantable"), ("+screen_capture", "tool_not_grantable"),
    ("+web_search", "tool_not_persona"), ("+*", "tool_wildcard"), ("-*", "tool_wildcard"), ("+knowledge_*", "tool_wildcard"),
    ("+image_generate -image_generate", "tool_conflict"), ("-respond", "tool_not_removable"), ("-nosuchtool", "tool_unknown"),
    ("image_generate", "tools_syntax"), ("", "tools_syntax"), ("+A", "tools_syntax"), (" ".join("+a%d" % i for i in range(21)), "tools_syntax")])
async def test_tools_refusals(db, val, exp):
    sv, _, _ = await mk(db)
    assert await code(sv.persona_set("bank", "tools", val, OWNER)) == exp
    assert await row(db, "bank") is None


async def test_grant_and_remove_listed_tool(db):
    sv, ctx, _ = await mk(db)
    old, new = await sv.persona_set("bank", "tools", "+image_generate", OWNER)
    p = ctx.personas.get("bank")
    assert new == "+image_generate" and "image_generate" in p.tools and "*" not in "".join(p.tools)
    assert ctx.personas.base("bank").tools == ("knowledge_*", "task_update", "approval_request", "respond")
    assert "image_generate" in {s.name for s in ctx.tools.for_agent(p)}
    r = await sv.persona_set("bank", "tools", "-knowledge_write", OWNER)  # G1T087-02: a listed tool is blocked centrally too
    p = ctx.personas.get("bank")
    assert "knowledge_write" not in p.tools and p.deny == ("knowledge_write",)
    assert "knowledge_write" not in {s.name for s in ctx.tools.for_agent(p)}
    assert "knowledge_write" not in {s.name for s in ctx.tools.for_agent(p, ("knowledge_write", "respond"))}
    assert r[1] == "-knowledge_write"
    assert await code(sv.persona_set("bank", "tools", "-knowledge_write", OWNER)) == "no_change"
    await sv.persona_set("bank", "tools", "+knowledge_write", OWNER)  # restores: off the deny list and back in the tools
    p = ctx.personas.get("bank")
    assert p.deny == () and "knowledge_write" in p.tools and (await row(db, "bank"))["ov_deny"] is None


async def test_tool_notes_wildcard_expansion_and_reserved_id(db):
    sv, ctx, _ = await mk(db)
    r = await sv.persona_set("kawin", "tools", "-approval_decide", OWNER)
    assert "cards_to_hq" in r.notes and ctx.personas.get("kawin").tools == ctx.personas.base("kawin").tools  # override_only: tools untouched
    assert "paid" in (await sv.persona_set("kawin", "tools", "+image_generate", OWNER)).notes
    praw = ctx.personas.get("praw")
    assert praw.tools == ("*",) and sv._eff(praw, ctx.tools)[0] == set(LISTED)  # OQ-6: "*" expands to the concrete listed names
    assert await code(sv.persona_set("hq", "effort", "low", OWNER)) == "persona_unknown"  # other reserved ids are not personas


async def test_praw_tools_star_expands_end_to_end_and_row_survives_reload(db):
    sv, ctx, _ = await mk(db)
    r = await sv.persona_set("praw", "tools", "-task_edit", OWNER)
    assert r[1] == "-task_edit"
    want = tuple(sorted(set(LISTED) - {"task_edit"}))
    assert ctx.personas.get("praw").tools == want and ctx.personas.base("praw").tools == ("*",)  # OQ-6: frozen concrete list
    assert (await row(db, "praw"))["kind"] == "override"
    await ctx.personas.reload()
    assert ctx.personas.get("praw").tools == want and ctx.personas.get("praw").deny == ("task_edit",)
    await sv.persona_set("praw", "effort", "low", OWNER)
    assert await sv.persona_reset("praw", "all", OWNER) == ["effort", "tools"]
    assert ctx.personas.get("praw").tools == ("*",)


async def test_deny_blocks_offer_and_call_and_survives_reload(db):
    sv, ctx, log = await mk(db)
    await sv.persona_set("kawin", "tools", "-web_search -approval_decide", OWNER)
    await ctx.personas.reload()
    p = ctx.personas.get("kawin")
    assert p.deny == ("approval_decide", "web_search")
    assert {s.name for s in ctx.tools.for_agent(p, ("approval_decide", "approval_escalate", "web_search"))} == {"approval_escalate"}
    await sv.persona_set("kawin", "tools", "-brainstorm_end", OWNER)  # G1T087-02: also gone from a tools_override run
    assert "brainstorm_end" not in {s.name for s in ctx.tools.for_agent(ctx.personas.get("kawin"), ("brainstorm_pass", "brainstorm_end"))}
    await sv.persona_set("kawin", "tools", "+brainstorm_end", OWNER)
    spec = next(s for s in ctx.tools.for_agent(ctx.personas.get("mali"), ("web_search",)))
    tctx = ToolContext(p, "r1", 1, 10, None, "human_message", None, None, "discord")
    res = await ctx.tools.invoke(tctx, ToolCall("c", "web_search", {}), [spec])  # in `allowed`, still refused at call time
    assert (res.ok, res.error) == (False, "tool_denied")
    assert log.ev("agent.tool_denied") == [{"id": "kawin", "tool": "web_search"}]
    other = ToolContext(ctx.personas.get("mali"), "r2", 1, 10, None, "human_message", None, None, "discord")
    assert (await ctx.tools.invoke(other, ToolCall("c", "web_search", {}), [spec])).ok  # only that persona is blocked
    await sv.persona_set("kawin", "tools", "+web_search", OWNER)
    assert ctx.personas.get("kawin").deny == ("approval_decide",)


async def test_deny_sql_refuses_wildcard_and_non_array(db):
    sv, _, _ = await mk(db)
    await sv.persona_set("kawin", "effort", "low", OWNER)
    for bad in ('["*"]', '"x"', '{"a":1}', "not json"):
        with pytest.raises(Exception):
            await db.execute("UPDATE personas_runtime SET ov_deny=?1 WHERE id='kawin'", bad)


# -- G1T087-03 reload re-checks every override ---------------------------------------------------------------
async def test_reload_drops_tampered_rows_per_field(db):
    sv, ctx, log = await mk(db)
    await sv.persona_set("kawin", "effort", "low", OWNER)  # creates the override row
    await db.execute("UPDATE personas_runtime SET ov_tools=?1, ov_deny=?2, ov_name=?3, ov_aliases=?4, ov_model=?5 WHERE id='kawin'",
                     '["approval_decide","screen_capture","image_generate"]', '[5,"respond","web_search"]', "ok<b>", '["abc"]',
                     "anthropic/claude-ghost-1")
    await ctx.personas.reload()
    p = ctx.personas.get("kawin")
    assert p.effort == "low" and p.model == "anthropic/claude-sonnet-5-6" and p.name == "กวิน"  # bad model + name dropped, effort kept
    assert p.tools == ("image_generate",) and p.deny == ("web_search",)  # only grantable names; NEVER_DENY and non-str dropped
    why = {(r["field"], r["reason"]) for r in log.ev("persona.override_dropped")}
    assert {("model", "model_unpriced"), ("name", "name_invalid"), ("tools", "tools_not_allowed"), ("deny", "deny_invalid")} <= why
    await db.execute("UPDATE personas_runtime SET ov_tools='[5]', ov_name=NULL, ov_aliases=NULL WHERE id='kawin'")
    await ctx.personas.reload()  # a malformed list never breaks reload; the base tools stay
    assert ctx.personas.get("kawin").tools == ctx.personas.base("kawin").tools


async def test_reload_never_raises_on_a_bad_row(db, monkeypatch):
    sv, ctx, log = await mk(db)
    await sv.persona_set("kawin", "effort", "low", OWNER)
    await sv.persona_set("mali", "effort", "low", OWNER)
    orig = ctx.personas._apply

    def boom(base, r, *a):
        if base.id == "kawin":
            raise TypeError("x")
        return orig(base, r, *a)
    monkeypatch.setattr(ctx.personas, "_apply", boom)
    await ctx.personas.reload()
    assert ctx.personas.get("kawin").effort != "low" and ctx.personas.get("mali").effort == "low"
    assert {"id": "kawin", "field": "all", "reason": "exception"} in log.ev("persona.override_dropped")


# -- AG3 model / effort -----------------------------------------------------------------------------------
@pytest.mark.parametrize("val,exp", [("anthropic/claude-ghost-9", "model_unpriced"), ("gemini/claude-opus-5-5", "model_invalid"),
                                     ("anthropic/gemini-3.8-flash", "model_invalid"), ("claude-opus-5-5", "model_invalid"),
                                     ("anthropic/claude opus", "model_invalid"), ("openai/gpt-5", "model_invalid")])
async def test_model_refusals(db, val, exp):
    sv, _, _ = await mk(db)
    assert await code(sv.persona_set("mali", "model", val, OWNER)) == exp


async def test_model_provider_missing_effort_and_no_change(db):
    sv, ctx, _ = await mk(db, providers=("google",))
    assert await code(sv.persona_set("mali", "model", "anthropic/claude-haiku-5-5", OWNER)) == "provider_unconfigured"
    old, new = await sv.persona_set("mali", "model", "gemini/gemini-3.1-flash-lite", OWNER)
    assert (old, new) == ("anthropic/claude-sonnet-5-6", "gemini/gemini-3.1-flash-lite") and ctx.personas.get("mali").model == new
    assert await code(sv.persona_set("mali", "model", new, OWNER)) == "no_change"
    assert await code(sv.persona_set("mali", "effort", "max", OWNER)) == "effort_invalid"
    assert await code(sv.persona_set("mali", "bogus", "x", OWNER)) == "field_invalid"
    assert await code(sv.persona_set("nobody", "effort", "low", OWNER)) == "persona_unknown"


async def test_reload_drops_model_that_left_the_price_table(db, monkeypatch):
    sv, ctx, log = await mk(db)
    r = await sv.persona_set("mali", "model", "anthropic/claude-haiku-5-5", OWNER)
    assert r.notes == ("price:0.1/0.5",)
    monkeypatch.delitem(prices.TOKEN, "claude-haiku-5-5")
    await ctx.personas.reload()
    assert ctx.personas.get("mali").model == "anthropic/claude-sonnet-5-6"
    assert {"id": "mali", "field": "model", "reason": "model_unpriced"} in log.ev("persona.override_dropped")


# -- AG4 names --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("val,exp", [
    ("กวิน", "name_taken"), ("kawin", "name_taken"), ("Zed mali", "name_taken"), ("น้อง มะลิ", "name_taken"), ("มะลิ", "name_taken"),
    ("ok", "name_invalid"), ("ab", "name_invalid"), ("dev", "name_invalid"), ("น้องฝน", "name_invalid"), ("hey", "name_invalid"),
    ("A|B", "name_invalid"), ("Discord Bot", "name_invalid"), ("<@1>", "name_invalid"), ("   ", "name_invalid"), ("x" * 81, "name_invalid")])
async def test_name_refusals(db, val, exp):
    sv, _, _ = await mk(db)
    assert await code(sv.persona_set("bank", "name", val, OWNER)) == exp
    assert await row(db, "bank") is None


async def test_rename_routes_old_and_new_and_voice(db):
    from core.voice.talk import address
    sv, ctx, log = await mk(db)
    r = await sv.persona_set("mali", "name", "Somsak", OWNER)
    assert r == ("มะลิ", "Somsak") and r.notes == ("alias_kept",) and ctx.voice_manager.n == 1
    reg = ctx.personas
    assert reg.get("mali").name == "Somsak" and reg.by_name("somsak").id == "mali" and reg.name_keys()["somsak"] == "mali"
    assert "มะลิ" in reg.get("mali").aliases and reg.name_keys()["มะลิ"] == "mali"
    assert address("somsak ช่วยหน่อย", reg, "")[0] == "mali"
    from core.gate.reply_gate import ReplyGate
    gate = ReplyGate(types.SimpleNamespace(config=types.SimpleNamespace(persona_name_suffix="", context_buffer_size=5, context_buffer_ttl_s=60),
                                           log=log, personas=reg))
    assert [h[0] for h in gate.tier1("hello Somsak can you help")] == ["mali"]
    assert [h[0] for h in gate.tier1("คุณมะลิ ช่วยหน่อย")] == ["mali"]
    assert await code(sv.persona_set("mali", "name", "somsak", OWNER)) == "no_change"
    assert await code(sv.persona_set("tek", "name", "Somsak", OWNER)) == "name_taken"
    assert await code(sv.persona_set("tek", "name", "มะลิ", OWNER)) == "name_taken"  # the old name still answers to mali
    assert await sv.persona_reset("mali", "name", OWNER) == ["name"] and reg.get("mali").name == "มะลิ"
    assert reg.name_keys().get("somsak") is None and ctx.voice_manager.n == 2


async def test_alias_chain_cap_and_long_old_name(db):
    sv, ctx, _ = await mk(db)
    reg = ctx.personas
    for n in ("Bee Two", "Cee Three"):
        await sv.persona_set("mali", "name", n, OWNER)
    assert reg.overrides("mali")["aliases"] == ["มะลิ", "Bee Two"]
    await sv.persona_set("mali", "name", "มะลิ", OWNER)  # back to the base name: it leaves the alias list
    assert reg.overrides("mali")["aliases"] == ["Bee Two", "Cee Three"]
    for i in range(11):
        await sv.persona_set("tek", "name", f"Nam{chr(97 + i)}x", OWNER)
    assert len(reg.overrides("tek")["aliases"]) == 10 and reg.overrides("tek")["aliases"][-1] == "Namjx"
    await sv.persona_set("anan", "name", "Wide" + "e" * 29, OWNER)
    r = await sv.persona_set("anan", "name", "Short Nam", OWNER)
    assert r.notes == ("alias_dropped",) and "Wide" + "e" * 29 not in reg.get("anan").aliases


async def test_reload_name_collision_file_wins(db):
    sv, ctx, log = await mk(db)
    await sv.persona_set("bank", "effort", "low", OWNER)
    await db.execute("UPDATE personas_runtime SET ov_name='มะลิ', ov_aliases='[\"Quux\"]' WHERE id='bank'")
    await ctx.personas.reload()
    assert ctx.personas.get("bank").name == "แบงค์" and ctx.personas.name_keys()["มะลิ"] == "mali" and "quux" not in ctx.personas.name_keys()
    assert {"id": "bank", "field": "name", "reason": "name_collision"} in log.ev("persona.override_dropped")
    assert ctx.personas.get("bank").effort == "low"


# -- other ------------------------------------------------------------------------------------------------
async def hire(sv):
    return await sv.hire(pid="ben", name="Ben Tan", aliases="benny, ben t", role="Helps with onboarding questions",
                         dept="dev", model="google/cheap", actor=CLI)


async def test_hired_model_override_reset_and_template_name(db):
    sv, ctx, _ = await mk(db)
    await hire(sv)
    reg = ctx.personas
    await sv.persona_set("ben", "model", "anthropic/claude-haiku-5-5", OWNER)
    r = await row(db, "ben")
    assert r["kind"] == "hired" and r["model"] == "google/cheap" and r["ov_model"] == "anthropic/claude-haiku-5-5"
    before = reg.get("ben")
    await sv.persona_set("ben", "name", "Benjamin", OWNER)
    p = reg.get("ben")
    assert p.name == "Benjamin" and "Benjamin" in p.body and "Ben Tan" in p.aliases and p.model == "anthropic/claude-haiku-5-5"
    assert before.model == "anthropic/claude-haiku-5-5" and before.name == "Ben Tan"  # a frozen Persona (an in-flight run) is unchanged
    assert await sv.persona_reset("ben", "model", OWNER) == ["model"] and reg.get("ben").model == "google/cheap"
    assert await sv.persona_reset("ben", "all", OWNER) == ["name"] and reg.get("ben").name == "Ben Tan"
    assert await code(sv.persona_reset("ben", "all", OWNER)) == "nothing_to_reset"
    assert (await sv.persona_view("ben", OWNER))["source"] == "hired"


async def test_reset_all_and_view(db):
    sv, ctx, _ = await mk(db)
    await sv.persona_set("kawin", "effort", "low", OWNER)
    await sv.persona_set("kawin", "model", "anthropic/claude-haiku-5-5", OWNER)
    await sv.persona_set("kawin", "tools", "-web_search +image_generate", OWNER)
    await sv.persona_set("kawin", "name", "Kay Win", OWNER)
    v = await sv.persona_view("kawin", OWNER)
    assert v["source"] == "file" and v["base"]["effort"] != "low" and v["effective"]["effort"] == "low" and v["deny"] == ["web_search"]
    assert v["override"]["model"] == "anthropic/claude-haiku-5-5" and "image_generate" in v["grantable"] and "approval_request" not in v["grantable"]
    assert await sv.persona_reset("kawin", "all", OWNER) == ["name", "model", "effort", "tools"]
    p, b = ctx.personas.get("kawin"), ctx.personas.base("kawin")
    assert p == b and p.deny == () and ctx.personas.overrides("kawin") == {}
    assert await code(sv.persona_reset("kawin", "model", OWNER)) == "nothing_to_reset"
    assert await code(sv.persona_reset("kawin", "zzz", OWNER)) == "field_invalid"
    rs = [a for a in await audits(db) if a["action"] == "reset"]
    assert [a["field"] for a in rs] == ["name", "model", "effort", "tools"] and rs[0]["actor"] == "discord:55500000000000000"


async def test_audit_exact_masked_and_tools_json(db):
    sv, ctx, _ = await mk(db)
    await sv.persona_set("mali", "effort", "low", OWNER)
    await sv.persona_set("mali", "tools", "-web_search", OWNER)
    a1, a2 = await audits(db)
    assert (a1["ref"], a1["action"], a1["field"], a1["old_value"], a1["new_value"], a1["actor"]) == ("mali", "set", "effort", "medium", "low", "discord:55500000000000000")
    t0 = set(json.loads(a2["old_value"])["tools"])
    assert json.loads(a2["old_value"])["deny"] == [] and json.loads(a2["new_value"]) == {"tools": sorted(t0), "deny": ["web_search"]}
    masking.set_exact(["Hush-Name-77"])  # a name that is a known secret never reaches the audit table
    assert await code(sv.persona_set("mali", "name", "Hush-Name-77", OWNER)) == "name_invalid"
    assert "Hush-Name-77" not in str(await audits(db))
    # a value that cannot fit is never stored cut off
    sv2 = sv._tools_audit({f"t{i}" for i in range(1000)}, set(), "+x")
    assert len(sv2) <= 4000 and not sv2.startswith("{") and "tools=1000" in sv2


async def test_fired_reload_failure_and_db_error(db, monkeypatch):
    sv, ctx, log = await mk(db)
    await db.execute("INSERT INTO personas_runtime (id, kind, status, updated_by) VALUES ('bank','override','fired','cli:admin')")
    await ctx.personas.reload()
    assert await code(sv.persona_set("bank", "effort", "low", OWNER)) == "already_fired"
    orig = ctx.personas.reload

    async def bad():
        raise RuntimeError("secret text")
    monkeypatch.setattr(ctx.personas, "reload", bad)
    assert await code(sv.persona_set("mali", "effort", "low", OWNER)) == "reload_failed"
    assert (await row(db, "mali"))["ov_effort"] == "low" and log.ev("persona.reload_failed") == [{"exc_type": "RuntimeError"}]
    monkeypatch.setattr(ctx.personas, "reload", orig)

    def boom():
        raise sqlite3.OperationalError("secret text")
    monkeypatch.setattr(ctx.db, "transaction", boom)  # a DB failure replies growth_unavailable without its text
    assert await code(sv.persona_set("mali", "effort", "high", OWNER)) == "growth_unavailable"
    assert (await row(db, "mali"))["ov_effort"] == "low" and log.ev("persona.set_failed") == [{"exc_type": "OperationalError"}]


async def test_logs_carry_ids_only(db):
    sv, ctx, log = await mk(db)
    await sv.persona_set("bank", "name", "Secretname", OWNER)
    assert log.ev("persona.setting_changed") == [{"id": "bank", "field": "name", "action": "set", "by": "discord:55500000000000000"}]
    assert "Secretname" not in json.dumps(log.rows, default=str) and "แบงค์" not in json.dumps(log.rows, default=str, ensure_ascii=False)


# -- G1T087-01 the real Engine.run ------------------------------------------------------------------------
def names_of(adapter, i=0):
    return {t.name for t in adapter.calls[i]["tools"]}


async def run(script, deny, setup=None, tools=("respond",)):
    p = eng_persona()
    p = dataclasses.replace(p, deny=tuple(deny))
    eng, ctx, ad, log = make(script, p, tools=[stub(t) for t in tools if t != "respond"])
    if setup:
        setup(ctx)
    res = await eng.run(req(Sink()))
    return res, ad, log, ctx


async def test_engine_filters_module_offers_rctx_and_catalog():
    async def amod(_p, _t): return [stub("skill_use", True), stub("artifact_request", True)]

    async def mmod(_p, _t): return [stub("mcp_use", True), stub("github_issue", True), stub("clickup_task", True)]

    async def bmod(_p, _t): return [stub("analysis_calc", True), stub("analysis_blocked", True), stub("analysis_other", True)]

    def setup(ctx):
        ctx.artifacts = types.SimpleNamespace(initial=amod)
        ctx.mcp = types.SimpleNamespace(initial=mmod)
        ctx.tools_builtin = types.SimpleNamespace(initial=bmod, catalog=frozenset({"analysis_blocked", "analysis_other"}),
                                                  use_spec=stub("tool_use", True))
    res, ad, _, _ = await run([[T("x"), U()]], ["skill_use", "github_issue", "analysis_blocked"], setup)
    got = names_of(ad)
    assert got == {"respond", "artifact_request", "mcp_use", "clickup_task", "analysis_calc", "tool_use"}
    assert "analysis_blocked" not in ad.calls[0]["system"] and "analysis_other" in ad.calls[0]["system"]
    res, ad, _, _ = await run([[T("x"), U()]], ["analysis_blocked", "analysis_other", "tool_use"], setup)
    assert names_of(ad) == {"respond", "skill_use", "artifact_request", "mcp_use", "github_issue", "clickup_task", "analysis_calc"}
    assert "Tool catalog" not in ad.calls[0]["system"]
    res, ad, _, _ = await run([[T("x"), U()]], [], setup)
    assert {"skill_use", "github_issue", "tool_use"} <= names_of(ad)


async def test_engine_refuses_a_blocked_name_the_model_remembers():
    res, ad, log, _ = await run([[C("knowledge_read", {}), U()], [T("done"), U()]], ["knowledge_read"], tools=("respond", "knowledge_read"))
    assert "knowledge_read" not in names_of(ad)
    tool_msg = [m for m in ad.calls[1]["messages"] if m.role == "tool"][0].content
    assert "tool_denied" in tool_msg and log.ev("agent.tool_denied")


async def test_use_paths_refuse_blocked_names():
    from core.mcp.gateway import Gateway
    from core.tools_builtin.service import BuiltinTools
    deny = dataclasses.replace(eng_persona(), deny=("analysis_b", "github_x"))
    ctx = ToolContext(deny, "r", 1, 1, None, "human_message", None, None, "discord", offered=[])
    spec = stub("analysis_b", True)
    me = types.SimpleNamespace(_specs={"analysis_b": spec}, catalog={"analysis_b"}, allowed=lambda p, n: True,
                               _log=lambda *a, **k: None, ctx=types.SimpleNamespace(), tools={})
    res = await BuiltinTools._use(me, ctx, {"names": ["analysis_b"]})
    assert res.ok is False and ctx.offered == []

    async def yes(*a): return True

    async def offer(p, svc): return [stub("github_x", True), stub("github_y", True)]
    gw = types.SimpleNamespace(services=lambda: ("github",), enabled=yes, role_ok=yes, offer_service=offer)
    res = await Gateway.use(gw, ctx, "github")
    assert [s.name for s in ctx.offered] == ["github_y"] and "github_x" not in res.content


def test_voice_personas_changed_resets_the_stt_cache():
    from core.voice.session import VoiceManager
    vm = types.SimpleNamespace(_stt=object())
    VoiceManager.personas_changed(vm)
    assert vm._stt is None


async def test_engine_tools_override_and_denied_head_tools():
    eng_tools = ["knowledge_read", "brainstorm_end", "brainstorm_pass"]
    res, ad, log, _ = await run([[T("x"), U()]], ["brainstorm_end"], tools=("respond", *eng_tools))
    assert "brainstorm_end" not in names_of(ad)
    p = dataclasses.replace(eng_persona(), deny=("brainstorm_end",))
    eng, ctx, ad, log = make([[T("x"), U()], [T("y"), U()]], p, tools=[stub(t) for t in eng_tools])
    await eng.run(req(Sink(), tools_override=("brainstorm_pass", "brainstorm_end")))  # a brainstorm turn (G1T087-02)
    assert names_of(ad) == {"brainstorm_pass"}
    p = dataclasses.replace(eng_persona(), deny=("approval_decide",))
    eng, ctx, ad, log = make([[T("x"), U()]], p, tools=[stub("approval_decide", True), stub("approval_escalate", True)])
    await eng.run(req(Sink(), tools_override=("approval_decide", "approval_escalate")))  # a head's review run
    assert names_of(ad) == {"approval_escalate"}


async def test_engine_use_paths_refuse_blocked_names_end_to_end():
    from core.mcp.gateway import Gateway
    from core.tools_builtin.service import BuiltinTools
    blocked = stub("analysis_b", True)
    me = types.SimpleNamespace(_specs={"analysis_b": blocked}, catalog={"analysis_b"}, allowed=lambda p, n: True,
                               _log=lambda *a, **k: None, ctx=types.SimpleNamespace(), tools={})

    async def yes(*a): return True

    async def offer(p, svc): return [stub("github_x", True), stub("github_y", True)]
    gw = types.SimpleNamespace(services=lambda: ("github",), enabled=yes, role_ok=yes, offer_service=offer)
    schema = {"type": "object", "properties": {"names": {"type": "array"}, "service": {"type": "string"}}, "additionalProperties": False}
    use = ToolSpec("tool_use", "d", schema, lambda c, a: BuiltinTools._use(me, c, a), override_only=True)
    mcp = ToolSpec("mcp_use", "d", schema, lambda c, a: Gateway.use(gw, c, a["service"]), override_only=True)

    def setup(ctx):
        ctx.tools.register(use)
        ctx.tools.register(mcp)
        ctx.tools_builtin = types.SimpleNamespace(initial=lambda p, t: _aw([blocked, stub("analysis_ok", True)]),
                                                  catalog=frozenset({"analysis_b", "analysis_ok"}), use_spec=use)
        ctx.mcp = types.SimpleNamespace(initial=lambda p, t: _aw([mcp]))
    res, ad, log, _ = await run([[C("tool_use", {"names": ["analysis_b"]}), C("mcp_use", {"service": "github"}, "c2"), U()], [T("ok"), U()]],
                                ["analysis_b", "github_x"], setup)
    got = [m.content for m in ad.calls[1]["messages"] if m.role == "tool"]
    assert "tool_refused" in got[0] and "github_y" in got[1] and "github_x" not in got[1]
    assert names_of(ad, 1) == {"respond", "tool_use", "mcp_use", "github_y"}  # the blocked tools never joined the offer mid-run


async def _aw(v):
    return v


async def test_engine_catalog_not_described_when_tool_use_is_blocked():
    def setup(ctx):
        ctx.tools_builtin = types.SimpleNamespace(initial=lambda p, t: _aw([stub("analysis_a", True)]),
                                                  catalog=frozenset({"analysis_a"}), use_spec=stub("tool_use", True))
    _, ad, _, _ = await run([[T("x"), U()]], ["tool_use"], setup)
    assert "analysis_a" not in ad.calls[0]["system"] and names_of(ad) == {"respond"}
    _, ad, _, _ = await run([[T("x"), U()]], [], setup)
    assert "analysis_a" in ad.calls[0]["system"] and "tool_use" in names_of(ad)


async def test_web_search_restored_stays_behind_the_module_switch():
    def off(ctx):
        ctx.tools_builtin = types.SimpleNamespace(initial=lambda p, t: _aw([]), catalog=frozenset())  # switch off: initial() offers nothing
    def on(ctx):
        ctx.tools_builtin = types.SimpleNamespace(initial=lambda p, t: _aw([stub("web_search", True)]), catalog=frozenset())
    assert "web_search" not in names_of((await run([[T("x"), U()]], [], off))[1])
    assert "web_search" not in names_of((await run([[T("x"), U()]], ["web_search"], on))[1])
    assert "web_search" in names_of((await run([[T("x"), U()]], [], on))[1])


async def test_common_word_old_name_is_not_kept_and_says_so(db):
    sv, ctx, _ = await mk(db)
    r = await sv.persona_set("fon", "name", "Zed Fon", OWNER)  # ฝน is an everyday word
    assert r.notes == ("alias_common",) and not ctx.personas.overrides("fon").get("aliases")
    assert (await row(db, "fon"))["ov_aliases"] is None


async def test_a_name_that_masking_would_change_never_reaches_a_prompt(db):  # G2T098A-07: file personas too
    sv, ctx, log = await mk(db)
    assert await code(sv.persona_set("bank", "name", "Pay to bearer", OWNER)) == "name_invalid"
    await sv.persona_set("bank", "effort", "low", OWNER)
    old = ctx.personas.get("bank").name
    await db.execute("UPDATE personas_runtime SET ov_name='Pay to bearer', ov_aliases='[\"Pay to bearer\"]' WHERE id='bank'")
    await ctx.personas.reload()
    assert ctx.personas.get("bank").name == old
    assert {"id": "bank", "field": "name", "reason": "name_masked"} in log.ev("persona.override_dropped")
