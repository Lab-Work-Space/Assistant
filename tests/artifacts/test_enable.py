import json

import pytest

from core.artifacts import service as S
from core.artifacts.hashing import tree_sha256
from tests.artifacts.envhelp import MAIN, PS, SKILL_MD, TOOL_TOML, approve, build_ready, make_env, put_tree, tctx


@pytest.fixture
async def e(tmp_path, db):
    return await make_env(tmp_path, db)


async def status(e, name="demo"):
    return (await e.ctx.db.fetchrow("SELECT status, current_version FROM artifacts WHERE name=?1", name))


async def test_nothing_runs_before_approval(e):
    await build_ready(e)
    assert e.svc.services() == {} and (await status(e))["status"] == "new"
    assert e.gw.policies == {}


async def test_enable_tool_stores_copy_audits_and_activates(e):
    code = await build_ready(e)
    await approve(e, code)
    st = await status(e)
    assert (st["status"], st["current_version"]) == ("enabled", 1)
    vdir = e.svc.store.version_dir("demo", 1)
    assert tree_sha256(vdir) == (await e.ctx.db.fetchrow("SELECT content_sha256 FROM artifact_versions"))["content_sha256"]
    assert not (vdir / "main.py").stat().st_mode & 0o222          # a-w
    assert e.svc.services() == {"demo": "tool"} and "demo" in e.gw.policies
    assert not e.svc.store.cand(code).exists()                    # build dirs deleted
    a = await e.ctx.db.fetchrow("SELECT * FROM audit_log WHERE scope='artifact' AND action='enable'")
    nv = json.loads(a["new_value"])
    assert len(nv["sha"]) == 64 and len(nv["grant_sha"]) == 64 and nv["approval"].startswith("APR-") and a["actor"] == "cli:admin"
    assert any(r[0] == "artifact.enabled" and r[1] == "WARNING" for r in e.log.rows)


async def test_refused_at_enable_hash_when_candidate_changed(e):
    code = await build_ready(e)
    (e.svc.store.cand(code) / "main.py").write_text(MAIN + "# evil\n")
    await approve(e, code)
    v = await e.ctx.db.fetchrow("SELECT status, error FROM artifact_versions")
    assert (v["status"], v["error"]) == ("enable_failed", "refused_at_enable:hash")
    assert e.svc.services() == {}
    assert (await e.ctx.db.fetchrow("SELECT field FROM audit_log WHERE action='refuse' AND scope='artifact'"))["field"] == "refused_at_enable"


async def test_refused_at_enable_grant_outside_declared(e):
    code = await build_ready(e)
    ap = await e.ctx.db.fetchrow("SELECT * FROM approvals")
    bad = ap["payload"]["artifact"]["granted"]
    bad["parts"]["demo"]["hosts"] = ["evil.example.com"]
    await e.ctx.db.execute("UPDATE approvals SET payload=json_set(payload,'$.artifact.granted',json(?2)) WHERE id=?1",
                           str(ap["id"]), json.dumps(bad))
    await approve(e, code)
    assert (await e.ctx.db.fetchval("SELECT error FROM artifact_versions")) == "refused_at_enable:grant"


async def test_reject_marks_rejected_and_cleans(e):
    code = await build_ready(e)
    row = await e.ctx.db.fetchrow("UPDATE approvals SET status='rejected', decided_by='cli:admin' RETURNING *")
    await e.svc.on_decision(row)
    assert (await e.ctx.db.fetchval("SELECT status FROM artifact_versions")) == "rejected"
    assert not e.svc.store.cand(code).exists()


async def test_hash_change_disables_on_call(e):
    await approve(e, await build_ready(e))
    f = e.svc.store.version_dir("demo", 1) / "main.py"
    f.chmod(0o644)
    f.write_text(MAIN + "#x\n")
    ok, _ = None, None
    from core.mcp.host import HostError
    with pytest.raises(HostError):
        await e.gw.host.call("demo", "demo", {"q": "1"})
    assert (await status(e))["status"] == "changed" and e.svc.services() == {}
    assert any(r[0] == "artifact.changed" and r[1] == "ERROR" for r in e.log.rows)
    assert await e.svc.enable("demo", None, "cli:admin") == "hash_mismatch"


async def test_verify_all_catches_change(e):
    await approve(e, await build_ready(e))
    f = e.svc.store.version_dir("demo", 1) / "main.py"
    f.chmod(0o644)
    f.write_text("x")
    await e.svc.verify_all()
    assert (await status(e))["status"] == "changed"


async def test_disable_archive_and_reenable(e):
    await approve(e, await build_ready(e))
    assert await e.svc.disable("demo", "cli:admin") == "ok"
    assert (await status(e))["status"] == "disabled" and e.svc.services() == {}
    assert await e.svc.enable("demo", None, "cli:admin") == "ok" and e.svc.services() == {"demo": "tool"}
    assert await e.svc.archive("demo", "cli:admin") == "ok"
    assert (await status(e))["status"] == "archived"
    assert await e.svc.enable("demo", None, "cli:admin") == "ok"


async def test_narrow_rules_and_rev(e):
    code = await build_ready(e, files={"main.py": MAIN, "manifest.toml": TOOL_TOML.replace('class = "read"', 'class = "write"\nhosts = ["a.example.com", "b.example.com"]')})
    apr = (await e.ctx.db.fetchrow("SELECT code FROM approvals"))["code"]
    assert await e.svc.narrow(apr, None, {"remove_host": "a.example.com"}, "cli:admin") == "ok"
    ap = await e.ctx.db.fetchrow("SELECT * FROM approvals")
    g = ap["payload"]["artifact"]
    assert g["grant_rev"] == 1 and g["granted"]["parts"]["demo"]["hosts"] == ["b.example.com"] and "net:a.example.com" not in ap["access"]
    assert await e.svc.narrow(apr, None, {"remove_host": "zzz.example.com"}, "cli:admin") == "invalid"
    assert await e.svc.narrow(apr, None, {"tool": "demo", "class": "read"}, "cli:admin") == "invalid"   # less gated: never
    assert await e.svc.narrow(apr, None, {"tool": "demo", "class": "settings"}, "cli:admin") == "invalid"
    assert await e.svc.narrow(apr, None, {"tool": "demo", "class": "irreversible"}, "cli:admin") == "ok"
    assert await e.svc.narrow(apr, None, {"allow": ["praw", "head:ZZZ"]}, "cli:admin") == "invalid"  # adds a role
    assert await e.svc.narrow(apr, None, {"allow": ["head:HQ"]}, "cli:admin") == "invalid"
    assert (await e.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE action='narrow'")) == 2
    await approve(e, code)
    pol = e.gw.policies["demo"]["demo"]
    assert pol.cls == "irreversible"
    assert await e.svc.narrow(apr, None, {"remove_host": "b.example.com"}, "cli:admin") == "not_pending"


async def test_narrow_stale_rev(e):
    await build_ready(e)
    apr = (await e.ctx.db.fetchrow("SELECT code, id FROM approvals"))
    # simulate a concurrent narrow landing between read and write
    orig = e.ctx.db.fetchrow

    async def racing(sql, *a):
        if sql.startswith("UPDATE approvals SET payload = json_set"):
            await e.ctx.db.execute("UPDATE approvals SET payload=json_set(payload,'$.artifact.grant_rev',5)")
        return await orig(sql, *a)
    e.ctx.db.fetchrow = racing
    assert await e.svc.narrow(apr["code"], None, {"allow": ["praw"]}, "cli:admin") == "stale"


async def test_rollback_does_not_rewiden(e):
    toml = TOOL_TOML.replace('class = "read"', 'class = "read"\nhosts = ["a.example.com"]')
    await approve(e, await build_ready(e, files={"main.py": MAIN, "manifest.toml": toml}))
    c2 = await build_ready(e, files={"main.py": MAIN + "#2\n", "manifest.toml": toml}) if False else None
    # v2 via update, narrowed to drop the host
    r = await e.svc.request(tctx(PS["praw"]), {"type": "tool", "name": "demo", "purpose": "second version here", "update": True})
    code = r.data["code"]
    put_tree(e.svc.store.cand(code), {"main.py": MAIN + "#2\n", "manifest.toml": toml})
    await e.svc.on_build_done({"status": "succeeded", "payload": e.jobs.q[-1][1], "result": {
        "status": "ready", "content_sha256": tree_sha256(e.svc.store.cand(code)), "checks": [], "tool_sha256": {},
            "manifest": {"description": "d"}, "part_manifests": {}, "osv": "x", "review_path": "/x/r.md",
            "deps": {"python": 0, "npm": 0, "names": [], "more": 0}}})
    apr = (await e.ctx.db.fetchrow("SELECT code FROM approvals WHERE status='pending'"))["code"]
    assert await e.svc.narrow(apr, None, {"remove_host": "a.example.com"}, "cli:admin") == "ok"
    await approve(e, code)
    assert e.svc._act["demo"].granted["hosts"] == [] and e.svc.version("demo") == 2
    assert await e.svc.enable("demo", 1, "cli:admin") == "ok"
    assert e.svc._act["demo"].version == 1 and e.svc._act["demo"].granted["hosts"] == []   # not re-widened
    assert (await e.ctx.db.fetchrow("SELECT action FROM audit_log WHERE action='rollback'")) is not None
    assert await e.svc.enable("demo", 9, "cli:admin") == "not_found"


async def test_enable_not_approved_and_backend_missing(e):
    await build_ready(e)
    assert await e.svc.enable("demo", 1, "cli:admin") == "not_approved"
    await approve(e, (await e.ctx.db.fetchrow("SELECT code FROM artifact_versions"))["code"])
    await e.svc.disable("demo", "cli:admin")
    e.svc.backend = None
    assert await e.svc.enable("demo", None, "cli:admin") == "sandbox_unavailable"


async def test_sweep_expires_cancelled_and_expired(e):
    code = await build_ready(e)
    await e.ctx.db.execute("UPDATE approvals SET status='cancelled'")
    await e.svc.sweep()
    assert (await e.ctx.db.fetchval("SELECT status FROM artifact_versions")) == "expired"
    assert not e.svc.store.cand(code).exists()


async def test_recover_finishes_enabling_and_reruns_approved(e):
    code = await build_ready(e)
    row = await e.ctx.db.fetchrow(
        "UPDATE approvals SET status='approved', decided_by='cli:admin' RETURNING *")
    # crash before any handler ran: approved approval, version still pending_approval
    await e.svc.recover()
    assert (await status(e))["status"] == "enabled" and e.svc.services() == {"demo": "tool"}
    # restart: activation of enabled artifacts from the DB
    e.svc._act.clear()
    await e.svc.recover()
    assert e.svc.services() == {"demo": "tool"}


async def test_recover_half_copied_enabling(e):
    code = await build_ready(e)
    await e.ctx.db.fetchrow("UPDATE approvals SET status='approved', decided_by='cli:admin'")
    await e.ctx.db.execute("UPDATE artifact_versions SET status='enabling'")
    half = e.svc.store.version_dir("demo", 1).with_name("v1.tmp")
    put_tree(half, {"x": "partial"})
    await e.svc.recover()
    assert (await status(e))["status"] == "enabled"
    assert not half.exists()


async def test_skill_enable_works_without_backend(e):
    code = await build_ready(e, typ="skill", files={"SKILL.md": SKILL_MD})
    e.svc.backend = None
    await approve(e, code)
    assert (await status(e))["status"] == "enabled"
    assert e.svc.services() == {} and "demo" in e.svc._act
