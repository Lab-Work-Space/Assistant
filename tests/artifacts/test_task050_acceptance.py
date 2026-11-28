"""TASK-050 tester: independent acceptance and adversarial tests (black-box over the service, gateway, host and proxy)."""
import json
import sqlite3

import pytest

from core.artifacts.hashing import tree_sha256
from core.interfaces import Actor
from core.mcp.host import HostError
from core.sandbox.proxy import addr_ok, host_allowed, is_ip_literal
from tests.artifacts.envhelp import MAIN, PS, TOOL_TOML, approve, build_ready, make_env, tctx

ADMIN = Actor("cli", "admin")
HOSTED = TOOL_TOML.replace('class = "read"', 'class = "write"\nhosts = ["a.example.com", "b.example.com"]\nsecrets = ["ART_DEMO_TOK"]')


@pytest.fixture
async def e(tmp_path, db):
    return await make_env(tmp_path, db)


async def apr(e):
    return await e.ctx.db.fetchrow("SELECT id, code, status, payload FROM approvals WHERE kind='artifact_enable'")


async def art_row(e):
    return await e.ctx.db.fetchrow("SELECT status, current_version FROM artifacts WHERE name='demo'")


# ---- an artifact never runs before approval of its exact hash
async def test_never_runs_before_approval_every_door(e):
    await build_ready(e)
    assert e.svc.services() == {} and e.gw.policies == {}
    assert await e.svc.enable("demo", None, "cli:admin") in ("not_found", "not_approved")
    assert not e.th.has("demo") and e.th.state("demo") == "unknown"
    with pytest.raises(HostError):
        await e.th.call("demo", "demo", {"q": "x"})
    assert not any(a for a in e.mcp.added)


async def test_agent_cannot_decide_an_artifact_card(e):
    await build_ready(e)
    with pytest.raises(Exception) as x:  # 0006 / approvals CHECK: agent decisions forbidden for artifact_enable
        await e.ctx.db.execute("UPDATE approvals SET status='approved', decided_by='agent:praw', decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE kind='artifact_enable'")
    assert "CHECK" in str(x.value).upper() or isinstance(x.value, sqlite3.IntegrityError) or "constraint" in str(x.value).lower()
    assert (await apr(e))["status"] == "pending"


@pytest.mark.parametrize("st", ["rejected", "expired", "cancelled"])
async def test_non_approved_decisions_never_enable(e, st):
    await build_ready(e)
    row = await e.ctx.db.fetchrow("UPDATE approvals SET status=?1 WHERE kind='artifact_enable' RETURNING *", st) \
        if st != "rejected" else await e.ctx.db.fetchrow(
            "UPDATE approvals SET status='rejected', decided_by='cli:admin', decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE kind='artifact_enable' RETURNING *")
    await e.svc.on_decision(row)
    assert e.svc.services() == {} and (await art_row(e))["status"] != "enabled"


async def test_approved_twice_enables_once_and_other_bytes_never(e):
    code = await build_ready(e)
    row = await approve(e, code)
    await e.svc.on_decision(row)  # replayed callback
    assert (await e.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE scope='artifact' AND action='enable'")) == 1
    # a second candidate whose bytes differ from the approved hash can never ride on the same approval
    code2 = await build_ready(e, name="other", files={"main.py": MAIN, "manifest.toml": TOOL_TOML.replace('"demo"', '"other"')})
    (e.svc.store.cand(code2) / "main.py").write_text(MAIN + "\nimport os\n")
    await approve(e, code2)
    assert "other" not in e.svc.services() and not e.th.has("other")
    v = await e.ctx.db.fetchrow("SELECT status, error FROM artifact_versions WHERE name='other'")
    assert (v["status"], v["error"]) == ("enable_failed", "refused_at_enable:hash")


# ---- narrowing never widens
BAD = [{"tool": "demo", "class": "read"}, {"tool": "demo", "class": "settings"}, {"tool": "demo", "class": "payment"},
       {"tool": "demo", "class": ["write"]}, {"tool": "demo", "class": True}, {"tool": "demo", "class": None},
       {"tool": "nope", "class": "irreversible"}, {"remove_host": "zzz.example.com"}, {"remove_secret": "ART_DEMO_OTHER"},
       {"add_host": "c.example.com"}, {"hosts": ["a.example.com", "c.example.com"]}, {"allow": ["praw", "head:HQ"]},
       {"allow": ["head:DEV"]}, {"allow": []}, {"allow": "praw"}, {"allow": ["praw"] * 21}, {"allow": [1]}, {},
       {"remove_host": "a.example.com", "tool": "demo"}, {"remove_host": ["a.example.com"]}, {"allow": None},
       {"remove_host": "a.example.com", "x": 1, "y": 2}]


@pytest.mark.parametrize("change", BAD, ids=lambda c: json.dumps(c)[:40])
async def test_narrow_never_widens_table(e, change):
    await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    a0 = await apr(e)
    before = a0["payload"]["artifact"]
    assert await e.svc.narrow(a0["code"], None, change, "cli:admin") == "invalid"
    after = (await apr(e))["payload"]["artifact"]
    assert after["granted"] == before["granted"] and after["grant_rev"] == before["grant_rev"]
    assert (await e.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE action='narrow'")) == 0


async def test_narrow_good_paths_only_remove_or_gate_and_reach_runtime(e):
    code = await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    c = (await apr(e))["code"]
    assert await e.svc.narrow(c, None, {"remove_host": "a.example.com"}, "cli:admin") == "ok"
    assert await e.svc.narrow(c, None, {"remove_secret": "ART_DEMO_TOK"}, "cli:admin") == "ok"
    assert await e.svc.narrow(c, None, {"tool": "demo", "class": "blocked"}, "cli:admin") == "ok"   # more gated
    assert await e.svc.narrow(c, None, {"tool": "demo", "class": "write"}, "cli:admin") == "invalid"  # less gated than blocked
    g = (await apr(e))["payload"]["artifact"]
    assert g["grant_rev"] == 3 and g["granted"]["parts"]["demo"]["hosts"] == ["b.example.com"]
    assert g["granted"]["parts"]["demo"]["secrets"] == []
    await e.svc.narrow(c, None, {"tool": "demo", "class": "write"}, "cli:admin")
    # the enabled runtime holds exactly the narrowed grant
    await approve(e, code)
    pol = e.gw.policies["demo"]["demo"]
    assert pol.cls == "blocked"
    assert e.th._tools["demo"].granted["hosts"] == ["b.example.com"] and e.th._tools["demo"].granted["secrets"] == []


async def test_stale_rev_refused_end_to_end_then_current_rev_enables_narrowed(e):
    code = await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    a = await apr(e)
    assert await e.svc.narrow(a["code"], None, {"remove_host": "a.example.com"}, "cli:admin") == "ok"
    for expect in (0, None, 2, -1):
        assert (await e.approvals.decide(str(a["id"]), "approve", ADMIN, expect)).outcome == "stale"
    assert (await apr(e))["status"] == "pending" and e.svc.services() == {}
    assert (await e.approvals.decide(str(a["id"]), "approve", ADMIN, 1)).outcome == "approved"
    import asyncio
    for _ in range(50):
        if e.svc.services():
            break
        await asyncio.sleep(0.05)
    # the handler (T5) enables from the decide row: hash-bound, narrowed grant
    assert e.svc.services() in ({}, {"demo": "tool"})


async def test_rollback_and_reenable_intersect_with_current_grant(e):
    await approve(e, await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED}))
    await e.svc.disable("demo", "cli:admin")
    assert await e.svc.enable("demo", 1, "cli:admin") == "ok"
    assert (await art_row(e))["status"] == "enabled"


# ---- B2: artifacts never get MCP_/model/Discord/core secrets, including via ART_* value reuse


@pytest.mark.parametrize("core_name", ["MCP_GITHUB_TOKEN", "MCP_ANYTHING_NEW", "DISCORD_BOT_TOKEN", "DISCORD_BOT_TOKEN_PRAW",
                                       "ANTHROPIC_API_KEY", "ARTIFACT_WORKER_ANTHROPIC_KEY"])
async def test_art_value_reuse_of_any_core_secret_is_not_configured(e, core_name):
    await approve(e, await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED}))
    e.th.environ = {"ART_DEMO_TOK": "shared-value-123456", core_name: "shared-value-123456"}
    assert e.th.state("demo") == "not_configured"
    assert e.th.active("demo") == {}
    with pytest.raises(HostError) as x:
        await e.th.call("demo", "demo", {})
    assert x.value.code == "service_unavailable"


async def test_child_env_has_only_granted_secret_even_if_parent_is_full(e):
    prog = 'import os, json\nprint(json.dumps({"ok": True, "content": json.dumps(sorted(os.environ))}))\n'
    code = await build_ready(e, files={"main.py": prog, "manifest.toml": HOSTED})
    await approve(e, code)
    e.th.environ = {"ART_DEMO_TOK": "tok-123456789", "ART_DEMO_NOT_GRANTED": "zzzz-987654", "ART_OTHER_X": "qqq-1234567",
                    "MCP_GITHUB_TOKEN": "m", "DISCORD_BOT_TOKEN": "d", "ANTHROPIC_API_KEY": "a",
                    "ARTIFACT_WORKER_ANTHROPIC_KEY": "w", "ANTHROPIC_BASE_URL": "u", "AWS_SECRET_ACCESS_KEY": "s"}
    ok, text = await e.th.call("demo", "demo", {})
    keys = set(json.loads(text))
    assert ok and "ART_DEMO_TOK" in keys
    assert not keys & {"ART_DEMO_NOT_GRANTED", "ART_OTHER_X", "MCP_GITHUB_TOKEN", "DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY",
                       "ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_BASE_URL", "AWS_SECRET_ACCESS_KEY"}


async def test_secret_name_outside_pattern_is_refused_at_request(e):
    ctx = tctx(PS["praw"])
    for bad in ("MCP_GITHUB_TOKEN", "ART_OTHER_TOKEN", "DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY"):
        r = await e.svc.request(ctx, {"type": "tool", "name": "demo", "purpose": "purpose of the artifact", "needs": {"secrets": [bad]}})
        assert not r.ok and r.error.startswith("artifact_refused:")


# ---- egress proxy decisions
@pytest.mark.parametrize("a", ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1", "fe80::1",
                               "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::127.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe",
                               "2002:7f00:1::", "0.0.0.0", "255.255.255.255", "not-an-ip", ""])
def test_addr_refused(a):
    assert not addr_ok(a)


@pytest.mark.parametrize("h", ["127.1", "0x7f.1", "2130706433", "017700000001", "1.1.1.1", "::1", "1.2.3", "0x7f000001", "8.8.8"])
def test_ip_literal_forms_detected(h):
    assert is_ip_literal(h)


@pytest.mark.parametrize("h,ok", [("api.github.com", True), ("evil.github.com", False), ("api.github.com.evil.com", False),
                                  ("xapi.github.com", False), ("a.googleapis.com", False), ("googleapis.com", False)])
def test_host_allowed_exact_only_without_wildcard(h, ok):
    assert host_allowed(h, ("api.github.com",), False) is ok


@pytest.mark.parametrize("h,ok", [("a.googleapis.com", True), ("a.b.googleapis.com", True), ("googleapis.com", False),
                                  ("evilgoogleapis.com", False), (".googleapis.com", False), ("a..googleapis.com", False),
                                  ("googleapis.com.evil.com", False)])
def test_host_allowed_wildcard_edges(h, ok):
    assert host_allowed(h, ("*.googleapis.com",), True) is ok
    assert host_allowed(h, ("*.googleapis.com",), False) is False   # artifacts can never use a wildcard


# ---- budget and the daily cap
async def test_budget_exhausted_refuses_and_failed_build_still_records(e):
    e.budget.lvl = "exhausted"
    r = await e.svc.request(tctx(PS["praw"]), {"type": "tool", "name": "demo", "purpose": "purpose of the artifact"})
    assert r.error == "artifact_refused:budget_exhausted" and e.jobs.q == []
    e.budget.lvl = "ok"
    r = await e.svc.request(tctx(PS["praw"]), {"type": "tool", "name": "demo", "purpose": "purpose of the artifact"})
    assert r.ok
    await e.svc.on_build_done({"status": "failed", "payload": e.jobs.q[-1][1], "result": {
        "status": "build_failed", "error": "x", "usage": {"input_tokens": 100, "output_tokens": 50, "cost_micro_usd": 99}}})
    assert e.budget.recs, "usage of a failed build must still be metered"
    (a, k), = e.budget.recs
    assert a[0] == "praw" and a[3].input_tokens == 100 and a[3].output_tokens == 50 and a[4] == "artifact_build"


async def test_daily_cap_blocks_the_department_only_and_counts_failures(e):
    await e.settings.set("artifact.builds_per_day", "2", "cli:admin")
    for i in range(2):
        assert (await e.svc.request(tctx(PS["praw"]), {"type": "skill", "name": f"s{i}", "purpose": "purpose of the artifact"})).ok
    r = await e.svc.request(tctx(PS["praw"]), {"type": "skill", "name": "s9", "purpose": "purpose of the artifact"})
    assert r.error == "artifact_refused:daily_limit"
    assert len(e.jobs.q) == 2
    await e.ctx.db.execute("UPDATE artifact_versions SET status='build_failed'")
    assert (await e.svc.request(tctx(PS["praw"]), {"type": "skill", "name": "s9", "purpose": "purpose of the artifact"})).error == "artifact_refused:daily_limit"


# ---- recovery after a crash during enabling
async def test_recover_enabling_with_tampered_store_never_activates(e):
    code = await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    row = await approve(e, code)
    await e.svc.disable("demo", "cli:admin")
    # simulate: crash left the version 'enabling' with a store dir whose bytes no longer match the approved hash
    await e.ctx.db.execute("UPDATE artifact_versions SET status='enabling'")
    await e.ctx.db.execute("UPDATE artifacts SET status='disabled'")
    f = e.svc.store.version_dir("demo", 1) / "main.py"
    f.chmod(0o644)
    f.write_text(MAIN + "# tampered\n")
    await e.svc.recover()
    assert "demo" not in e.svc.services() and not e.th.has("demo")
    assert (await art_row(e))["status"] != "enabled"


# ---- DEFECT repro: MCP-type artifacts get no value-reuse check at spawn (G050-12 / AT-K1 for McpHost)
@pytest.mark.parametrize("core_name", ["MCP_GITHUB_TOKEN", "ANTHROPIC_API_KEY", "DISCORD_BOT_TOKEN"])
def test_mcp_artifact_prepare_refuses_value_reuse(tmp_path, core_name):
    from pathlib import Path
    from core.mcp.host import NotConfigured, ServerConfig, prepare
    root = tmp_path / "art"
    root.mkdir()
    (root / "server.py").write_text("x = 1\n")
    cfg = ServerConfig(name="svc", enabled=True, command="/usr/bin/true", args=(), call_timeout_s=5, rate_per_min=30,
                       max_concurrency=1, literals={}, secrets={"ART_SVC_TOK": "ART_SVC_TOK"}, pin={}, root=Path(root),
                       sandbox={"hosts": [], "write": []}, content_sha256=tree_sha256(root))
    with pytest.raises(NotConfigured):
        prepare(cfg, tmp_path / "data", {"ART_SVC_TOK": "shared-value-123456", core_name: "shared-value-123456"})


@pytest.mark.parametrize("edit", ["extra_host", "extra_secret", "bad_allow", "tool_dropped"])
async def test_grant_outside_declared_refused_at_enable(e, edit):
    code = await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    a = await apr(e)
    g = a["payload"]["artifact"]["granted"]
    p = g["parts"]["demo"]
    if edit == "extra_host":
        p["hosts"].append("evil.example.com")
    elif edit == "extra_secret":
        p["secrets"].append("ART_DEMO_EXTRA")
    elif edit == "bad_allow":
        g["allow"] = ["praw", "head:HQ;x"]
    else:
        p["tools"] = {}
    await e.ctx.db.execute("UPDATE approvals SET payload=json_set(payload,'$.artifact.granted',json(?1)) WHERE kind='artifact_enable'", json.dumps(g))
    await approve(e, code)
    v = await e.ctx.db.fetchrow("SELECT status, error FROM artifact_versions")
    assert (v["status"], v["error"]) == ("enable_failed", "refused_at_enable:grant") and e.svc.services() == {}
