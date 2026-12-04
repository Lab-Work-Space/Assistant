"""TASK-065-S: screen_capture (spec 5, 11; Gate 1 G065-01/02/03/09/10). Real approvals + real DB; fake subprocess, sink, providers.
The real screencapture is never run."""
import asyncio
import importlib.util
import os
import struct
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.approvals.service import PgApprovalService
from core.interfaces import Actor, TargetError
from core.tools_builtin import imgconv, run as trun
from core.tools_builtin.service import ToolErr
from tests.conftest import make_db_path

P = Path(__file__).resolve().parents[2] / "tools" / "screen" / "capture" / "tool.py"
spec = importlib.util.spec_from_file_location("t_screen", P)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

OWNER, OTHER = 111111111111111111, 222222222222222222
SECRET = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
PERSONA = NS(id="praw", name="Praw", dept="hq")


def png(w=100, h=100, n=400):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x06\0\0\0" + b"x" * n


class Log:
    def __init__(self): self.events = []
    def write_log(self, system, message, level="INFO", **f): self.events.append((message, f))


class Sink:
    def __init__(self): self.files, self.said = [], []
    async def send_file(self, name, data, content=""): self.files.append((name, data, content)); return 1
    async def fail(self, text): self.said.append(text)


class Sinks:
    def __init__(self): self.sink, self.bad, self.calls = Sink(), False, []
    def for_channel(self, cid, persona):
        self.calls.append(cid)
        if self.bad:
            raise TargetError("target_not_allowed")
        return self.sink


class Policy:
    surface = "discord"
    async def is_approver(self, a): return a.user_id in (str(OWNER), str(OTHER))


class Engine:
    def __init__(self): self.reqs = []
    async def run(self, req): self.reqs.append(req)


class Google:
    def __init__(self): self.calls = 0
    async def describe_image(self, **kw):
        self.calls += 1
        return "a desktop", NS(input_tokens=1, output_tokens=1)


class Budget:
    def __init__(self): self.rec = []
    async def record(self, *a, **k): self.rec.append((a, k))


class Settings:
    on = True
    async def tool_enabled(self, k): return self.on
    def is_disabled(self, pid): return False


class Proc:
    def __init__(self, rc, hang): self.rc, self.hang, self.pid, self.ev = rc, hang, 2 ** 22 + 7, asyncio.Event()
    returncode = property(lambda s: s.rc)
    async def wait(self):
        if self.hang:
            await self.ev.wait()
        return self.rc


@pytest.fixture
def w(tmp_path, monkeypatch):
    trun.root(tmp_path / "data")
    monkeypatch.setattr(tool.sys, "platform", "darwin")
    ns = NS(calls=[], mode="ok", data=png(), rc=0, hang=False, killed=[])

    def fake_exec(*a, **k):
        ns.calls.append((a, k))
        if ns.mode == "ok" and not ns.hang:
            Path(a[-1]).write_bytes(ns.data)
        return _co(Proc(ns.rc, ns.hang))

    async def _co(x): return x
    monkeypatch.setattr(tool, "_exec", fake_exec)
    monkeypatch.setattr(tool.os, "killpg", lambda pid, sig: ns.killed.append((pid, sig)) or ns.proc.ev.set())
    ns.proc_holder = None
    return ns


@pytest.fixture
async def env(tmp_path, w, monkeypatch):
    pool = await __import__("core.db.sqlite", fromlist=["open_database"]).open_database(make_db_path(tmp_path))
    log = Log()
    cfg = NS(approval_ttl_h=24, discord_guild_id=1, owner_discord_user_id=OWNER, gemini_paid_tier_confirmed=True,
             default_cheap_model="google/gemini-x")
    ap = PgApprovalService(pool, cfg, log, Policy())
    sinks, engine, google, anthropic, budget, st = Sinks(), Engine(), Google(), Google(), Budget(), Settings()
    app = NS(db=pool, config=cfg, log=log, approvals=ap, sinks=sinks, engine=engine, personas={"praw": PERSONA}, settings=st, budget=budget,
             providers={"google": google, "anthropic": anthropic})
    app.personas = NS(get=lambda i: PERSONA if i == "praw" else None)
    audits = []

    async def audit(t, *a): audits.append(a)
    svc = NS(ctx=app, audit=audit, rundir=trun.rundir)
    ap.register_handler("screen_capture", lambda row: tool.on_decision(svc, row))
    e = NS(pool=pool, app=app, svc=svc, ap=ap, sinks=sinks, engine=engine, google=google, anthropic=anthropic, log=log, st=st, audits=audits,
           budget=budget)
    yield e
    await asyncio.gather(*list(ap._tasks))
    await pool.close()


def tctx(**kw):
    d = dict(agent=PERSONA, run_id="r1", guild_id=1, channel_id=500, thread_id=None, trigger="human_message", human_user_id=OWNER,
             origin="discord", human_actor=Actor("discord", str(OWNER)), thread_record_id=None, tainted=False)
    return NS(**{**d, **kw})


async def req(e, args=None, **kw):
    return await tool.run(args or {}, NS(tctx=tctx(**kw), app=e.app, svc=e.svc))


async def refused(e, token, args=None, **kw):
    with pytest.raises(ToolErr) as x:
        await req(e, args, **kw)
    assert x.value.token == token


async def decide(e, code_or_aid, action="approve", who=OWNER):
    d = await e.ap.decide(code_or_aid, action, Actor("discord", str(who)))
    await asyncio.gather(*list(e.ap._tasks))
    return d


async def card(e, **a):
    r = await req(e, a or {"display": 2})
    return await e.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", r.data["code"])


async def state(e, code):
    return await e.pool.fetchval("SELECT json_extract(payload,'$.screen.state') FROM approvals WHERE code=?1", code)


# ---- request
async def test_spec_loader_keys():
    from core.tools_builtin import loader
    assert loader._check("screen_capture", tool.SPEC, tool) is None
    assert tool.SPEC["class"] == "write" and tool.SPEC["sandbox"] is False and tool.SPEC["needs_human_trigger"] is True


async def test_request_files_hq_card_and_audits(env):
    r = await req(env, {"display": 2, "describe": True, "question": "what?", "reason": "check the build"})
    assert r.ok and r.data["code"].startswith("APR-")
    row = await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", r.data["code"])
    assert (row["kind"], row["level"], row["route_reason"], row["status"]) == ("screen_capture", "hq", "kind_dangerous", "pending")
    assert row["payload"]["screen"] == {"display": 2, "describe": True, "question": "what?", "persona": "praw"}
    assert "Anything on screen is posted" in row["summary"] and "Gemini" in row["summary"]
    assert env.audits == [("screen_capture", "request", "approval", r.data["code"])]


@pytest.mark.parametrize("kw,tok", [
    (dict(trigger="agent"), "owner_only"), (dict(origin="cli"), "owner_only"), (dict(human_user_id=OTHER), "owner_only"),
    (dict(human_actor=Actor("discord", str(OTHER))), "owner_only"), (dict(human_actor=None), "owner_only"),
    (dict(tainted=True), "screen_tainted"), (dict(guild_id=None), "screen_bad_origin")])
async def test_request_refusals(env, kw, tok):
    await refused(env, tok, **kw)
    assert await env.pool.fetchval("SELECT count(*) FROM approvals") == 0


async def test_unsupported_os_owner_unset_bad_channel(env, monkeypatch):
    env.sinks.bad = True
    await refused(env, "screen_bad_origin")
    env.sinks.bad = False
    env.app.config.owner_discord_user_id = None
    await refused(env, "owner_not_configured")
    monkeypatch.setattr(tool.sys, "platform", "linux")
    await refused(env, "screen_unsupported_os")


async def test_pending_blocks_but_old_pending_does_not(env):
    c = await card(env)
    await refused(env, "screen_pending")
    await env.pool.execute("UPDATE approvals SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-31 minutes') WHERE code=?1", c["code"])
    assert (await req(env)).ok


@pytest.mark.parametrize("reason", ["a‮b", "a\x07b", f"key {SECRET}"])
async def test_reason_unreviewable(env, reason):
    await refused(env, "reason_unreviewable", {"reason": reason})


async def test_rate_limited_and_unavailable(env, monkeypatch):
    async def boom(**k): raise ValueError("rate_limited")
    orig = env.ap.request
    monkeypatch.setattr(env.ap, "request", boom)
    await refused(env, "approval_rate_limited")
    env.ap._handlers.clear()  # unsupported_kind
    monkeypatch.setattr(env.ap, "request", orig)  # not undo(): that also drops the fixture's platform patch (Linux CI)
    env.app.approvals = env.ap
    await refused(env, "approval_unavailable")


# ---- decide gate (G065-02)
async def test_owner_approves_nonowner_cannot(env):
    c = await card(env)
    d = await decide(env, str(c["id"]), who=OTHER)
    assert d.outcome == "not_approver"
    assert await env.pool.fetchval("SELECT status FROM approvals WHERE code=?1", c["code"]) == "pending"
    assert await env.pool.fetchval("SELECT count(*) FROM audit_log WHERE scope='approval' AND ref=?1 AND action='refuse' AND actor=?2",
                                   c["code"], f"discord:{OTHER}") == 1
    assert env.sinks.sink.files == []
    assert (await decide(env, str(c["id"]), who=OWNER)).outcome == "approved"


async def test_nonowner_reject_ok_and_no_capture(env, w):
    c = await card(env)
    assert (await decide(env, str(c["id"]), "reject", OTHER)).outcome == "rejected"
    assert w.calls == [] and await state(env, c["code"]) is None


async def test_owner_without_role_and_unset_owner(env):
    c = await card(env)
    assert (await decide(env, str(c["id"]), who=333333333333333333)).outcome == "not_approver"  # no APPROVER_ROLE_ID
    env.app.config.owner_discord_user_id = None
    assert (await decide(env, str(c["id"]), who=OTHER)).outcome == "not_approver"
    assert (await decide(env, str(c["id"]), who=OWNER)).outcome == "not_approver"
    assert (await env.ap.decide(str(c["id"]), "approve", Actor("cli", "admin"))).outcome == "not_approver"


# ---- handler
async def test_success_posts_audits_and_leaves_nothing(env, w, tmp_path):
    c = await card(env)
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "done"
    (name, data, content), = env.sinks.sink.files
    assert name == f"screen-{c['code']}.png" and data == png() and "approved by the owner" in content
    (a, k), = w.calls
    assert a == ("/usr/sbin/screencapture", "-x", "-t", "png", "-D", "2", a[-1])
    assert k["env"]["PATH"] == "/usr/bin:/bin" and set(k["env"]) == {"PATH", "HOME", "TMPDIR", "LANG"} and k["start_new_session"] is True
    assert await env.pool.fetchval("SELECT actor FROM audit_log WHERE scope='tool' AND ref='screen_capture' AND action='call'") == f"discord:{OWNER}"
    assert [p for p in (tmp_path / "data" / "toolruns").iterdir()] == []
    assert env.engine.reqs == []  # describe off


@pytest.mark.parametrize("mode,rc,tok", [("ok", 1, "failed:permission_denied"), ("none", 0, "failed:permission_denied")])
async def test_capture_failures(env, w, mode, rc, tok):
    w.mode, w.rc = mode, rc
    c = await card(env)
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == tok and env.sinks.sink.files == [] and env.sinks.sink.said


async def test_not_a_png_blank_and_too_large(env, w):
    for data, tok in ((b"GIF89a" + b"x" * 40, "failed:capture"), (png(4000, 4000, 100), "failed:blank"), (png() + b"x" * (21 << 20), "failed:too_large")):
        w.data = data
        c = await card(env)
        await decide(env, str(c["id"]))
        assert await state(env, c["code"]) == tok
    assert env.sinks.sink.files == []


async def test_oversize_is_normalised(env, w, monkeypatch):
    async def norm(b, log=None): return b"jpg", "image/jpeg"
    monkeypatch.setattr(imgconv, "normalise", norm)
    w.data = png(n=9 << 20)
    c = await card(env)
    await decide(env, str(c["id"]))
    assert env.sinks.sink.files[0][:2] == (f"screen-{c['code']}.jpg", b"jpg")


async def test_timeout_kills_group_and_cleans(env, w, monkeypatch, tmp_path):
    monkeypatch.setattr(tool, "CAPTURE_S", 0.05)
    w.hang = True
    c = await card(env)
    orig = tool._exec

    def keep(*a, **k):
        async def go():
            p = await orig(*a, **k)
            w.proc = p
            return p
        return go()
    monkeypatch.setattr(tool, "_exec", keep)
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "failed:permission_denied" and len(w.killed) == 1
    assert list((tmp_path / "data" / "toolruns").iterdir()) == []


async def test_target_not_allowed_before_capture(env, w):
    c = await card(env)
    env.sinks.bad = True
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "refused:target" and w.calls == []


async def test_send_failure(env, w):
    async def boom(*a, **k): raise TargetError("x")
    env.sinks.sink.send_file = boom
    c = await card(env)
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "failed:target"


async def test_claim_windows_and_single_use(env, w):
    c = await card(env)
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "done"
    row = await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", c["code"])
    await tool.on_decision(env.svc, row)  # second run: no claim
    assert len(w.calls) == 1 and len(env.sinks.sink.files) == 1
    for col, ago in (("decided_at", "-3 minutes"), ("created_at", "-31 minutes")):
        c = await card(env)
        await env.pool.execute(f"UPDATE approvals SET status='approved', decided_by=?2, {col}=strftime('%Y-%m-%dT%H:%M:%fZ','now','{ago}'),"
                               " decided_at=COALESCE(CASE WHEN ?3='created_at' THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') END, decided_at) WHERE code=?1",
                               c["code"], f"discord:{OWNER}", col)
        if col == "decided_at":
            await env.pool.execute("UPDATE approvals SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE code=?1", c["code"])
        await tool.on_decision(env.svc, await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", c["code"]))
        assert await state(env, c["code"]) == "stale"
        assert any("expired" in s for s in env.sinks.sink.said)
    assert len(w.calls) == 1


async def test_forged_decider_refused(env, w):
    c = await card(env)
    await env.pool.execute("UPDATE approvals SET status='approved', decided_by=?2, decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE code=?1",
                           c["code"], f"discord:{OTHER}")
    await tool.on_decision(env.svc, await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", c["code"]))
    assert await state(env, c["code"]) == "refused:decider" and w.calls == []


async def test_setting_off_refuses(env, w):
    c = await card(env)
    env.st.on = False
    await decide(env, str(c["id"]))
    assert await state(env, c["code"]) == "refused:disabled" and w.calls == []


# ---- describe (Gemini only, tainted wake)
async def test_describe_wakes_tainted_gemini_only(env):
    c = await card(env, describe=True, question="q")
    await decide(env, str(c["id"]))
    assert env.google.calls == 1 and env.anthropic.calls == 0 and env.budget.rec[0][0][-1] == "vision"
    (r,) = env.engine.reqs
    assert r.start_tainted is True and r.human_user_id is None and r.trigger == "approval_decided" and "screen_text" in r.text and "a desktop" in r.text
    assert len(env.sinks.sink.files) == 1  # posted before describing


async def test_describe_unconfirmed_tier_no_fallback(env):
    env.app.config.gemini_paid_tier_confirmed = False
    c = await card(env, describe=True)
    await decide(env, str(c["id"]))
    assert env.google.calls == 0 and env.anthropic.calls == 0 and env.engine.reqs == [] and len(env.sinks.sink.files) == 1
    assert await state(env, c["code"]) == "done"


# ---- leak canary (G065-09)
async def test_no_marker_in_logs(env):
    c = await card(env, describe=True, question="MARKERQ", reason="MARKERR")
    await decide(env, str(c["id"]))
    assert "MARKER" not in repr(env.log.events) and "a desktop" not in repr(env.log.events)


# ---- registration (G065-10)
async def test_failing_register_keeps_other_builtins(tmp_path):
    from core.tools_builtin import ext
    reg = NS(register=lambda s: reg.names.append(s.name), names=[])
    class Ap:
        def register_handler(self, *a): raise RuntimeError("x")
    ctx = NS(tools=reg, settings=NS(), db=NS(), config=NS(database_path=str(tmp_path / "d" / "x.db")), log=Log(), approvals=Ap(), tools_builtin=None)
    (tmp_path / "d").mkdir()
    ext.init(ctx)
    assert ctx.tools_builtin is not None and "screen_capture" in reg.names and "calc" in reg.names


# ---- TASK-081: Founder role = owner (real decide + CLAIM SQL; G1T081-01/07)
FOUNDER = 333333333333333333


class FPolicy:
    surface, rid, calls = "discord", 7, 0

    def __init__(self): self.founders = {str(FOUNDER)}

    def founder_role_id(self): return self.rid
    async def is_approver(self, a): return a.user_id in self.founders or a.user_id == str(OTHER)

    async def is_founder(self, a):
        self.calls += 1
        return a.user_id in self.founders


def founders_only(e):
    e.app.config.owner_discord_user_id = None
    e.app.approver_policy = e.ap.policy = FPolicy()
    return e.ap.policy


async def test_founder_files_card_nonfounder_and_mismatch_refused(env):
    founders_only(env)
    await req(env, human_user_id=FOUNDER, human_actor=Actor("discord", str(FOUNDER)))
    assert await env.pool.fetchval("SELECT count(*) FROM approvals") == 1
    await refused(env, "owner_only", human_user_id=OTHER, human_actor=Actor("discord", str(OTHER)))
    await refused(env, "owner_only", human_user_id=OTHER, human_actor=Actor("discord", str(FOUNDER)))  # id mismatch
    env.app.approver_policy.rid = None
    await refused(env, "owner_not_configured")


async def test_founder_decides_nonfounder_refused(env, w):
    founders_only(env)
    r = await req(env, {"display": 2}, human_user_id=FOUNDER, human_actor=Actor("discord", str(FOUNDER)))
    row = await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", r.data["code"])
    d = await decide(env, str(row["id"]), who=OTHER)
    assert d.outcome == "not_approver" and await env.pool.fetchval(
        "SELECT count(*) FROM audit_log WHERE scope='approval' AND action='refuse' AND actor=?1", f"discord:{OTHER}") == 1
    assert (await decide(env, str(row["id"]), who=FOUNDER)).outcome == "approved"
    # G1T081-01: audit actor is the real decider, never discord:None
    assert env.sinks.sink.files and await env.pool.fetchval(
        "SELECT actor FROM audit_log WHERE scope='tool' AND ref='screen_capture' AND action='call'") == f"discord:{FOUNDER}"
    assert await env.pool.fetchval("SELECT count(*) FROM audit_log WHERE actor='discord:None'") == 0


async def test_role_lost_before_capture_refused_decider(env, w):
    pol = founders_only(env)
    r = await req(env, {"display": 2}, human_user_id=FOUNDER, human_actor=Actor("discord", str(FOUNDER)))
    row = await env.pool.fetchrow("SELECT * FROM approvals WHERE code=?1", r.data["code"])
    orig = pol.is_founder

    async def lose_after_decide(a):  # decide() sees the role; the capture-time re-check does not
        ok = await orig(a)
        pol.founders.clear()
        return ok
    pol.is_founder = lose_after_decide
    assert (await decide(env, str(row["id"]), who=FOUNDER)).outcome == "approved"
    assert await state(env, r.data["code"]) == "refused:decider" and w.calls == [] and env.sinks.sink.files == []


async def test_generic_card_never_looks_up_founder(env):
    pol = founders_only(env)

    async def noop(row): return None
    env.ap.register_handler("generic", noop)
    i = await env.ap.request(kind="generic", title="t", summary="s", access=["a"], requested_by="praw", origin="discord", human_user_id=None,
                             origin_channel_id=5, origin_thread_id=None, payload={})
    assert (await decide(env, i, who=FOUNDER)).outcome == "approved" and pol.calls == 0
