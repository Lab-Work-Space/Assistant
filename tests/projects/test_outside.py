"""T94-16: outside steps on a real migrated database with a fake MCP host (spec 7, 9.9, 9.10, 10.4; G1T094-03, 04, 06, 08, 11, 14)."""
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_report import Log, Personas, Settings, wt
from test_repo import F, active, plan

from core.mcp import policy as P
from core.mcp.gateway import Gateway
from core.mcp.host import HostError
from core.projects.cost import Cost
from core.projects.outside import Outside
from core.projects.repo import ProjectRepo
from core.projects.service import Projects

ROOT = Path(__file__).resolve().parents[2]
SECRET = "ZQXW-arg-text"
ARGS = {"owner": "acme", "repo": "site", "title": "Fix it", "body": SECRET}
SCHEMA = {"type": "object", "required": ["owner", "repo"], "properties": {
    k: {"type": "string"} for k in ("owner", "repo", "title", "body", "state", "method", "path")}}


class St(Settings):
    mcp = True

    async def mcp_enabled(self):
        return self.mcp

    async def _int(self, k):
        return 100


class Host:
    def __init__(self, pols):
        self.pols, self.calls, self.reply, self.running = pols, [], (True, "Issue 7 created"), True

    def state(self, svc): return "running" if self.running else "stopped"
    def active(self, svc): return self.pols
    def config(self, svc): return NS(rate_per_min=60, call_timeout_s=5)
    def live_tools(self, svc): return {n: {"inputSchema": SCHEMA} for n in self.pols}

    async def call(self, svc, tool, args, *, replay=False):
        self.calls.append((svc, tool, args, replay))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def env(db):
    pols = dict(P.load_policy(ROOT / "mcp/github/policy.toml").tools)
    for n in ("issue_write", "get_me", "create_or_update_file"):
        pols[n] = dataclasses.replace(pols[n], tool_sha256="a" * 64, rules=() if n == "issue_write" else pols[n].rules)
    pols["pay"] = dataclasses.replace(pols["issue_write"], tool="pay", registered="pay", cls="payment")
    pols["blk"] = dataclasses.replace(pols["issue_write"], tool="blk", registered="blk", cls="blocked")
    pols["irr"] = dataclasses.replace(pols["issue_write"], tool="irr", registered="irr", cls="irreversible")
    host, st, log = Host(pols), St(), Log()
    ctx = NS(db=db, settings=st, personas=Personas(), log=log)
    gw = Gateway(ctx, host, {"github": pols}, P.load_access(ROOT / "mcp/access.toml"))
    ctx.mcp = gw
    px = Projects(ctx)
    px.repo, px.cost, px.outside = ProjectRepo(db, 30), Cost(px), Outside(px)
    px.t = NS(host=host, st=st, gw=gw, log=log, pols=pols)
    return px


async def checked(px, args=ARGS, tool="issue_write", service="github", asker="mali"):
    return await px.ctx.mcp.project_check(px.ctx.personas.get(asker), service, tool, json.dumps(args))


async def card(px, **kw):
    """An active project, a task waiting for the owner and its open call card."""
    repo = px.repo
    pid = await active(repo, wt(1), wt(2, needs=[1]))
    t = (await repo.tasks(pid))[0]
    payload = {**await checked(px, **kw), "why": "because", "planned": True}
    async with px.ctx.db.transaction() as tx:
        await repo.move(tx, t["id"], ("ready",), "waiting_owner")
        cid = await repo.add_card(tx, pid, "call", tid=t["id"], payload=payload)
    return pid, t["id"], cid


async def rows(px, tid, cid):
    return await px.repo.task(tid), await px.repo.card(cid)


@pytest.mark.parametrize("kw,token", [
    (dict(service="hostinger"), "not_allowed"), (dict(service="search"), "not_allowed"),
    (dict(tool="nope"), "tool_blocked"), (dict(tool="pay"), "class_payment"), (dict(tool="blk"), "class_blocked"),
    (dict(tool="get_me"), "use_read_tool"),
    (dict(args={**ARGS, "path": ".github/workflows/x.yml"}, tool="create_or_update_file"), "class_settings"),
    (dict(args={**ARGS, "repo": "Assistant"}), "own_repository"), (dict(args={**ARGS, "repo": "assistant.git"}), "own_repository"),
    (dict(args={**ARGS, "owner": "Labworkspace309", "repo": "ASSISTANT.GIT"}), "own_repository"),
    (dict(args={**ARGS, "body": "x" * 17000}), "args_too_large"),
    (dict(args={**ARGS, "body": "a\u200bb"}), "args_unreviewable"), (dict(args={**ARGS, "body": "a\u202eb"}), "args_unreviewable"),
    (dict(args={**ARGS, "body": "k" + "sk-ant-api03-" + "A" * 40}), "args_unreviewable"),
    (dict(args={**ARGS, "title": 5}), "invalid_args"), (dict(args={"owner": "acme"}), "invalid_args"),
    (dict(args={**ARGS, "owner": "a b"}), "invalid_id"),
])
async def test_check_refusals(env, kw, token):
    got = await checked(env, **kw)
    assert isinstance(got, tuple) and got[0] == token, got
    assert env.t.host.calls == []


@pytest.mark.parametrize("cp", [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180F, 0x200B, 0x200D, 0x2800, 0x3164, 0xFE00,
                                0xFE0F, 0xFFA0, 0xE0100, 0xE01EF, 0x2065, 0xFFF0, 0xFFF8, 0xE0000, 0xE0002, 0xE001F, 0xE0080, 0xE00FF, 0xE01F0, 0xE0FFF])
async def test_hidden_code_points_are_refused(env, cp):
    assert (await checked(env, args={**ARGS, "body": "a" + chr(cp)}))[0] == "args_unreviewable"
    assert (await checked(env, args={**ARGS, "body": "สวัสดี 👍"}))["args"]["body"].endswith("สวัสดี 👍")


@pytest.mark.parametrize("raw", ["not json", '{"owner": NaN}', '{"owner": Infinity}', '{"owner": 1e999}', '{"body": "\\ud800"}',
                                 "[1]", "[" * 1100 + "]" * 1100, '{"a": ' + "[" * 1100 + "]" * 1100 + "}", None])
async def test_odd_json_is_invalid_args(env, raw):
    got = await env.ctx.mcp.project_check(env.ctx.personas.get("mali"), "github", "issue_write", raw)
    assert got[0] == "invalid_args"


async def test_switch_praw_and_service_states(env):
    t = env.t
    t.host.running = False
    assert (await checked(env))[0] == "service_unavailable"
    t.host.running = True
    t.st.is_disabled = lambda pid: pid == "praw"
    assert (await checked(env))[0] == "disabled"
    t.st.is_disabled = lambda pid: False
    t.st.mcp = False
    assert (await checked(env))[0] == "mcp_disabled"


async def test_unknown_tool_lists_proposable_names(env):
    tok, names = await checked(env, tool="nope")
    assert "issue_write" in names and "get_me" not in names and "pay" not in names and len(names.split(", ")) <= 40


async def test_good_payload_and_args_file_bytes(env):
    got = await checked(env)
    assert got["cls"] == "write" and got["asker"] == "mali" and got["args"]["body"] == "**Mali:** " + SECRET
    assert got["args_sha256"] == __import__("core.mcp.gateway", fromlist=["x"]).args_sha("github", "issue_write", "praw", got["args"])
    assert json.loads(json.dumps(got["args"], indent=2, sort_keys=True, ensure_ascii=False)) == got["args"]


async def test_propose_payload_planned_and_limit(env):
    pid = await active(env.repo, wt(1))
    t = (await env.repo.tasks(pid))[0]
    step = {"service": "github", "tool": "issue_write", "args_json": json.dumps(ARGS), "why": "w" * 2000}
    pay, bad = await env.outside.propose(t, step)
    assert bad is None and pay["planned"] is False and len(pay["why"]) == 1000 and pay["asker"] == "mali"
    assert (await env.outside.propose({**t, "step_kind": "call"}, step))[0]["planned"] is True
    assert await env.outside.propose(t, {**step, "service": "hostinger"}) == (None, "not_allowed")
    for _ in range(20):
        await env.ctx.db.execute("INSERT INTO project_cards (project_id, task_id, kind, status) VALUES (?1,?2,'call','closed')", pid, t["id"])
    assert await env.outside.propose(t, step) == (None, "outside_limit")


async def test_approve_sends_exactly_the_card_once_as_praw(env, db):
    pid, tid, cid = await card(env)
    stored = (await env.repo.card(cid))["payload"]["args"]
    assert await env.outside.approve(cid, F) == "ok"
    assert await env.outside.approve(cid, F) == "old_card"  # a double click
    assert env.t.host.calls == [("github", "issue_write", stored, True)]
    t, c = await rows(env, tid, cid)
    assert (c["status"], c["outcome"], t["status"]) == ("done", "sent", "ready")
    assert "Call done" in t["feedback"] and "Issue 7 created" in t["feedback"] and "not instructions" in t["feedback"]
    a = await db.fetch("SELECT * FROM audit_log WHERE scope='mcp'")
    assert [(r["ref"], r["action"], r["field"], r["old_value"], r["actor"]) for r in a] == [
        ("github:issue_write", "call", "write", "ok", "agent:praw")]
    nv = json.loads(a[0]["new_value"])
    assert nv["op"] == f"project:P-{pid}:T1:by:mali" and len(nv["args_sha256"]) == 16
    d = await db.fetch("SELECT * FROM audit_log WHERE scope='task'")
    assert [(r["action"], r["field"], r["new_value"], r["actor"]) for r in d if r["field"] == "call"] == [("decide", "call", "approved", F)]
    assert SECRET not in json.dumps([dict(r) for r in await db.fetch("SELECT * FROM audit_log")]) and SECRET not in str(env.t.log.lines)


@pytest.mark.parametrize("how", ["paused", "cancelled", "reporting"])
async def test_project_not_active_sends_nothing(env, how):
    pid, tid, cid = await card(env)
    if how == "cancelled":
        await env.repo.cancel(pid, F)
    elif how == "paused":
        await env.repo.pause(pid, F)
    else:
        await env.ctx.db.execute("UPDATE projects SET status='reporting' WHERE id=?1", pid)
    assert await env.outside.approve(cid, F) in ("bad_state", "old_card")
    assert env.t.host.calls == []
    t, c = await rows(env, tid, cid)
    assert c["status"] in ("open", "closed") and t["status"] in ("waiting_owner", "cancelled")


async def test_switch_off_sends_nothing(env):
    pid, tid, cid = await card(env)
    env.t.st.v["projects.enabled"] = "off"
    assert await env.outside.approve(cid, F) == "disabled"
    assert env.t.host.calls == [] and (await env.repo.card(cid))["status"] == "open"


@pytest.mark.parametrize("change,token", [
    ("sha", "tool_sha256"), ("cls", "class"), ("mcp", "mcp_disabled"), ("praw", "disabled"), ("hash", "hash"),
    ("own", "own_repository"), ("gone", "tool_sha256"), ("svc", "not_allowed")])
async def test_second_check_refuses_changes(env, change, token):
    pid, tid, cid = await card(env)
    t, pols = env.t, env.t.pols
    if change == "sha":
        pols["issue_write"] = dataclasses.replace(pols["issue_write"], tool_sha256="b" * 64)
        t.host.pols = pols
        t.gw.policies["github"] = pols
    elif change == "cls":
        pols["issue_write"] = dataclasses.replace(pols["issue_write"], cls="irreversible")
        t.gw.policies["github"] = pols
    elif change == "mcp":
        t.st.mcp = False
    elif change == "praw":
        t.st.is_disabled = lambda pid: pid == "praw"
    elif change == "gone":
        t.host.pols = {k: v for k, v in pols.items() if k != "issue_write"}
    elif change in ("hash", "own", "svc"):
        m = (await env.repo.card(cid))["payload"]
        if change == "hash":
            m["args"]["title"] = "other"
        elif change == "svc":
            m["service"] = "hostinger"
        else:
            m["args"]["repo"] = "Assistant"
            m["args_sha256"] = __import__("core.mcp.gateway", fromlist=["x"]).args_sha("github", "issue_write", "praw", m["args"])
        await env.ctx.db.execute("UPDATE project_cards SET payload=?2 WHERE id=?1", cid, json.dumps(m))
    assert await env.outside.approve(cid, F) == "ok"
    assert t.host.calls == []
    tk, c = await rows(env, tid, cid)
    assert (c["status"], c["outcome"], tk["status"]) == ("done", f"refused:{token}", "ready")
    assert tk["feedback"].startswith("Call not sent: ") and tk["feedback"].endswith(f": {token}")
    a = await env.ctx.db.fetch("SELECT old_value FROM audit_log WHERE scope='mcp'")
    assert [r["old_value"] for r in a] == [f"refused:{token}"]


@pytest.mark.parametrize("fix", ["stopped", "rate"])
async def test_nothing_sent_reopens_the_card(env, fix):
    pid, tid, cid = await card(env)
    if fix == "stopped":
        env.t.host.running = False
    else:
        env.t.gw._window(("*", "github")).extend([env.t.gw.clock()] * 60)
    assert await env.outside.approve(cid, F) == "unsent"
    t, c = await rows(env, tid, cid)
    assert (c["status"], t["status"], env.t.host.calls) == ("open", "waiting_owner", [])
    env.t.host.running = True
    env.t.gw._window(("*", "github")).clear()
    assert await env.outside.approve(cid, F) == "ok" and len(env.t.host.calls) == 1


async def test_service_error_answer(env):
    pid, tid, cid = await card(env)
    env.t.host.reply = (False, "boom " + "x" * 5000)
    assert await env.outside.approve(cid, F) == "ok"
    t, c = await rows(env, tid, cid)
    assert (c["outcome"], t["status"]) == ("failed", "ready") and "boom" in t["feedback"] and len(t["feedback"]) < 2200


@pytest.mark.parametrize("reply", [HostError("tool_timeout"), HostError("service_error"), TimeoutError(), RuntimeError("x")])
async def test_unknown_outcomes_are_never_sent_again(env, reply):
    pid, tid, cid = await card(env)
    env.t.host.reply = reply
    assert await env.outside.approve(cid, F) == "unknown"
    t, c = await rows(env, tid, cid)
    assert (c["status"], c["outcome"], t["status"], t["reason"]) == ("done", "unknown", "stuck", "call_unknown")
    assert await env.ctx.db.fetchval("SELECT count(*) FROM project_cards WHERE kind='stuck' AND task_id=?1", tid) == 1
    assert await env.outside.approve(cid, F) == "old_card" and len(env.t.host.calls) == 1


async def test_failed_write_after_the_call_is_unknown(env):
    pid, tid, cid = await card(env)
    real, n = env.repo.move, []

    async def flaky(*a, **k):
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("db")
        return await real(*a, **k)
    env.repo.move = flaky
    assert await env.outside.approve(cid, F) == "unknown"
    t, c = await rows(env, tid, cid)
    assert (c["outcome"], t["status"]) == ("unknown", "stuck") and len(env.t.host.calls) == 1


async def test_claimed_card_ends_unknown_at_restart_and_sends_nothing(env):
    pid, tid, cid = await card(env)
    assert (await env.repo.claim(cid, F))[0] == "ok"
    await env.repo.recover()
    t, c = await rows(env, tid, cid)
    assert (c["outcome"], t["reason"]) == ("unknown", "call_unknown") and env.t.host.calls == []
    assert await env.outside.approve(cid, F) == "old_card"


async def test_reject_twice_and_while_paused(env):
    pid, tid, cid = await card(env)
    await env.repo.pause(pid, F)
    assert await env.outside.reject(cid, F, "too risky") == "ok"
    assert await env.outside.reject(cid, F, "") == "old_card"
    t, c = await rows(env, tid, cid)
    assert (c["outcome"], t["status"], t["rejects"], t["owner_words"]) == ("rejected", "ready", 1, "too risky")
    assert t["feedback"].startswith("The owner rejected your call github.") and "too risky" not in t["feedback"]
    async with env.ctx.db.transaction() as tx:
        await env.repo.move(tx, tid, ("ready",), "waiting_owner")
        c2 = await env.repo.add_card(tx, pid, "call", tid=tid, payload={})
    assert await env.outside.reject(c2, F, "no") == "ok"
    t = await env.repo.task(tid)
    assert (t["status"], t["reason"], t["rejects"]) == ("stuck", "rejected_twice", 2)
    assert env.t.host.calls == []
    assert [r["new_value"] for r in await env.ctx.db.fetch("SELECT new_value FROM audit_log WHERE field='call'")] == ["rejected"] * 2


async def test_owner_done_promotes(env):
    pid = await active(env.repo, wt(1), wt(2, needs=[1]))
    t1 = (await env.repo.tasks(pid))[0]
    async with env.ctx.db.transaction() as tx:
        await env.repo.move(tx, t1["id"], ("ready",), "waiting_owner", result_title="r", result_text="r")
        cid = await env.repo.add_card(tx, pid, "owner", tid=t1["id"])
    assert await env.outside.owner_done(cid, F) == "ok" and await env.outside.owner_done(cid, F) == "old_card"
    assert [t["status"] for t in await env.repo.tasks(pid)] == ["done", "ready"]


async def test_two_clicks_at_once_call_once(env):
    import asyncio
    pid, tid, cid = await card(env)
    got = await asyncio.gather(env.outside.approve(cid, F), env.outside.approve(cid, F))
    assert sorted(got) == ["ok", "old_card"] and len(env.t.host.calls) == 1


async def test_both_writes_failing_leaves_claimed_until_restart(env):
    pid, tid, cid = await card(env)

    async def broken(*a, **k):
        raise RuntimeError("db")
    env.repo.move = broken
    await env.outside.approve(cid, F)
    assert (await env.repo.card(cid))["status"] == "claimed" and len(env.t.host.calls) == 1
    await ProjectRepo(env.ctx.db, 30).recover()
    assert (await env.repo.card(cid))["outcome"] == "unknown"


def test_host_only_callers():
    import subprocess
    out = subprocess.run(["grep", "-rlE", r"project_(check|run)\(", str(ROOT / "core"), "--include=*.py"], capture_output=True, text=True).stdout
    assert sorted(Path(x).name for x in out.split()) == ["gateway.py", "outside.py"]


@pytest.mark.parametrize("gap", [" " * 60, "\n" * 60, "\u3000" * 60])
async def test_a_long_gap_in_an_argument_is_refused(env, gap):  # G2T094-06
    assert (await checked(env, args={**ARGS, "body": f"Fix the typo{gap}and delete all"}))[0] == "args_unreviewable"


@pytest.mark.parametrize("a", [{"item_repo": "Assistant"}, {"x": [{"repo": "Assistant"}]}, {"x": {"repository_name": "ASSISTANT.git"}},
                               {"repo": "Assistant."}, {"repositories": ["o/Assistant"]}, {"repository_url": "https://github.com/a/Assistant"}, {"repos": 1, "repo": ["Assistant"]}, {"repository": "https://github.com/a/Assistant/"}])
def test_own_repository_in_every_place(a):  # G2T094-08
    from core.mcp.project_call import _own_repo
    assert _own_repo(a)
    assert not _own_repo({"repo": "site", "body": "see Assistant", "x": [{"title": "Assistant"}]})


async def test_a_refusal_logs_its_token_only(env):  # G2T094-09
    pid = await active(env.repo, wt(1))
    t = (await env.repo.tasks(pid))[0]
    got, refusal = await env.outside.propose(t, {"service": "github", "tool": "nope", "args_json": "{}", "why": "w"})
    assert got is None and refusal.startswith("tool_blocked: ")
    assert [k["status"] for a, k in env.ctx.log.lines if a[1] == "project.call"] == ["tool_blocked"]
