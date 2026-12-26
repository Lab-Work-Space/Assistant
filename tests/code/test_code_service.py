"""TASK-060-15/16: CodeService against real SQLite, settings and a real file:// git remote; fake gateway, backend, jobs, sinks."""
import asyncio
from pathlib import Path
import json
import os
import subprocess
import types
from dataclasses import dataclass

import pytest

from core.agent_tools.registry import Registry
from core.code import git as G, workspace as W
from core.code.service import CodeService, _secret_values, branch_name
from core.interfaces import AppContext, ToolResult
from core.jobs.kinds.code_task import acode
from core.mcp import policy as P
from core.mcp.gateway import PREFIX
from core.settings.service import SettingsService
from tests.artifacts.envhelp import PS, REG, Budget, tctx
from tests.test_mcp_gateway import ELog

TOKEN = "ghp_CANARYtoken0123456789abcdefABCDEF"
ACCESS = {"github_default_owner": "acme", "services": {"github": {"depts": ["DEV"]}}, "scopes": {"DEV": {"github_repos": ["app*"]}}}
PFX = PREFIX.format("github")
PR_URL = "https://github.com/acme/app/pull/7"


@dataclass
class FP:
    data_dir: str


class FakeBackend:
    name = "fake"

    def __init__(self, data):
        self.paths = FP(str(data))

    def available(self):
        return True


class Jobs:
    def __init__(self):
        self.q, self.cancelled = [], []

    async def enqueue(self, kind, payload, created_by, timeout_s=None):
        self.q.append((kind, payload, created_by, timeout_s))
        return "00000000-0000-4000-8000-%012d" % len(self.q)

    async def cancel(self, jid):
        self.cancelled.append(jid)
        return True


class Gw:
    def __init__(self):
        self.access = P.parse_access(ACCESS)
        self.host = types.SimpleNamespace(state=lambda s: "running")
        self.calls, self.resp = [], {}

    async def call_for(self, persona, svc, tool, args, *, run_id, repo):
        self.calls.append((persona.id, tool, args, run_id, repo))
        r = self.resp.get((tool, args.get("method")))
        r = r(args) if callable(r) else r
        if r is not None:
            return r
        if tool == "create_pull_request":
            return ToolResult(ok=True, content=f"{PFX}\n{{\"html_url\": \"{PR_URL}\"}}")
        return ToolResult(ok=True, content=f"{PFX}\n[]")


class Sinks:
    def __init__(self):
        self.msgs = []

    def for_channel(self, chan, persona, fallback=False):
        outer = self

        class S:
            async def start(self): pass
            async def write(self, t): outer.msgs.append((chan, persona.id, t))
            async def finish(self): return []
        return S()


def sh(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env={**G.ENV, "PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout


def good_worker(x):
    Path(x.src + "/new.txt").write_text("hello\n")
    os.makedirs(x.src + "/.ai", exist_ok=True)
    Path(x.src + "/.ai/summary.md").write_text("title: Add new file\ntest_command: pytest\ntest_result: passed\n\n- added new.txt\n")
    Path(x.src + "/.ai/test-output.txt").write_text("1 passed\n")
    return {"ok": True}


def writer(path, data="x\n", title="Change"):
    def w(x):
        os.makedirs(os.path.dirname(x.src + "/" + path), exist_ok=True)
        Path(x.src + "/" + path).write_text(data)
        os.makedirs(x.src + "/.ai", exist_ok=True)
        Path(x.src + "/.ai/summary.md").write_text(f"title: {title}\ntest_command: none\ntest_result: not_found\n\nbody\n")
        return {"ok": True}
    return w


@pytest.fixture
def remote(tmp_path, monkeypatch):
    bare, seed = str(tmp_path / "remote.git"), str(tmp_path / "seed")
    sh("init", "--bare", "-b", "main", bare)
    sh("init", "-b", "main", seed)
    Path(seed + "/a.txt").write_text("one\n")
    sh("add", ".", cwd=seed)
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    sh("push", bare, "main", cwd=seed)
    sh("push", bare, "main:other", cwd=seed)
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + bare)
    return bare


class E:
    async def settle(self):
        while self.svc._tasks:
            await asyncio.gather(*list(self.svc._tasks), return_exceptions=True)

    async def row(self, code="CT-DEV-0001"):
        return await self.db.fetchrow("SELECT * FROM code_tasks WHERE code=?1", code)

    async def req(self, who="tek", **a):
        a = a if "task" in a or "repo" in a else {"repo": "app", "goal": "Fix the login bug please", **a}
        r = await self.svc.request(tctx(PS[who]), a)
        await self.settle()
        return r

    async def job(self, worker=good_worker, status="succeeded"):
        kind, pl, _, _ = self.jobs.q[-1]
        assert kind == "code_task"
        res = await acode(pl, lambda m: None, worker=worker, backend=self.backend)
        await self.svc.on_job_done({"status": status, "payload": json.dumps(pl), "result": json.dumps(res)})
        await self.settle()
        return res

    async def audit(self, action):
        return await self.db.fetch("SELECT * FROM audit_log WHERE scope='code' AND action=?1 ORDER BY id", action)


@pytest.fixture
async def e(tmp_path, db, remote):
    e = E()
    e.db, e.log = db, ELog()
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("")
    cfg = types.SimpleNamespace(approval_ttl_h=24, database_path=str(tmp_path / "data" / "emp.db"), artifact_worker_model="claude-x",
                                artifact_worker_venv=str(venv), code_commit_email="bot@users.noreply.github.com")
    e.settings = SettingsService(db, cfg, e.log, REG)
    e.disabled = set()
    e.settings.is_disabled = lambda pid: pid in e.disabled
    await db.execute("INSERT INTO settings (key, value, updated_by) VALUES ('code.enabled','on','cli:x')")
    e.jobs, e.budget, e.gw, e.sinks = Jobs(), Budget(), Gw(), Sinks()
    e.backend = FakeBackend(tmp_path / "data")
    e.ctx = AppContext(config=cfg, log=e.log, db=db, personas=REG, surface="cli", approver_policy=None, tools=Registry(e.log), settings=e.settings,
                       jobs=e.jobs, budget=e.budget, mcp=e.gw, sinks=e.sinks)
    e.svc = CodeService(e.ctx, backend=e.backend, pin_check=lambda: False, environ={"MCP_GITHUB_TOKEN": TOKEN}, git_ok=True)
    e.ctx.code = e.svc
    yield e
    await e.settle()


# ---------------------------------------------------------------- happy path
async def test_new_task_to_open_with_pr(e, remote):
    r = await e.req()
    assert r.ok and r.data["code"] == "CT-DEV-0001" and "ai/ct-dev-0001-fix-the-login-bug" in r.content
    row = await e.row()
    assert row["status"] == "running" and row["default_branch"] == "main" and row["base"] == "main" and row["job_id"]
    kind, pl, by, to = e.jobs.q[0]
    assert by == "agent:tek" and to == 2400 and pl["owner"] == "acme" and pl["followup"] is False and pl["review"] is None
    assert TOKEN not in json.dumps(pl) and "token" not in " ".join(pl).lower()
    assert not os.path.lexists(W.paths("CT-DEV-0001").src + "/.git")
    await e.job()
    row = await e.row()
    assert row["status"] == "open" and row["pr_number"] == 7 and row["pr_url"] == PR_URL and row["error"] is None
    assert row["head_sha"] == row["pushed_sha"] == sh("--git-dir=" + remote, "rev-parse", row["branch"]).strip()
    tools = [c[1] for c in e.gw.calls]
    assert tools == ["list_pull_requests", "create_pull_request"]
    lp, cp = e.gw.calls
    assert lp[2] == {"head": f"acme:{row['branch']}", "state": "open"} and lp[3] == "code:CT-DEV-0001:1" and lp[4] == "app"
    assert cp[2]["title"] == "[AI] Add new file" and cp[2]["head"] == row["branch"] and cp[2]["base"] == "main" and cp[2]["draft"] is False
    assert "code-task: CT-DEV-0001" in cp[2]["body"] and "Reported by the worker" in cp[2]["body"]
    (chan, who, text), = e.sinks.msgs
    assert who == "tek" and PR_URL in text and "pytest" in text and "1 passed" in text
    (a, k), = e.budget.recs
    assert a[0] == "tek" and a[4] == "code_task" and k["ref"] == "CT-DEV-0001"
    assert [x["action"] for x in await e.db.fetch("SELECT action FROM audit_log WHERE scope='code' ORDER BY id")] == ["request", "build", "build", "push"]
    msg = sh("--git-dir=" + remote, "log", "-1", "--format=%an <%ae>%n%B", row["branch"])
    assert "Tek (AI) <bot@users.noreply.github.com>" in msg and "Code-Task: CT-DEV-0001" in msg and "Requested-By: tek" in msg
    assert not os.path.exists(sh("--git-dir=" + remote, "ls-tree", "-r", "--name-only", row["branch"]).replace("\n", "") + "x/.ai")
    assert ".ai" not in sh("--git-dir=" + remote, "ls-tree", "-r", "--name-only", row["branch"])
    cfg = Path(W.paths("CT-DEV-0001").git + "/config").read_text()
    assert TOKEN not in cfg


async def test_any_dev_persona_not_only_the_head(e):
    assert (await e.req("qin")).ok


async def test_praw_task_is_hq_and_any_repo(e):
    r = await e.req("praw", repo="whatever", goal="Do something useful here")
    assert r.ok and r.data["code"] == "CT-HQ-0001"


async def test_branch_name_rules():
    b = branch_name("CT-DEV-0001", "Fix the Login bug, now! extra words")
    assert b == "ai/ct-dev-0001-fix-the-login-bug" and G.BRANCH_RE.fullmatch(b)
    assert branch_name("CT-HQ-0012", "!!! ???") == "ai/ct-hq-0012-task"
    long = branch_name("CT-DEV-0001", " ".join(["a" * 25] * 4))
    assert len(long) <= 80 and G.BRANCH_RE.fullmatch(long)


# ---------------------------------------------------------------- refusals (3.2)
async def test_refusals(e, tmp_path):
    async def tok(who="tek", **a):
        r = await e.req(who, **a)
        assert not r.ok
        return r.error.removeprefix("code_refused:")
    assert await tok("mali") == "not_allowed"
    e.disabled.add("tek")
    assert await tok() == "not_allowed"
    e.disabled.clear()
    assert [r["new_value"] for r in await e.audit("refuse")] == ["not_allowed", "not_allowed"]
    await e.db.execute("UPDATE settings SET value='off' WHERE key='code.enabled'")
    assert await tok() == "code_disabled"
    await e.db.execute("UPDATE settings SET value='on' WHERE key='code.enabled'")
    e.svc.backend = None
    assert await tok() == "sandbox_unavailable"
    e.svc.backend = e.backend
    e.ctx.config.artifact_worker_venv = str(tmp_path / "nope")
    assert await tok() == "worker_not_configured"
    e.ctx.config.artifact_worker_venv = str(tmp_path / "venv")
    e.svc.pin_check = lambda: True
    assert await tok() == "worker_pin_mismatch"
    e.svc.pin_check = lambda: False
    for brk, restore in ((lambda: setattr(e.svc, "environ", {}), lambda: setattr(e.svc, "environ", {"MCP_GITHUB_TOKEN": TOKEN})),
                         (lambda: setattr(e.svc, "git_ok", False), lambda: setattr(e.svc, "git_ok", True)),
                         (lambda: setattr(e.ctx.config, "code_commit_email", ""), lambda: setattr(e.ctx.config, "code_commit_email", "b@x")),
                         (lambda: setattr(e.gw.host, "state", lambda s: "stopped"), lambda: setattr(e.gw.host, "state", lambda s: "running")),
                         (lambda: setattr(e.ctx, "mcp", None), lambda: setattr(e.ctx, "mcp", e.gw))):
        brk()
        assert await tok("praw", repo="app", goal="Fix the login bug please") == "not_configured"
        restore()
    assert await tok(repo="app", goal="short") == "invalid_args"
    assert await tok(repo="acme/app", goal="Fix the login bug please") == "invalid_args"
    assert await tok(task="CT-DEV-0001", repo="app") == "invalid_args"
    assert await tok(task="CT-DEV-0001", base="main") == "invalid_args"
    assert await tok(repo="app") == "invalid_args"
    assert await tok(repo="secret-repo", goal="Fix the login bug please") == "scope_denied"
    assert [r["new_value"] for r in await e.audit("refuse")][-1] == "scope_denied"
    assert (await e.req("praw", repo="secret-repo", goal="Fix the login bug please")).ok
    assert await tok(task="CT-DEV-0099") == "task_not_found"
    assert await e.db.fetchval("SELECT count(*) FROM code_tasks") == 1  # only praw's


async def test_no_daily_limit_busy_closed_and_dept_isolation(e):
    assert (await e.req()).ok and (await e.req()).ok and (await e.req()).ok  # TASK-067: no per-day count
    assert (await e.req("praw", repo="x", goal="Do something useful here")).ok
    assert (await e.req(task="CT-DEV-0001")).error == "code_refused:task_busy"  # running
    for st, want in (("shipping", "task_busy"), ("cloning", "task_busy"), ("closed", "task_closed"), ("cancelled", "task_closed")):
        await e.db.execute("UPDATE code_tasks SET status=?1 WHERE code='CT-DEV-0001'", st)
        assert (await e.req(task="CT-DEV-0001")).error == f"code_refused:{want}"
    await e.db.execute("UPDATE code_tasks SET dept='FIN' WHERE code='CT-DEV-0002'")
    assert (await e.req("tek", task="CT-DEV-0002")).error == "code_refused:not_allowed"


# ---------------------------------------------------------------- follow-up (3.4)
def human_commit(remote, tmp_path, branch, name="h.txt", reset_to=None):
    d = str(tmp_path / ("human" + name))
    sh("clone", "-q", remote, d)
    sh("checkout", "-q", branch, cwd=d)
    if reset_to:
        sh("reset", "-q", "--hard", reset_to, cwd=d)
    Path(d + "/" + name).write_text("human\n")
    sh("add", ".", cwd=d)
    sh("-c", "user.name=h", "-c", "user.email=h@h", "commit", "-qm", "human", cwd=d)
    sh("push", "-q", "-f", "origin", branch, cwd=d)


async def opened(e):
    await e.req()
    await e.job()
    return await e.row()


async def test_follow_up_recreates_src_fast_forwards_and_filters_review(e, remote, tmp_path):
    row = await opened(e)
    ws = W.paths("CT-DEV-0001")
    Path(ws.wt + "/junk").write_text("worker output")
    human_commit(remote, tmp_path, row["branch"])
    c = lambda body, a=None, t="1": {"body": body, "created_at": t, **({"author_association": a} if a else {})}
    e.gw.resp[("pull_request_read", "get_review_comments")] = ToolResult(
        ok=True, content=f"{PFX}\n" + json.dumps([c("fix x", "OWNER", "2"), c("evil", "NONE", "3"), c("no field", None, "4"), c("contrib", "CONTRIBUTOR")]))
    e.gw.resp[("pull_request_read", "get_comments")] = ToolResult(ok=True, content=f"{PFX}\n" + json.dumps({"comments": [c("member says", "MEMBER")]}))
    r = await e.req(task="CT-DEV-0001")
    assert r.ok
    row2 = await e.row()
    assert row2["error"] is None and row2["runs"] == 2 and row2["status"] == "running" and row2["goal"] == "Address the latest pull request review comments."
    pl = e.jobs.q[-1][1]
    assert pl["followup"] is True and pl["review"] == "fix x\n---\nmember says"
    assert not os.path.exists(ws.wt + "/junk") and os.path.exists(ws.wt + "/h.txt") and os.path.exists(ws.wt + "/new.txt")
    reads = [c for c in e.gw.calls if c[1] == "pull_request_read"]
    assert {c[2]["method"] for c in reads} == {"get_review_comments", "get_comments"} and all(c[2]["pullNumber"] == 7 for c in reads)
    await e.job(writer("more.txt", title="More"))
    row3 = await e.row()
    assert row3["status"] == "open" and row3["pr_number"] == 7
    assert [c[1] for c in e.gw.calls].count("create_pull_request") == 1  # the same PR is updated by the push
    assert sh("--git-dir=" + remote, "rev-parse", row3["branch"]).strip() == row3["head_sha"]
    assert "human" in sh("--git-dir=" + remote, "log", "--format=%s", row3["branch"])  # history kept, never forced


async def test_follow_up_diverged_and_branch_gone(e, remote, tmp_path):
    row = await opened(e)
    human_commit(remote, tmp_path, row["branch"], reset_to="origin/main")
    assert (await e.req(task="CT-DEV-0001")).ok
    r = await e.row()
    assert (r["status"], r["error"]) == ("failed", "branch_diverged")
    sh("--git-dir=" + remote, "branch", "-D", row["branch"])
    assert (await e.req(task="CT-DEV-0001")).ok
    r = await e.row()
    assert (r["status"], r["error"]) == ("closed", "task_closed") and not os.path.exists(W.paths("CT-DEV-0001").ws)


async def test_follow_up_of_swept_task_reclones_branch(e, remote):
    row = await opened(e)
    await e.db.execute("UPDATE code_tasks SET activity_at='2020-01-01T00:00:00.000Z' WHERE code='CT-DEV-0001'")
    await e.svc.sweep()
    assert (await e.row())["status"] == "swept" and not os.path.exists(W.paths("CT-DEV-0001").ws)
    assert (await e.req(task="CT-DEV-0001", goal="Add one more small change")).ok
    assert os.path.exists(W.paths("CT-DEV-0001").wt + "/new.txt")  # the pushed branch, not base
    await e.job(writer("again.txt"))
    assert (await e.row())["status"] == "open"


# ---------------------------------------------------------------- failures
@pytest.mark.parametrize("worker,token", [
    (writer(".github/workflows/x.yml"), "ci_change_refused"), (lambda x: {"ok": True}, "no_changes"),
    (writer("k.txt", "password=" + TOKEN), "secret_found"), (lambda x: {"ok": False, "error": "worker_timeout"}, "worker_timeout")])
async def test_post_check_failure_marks_failed_and_tells_the_thread(e, remote, worker, token):
    await e.req()
    await e.job(worker)
    row = await e.row()
    assert (row["status"], row["error"]) == ("failed", token)
    want = "CT-DEV-0001: finished, no changes needed (no pull request)" if token == "no_changes" else f"CT-DEV-0001: failed: {token}"
    assert [m[2] for m in e.sinks.msgs] == [want]
    assert not e.gw.calls and "ai/ct" not in sh("--git-dir=" + remote, "branch")
    assert len(e.budget.recs) == 1


async def test_job_status_not_succeeded(e):
    await e.req()
    kind, pl, *_ = e.jobs.q[0]
    await e.svc.on_job_done({"status": "timed_out", "payload": json.dumps(pl), "result": None})
    assert (await e.row())["error"] == "job_timed_out"


async def test_clone_failures(e, remote):
    r = await e.req(base="nope")
    assert r.ok and (await e.row())["error"] == "base_not_found" and not e.jobs.q
    sh("--git-dir=" + remote, "branch", "ai/ct-dev-0002-fix-the-login-bug", "main")
    await e.req()
    assert (await e.row("CT-DEV-0002"))["error"] == "branch_exists"


async def test_push_refused_rejected_and_pr_failed_then_retry(e, remote, monkeypatch):
    await e.req()
    kind, pl, *_ = e.jobs.q[0]
    res = await acode(pl, lambda m: None, worker=good_worker, backend=e.backend)
    await e.db.execute("UPDATE code_tasks SET default_branch=upper(branch) WHERE code='CT-DEV-0001'")
    await e.svc.on_job_done({"status": "succeeded", "payload": json.dumps(pl), "result": json.dumps(res)})
    await e.settle()
    assert (await e.row())["error"] == "push_refused" and "ai/ct" not in sh("--git-dir=" + remote, "branch")
    # a remote rejection
    await e.db.execute("UPDATE code_tasks SET status='shipping', default_branch='main' WHERE code='CT-DEV-0001'")

    async def rej(row, token):
        raise G.GitError("push_rejected")
    monkeypatch.setattr(G, "push", rej)
    await e.svc._ship("CT-DEV-0001", res)
    assert (await e.row())["error"] == "push_rejected"
    monkeypatch.undo()
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + remote)
    # PR creation refused by the gateway: branch is pushed and kept, the next follow-up retries
    e.gw.resp[("create_pull_request", None)] = ToolResult(ok=False, error="mcp_refused:not_allowed")
    await e.db.execute("UPDATE code_tasks SET status='shipping' WHERE code='CT-DEV-0001'")
    await e.svc._ship("CT-DEV-0001", res)
    row = await e.row()
    assert (row["status"], row["error"], row["pr_number"]) == ("failed", "pr_failed", None) and row["pushed_sha"] == row["head_sha"]
    assert "ai/ct" in sh("--git-dir=" + remote, "branch")
    del e.gw.resp[("create_pull_request", None)]
    assert (await e.req(task="CT-DEV-0001", goal="Retry opening the pull request")).ok
    await e.job(writer("r.txt"))
    assert (await e.row())["status"] == "open"


async def test_secret_in_unpushed_commit_blocks_push(e, remote):
    await e.req()
    kind, pl, *_ = e.jobs.q[0]
    res = await acode(pl, lambda m: None, worker=writer("c.txt", "tok-0123456789\n"), backend=e.backend)
    e.svc.environ = {"MCP_GITHUB_TOKEN": "not-in-diff", "DISCORD_BOT_TOKEN": "tok-0123456789"}  # a secret value that is in the added lines
    await e.svc.on_job_done({"status": "succeeded", "payload": json.dumps(pl), "result": json.dumps(res)})
    await e.settle()
    assert (await e.row())["error"] == "secret_found" and "ai/ct" not in sh("--git-dir=" + remote, "branch")


def test_secret_values_skip_plain_config_and_short_values():  # CT-HQ-0005: "Requested-By: praw" and "true" in code hit
    env = {"INTAKE_PERSONA": "praw", "VOICE_ENABLED": "true", "DATABASE_PATH": "/var/lib/employee/employee.db",
           "SELF_PR_TOKEN": "github_pat_0123456789", "MCP_CLICKUP_TEAM_ID": "90181234567", "DISCORD_BOT_TOKEN_PRAW": "x" * 72,
           "ANTHROPIC_API_KEY": "short"}
    assert _secret_values(env) == {"github_pat_0123456789", "90181234567", "x" * 72}


# ---------------------------------------------------------------- cancel (3.5)
async def test_cancel_in_each_allowed_state(e, remote, monkeypatch):
    assert await e.svc.cancel("CT-DEV-0009", "discord:1") == "not_found"
    await e.req()
    assert await e.svc.cancel("CT-DEV-0001", "discord:9") == "ok"  # running
    assert e.jobs.cancelled == ["00000000-0000-4000-8000-000000000001"] and not os.path.exists(W.paths("CT-DEV-0001").ws)
    r = await e.audit("cancel")
    assert r[0]["actor"] == "discord:9" and r[0]["ref"] == "CT-DEV-0001"
    assert await e.svc.cancel("CT-DEV-0001", "discord:9") == "closed"
    # a late job result only charges usage
    kind, pl, *_ = e.jobs.q[0]
    await e.svc.on_job_done({"status": "succeeded", "payload": json.dumps(pl), "result": json.dumps({"status": "committed", "head_sha": "a" * 40,
                                                                                                  "usage": {"input_tokens": 3, "output_tokens": 1, "cost_micro_usd": 4}})})
    assert (await e.row())["status"] == "cancelled" and len(e.budget.recs) == 1 and not e.gw.calls
    # open / failed / swept
    for st in ("open", "failed", "swept"):
        await e.req()
        code = f"CT-DEV-{await e.db.fetchval('SELECT count(*) FROM code_tasks'):04d}"
        await e.db.execute("UPDATE code_tasks SET status=?2 WHERE code=?1", code, st)
        assert await e.svc.cancel(code, "cli:me") == "ok" and (await e.row(code))["status"] == "cancelled"
    await e.req()
    await e.db.execute("UPDATE code_tasks SET status='shipping' WHERE code='CT-DEV-0005'")
    assert await e.svc.cancel("CT-DEV-0005", "discord:1") == "busy" and (await e.row("CT-DEV-0005"))["status"] == "shipping"


async def test_cancel_while_cloning_kills_the_task(e, monkeypatch):
    started = asyncio.Event()

    async def slow(*a, **k):
        started.set()
        await asyncio.sleep(30)
    monkeypatch.setattr(G, "ls_remote_head", slow)
    r = await e.svc.request(tctx(PS["tek"]), {"repo": "app", "goal": "Fix the login bug please"})
    await started.wait()
    assert (await e.row())["status"] == "cloning"
    assert await e.svc.cancel("CT-DEV-0001", "discord:1") == "ok"
    await e.settle()
    assert (await e.row())["status"] == "cancelled" and not e.jobs.q and not e.svc._run


# ---------------------------------------------------------------- recover and sweep
async def test_recover_states(e, remote):
    for _ in range(3):
        await e.req()
    await e.db.execute("UPDATE code_tasks SET status='cloning' WHERE code='CT-DEV-0001'")      # interrupted clone
    await e.db.execute("UPDATE code_tasks SET job_id=NULL WHERE code='CT-DEV-0003'")           # running, job missing
    await e.db.execute("INSERT INTO jobs (id, kind, payload, created_by, timeout_s, status, error) "
                       "VALUES ('00000000-0000-4000-8000-000000000002','code_task',?1,'agent:tek',60,'failed','orphaned')",
                       json.dumps(e.jobs.q[1][1]))
    await e.svc.recover()
    assert [(r["code"], r["status"], r["error"]) for r in await e.db.fetch("SELECT * FROM code_tasks ORDER BY code")] == [
        ("CT-DEV-0001", "failed", "interrupted"), ("CT-DEV-0002", "failed", "job_failed"), ("CT-DEV-0003", "failed", "interrupted")]
    assert not os.path.exists(W.paths("CT-DEV-0001").ws) and os.path.exists(W.paths("CT-DEV-0002").ws)
    assert len(e.budget.recs) == 1  # usage of the orphaned job charged once


async def test_recover_shipping_is_idempotent(e, remote, monkeypatch):
    await e.req()
    kind, pl, *_ = e.jobs.q[0]
    res = await acode(pl, lambda m: None, worker=good_worker, backend=e.backend)
    spawn = e.svc._spawn
    monkeypatch.setattr(e.svc, "_spawn", lambda coro, code=None: coro.close())  # the bot "dies" before _ship runs
    await e.svc.on_job_done({"status": "succeeded", "payload": json.dumps(pl), "result": json.dumps(res)})
    monkeypatch.setattr(e.svc, "_spawn", spawn)
    assert (await e.row())["status"] == "shipping"
    await e.svc.recover()
    await e.settle()
    row = await e.row()
    assert row["status"] == "open" and row["pr_number"] == 7
    await e.db.execute("UPDATE code_tasks SET status='shipping', pr_number=NULL, pr_url=NULL WHERE code='CT-DEV-0001'")
    e.gw.resp[("list_pull_requests", None)] = ToolResult(ok=True, content=f"{PFX}\n[{{\"html_url\": \"{PR_URL}\"}}]")
    n = len([c for c in e.gw.calls if c[1] == "create_pull_request"])
    await e.svc.recover()
    await e.settle()
    assert (await e.row())["status"] == "open" and len([c for c in e.gw.calls if c[1] == "create_pull_request"]) == n  # PR looked up first


async def test_sweep_closed_merged_and_idle(e, remote):
    await opened(e)
    ws = W.paths("CT-DEV-0001").ws
    e.gw.resp[("pull_request_read", "get")] = ToolResult(ok=False, error="mcp_error:service_error")
    await e.svc.sweep()
    assert (await e.row())["status"] == "open" and os.path.exists(ws)  # gateway down: the idle rule only
    e.gw.resp[("pull_request_read", "get")] = ToolResult(ok=True, content=f'{PFX}\n{{"state": "open", "merged": false}}')
    await e.svc.sweep()
    assert (await e.row())["status"] == "open"
    e.gw.resp[("pull_request_read", "get")] = ToolResult(ok=True, content=f'{PFX}\n{{"state": "closed", "merged": true}}')
    await e.svc.sweep()
    assert (await e.row())["status"] == "closed" and not os.path.exists(ws)
    d = await e.audit("delete")
    assert (d[0]["field"], d[0]["new_value"]) == ("workspace", "closed")
    await e.svc.sweep()  # closed rows are left alone
    await e.req()
    await e.db.execute("UPDATE code_tasks SET status='failed', activity_at='2020-01-01T00:00:00.000Z' WHERE code='CT-DEV-0002'")
    await e.svc.sweep()
    assert (await e.row("CT-DEV-0002"))["status"] == "swept" and (await e.audit("delete"))[-1]["new_value"] == "swept"


# ---------------------------------------------------------------- command API and offer
async def test_list_and_show_never_expose_goal(e):
    await e.req()
    rows = await e.svc.list_rows()
    assert rows[0]["code"] == "CT-DEV-0001" and not {"goal", "summary", "args"} & set(rows[0])
    s = await e.svc.show_row("CT-DEV-0001")
    assert s["runs"] == 1 and "goal" not in s and await e.svc.show_row("CT-DEV-0042") is None


async def test_initial_offers_to_requesters_only_when_enabled(e):
    assert [s.name for s in await e.svc.initial(PS["tek"], "x")] == ["code_task"]
    assert [s.name for s in await e.svc.initial(PS["praw"], "x")] == ["code_task"]
    assert await e.svc.initial(PS["mali"], "x") == []
    await e.db.execute("UPDATE settings SET value='off' WHERE key='code.enabled'")
    assert await e.svc.initial(PS["tek"], "x") == []
    await e.db.execute("UPDATE settings SET value='on' WHERE key='code.enabled'")
    e.svc.backend = None
    assert await e.svc.initial(PS["tek"], "x") == []
