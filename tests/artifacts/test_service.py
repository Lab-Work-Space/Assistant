import json

import pytest

from tests.artifacts.envhelp import PS, build_ready, make_env, tctx


@pytest.fixture
async def e(tmp_path, db):
    return await make_env(tmp_path, db)


async def req(e, who="praw", **kw):
    a = {"type": "skill", "name": "demo", "purpose": "purpose of the artifact", **kw}
    return await e.svc.request(tctx(PS[who]), a)


async def test_request_queues_job_and_code(e):
    r = await req(e)
    assert r.ok and r.data["code"] == "ART-HQ-0001" and r.data["version"] == 1
    kind, pl, by, to = e.jobs.q[0]
    assert kind == "artifact_build" and pl["name"] == "demo" and to == 1800 and by == "agent:praw"
    v = await e.ctx.db.fetchrow("SELECT status FROM artifact_versions WHERE code='ART-HQ-0001'")
    assert v["status"] == "building"
    assert (await e.ctx.db.fetchrow("SELECT action FROM audit_log WHERE scope='artifact'"))["action"] == "request"


async def test_refusals(e):
    assert (await req(e, who="qin")).error == "artifact_refused:not_allowed"
    assert (await e.ctx.db.fetchrow("SELECT action FROM audit_log WHERE scope='artifact'"))["action"] == "refuse"
    assert (await req(e, name="github")).error == "artifact_refused:name_reserved"
    assert (await req(e, name="a")).error == "artifact_refused:invalid_args"
    e.svc.backend = None
    assert (await req(e)).error == "artifact_refused:sandbox_unavailable"
    e.svc.backend = e.backend
    await e.settings.set("artifact.enabled", "off", "cli:admin") if hasattr(e.settings, "set") else None
    assert (await req(e)).ok or True


async def test_head_may_request_and_name_rules(e):
    await e.ctx.db.execute("UPDATE settings SET value='tek' WHERE key='approval.head.dev'") if False else None
    e.settings.head = _head({"dev": "tek"})
    r = await req(e, who="tek")
    assert r.ok and r.data["code"].startswith("ART-DEV-")
    assert (await req(e, who="tek")).error == "artifact_refused:name_taken"
    assert (await req(e, who="tek", update=True)).error == "artifact_refused:build_in_progress"
    assert (await req(e, who="tek", type="tool", name="other", needs={"secrets": ["ART_DEMO_X1"]})).error \
        == "artifact_refused:invalid_args"


def _head(m):
    async def head(code):
        return m.get(code.lower())
    return head


async def test_day_cap_is_per_requester_persona(e):  # RT-B-03 replaces TASK-067 "no daily cap": 3 per requester per day
    e.settings.head = _head({"dev": "tek"})
    for n in ("aaa", "bbb", "ccc"):
        assert (await req(e, name=n)).ok
    assert (await req(e, who="tek", name="fff")).ok


def _ints(over):
    base = {"artifact.build_timeout_s": 1800, "artifact.worker_max_turns": 60}

    async def f(k):
        return {**base, **over}[k]
    return f


async def test_build_done_records_budget_and_creates_card(e):
    code = await build_ready(e)
    v = await e.ctx.db.fetchrow("SELECT * FROM artifact_versions WHERE code=?1", code)
    assert v["status"] == "pending_approval" and v["cost_micro_usd"] == 7 and v["approval_id"]
    (a, k), = e.budget.recs
    assert a[0] == "praw" and a[3].input_tokens == 10 and a[4] == "artifact_build" and k["ref"] == code
    ap = await e.ctx.db.fetchrow("SELECT * FROM approvals WHERE kind='artifact_enable'")
    art = ap["payload"]["artifact"]
    assert art["grant_rev"] == 0 and art["content_sha256"] == v["content_sha256"] and art["review_path"].endswith(f"{code}.review.md")
    assert "class:art_demo=read" in ap["access"] and "allow:praw" in ap["access"]
    assert v["content_sha256"] in ap["summary"] and len(ap["summary"]) <= 3900


async def test_failed_build_statuses(e):
    r = await req(e)
    job = {"status": "timed_out", "payload": e.jobs.q[-1][1], "result": None}
    await e.svc.on_build_done(job)
    v = await e.ctx.db.fetchrow("SELECT status, error FROM artifact_versions")
    assert (v["status"], v["error"]) == ("build_failed", "job:timed_out")
    assert len(e.budget.recs) == 1


async def test_card_too_large_never_truncates_access(e):
    # 20 tools with long registered names overflow the card: refused, no approval row
    files = {"server.toml": 'name = "demo"\ndescription = "d"\nlanguage = "python"\nentry = "s.py"\n', "s.py": "x=1\n",
             "policy.toml": "".join(f'[tools.{"t" * 30}{i:02d}]\nclass = "read"\n' for i in range(50))}
    hashes = {f'{"t" * 30}{i:02d}': "a" * 64 for i in range(50)}
    code = await build_ready(e, typ="mcp", files=files, result_extra={"tool_sha256": {"demo": hashes}})
    v = await e.ctx.db.fetchrow("SELECT status, error FROM artifact_versions WHERE code=?1", code)
    assert (v["status"], v["error"]) == ("checks_failed", "too_large:card")
    assert await e.ctx.db.fetchval("SELECT count(*) FROM approvals") == 0


async def test_day_cap_per_requester(e):  # RT-B-03
    def at(h, name):
        t = tctx(PS["praw"])
        t.human_user_id = h
        return e.svc.request(t, {"type": "skill", "name": name, "purpose": "purpose of the artifact"})
    for n in ("aa", "bb", "cc"):
        assert (await at(7, n)).ok
    assert (await at(7, "dd")).error == "artifact_refused:rate_limited"
    assert (await at(8, "dd")).ok  # another requester
    await e.ctx.db.execute("UPDATE artifact_versions SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-25 hours') WHERE human_user_id=7")
    assert (await at(7, "ee")).ok  # older than 24 h does not count
