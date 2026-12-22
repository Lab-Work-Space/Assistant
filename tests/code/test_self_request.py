"""TASK-088 T88-07: CodeService.request, target=self (spec 3.1, 3.7; G1T088-01/02/10). Repo-target tests stay in test_code_service."""
import sys

import pytest

from core.interfaces import Actor
from tests.artifacts.envhelp import PS, tctx
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)

A, C, B = "github_pat_AAAAAAAAAAAA", "github_pat_CCCCCCCCCCCC", "github_pat_BBBBBBBBBBBB"
OWNER = "111111111111111111"
GOAL = {"target": "self", "goal": "Add a self tool that lists open tasks"}


@pytest.fixture
async def s(e, remote, monkeypatch):  # noqa: F811
    sh("--git-dir=" + remote, "branch", "master", "main")  # the self base is master
    monkeypatch.setattr(sys, "platform", "linux")
    await e.db.execute("INSERT INTO settings (key, value, updated_by) VALUES ('code.self_enabled','on','cli:x')")
    e.svc.environ.update(SELF_FORK_TOKEN=A, SELF_PR_TOKEN=C, MCP_GITHUB_TOKEN=B)
    e.ctx.config.owner_discord_user_id = int(OWNER)
    e.ctx.config.self_app_slug, e.ctx.config.self_app_bot_id = "emp-self", 4242  # G1R2-09
    e.gw.host.state = lambda _s: "stopped"  # the self path does not need the gateway
    return e


def founder(who="praw", tainted=False, trigger="human_message", actor=OWNER):
    t = tctx(PS[who], tainted=tainted)
    t.trigger, t.human_actor = trigger, Actor("discord", actor) if actor else None
    return t


async def ask(s, ctx=None, args=GOAL):
    r = await s.svc.request(ctx or founder(), dict(args))
    await s.settle()
    return r


async def n(s):
    return await s.db.fetchval("SELECT count(*) FROM code_tasks")


async def test_new_self_task_row_and_audit(s):
    r = await ask(s)
    assert r.ok and r.data["code"] == "CT-HQ-0001"
    row = await s.row("CT-HQ-0001")
    assert (row["target"], row["fork_owner"], row["owner"], row["repo"], row["tainted"]) == ("self", "Labworkspace309", "Lab-Work-Space", "Assistant", 0)
    (a,) = await s.audit("request")
    assert (a["ref"], a["field"], a["old_value"], a["new_value"], a["actor"]) == ("CT-HQ-0001", "self", None, "Lab-Work-Space/Assistant", "agent:praw")


async def test_not_allowed_other_persona(s):
    r = await ask(s, founder("tek"))
    assert r.error == "code_refused:not_allowed" and await n(s) == 0 and len(await s.audit("refuse")) == 1


@pytest.mark.parametrize("key,tok", [("code.enabled", "code_disabled"), ("code.self_enabled", "self_disabled")])
async def test_switches(s, key, tok):
    await s.db.execute("UPDATE settings SET value='off' WHERE key=?1", key)
    assert (await ask(s)).error == f"code_refused:{tok}" and await n(s) == 0


async def test_darwin_not_configured(s, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert (await ask(s)).error == "code_refused:not_configured" and await n(s) == 0


@pytest.mark.parametrize("env", [
    {"SELF_FORK_TOKEN": ""}, {"SELF_PR_TOKEN": "github_pat_"}, {"SELF_PR_TOKEN": A}, {"MCP_GITHUB_TOKEN": A},
    {"SELF_FORK_TOKEN": "x" * 20}, {"SELF_PR_TOKEN": "ghp_" + "C" * 20}, {"MCP_GITHUB_TOKEN": "ghp_" + "B" * 20}])
async def test_github_pat_prefix(s, env):  # G1T088-10: prefix, min 12, all three differ
    s.svc.environ.update(env)
    assert (await ask(s)).error == "code_refused:not_configured" and await n(s) == 0


async def test_no_commit_email_not_configured(s):
    s.ctx.config.code_commit_email = ""
    assert (await ask(s)).error == "code_refused:not_configured"


@pytest.mark.parametrize("args", [{"target": "self"}, {"target": "self", "goal": "short"}, {"target": "self", "goal": "x" * 20, "repo": "app"}])
async def test_invalid_args(s, args):
    assert (await ask(s, args=args)).error == "code_refused:invalid_args"


@pytest.mark.parametrize("ctx", [founder(trigger="scheduled"), founder(actor="222222222222222222"), founder(actor=None)])
async def test_not_founder_audited(s, ctx):
    assert (await ask(s, ctx)).error == "code_refused:not_founder" and await n(s) == 0
    assert len(await s.audit("refuse")) == 1


async def test_cli_actor_refused(s):
    t = founder()
    t.human_actor = Actor("cli", "admin")
    assert (await ask(s, t)).error == "code_refused:not_founder"


async def test_tainted_run_refused(s):  # G1T088-01: new task and follow-up
    r = await ask(s, founder(tainted=True))
    assert r.error == "code_refused:tainted_run" and await n(s) == 0
    assert (await s.audit("refuse"))[0]["new_value"] == "tainted_run"
    assert (await ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='open' WHERE code='CT-HQ-0001'")
    r = await ask(s, founder(tainted=True), {"task": "CT-HQ-0001"})
    assert r.error == "code_refused:tainted_run"
    row = await s.row("CT-HQ-0001")
    assert row["status"] == "open" and row["runs"] == 1 and row["tainted"] == 0
    assert len(await s.audit("refuse")) == 2


async def test_followup_self_rules(s):
    assert (await ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='open' WHERE code='CT-HQ-0001'")
    assert (await ask(s, founder("tek"), {"task": "CT-HQ-0001"})).error == "code_refused:not_allowed"
    assert (await ask(s, founder(trigger="scheduled"), {"task": "CT-HQ-0001"})).error == "code_refused:not_founder"
    assert (await ask(s, args={"task": "CT-HQ-0001", "goal": "Address the review comments"})).ok
    assert (await s.row("CT-HQ-0001"))["runs"] == 2


async def test_limit_open_3(s):
    for _ in range(3):
        r = await ask(s)
        assert r.ok
        await s.db.execute("UPDATE code_tasks SET status='open' WHERE status='failed'")
    r = await ask(s)
    assert r.error == "code_refused:self_limit_open" and await n(s) == 3
    assert (await s.audit("refuse"))[-1]["new_value"] == "self_limit_open"
    await s.db.execute("UPDATE code_tasks SET status='closed' WHERE code='CT-HQ-0001'")
    assert (await ask(s)).ok


async def test_limit_day_10(s):
    for i in range(10):
        r = await ask(s)
        assert r.ok, i
        await s.db.execute("UPDATE code_tasks SET status='closed'")
    r = await ask(s)
    assert r.error == "code_refused:self_limit_day" and await n(s) == 10
    assert (await s.audit("refuse"))[-1]["new_value"] == "self_limit_day"
    await s.db.execute("UPDATE code_tasks SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-2 day')")
    assert (await ask(s)).ok


@pytest.mark.parametrize("repo", ["Assistant", "assistant", "ASSISTANT"])
async def test_use_target_self(e, repo):
    e.svc._access = lambda: type("A", (), {"github_default_owner": "Lab-Work-Space", "services": e.gw.access.services,
                                           "scopes": {"DEV": {"github_repos": ("*",)}}})()
    e.svc.environ["MCP_GITHUB_TOKEN"] = "ghp_" + "x" * 20
    r = await e.svc.request(tctx(PS["praw"]), {"repo": repo, "goal": "Fix the login bug please"})
    assert r.error == "code_refused:use_target_self" and await e.db.fetchval("SELECT count(*) FROM code_tasks") == 0


async def test_self_payload_flag(s):  # G1T088-03: the worker gets self_target, so it drops hosts and adds SELF_NOTE
    assert (await ask(s)).ok
    assert s.jobs.q[-1][1]["self_target"] is True


async def test_repo_payload_flag(e, remote):  # noqa: F811
    assert (await e.req()).ok
    assert e.jobs.q[0][1]["self_target"] is False
