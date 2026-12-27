"""T94-25: the autonomous-projects feature end to end. Real: Projects (core.projects.ext.init), database, tool registry and handlers,
DiscordSurface, button Router and handler, /project command functions, MCP Gateway (second check and call), settings.
Faked: the model engine (a script that calls the real tools), the MCP host, CodeService (job and GitHub), the clock, Discord channels.
Everything runs under the real Runner loop (TICK_S and GAP_S made small); waiting is by `until`, never by a fixed sleep."""
import asyncio
import dataclasses
import itertools
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import discord
import pytest
from test_outside import SCHEMA, Host
from test_report import mk_plan, wt

from core.agent_tools.registry import Registry
from core.approvals.service import is_owner  # noqa: F401
from core.discord import project_cards as PC, project_commands as PCm
from core.discord.buttons import Router, make_custom_id
from core.interfaces import AgentResult, AppContext, ToolCall, ToolContext, ToolResult, ToolSpec, Usage
from core.mcp import policy as MP
from core.mcp.gateway import Gateway
from core.projects import ext
from core.projects import runner as R
from core.settings.service import SettingsService

ROOT = Path(__file__).resolve().parents[2]
ME, ROLE, GUILD, PARENT = 900, 777, 1, 5000
FOUNDER, OTHER = 444444444444444401, 444444444444444402
SECRET = "ZQXW-secret-marker"  # must never reach a log line
ARGS = {"owner": "acme", "repo": "site", "title": "Fix it", "body": f"{SECRET}-arg"}
_ids = itertools.count(6000)
_W = []


async def until(cond, timeout=15.0, what="condition"):
    end = asyncio.get_running_loop().time() + timeout
    while True:
        v = cond()
        if asyncio.iscoroutine(v):
            v = await v
        if v:
            return v
        if asyncio.get_running_loop().time() > end:
            rows = _W[0].calls[-4:] + [(m, lv, f) for _, m, lv, f in (_W[0].log_rows if _W else []) if m.startswith("project") or lv != "INFO"][-12:]
            raise AssertionError(f"timeout: {what}\n" + "\n".join(map(str, rows)))
        await asyncio.sleep(0.02)


# ---- fake Discord ---------------------------------------------------------------------------------------------
class Msg:
    def __init__(self, ch, kw):
        self.id, self.ch, self.kw = next(_ids), ch, kw
        self.view, self.edits, self.file = kw.get("view"), [], None
        f = kw.get("file")
        if f is not None:
            self.file = (f.filename, f.fp.getvalue())

    @property
    def text(self):
        e = [self.kw.get("content") or ""] + [(x.title or "") + "\n" + (x.description or "") for x in
                                             [*self.kw.get("embeds", []), *([self.kw["embed"]] if "embed" in self.kw else [])]]
        return "\n".join(e) + "".join(str(x) for x in self.edits)

    def actions(self):
        return [b.custom_id.split(":")[2] for b in self.view.children] if self.view else []


class Chan:
    def __init__(self, world, parent=None):
        self.id, self.world, self.parent, self.sent = next(_ids), world, parent, []
        world.chans[self.id] = self

    async def send(self, **kw):
        m = Msg(self, kw)
        self.sent.append(m)
        self.world.msgs[m.id] = m
        return NS(id=m.id)

    def get_partial_message(self, mid):
        async def edit(**kw):
            m = self.world.msgs[mid]
            m.edits.append(kw.get("content") or "")
            if "embed" in kw:
                m.kw["embed"] = kw["embed"]
            if "view" in kw:
                m.view = kw["view"]
        return NS(edit=edit)

    async def create_thread(self, name, type=None):
        return Chan(self.world, self)


class Loop:
    global_rule = None

    async def pressure(self):
        return False


# ---- the world: everything that outlives one process ----------------------------------------------------------
class World:
    def __init__(self, db, tmp):
        self.db, self.chans, self.msgs, self.offset = db, {}, {}, 0.0
        self.parent = Chan(self)
        self.parent.id = PARENT
        self.chans[PARENT] = self.parent
        pols = dict(MP.load_policy(ROOT / "mcp/github/policy.toml").tools)
        pols["issue_write"] = dataclasses.replace(pols["issue_write"], tool_sha256="a" * 64, rules=())
        self.host, self.pols = Host(pols), pols
        self.code, self.stacks = Code(self), []
        self.ceiling, self.loop, self.disabled, self.founders = False, Loop(), set(), {FOUNDER}
        self.hooks, self.plan, self.cost, self.log_rows = {}, None, {}, []
        self.active, self.max_active, self.trace, self.calls, self.reqs = 0, 0, [], [], []
        self.persona_rows = [NS(id=i, name=i.title(), role="role", dept="HQ", tools=("*",), deny=()) for i in ("praw", "mali", "ton", "dev")]

    def now(self):
        return datetime.now(timezone.utc) + timedelta(seconds=self.offset)

    def meeting(self, topic="Launch the new site"):
        ch = Chan(self, self.parent)
        return {"id": uuid.uuid4().hex, "kind": "brainstorm", "guild_id": GUILD, "parent_channel_id": PARENT, "thread_id": ch.id,
                "owner_agent": "praw", "topic": topic, "closed_at": "2026-12-24T10:00:00.000Z", "status": "closed"}

    async def boot(self) -> "Stack":
        s = Stack(self)
        self.stacks.append(s)
        await s.up()
        return s

    async def kill(self, s: "Stack"):
        """A process death: the loop and every run stop where they are; nothing is settled."""
        px = s.ctx.projects
        tasks = [t for _, t in px.runner.flight.values()] + ([px.runner._task] if px.runner._task else [])
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        for s in self.stacks:
            await self.kill(s)


class Log:
    def __init__(self, w):
        self.w = w

    def write_log(self, system, message, level="INFO", **f):
        self.w.log_rows.append((system, message, level, f))

    def events(self, name):
        return [f for _, m, _, f in self.w.log_rows if m == name]


class Code:
    """CodeService job and GitHub. start_project does what the real one does to the project task (T94-17 covers the real one)."""
    def __init__(self, w):
        self.w, self.starts, self.cancels, self.refuse, self.pr, self.n = w, [], [], None, {}, itertools.count(1)

    async def start_project(self, gctx, args, project):
        self.starts.append((args, project.task_id, project.follow))
        if self.refuse:
            return ToolResult(ok=False, error=f"code_refused:{self.refuse}")
        db = self.w.db
        code = args.get("task")
        if not code:
            code = f"CT-HQ-{next(self.n):04d}"
            await db.execute("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id,status)"
                             " VALUES (?1,'HQ','praw','praw','acme','site','main',?2,?3,'discord',2,'running')", code, f"ai/ct-{code[3:]}", args["goal"])
            await db.execute("INSERT INTO project_runs (ref, project_id, task_id, kind, status, finished_at) VALUES (?1,"
                             "(SELECT project_id FROM project_tasks WHERE id=?2),?2,'code','ok',strftime('%Y-%m-%dT%H:%M:%fZ','now'))", code, project.task_id)
        else:
            await db.execute("UPDATE code_tasks SET status='running', error=NULL WHERE code=?1", code)
        await db.execute("UPDATE project_tasks SET status='running', code=?2, reason=NULL, ci_followups=ci_followups+?3 WHERE id=?1",
                         project.task_id, code, int(project.follow))
        return ToolResult(ok=True, data={"code": code})

    async def job(self, code, status, error=None, pr=None):
        """The job ends: `open` with a pull request, or failed / cancelled."""
        await self.w.db.execute("UPDATE code_tasks SET status=?2, error=?3, pr_number=?4, pr_url=?5 WHERE code=?1", code, status, error,
                                pr, f"https://github.com/acme/site/pull/{pr}" if pr else None)

    async def pr_state(self, code, checks=True):
        st = self.pr.get(code) or self.pr.get("*")
        return dict(st) if st else None

    async def cancel(self, code, actor):
        self.cancels.append(code)
        await self.w.db.execute("UPDATE code_tasks SET status='cancelled' WHERE code=?1", code)
        return "ok"


class Engine:
    """The model: a script that calls the real tools through the real registry. Costs are written as the real engine writes them."""
    def __init__(self, s):
        self.s = s

    async def run(self, req):
        w, ctx = self.s.w, self.s.ctx
        run = await ctx.db.fetchrow("SELECT * FROM project_runs WHERE ref=?1", req.run_id)
        t = await ctx.db.fetchrow("SELECT * FROM project_tasks WHERE id=?1", run["task_id"]) if run and run["task_id"] else None
        kind = "round" if run["kind"] == "round" else run["kind"]
        persona = ctx.personas.get(req.agent_id)

        async def call(name, args):
            allowed = ctx.tools.for_agent(persona, req.tools_override)
            tctx = ToolContext(agent=persona, run_id=req.run_id, guild_id=req.guild_id, channel_id=req.channel_id, thread_id=req.thread_id,
                               trigger=req.trigger, human_user_id=None, sink=req.sink, origin="discord", tainted=True)
            r = await ctx.tools.invoke(tctx, ToolCall("c1", name, args), allowed)
            w.calls.append((name, r.ok, r.error))
            return r
        x = NS(req=req, run=run, t=t, call=call, w=w, kind=kind, ctx=ctx)
        key = (kind, t["num"] if t else None)
        w.reqs.append(req)
        w.active += 1
        w.max_active = max(w.max_active, w.active)
        w.trace.append((key, "start", t["project_id"] if t else run["project_id"]))
        try:
            res = None
            hook = w.hooks.get(key) or w.hooks.get(kind)
            if hook:
                res = await hook(x)
            if res is None:
                res = await self.default(x)
        finally:
            w.active -= 1
            w.trace.append((key, "end", t["project_id"] if t else run["project_id"]))
        err, text = res if isinstance(res, tuple) else (None, "")
        await ctx.db.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, cost_micro_usd, ref) VALUES"
                             " (?1, date('now'), 'x', 'm', 'chat', ?2, ?3)", req.agent_id, w.cost.get(kind, 1000), f"{req.run_id}:1")
        return AgentResult(err is None, text, [], Usage(), [], req.run_id, err)

    async def default(self, x):
        if x.kind == "report":
            plan = self.s.w.plan(x) if callable(self.s.w.plan) else self.s.w.plan
            if asyncio.iscoroutine(plan):
                plan = await plan
            r = await x.call("project_plan", {k: v for k, v in plan.items() if k != "carried"})
            return (None, "") if r.ok else (None, r.error)
        if x.kind == "closing":
            return None, "All the planned work is finished."
        if x.kind == "round":
            await x.call("project_step", {"action": "done", "title": f"Result {x.t['num']}", "result": f"Result text of T{x.t['num']}"})
            return None, ""
        await x.call("project_step", {"action": "accept"})
        return None, ""


class Stack:
    """One process: ctx, app, Projects (real, from ext.init), router, surface (made by the real recover)."""
    def __init__(self, w: World):
        self.w, db = w, w.db
        self.log = Log(w)
        cfg = NS(tasks_retention_days=30, agent_max_concurrency=4, agent_max_tool_rounds=8, prompts_dir="prompts", discord_guild_id=GUILD, owner_discord_user_id=None)
        pol = NS(surface="discord", is_founder=self._is_founder)
        ctx = AppContext(config=cfg, log=self.log, db=db, personas=NS(get=self._persona, all=lambda: w.persona_rows), surface="discord",
                         approver_policy=pol)
        self.ctx = ctx
        ctx.settings = SettingsService(db, cfg, self.log)
        ctx.settings.is_disabled = lambda pid: pid in w.disabled
        ctx.tools, ctx.engine = Registry(self.log), Engine(self)
        ctx.threads = NS(history=self._history)
        ctx.jobs = NS(add_sweep=lambda f: None)
        self.recover_orig = self._noop
        ctx.approvals = NS(recover=self._noop)
        ctx.budget = NS(over_ceiling=self._ceiling)
        ctx.loopguard, ctx.code, ctx.tools_builtin = w.loop, w.code, None
        self.router = Router(self.log, db, intake_user_id=lambda: ME)
        self.app = NS(ctx=ctx, cfg=cfg, log=self.log, router=self.router, listen=lambda name, fn: None, intake=NS(
            get_channel=lambda i: w.chans.get(int(i)), fetch_channel=self._fetch, user=NS(id=ME), add_application_command=lambda g: None),
            gate=NS(channel_ok=lambda c: True, approver_role_id=ROLE))
        ctx.sinks = NS(app=self.app, null=lambda: "null")
        ctx.mcp = Gateway(ctx, w.host, {"github": w.pols}, MP.load_access(ROOT / "mcp/access.toml"))
        ctx.tools.register(ToolSpec("reminder_create", "writer", {"type": "object", "additionalProperties": False}, self._writer, timeout_s=5))
        self.writes = []

    async def _writer(self, tctx, a):
        self.writes.append(a)
        return ToolResult(ok=True, content="done")

    async def _noop(self):
        return None

    async def _fetch(self, i):
        return self.w.chans.get(int(i))

    async def _ceiling(self):
        return self.w.ceiling

    async def _history(self, tid, n):
        return []

    def _persona(self, i):
        return next((p for p in self.w.persona_rows if p.id == i), None)

    async def _is_founder(self, actor):
        return int(actor.user_id) in self.w.founders

    async def up(self):
        ext.init(self.ctx)
        px = self.ctx.projects
        assert px is not None, self.log.w.log_rows[-3:]
        px.runner.clock = px.codewatch.clock = self.w.now
        await self.ctx.approvals.recover()  # the real wrapped recover: orphans, orig, runner.start, button handler

    @property
    def px(self):
        return self.ctx.projects


@pytest.fixture
async def w(db, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "TICK_S", 0.05)
    monkeypatch.setattr(R, "GAP_S", 0.05)
    world = World(db, tmp_path)
    _W[:] = [world]
    world.plan = lambda x: mk_plan(wt(1))
    yield world
    await world.close()


async def on(w):
    await w.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('projects.enabled','on','cli:test')")


async def off(w):
    await w.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('projects.enabled','off','cli:test')")


# ---- helpers: the owner's hands -------------------------------------------------------------------------------
def interaction(cid, mid, uid, kind=discord.InteractionType.component, channel=None):
    out = []

    async def rec(tag, *a, **k):
        out.append((tag, a, k))
    return NS(type=kind, data={"custom_id": cid}, out=out, guild_id=GUILD, channel=channel, channel_id=getattr(channel, "id", PARENT),
              user=NS(id=uid, bot=False, display_name="x"), client=NS(user=NS(id=ME)), message=NS(id=mid, author=NS(id=ME)),
              response=NS(send_message=lambda *a, **k: rec("resp", *a, **k), defer=lambda *a, **k: rec("defer", *a, **k),
                          send_modal=lambda m: rec("modal", m)),
              followup=NS(send=lambda *a, **k: rec("say", *a, **k)))


def said(i):
    return [o[1][0] for o in i.out if o[0] in ("say", "resp") and o[1]]


async def card(s, pid, kind, status="open"):
    return await s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind=?2 AND status=?3 AND message_id IS NOT NULL ORDER BY created_at DESC, rowid DESC",
                                   pid, kind, status)


async def press(s, c, action, *vals, uid=FOUNDER, force=False, stack=None):
    """Click a button of a posted card the way Discord would: through the real Router; a form is opened and submitted."""
    c = await s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE id=?1", c["id"])
    msg = s.w.msgs[c["message_id"]]
    if not force:
        assert action in msg.actions(), f"{c['kind']} card has no {action} button, only {msg.actions()}"
    ch = msg.ch
    i = interaction(make_custom_id("proj", action, c["id"]), msg.id, uid, channel=ch)
    await s.router.dispatch(i)
    out = said(i)
    modal = next((o[1][0] for o in i.out if o[0] == "modal"), None)
    if modal is not None:
        for ch_, v in zip([b for _, b in modal.boxes] if hasattr(modal, "boxes") else modal.children, vals):
            ch_.value = v
        sub = interaction(make_custom_id("proj", action, c["id"]), msg.id, uid, kind=discord.InteractionType.modal_submit, channel=ch)
        await modal.callback(sub)
        out = said(sub)
    return out


async def command(s, fn, pid, *a, uid=FOUNDER):
    i = interaction("x", 1, uid, kind=discord.InteractionType.application_command, channel=s.w.parent)
    await fn(s.app, i, pid, *a)
    return said(i)


async def tasks(s, pid):
    return {t["num"]: t["status"] for t in await s.px.repo.tasks(pid)}


async def pstatus(s, pid):
    return (await s.px.repo.get(pid))["status"]


async def start_meeting(w, s, topic="Launch the new site"):
    """A brainstorm ends normally: the real hook of the brainstorm service."""
    from core.tasks.brainstorm import Orchestrator
    row = w.meeting(topic)
    bs = Orchestrator.__new__(Orchestrator)
    bs.ctx, bs._by_human = s.ctx, set()

    async def get(_):
        return row
    bs.repo = NS(get=get)
    await bs._project_hook(row["id"], True)
    return row, await s.px.repo.live_by_thread(row["thread_id"])


async def approve_card(s, pid, n=None):
    c = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                              " AND message_id IS NOT NULL", pid), what="approve card posted")
    return c


async def approved(w, s, topic="Launch the new site"):
    row, p = await start_meeting(w, s, topic)
    c = await approve_card(s, p["id"])
    assert (await press(s, c, "approve"))[0].startswith("Done.")
    return p["id"]


def settled_logs(w):
    return "\n".join(f"{m} {f}" for _, m, _, f in w.log_rows)


# =============================================================================================================
# (1) a brainstorm ends: report, one card, nothing starts before a Founder approves
# =============================================================================================================
async def test_1_report_card_and_nothing_runs_before_approval(w):
    await on(w)
    s = await w.boot()
    snap = lambda: s.ctx.db.fetch("SELECT * FROM project_tasks")  # noqa: E731
    row, p = await start_meeting(w, s, f"Launch {SECRET} site")
    assert p["status"] == "reporting"
    c = await approve_card(s, p["id"])
    msg = w.msgs[c["message_id"]]
    name, data = msg.file
    md = data.decode()
    heads = [ln for ln in md.splitlines() if ln.startswith("## ")]
    assert name == f"P-{p['id']}-v1.md" and [h.split(".")[0] for h in heads] == [f"## {i}" for i in range(1, 11)], heads
    assert await pstatus(s, p["id"]) == "awaiting_approval"
    assert await snap() == [] and w.max_active <= 1  # only the report run so far
    assert [x for x in w.trace if x[0][0] != "report"] == []
    assert msg.actions() == ["approve", "changes", "cancel"]
    assert len(await s.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve'", p["id"])) == 1
    # a non-Founder click changes nothing, in any table
    before = [await s.ctx.db.fetch(f"SELECT * FROM {t}") for t in ("projects", "project_versions", "project_tasks", "project_cards", "project_runs")]
    out = await press(s, c, "approve", uid=OTHER)
    assert "Only founders" in out[0]
    for who in (OTHER,):
        for act in ("changes", "cancel"):
            await press(s, c, act, "x", uid=who)
    after = [await s.ctx.db.fetch(f"SELECT * FROM {t}") for t in ("projects", "project_versions", "project_tasks", "project_cards", "project_runs")]
    assert before == after
    await asyncio.sleep(0.4)  # the loop is running: still nothing starts
    assert await snap() == [] and await pstatus(s, p["id"]) == "awaiting_approval"
    # the Founder approves; a double click is an old card
    assert (await press(s, c, "approve"))[0].startswith("Done.")
    assert "old" in (await press(s, c, "approve", force=True))[0]
    await until(lambda: tasks(s, p["id"]), what="tasks")
    assert SECRET not in settled_logs(w)


async def test_1b_brainstorm_that_ended_early_gets_a_report_card_not_a_plan(w):
    await on(w)
    s = await w.boot()
    from core.tasks.brainstorm import Orchestrator
    row = w.meeting()
    bs = Orchestrator.__new__(Orchestrator)
    bs.ctx, bs._by_human = s.ctx, set()
    bs.repo = NS(get=lambda _: asyncio.sleep(0, row))
    await bs._project_hook(row["id"], False)
    p = await s.px.repo.live_by_thread(row["thread_id"])
    assert p["status"] == "report_failed"
    c = await until(lambda: card(s, p["id"], "report") if False else s.ctx.db.fetchrow(
        "SELECT * FROM project_cards WHERE project_id=?1 AND kind='report' AND message_id IS NOT NULL", p["id"]), what="report card")
    assert w.msgs[c["message_id"]].actions() == ["make", "cancel"]
    assert w.max_active == 0  # no model run for a meeting that ended early


# =============================================================================================================
# (2) after approval: a mixed plan runs until the project is finished
# =============================================================================================================
def mixed_plan(secret=SECRET):
    return mk_plan(
        wt(1, title=f"Research {secret}"), wt(2), wt(3, needs=[1, 2], outside={"kind": "call", "what": "Open an issue for the site"}),
        wt(4, needs=[1], outside={"kind": "owner", "what": "Sign the contract on paper"}), wt(5),
        wt(6, "code", repo="site"), wt(7, needs=[3, 4, 5, 6]))


def overlap_hook(w):
    seen = {1: asyncio.Event(), 2: asyncio.Event()}
    w.overlap = False

    async def hook(x):
        n = x.t["num"]
        if x.t["rounds"] == 0:
            seen[n].set()
            try:
                await asyncio.wait_for(seen[3 - n].wait(), 5)
                w.overlap = True
            except asyncio.TimeoutError:
                pass
        return None
    w.hooks[("round", 1)] = w.hooks[("round", 2)] = hook


async def test_2_mixed_plan_runs_to_the_closing_document(w):
    await on(w)
    w.plan = lambda x: mixed_plan()
    overlap_hook(w)

    async def t3(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "propose", "service": "github", "tool": "issue_write",
                                          "args_json": json.dumps(ARGS), "why": f"track the work {SECRET}"})
            return None, ""

    async def t5(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "need_owner", "question": f"Which colour {SECRET}?"})
            return None, ""
    w.hooks[("round", 3)], w.hooks[("round", 5)] = t3, t5
    s = await w.boot()
    pid = await approved(w, s, f"Launch {SECRET} site")
    # the question, the call card and the owner step each wait for a person while everything else goes on
    q = await until(lambda: card(s, pid, "question"), what="question card")
    assert (await press(s, q, "answer", f"blue {SECRET}"))[0].startswith("Done.")
    call = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='call' AND status='open'"
                                                  " AND message_id IS NOT NULL", pid), what="call card")
    assert w.msgs[call["message_id"]].file[0] == "args.json" and w.host.calls == []
    assert (await press(s, call, "approve"))[0].startswith("Done.")
    assert [c[:2] for c in w.host.calls] == [("github", "issue_write")]
    code = await until(lambda: w.code.starts, what="code task started")
    await w.code.job("CT-HQ-0001", "open", pr=7)
    await until(lambda: _eq(tasks(s, pid), 6, "waiting_owner"), what="T6 waits for the merge")
    w.code.pr["CT-HQ-0001"] = {"merged": True, "closed": True, "red": False}
    w.offset += 700
    await until(lambda: _eq(tasks(s, pid), 6, "done"), what="T6 merged")
    await until(lambda: _all(tasks(s, pid), {1: "done", 2: "done", 3: "done", 5: "done", 4: "waiting_owner", 7: "waiting"}), what="all but T4")
    assert w.overlap and w.max_active >= 2
    assert await pstatus(s, pid) == "active"  # held only by the owner step
    owner = await card(s, pid, "owner")
    assert (await press(s, owner, "done"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished")
    p = await s.px.repo.get(pid)
    posted = [m for m in w.msgs.values() if m.file and m.file[0] == f"P-{pid} result.md"]
    assert posted and b"## " in posted[0].file[1] and p["result_link"] is None
    assert len(w.host.calls) == 1 and len(w.code.starts) == 1
    assert SECRET not in settled_logs(w)
    assert [t["status"] for t in await s.px.repo.tasks(pid)] == ["done"] * 7
    assert code


async def _ps(s, pid, st):
    return await pstatus(s, pid) == st


async def _eq(coro, n, st):
    return (await coro).get(n) == st


async def _in(coro, n, sts):
    return (await coro).get(n) in sts


async def _all(coro, want):
    got = await coro
    return all(got.get(k) == v for k, v in want.items())


# =============================================================================================================
# (3) two projects at once, the third waits in line and starts by itself
# =============================================================================================================
def status_texts(w, s, pid, thread):
    return [m.text for m in w.chans[thread].sent if m.text.startswith(f"\nP-{pid}") or f"P-{pid}\n" in m.text]


async def test_3_two_projects_run_and_the_third_waits_in_line(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1), wt(2), wt(3))
    s = await w.boot()
    gate, hold = asyncio.Event(), {"on": False}

    async def slow(x):
        if hold["on"]:
            await gate.wait()
    w.hooks["round"] = slow
    rows, cards = [], []
    for i in range(3):  # three reports and cards, nothing approved yet
        row, p = await start_meeting(w, s, f"Project number {i}")
        rows.append((row, p["id"]))
        cards.append(await approve_card(s, p["id"]))
    await off(w)  # approving does not need the switch; nothing may start while it is off
    for c in cards:
        assert (await press(s, c, "approve"))[0].startswith("Done.")
    await asyncio.sleep(0.3)
    assert w.max_active == 1 and [x for x in w.trace if x[0][0] == "round"] == []
    hold["on"] = True
    await on(w)
    await until(lambda: len(s.px.runner.flight) >= 3, what="three rounds in flight")
    await asyncio.sleep(0.4)
    running = {pid for (_, pid) in {(k, v[0]) for k, v in s.px.runner.flight.items()}}
    p1, p2, p3 = (pid for _, pid in rows)
    assert running == {p1, p2} and len(s.px.runner.flight) <= 3
    # the third says why it waits
    await until(lambda: _in_line(w, rows[2]), what="in-line text for the third project")
    gate.set()
    for _, pid in rows:
        await until(lambda pid=pid: _ps(s, pid, "finished"), what=f"P-{pid} finished")
    assert w.max_active <= 3
    assert [await tasks(s, pid) for _, pid in rows] == [{1: "done", 2: "done", 3: "done"}] * 3


async def _in_line(w, row):
    return any("In line behind other projects" in m.text for m in w.chans[row[0]["thread_id"]].sent)


# =============================================================================================================
# (4) restart in every state: a fresh Projects on the same database; nothing lost, nothing sent twice
# =============================================================================================================
async def hang(x):
    await asyncio.Event().wait()


async def restart(w, s):
    await w.kill(s)
    w.hooks.clear()
    return await w.boot()


def starts(w, key):
    return [x for x in w.trace if x[0] == key and x[1] == "start"]


def posts(w):
    """card id -> how many messages carried its buttons"""
    out = {}
    for m in w.msgs.values():
        for b in (m.view.children if m.view else []):
            cid = b.custom_id.split(":")[3]
            out[cid] = out.get(cid, 0) + (b is m.view.children[0])
    return out


async def test_4_round_without_a_saved_step_runs_again(w):
    await on(w)
    w.hooks[("round", 1)] = hang
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: starts(w, ("round", 1)), what="round started")
    s = await restart(w, s)
    await until(lambda: _ps(s, pid, "finished"), what="finished after restart")
    assert len(starts(w, ("round", 1))) == 2 and await tasks(s, pid) == {1: "done"}


async def test_4_round_with_a_saved_step_is_settled_not_repeated(w):
    await on(w)

    async def saves_then_hangs(x):
        await x.call("project_step", {"action": "done", "title": "R", "result": "saved before the crash"})
        await asyncio.Event().wait()
    w.hooks[("round", 1)] = saves_then_hangs
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: s.ctx.db.fetchval("SELECT step FROM project_runs WHERE kind='round'"), what="step saved")
    s = await restart(w, s)
    await until(lambda: _ps(s, pid, "finished"), what="finished after restart")
    assert len(starts(w, ("round", 1))) == 1, "the saved step was run again"
    t = (await s.px.repo.tasks(pid))[0]
    assert t["result_text"] == "saved before the crash"


async def test_4_check_without_a_verdict_runs_again(w):
    await on(w)
    w.hooks[("check", 1)] = hang
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: starts(w, ("check", 1)), what="check started")
    s = await restart(w, s)
    await until(lambda: _ps(s, pid, "finished"), what="finished")
    assert len(starts(w, ("check", 1))) == 2 and len(starts(w, ("round", 1))) == 1


async def test_4_report_in_progress_runs_again_and_the_card_is_posted_once(w):
    await on(w)
    w.hooks["report"] = hang
    s = await w.boot()
    row, p = await start_meeting(w, s)
    await until(lambda: starts(w, ("report", None)), what="report started")
    s = await restart(w, s)
    c = await approve_card(s, p["id"])
    s = await restart(w, s)  # and again with the card already posted
    await asyncio.sleep(0.4)
    assert posts(w)[c["id"]] == 1 and len(starts(w, ("report", None))) == 2


async def test_4_a_card_that_could_not_be_posted_goes_out_once_after_restart(w):
    await on(w)
    s = await w.boot()
    orig = Chan.send
    fail = {"on": True}

    async def flaky(self, **kw):
        if fail["on"] and kw.get("view") is not None:
            raise RuntimeError("discord down")
        return await orig(self, **kw)
    Chan.send = flaky
    try:
        row, p = await start_meeting(w, s)
        await until(lambda: _ps(s, p["id"], "awaiting_approval"), what="plan stored")
        await asyncio.sleep(0.3)
        assert await s.ctx.db.fetchval("SELECT message_id FROM project_cards WHERE project_id=?1", p["id"]) is None
        await w.kill(s)
        fail["on"] = False
        s = await w.boot()
        c = await approve_card(s, p["id"])
        await asyncio.sleep(0.3)
        assert posts(w)[c["id"]] == 1
    finally:
        Chan.send = orig


async def test_4_waiting_owner_cards_survive_and_their_buttons_work_in_the_new_process(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, outside={"kind": "owner", "what": "Sign the contract on paper"}), wt(2), wt(3))

    async def ask(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "need_owner", "question": "Which colour?"})
            return None, ""

    async def prop(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "propose", "service": "github", "tool": "issue_write",
                                          "args_json": json.dumps(ARGS), "why": "track"})
            return None, ""
    w.hooks[("round", 2)], w.hooks[("round", 3)] = ask, prop
    s = await w.boot()
    pid = await approved(w, s)
    q, o, c = [await until(lambda k=k: card(s, pid, k), what=k) for k in ("question", "owner", "call")]
    before = posts(w)
    s = await restart(w, s)
    await asyncio.sleep(0.4)
    assert posts(w) == before, "a card was posted again"
    assert (await press(s, q, "answer", "blue"))[0].startswith("Done.")
    assert (await press(s, c, "approve"))[0].startswith("Done.")
    assert (await press(s, o, "done"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished")
    assert len(w.host.calls) == 1


async def test_4_a_call_in_flight_at_the_crash_is_never_sent_again(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1))

    async def prop(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "propose", "service": "github", "tool": "issue_write",
                                          "args_json": json.dumps(ARGS), "why": "track"})
            return None, ""
    w.hooks[("round", 1)] = prop
    s = await w.boot()
    pid = await approved(w, s)
    c = await until(lambda: card(s, pid, "call"), what="call card")
    hung = asyncio.Event()
    orig = w.host.call

    async def call(svc, tool, args, *, replay=False):
        w.host.calls.append((svc, tool, args, replay))
        hung.set()
        await asyncio.Event().wait()
    w.host.call = call
    click = asyncio.ensure_future(press(s, c, "approve"))
    await hung.wait()
    assert (await s.ctx.db.fetchrow("SELECT status FROM project_cards WHERE id=?1", c["id"]))["status"] == "claimed"
    await w.kill(s)
    click.cancel()
    w.host.call = orig
    w.hooks.clear()
    s = await w.boot()
    stuck = await until(lambda: card(s, pid, "stuck"), what="stuck card")
    assert len(w.host.calls) == 1, "the call was sent again"
    t = (await s.px.repo.tasks(pid))[0]
    assert (t["status"], t["reason"]) == ("stuck", "call_unknown")
    assert "not known if the call went out" in w.msgs[stuck["message_id"]].text
    assert (await s.ctx.db.fetchrow("SELECT outcome FROM project_cards WHERE id=?1", c["id"]))["outcome"] == "unknown"
    assert (await press(s, stuck, "retry", "hint"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished after Try again")
    assert len(w.host.calls) == 1


async def test_4_cancelled_project_with_a_live_code_job_is_stopped_on_start(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, "code", repo="site"))
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: _eq(tasks(s, pid), 1, "running"), what="code task saved")
    await w.kill(s)  # the process dies between the database cancel and the job cancel
    assert await s.px.repo.cancel(pid, "discord:1") == ["CT-HQ-0001"]
    assert w.code.cancels == []
    s = await w.boot()
    await until(lambda: w.code.cancels, what="orphan job cancelled")
    assert w.code.cancels == ["CT-HQ-0001"]


@pytest.mark.parametrize("state", ["awaiting_approval", "report_failed", "paused", "finished", "cancelled"])
async def test_4_resting_projects_stay_put_and_send_nothing(w, state):
    await on(w)
    s = await w.boot()
    if state == "report_failed":
        row = w.meeting()
        await s.px.report.meeting_closed(row, False)
        p = await s.px.repo.live_by_thread(row["thread_id"])
        pid = p["id"]
        await until(lambda: card(s, pid, "report"), what="report card")
    else:
        pid = await approved(w, s) if state != "awaiting_approval" else (await start_meeting(w, s))[1]["id"]
        if state == "awaiting_approval":
            await approve_card(s, pid)
        if state == "paused":
            await until(lambda: _ps(s, pid, "finished"), what="finished")  # runs through; pause a second project below
            pid = await approved(w, s, "Another one")
            assert await s.px.repo.pause(pid, "discord:1") == "ok"
        if state == "finished":
            await until(lambda: _ps(s, pid, "finished"), what="finished")
        if state == "cancelled":
            assert await PC.cancel_project(s.px, pid, "discord:1") is not None
    await asyncio.sleep(0.3)
    want = (await s.px.repo.get(pid))["status"]
    if state in ("awaiting_approval", "report_failed", "cancelled", "finished"):
        assert want == {"awaiting_approval": "awaiting_approval", "report_failed": "report_failed", "cancelled": "cancelled",
                        "finished": "finished"}[state]
    sent, before = sum(len(c.sent) for c in w.chans.values()), (posts(w), len(w.host.calls), len(w.code.starts))
    s = await restart(w, s)
    await asyncio.sleep(0.5)
    assert (await s.px.repo.get(pid))["status"] == want
    assert (posts(w), len(w.host.calls), len(w.code.starts)) == before
    new = sum(len(c.sent) for c in w.chans.values()) - sent
    assert new <= 1, "more than one message after a restart of a resting project"  # at most a refreshed status


# =============================================================================================================
# (5) budget 80 / 100 percent, daily ceiling, loop pause, switch off: a visible reason, and on by itself afterwards
# =============================================================================================================
async def shows(s, pid, text):
    p = await s.px.repo.get(pid)
    m = s.w.msgs.get(p["status_message_id"]) if p["status_message_id"] else None
    return bool(m and text in m.text)


async def say_texts(w, pid_thread):
    return [m.text for m in w.chans[pid_thread].sent]


async def test_5_budget_80_and_100_percent_then_add_budget_goes_on_by_itself(w):
    await on(w)
    await w.db.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('projects.default_budget_usd','1','cli:test')")
    w.plan = lambda x: mk_plan(wt(1), wt(2, needs=[1]), wt(3, needs=[2]), wt(4, needs=[3]), wt(5, needs=[4]), wt(6, needs=[5]))
    w.cost = {"round": 100_000, "check": 100_000, "report": 1, "closing": 1}
    s = await w.boot()
    row, p = await start_meeting(w, s)
    pid = p["id"]
    c = await approve_card(s, pid)
    await press(s, c, "approve")
    th = row["thread_id"]
    await until(lambda: _eq(tasks(s, pid), 4, "done"), what="T4 done (80 percent)")
    # T5 round is 90 percent and its check ends at exactly 100 percent
    bc = await until(lambda: card(s, pid, "budget"), what="budget card")
    notes = [t for t in await say_texts(w, th) if "80%" in t]
    assert len(notes) == 1, notes
    await asyncio.sleep(0.4)
    assert (await tasks(s, pid))[6] == "ready" and starts(w, ("round", 6)) == []
    await until(lambda: shows(s, pid, "Project budget used up"), what="visible reason in the status")
    assert "Add budget" in " ".join(w.msgs[bc["message_id"]].view.children[0].label for _ in [0])
    # a bad amount changes nothing; a good one lets the project go on by itself
    assert "1 to 1000" in (await press(s, bc, "budget", "0"))[0]
    assert (await press(s, bc, "budget", "5"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished after Add budget")
    assert len([t for t in await say_texts(w, th) if "80%" in t]) == 1  # not again after the new budget (spent is below 80 percent of 6)
    assert await s.ctx.db.fetchval("SELECT count(*) FROM project_cards WHERE project_id=?1 AND kind='budget'", pid) == 1


@pytest.mark.parametrize("gate,text", [("ceiling", "Daily budget ceiling"), ("loop", "Paused by the loop guard"), ("off", "Projects are off")])
async def test_5_global_gates_stop_with_a_reason_and_resume_by_themselves(w, gate, text):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1), wt(2, needs=[1]))
    s = await w.boot()
    row, p = await start_meeting(w, s)
    pid = p["id"]
    c = await approve_card(s, pid)
    if gate == "ceiling":
        w.ceiling = True
    elif gate == "loop":
        w.loop.global_rule = "x"
    else:
        await off(w)
    await press(s, c, "approve")
    await until(lambda: shows(s, pid, text), what=f"status says: {text}")
    await asyncio.sleep(0.3)
    assert w.trace and [x for x in w.trace if x[0][0] in ("round", "check")] == []
    assert await tasks(s, pid) == {1: "ready", 2: "waiting"}
    w.ceiling, w.loop.global_rule = False, None
    await on(w)
    await until(lambda: _ps(s, pid, "finished"), what="finished once the reason ended")
    assert not await shows(s, pid, text)


async def test_5_a_run_in_progress_is_not_cut_by_the_gate(w):
    await on(w)
    gate = asyncio.Event()

    async def slow(x):
        await gate.wait()
    w.hooks[("round", 1)] = slow
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: starts(w, ("round", 1)), what="round running")
    w.ceiling = True
    await asyncio.sleep(0.3)
    assert w.active == 1
    gate.set()
    await until(lambda: _in(tasks(s, pid), 1, ("reviewing", "done")), what="the run finished its work")
    w.ceiling = False
    await until(lambda: _ps(s, pid, "finished"), what="finished")


# =============================================================================================================
# (6) ask for changes, continue the meeting of a running project, keep the old plan, revise with finished tasks carried
# =============================================================================================================
async def test_6_ask_for_changes_makes_version_2_and_the_old_card_is_dead(w):
    await on(w)
    s = await w.boot()
    row, p = await start_meeting(w, s)
    pid = p["id"]
    c1 = await approve_card(s, pid)
    out = await press(s, c1, "changes", f"Make it smaller {SECRET}", "30")
    assert out[0].startswith("Done.")
    v2 = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                                " AND version=2 AND message_id IS NOT NULL", pid), what="card of version 2")
    assert w.msgs[c1["message_id"]].view is None  # buttons taken off the old card
    assert any("Change requested by the founder:" in r.text and "Make it smaller" in r.text for r in w.reqs)
    assert "old" in (await press(s, c1, "approve", force=True))[0] and await pstatus(s, pid) == "awaiting_approval"
    assert (await press(s, v2, "approve"))[0].startswith("Done.")
    p = await s.px.repo.get(pid)
    assert (p["version"], p["budget_micro"]) == (2, 30_000_000)
    await until(lambda: _ps(s, pid, "finished"), what="finished")
    assert SECRET not in settled_logs(w)


async def active_with_gated_t2(w, s, plan_tasks=None):
    gate = asyncio.Event()

    async def slow(x):
        await gate.wait()
    w.hooks[("round", 2)] = slow
    w.plan = lambda x: mk_plan(wt(1), wt(2, needs=[1]), wt(3, needs=[2]))
    pid = await approved(w, s)
    await until(lambda: _eq(tasks(s, pid), 1, "done"), what="T1 done")
    await until(lambda: starts(w, ("round", 2)), what="T2 running")
    return pid, gate


async def plan_rest(x):
    """The report of a revise: the chain T1..T3 without what is finished, which is carried."""
    done = [t["num"] for t in await x.ctx.db.fetch("SELECT num FROM project_tasks WHERE project_id=?1 AND status='done'", x.run["project_id"])]
    return mk_plan(*[wt(n, needs=[n - 1] if n > 1 else []) for n in range(1, 4) if n not in done], carried=done)


async def test_6_continued_meeting_of_a_running_project_then_keep_the_old_plan(w):
    await on(w)
    s = await w.boot()
    pid, gate = await active_with_gated_t2(w, s)
    w.plan = plan_rest
    p = await s.px.repo.get(pid)
    row = {**w.meeting(), "thread_id": p["thread_id"], "id": uuid.uuid4().hex, "closed_at": "2026-12-24T11:00:00.000Z"}
    await s.px.report.meeting_closed(row, True)
    await s.px.report.meeting_closed(row, True)  # the hook called twice for one close
    p = await s.px.repo.get(pid)
    assert (p["status"], p["pause_reason"]) == ("paused", "revise")
    assert await s.ctx.db.fetchval("SELECT count(*) FROM project_versions WHERE project_id=?1", pid) == 2
    assert await s.ctx.db.fetchval("SELECT change_request FROM project_versions WHERE project_id=?1 AND n=2", pid) == "The meeting was continued. Use its new conclusions."
    v2 = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                                " AND message_id IS NOT NULL", pid), what="card of the new plan")
    assert "keep" in w.msgs[v2["message_id"]].actions()
    gate.set()  # the run in progress finishes; nothing new starts while paused
    await asyncio.sleep(0.4)
    assert await pstatus(s, pid) == "paused" and (await tasks(s, pid))[3] == "waiting"
    assert (await press(s, v2, "keep"))[0].startswith("Done.")
    p = await s.px.repo.get(pid)
    assert (p["status"], p["version"]) == ("active", 1)
    assert w.msgs[v2["message_id"]].view is None
    await until(lambda: _ps(s, pid, "finished"), what="the old plan went on and finished")
    assert await s.ctx.db.fetchval("SELECT status FROM project_versions WHERE project_id=?1 AND n=2", pid) == "replaced"


async def test_6_revise_with_finished_tasks_carried(w):
    await on(w)
    s = await w.boot()
    pid, gate = await active_with_gated_t2(w, s)

    async def v2(x):
        done = [t["num"] for t in await x.ctx.db.fetch("SELECT num FROM project_tasks WHERE project_id=?1 AND status='done'", x.run["project_id"])]
        return mk_plan(wt(2, needs=[1]), wt(4, needs=[2]), carried=done)
    w.plan = lambda x: v2(x)
    assert (await command(s, PCm.project_revise, pid, f"Drop T3, add T4 {SECRET}"))[0].startswith("Done.")
    assert (await s.px.repo.get(pid))["pause_reason"] == "revise"
    c = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                              " AND message_id IS NOT NULL", pid), what="card of the revised plan")
    md = w.msgs[c["message_id"]].file[1].decode()
    assert "T1 (finished earlier, kept)" in md or "T1 (" in md
    gate.set()
    await asyncio.sleep(0.3)
    assert (await press(s, c, "approve"))[0].startswith("Done.")
    p = await s.px.repo.get(pid)
    assert (p["status"], p["version"]) == ("active", 2)
    t = {x["num"]: x for x in await s.px.repo.tasks(pid)}
    assert t[1]["status"] == "done" and t[1]["result_text"] == "Result text of T1"
    old = {x["num"]: x["status"] for x in await s.px.repo.tasks(pid, 1)}
    assert old[3] == "cancelled" and 4 not in old
    await until(lambda: _ps(s, pid, "finished"), what="finished with the revised plan")
    assert {n: x["status"] for n, x in {x["num"]: x for x in await s.px.repo.tasks(pid)}.items()} == {1: "done", 2: "done", 4: "done"}


async def test_6_finished_tasks_changed_while_the_new_plan_waited_gives_a_new_version(w):
    await on(w)
    s = await w.boot()
    release = asyncio.Event()

    async def late_check(x):
        if x.t["num"] == 2:
            await release.wait()
    w.hooks[("check", 2)] = late_check
    w.plan = lambda x: mk_plan(wt(1), wt(2, needs=[1]), wt(3, needs=[2]))
    pid = await approved(w, s)
    await until(lambda: starts(w, ("check", 2)), what="check of T2 running")

    async def v2(x):
        done = [t["num"] for t in await x.ctx.db.fetch("SELECT num FROM project_tasks WHERE project_id=?1 AND status='done'", x.run["project_id"])]
        return mk_plan(*[wt(n, needs=[n - 1] if n > 1 else []) for n in range(1, 4) if n not in done], carried=done)
    w.plan = lambda x: v2(x)
    assert (await command(s, PCm.project_revise, pid, "Change it"))[0].startswith("Done.")
    c = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                              " AND message_id IS NOT NULL", pid), what="card")
    release.set()
    await until(lambda: _eq(tasks(s, pid), 2, "done"), what="T2 done meanwhile")
    out = await press(s, c, "approve")
    assert "Finished tasks changed" in out[0]
    c2 = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                               " AND message_id IS NOT NULL AND id<>?2", pid, c["id"]), what="a new card with the new carried list")
    assert (await press(s, c2, "approve"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished")


# =============================================================================================================
# (7) cancel by button and by command, during a round and during a code job
# =============================================================================================================
async def cancel_world(w, s, code=False):
    w.cancelled = []

    entered = []

    async def slow(x):
        entered.append(x.t["num"])
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            w.cancelled.append(x.t["num"])
            raise
    if code:
        w.plan = lambda x: mk_plan(wt(1), wt(2, "code", repo="site"))
        w.hooks[("round", 1)] = slow
    else:
        w.plan = lambda x: mk_plan(wt(1), wt(2))
        w.hooks["round"] = slow
    pid = await approved(w, s)
    if code:
        await until(lambda: w.code.starts and entered, what="code job and round running")
    else:
        await until(lambda: len(entered) == 2, what="two rounds in the engine")
    return pid


async def cancel_by_button(w, s, pid):
    p = await s.px.repo.get(pid)
    row = {**w.meeting(), "thread_id": p["thread_id"], "id": uuid.uuid4().hex, "closed_at": "2026-12-24T11:00:00.000Z"}
    await s.px.report.meeting_closed(row, True)
    c = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'"
                                              " AND message_id IS NOT NULL", pid), what="a card with Cancel")
    return await press(s, c, "cancel")


async def assert_stopped(w, s, pid, cancelled=(1, 2)):
    p = await s.px.repo.get(pid)
    assert p["status"] == "cancelled"
    assert set(w.cancelled) == set(cancelled), "the engine run was not stopped"
    await until(lambda: not s.px.runner.flight, what="no run in flight")
    assert {t["status"] for t in await s.px.repo.tasks(pid)} == {"cancelled"}
    assert await s.ctx.db.fetchval("SELECT count(*) FROM project_cards WHERE project_id=?1 AND status='open'", pid) == 0
    n = len(w.trace)
    await asyncio.sleep(0.4)
    assert len(w.trace) == n and len(w.code.starts) <= 1
    assert any("is cancelled" in m.text for m in w.chans[p["thread_id"]].sent)


async def test_7_cancel_by_button_during_a_round(w):
    await on(w)
    s = await w.boot()
    pid = await cancel_world(w, s)
    assert (await cancel_by_button(w, s, pid))[0].startswith("Done.")
    await assert_stopped(w, s, pid)


async def test_7_cancel_by_command_during_a_round(w):
    await on(w)
    s = await w.boot()
    pid = await cancel_world(w, s)
    assert "is cancelled" in (await command(s, PCm.project_cancel, pid))[0]
    await assert_stopped(w, s, pid)
    assert "Not possible" in (await command(s, PCm.project_cancel, pid))[0]  # twice: refused, nothing breaks
    assert "Only founders" in (await command(s, PCm.project_cancel, pid, uid=OTHER))[0]


@pytest.mark.parametrize("how", ["button", "command"])
async def test_7_cancel_during_a_code_job_stops_the_job(w, how):
    await on(w)
    s = await w.boot()
    pid = await cancel_world(w, s, code=True)
    if how == "button":
        assert (await cancel_by_button(w, s, pid))[0].startswith("Done.")
    else:
        assert "is cancelled" in (await command(s, PCm.project_cancel, pid))[0]
    await assert_stopped(w, s, pid, cancelled=(1,))
    assert w.code.cancels == ["CT-HQ-0001"]
    assert await s.ctx.db.fetchval("SELECT status FROM code_tasks WHERE code='CT-HQ-0001'") == "cancelled"


async def test_7_cancel_with_an_open_pull_request_lists_it_and_leaves_it(w):
    await on(w)
    s = await w.boot()
    w.plan = lambda x: mk_plan(wt(1, "code", repo="site"))
    pid = await approved(w, s)
    await until(lambda: w.code.starts, what="started")
    await w.code.job("CT-HQ-0001", "open", pr=7)
    await until(lambda: _eq(tasks(s, pid), 1, "waiting_owner"), what="pull request open")
    out = (await command(s, PCm.project_cancel, pid))[0]
    assert "https://github.com/acme/site/pull/7" in out and w.code.cancels == []
    assert await s.ctx.db.fetchval("SELECT status FROM code_tasks WHERE code='CT-HQ-0001'") == "open"


async def test_7_non_founder_cannot_cancel(w):
    await on(w)
    s = await w.boot()
    pid = await approved(w, s)
    assert "Only founders" in (await command(s, PCm.project_cancel, pid, uid=OTHER))[0]
    assert await pstatus(s, pid) in ("active", "finished")


# =============================================================================================================
# (8) every stuck reason: Try again and Skip bring the project to an end; the owner is told why
# =============================================================================================================
def trio(target):
    return lambda x: mk_plan(target, wt(2), wt(3, needs=[target["num"]]))


async def cont(x, note=None):
    await x.call("project_step", {"action": "continue", "note": note or "still working on the same thing"})
    return None, ""


async def unique_note(x):
    return await cont(x, f"{uuid.uuid4().hex}{uuid.uuid4().hex}")


async def no_check_verdict(x):
    return None, ""


async def returns(x):
    await x.call("project_step", {"action": "return", "note": f"not good enough {uuid.uuid4().hex}"})
    return None, ""


async def provider_down(x):
    return "provider_timeout", ""


async def proposes(x):
    await x.call("project_step", {"action": "propose", "service": "github", "tool": "issue_write",
                                  "args_json": json.dumps(ARGS), "why": "track"})
    return None, ""


async def drive_reject_twice(w, s, pid):
    seen = set()
    for _ in range(2):
        c = await until(lambda: s.ctx.db.fetchrow(
            "SELECT * FROM project_cards WHERE project_id=?1 AND kind='call' AND status='open' AND message_id IS NOT NULL", pid), what="call card")
        seen.add(c["id"])
        await press(s, c, "reject", "no thanks")


async def drive_unknown_call(w, s, pid):
    c = await until(lambda: card(s, pid, "call"), what="call card")

    async def boom(svc, tool, args, *, replay=False):
        w.host.calls.append((svc, tool, args, replay))
        raise TimeoutError()
    w.host.call = boom
    out = await press(s, c, "approve")
    assert "not known" in out[0]


async def drive_reject_goal(w, s, pid):
    c = await until(lambda: card(s, pid, "goal"), what="goal card")
    await press(s, c, "reject", "no")


async def approve_goal_later(w, s, pid):
    c = await until(lambda: card(s, pid, "goal"), what="goal card again")
    await press(s, c, "approve")


def pr(**kw):
    return {"merged": False, "closed": False, "red": False, **kw}


MERGED = pr(merged=True, closed=True)
CODE1 = wt(1, "code", repo="site")
SC = {
    "no_progress": dict(plan=trio(wt(1)), hooks={("round", 1): cont}, target=1),
    "round_limit": dict(plan=trio(wt(1)), hooks={("round", 1): unique_note}, target=1),
    "returned_twice": dict(plan=trio(wt(1)), hooks={("check", 1): returns}, target=1),
    "check_failed": dict(plan=trio(wt(1)), hooks={("check", 1): no_check_verdict}, target=1),
    "run_failed": dict(plan=trio(wt(1)), hooks={("round", 1): provider_down}, target=1, bump=True),
    "rejected_twice": dict(plan=trio(wt(1)), hooks={("round", 1): proposes}, target=1, drive=drive_reject_twice),
    "call_unknown": dict(plan=trio(wt(1)), hooks={("round", 1): proposes}, target=1, drive=drive_unknown_call),
    "persona_unavailable": dict(plan=trio(wt(1, maker="dev")), target=1, disable={"dev", "praw"}),
    "goal_rejected": dict(plan=lambda x: mk_plan(wt(1), wt(2, "code", repo="site", needs=[1], use_results=True), wt(3, needs=[2])),
                          target=2, drive=drive_reject_goal, after=approve_goal_later, job="open", merged=True, other=1),
    "code_refused": dict(plan=trio(CODE1), target=1, refuse="no_such_repo", job="open", merged=True),
    "code_failed": dict(plan=trio(CODE1), target=1, job="fail:boom", job_fixed="open", merged=True),
    "code_no_changes": dict(plan=trio(CODE1), target=1, job="fail:no_changes", job_fixed="open", merged=True),
    "code_cancelled": dict(plan=trio(CODE1), target=1, job="cancelled", job_fixed="open", merged=True),
    "pr_closed": dict(plan=trio(CODE1), target=1, job="open", pr=pr(closed=True), merged=True, bump=True),
    "ci_red": dict(plan=trio(CODE1), target=1, job="open", pr=pr(red=True), merged=True, bump=True),
}


async def jobber(w, mode):
    """The code job ends the way the scenario says, whenever a job is running."""
    while True:
        m = w.job_mode
        for r in await w.db.fetch("SELECT code FROM code_tasks WHERE status='running'"):
            if m == "open":
                await w.code.job(r["code"], "open", pr=7)
            elif m.startswith("fail:"):
                await w.code.job(r["code"], "failed", error=m[5:])
            elif m == "cancelled":
                await w.code.job(r["code"], "cancelled")
        await asyncio.sleep(0.03)


async def bumper(w):
    while True:
        w.offset += 700
        await asyncio.sleep(0.04)


async def stuck_run(w, reason, outcome):
    await on(w)
    sc = SC[reason]
    w.plan, w.hooks = sc["plan"], dict(sc.get("hooks", {}))
    w.code.refuse, w.job_mode = sc.get("refuse"), sc.get("job", "open")
    w.code.pr["*"] = sc.get("pr", pr())
    bg = [asyncio.ensure_future(jobber(w, None))]
    if sc.get("bump"):
        bg.append(asyncio.ensure_future(bumper(w)))
    try:
        s = await w.boot()
        row, p = await start_meeting(w, s)
        pid = p["id"]
        c = await approve_card(s, pid)
        w.disabled = set(sc.get("disable", ()))
        await press(s, c, "approve")
        if "drive" in sc:
            bg.append(asyncio.ensure_future(sc["drive"](w, s, pid)))
        stuck = await until(lambda: card(s, pid, "stuck"), timeout=30, what=f"stuck card for {reason}")
        tgt = sc["target"]
        t = {x["num"]: x for x in await s.px.repo.tasks(pid)}
        assert (t[tgt]["status"], t[tgt]["reason"]) == ("stuck", reason)
        assert PC.STUCK[reason][0] in w.msgs[stuck["message_id"]].text, w.msgs[stuck["message_id"]].text
        assert w.msgs[stuck["message_id"]].actions() == ["retry", "skip", "cancel"]
        other = sc.get("other", 2)
        await until(lambda: _eq(tasks(s, pid), other, "done"), what="other tasks went on while one was stuck")
        assert await pstatus(s, pid) == "active"
        if outcome == "skip":
            assert (await press(s, stuck, "skip"))[0].startswith("Done.")
        else:
            w.hooks.clear()
            w.code.refuse, w.disabled = None, set()
            w.job_mode = sc.get("job_fixed", w.job_mode)
            w.code.pr["*"] = MERGED
            if "after" in sc:
                bg.append(asyncio.ensure_future(sc["after"](w, s, pid)))
            bg.append(asyncio.ensure_future(bumper(w))) if not sc.get("bump") else None
            assert (await press(s, stuck, "retry", "try it differently"))[0].startswith("Done.")
        await until(lambda: _ps(s, pid, "finished"), timeout=30, what=f"finished after {outcome}")
        final = {n: x["status"] for n, x in {x["num"]: x for x in await s.px.repo.tasks(pid)}.items()}
        if outcome == "skip":
            assert final[tgt] == "skipped" and all(v in ("done", "skipped") for v in final.values()), final
        else:
            assert set(final.values()) == {"done"}, final
        assert SECRET not in settled_logs(w)
    finally:
        for b in bg:
            b.cancel()
        await asyncio.gather(*bg, return_exceptions=True)


@pytest.mark.parametrize("outcome", ["retry", "skip"])
@pytest.mark.parametrize("reason", list(SC))
async def test_8_stuck_reason(w, reason, outcome):
    await stuck_run(w, reason, outcome)


def test_8_every_card_reason_is_covered():
    # reasons the code can produce for a stuck task; code_missing is a record deleted behind the system's back
    assert set(PC.STUCK) - set(SC) == {"code_missing", "goal_too_long", "lens_open"}  # the last two have their own tests below


async def lens_world(w, findings):
    """QA on, one task. The lens hook hands in `findings` or fails; a failed try is made due at once."""
    await on(w)
    await w.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('qa.lenses','on','cli:test')")
    w.plan = trio(wt(1))

    async def lens(x):
        if findings is None:
            return "provider_timeout", ""
        await x.call("project_findings", {"findings": findings})
        return None, ""

    async def due():
        while True:
            await w.db.execute("UPDATE project_lenses SET next_at=NULL WHERE next_at IS NOT NULL")
            await asyncio.sleep(0.05)
    w.hooks = {"lens": lens}
    s = await w.boot()
    return s, await approved(w, s), asyncio.ensure_future(due())


async def test_8_lens_open_stuck_card_shows_the_findings_and_try_again_resets(w):
    bad = {"level": "must_fix", "place": "Row 1", "problem": "Wrong sum", "how": "Added it"}
    s, pid, bg = await lens_world(w, [bad])
    try:
        c = await until(lambda: card(s, pid, "stuck"), timeout=30, what="stuck card for lens_open")
        text = w.msgs[c["message_id"]].text
        assert PC.STUCK["lens_open"][0] in text and "Row 1: Wrong sum" in text
        assert (await s.px.repo.task(c["task_id"]))["lens_returns"] == 2
        w.ceiling = True  # nothing new starts, so the reset value can be read
        assert (await press(s, c, "retry", ""))[0].startswith("Done.")
        assert (await s.px.repo.task(c["task_id"]))["lens_returns"] == 0
    finally:
        bg.cancel()
        await asyncio.gather(bg, return_exceptions=True)


async def test_8_unchecked_card_try_again_then_accept_unchecked(w):
    s, pid, bg = await lens_world(w, None)
    try:
        c = await until(lambda: card(s, pid, "unchecked"), timeout=30, what="unchecked card")
        assert "Facts and sources" in w.msgs[c["message_id"]].text
        assert "Only founders" in (await press(s, c, "accept", uid=OTHER))[0]
        await w.db.execute("UPDATE project_tasks SET lens_returns=1 WHERE id=?1", c["task_id"])
        w.ceiling = True  # nothing new starts, so the reset value can be read
        assert (await press(s, c, "again"))[0].startswith("Done.")
        assert (await s.px.repo.task(c["task_id"]))["lens_returns"] == 0
        assert "old or already decided" in (await press(s, c, "accept", force=True))[0]
        w.ceiling = False
        c2 = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='unchecked' AND status='open'"
                                                   " AND message_id IS NOT NULL AND id<>?2 AND task_id=?3", pid, c["id"], c["task_id"]),
                         timeout=30, what="second card of the same task")
        assert (await press(s, c2, "accept"))[0].startswith("Done.")
        num = (await s.px.repo.task(c["task_id"]))["num"]
        await until(lambda: _eq(tasks(s, pid), num, "done"), timeout=30, what="done without the reviews")
    finally:
        bg.cancel()
        await asyncio.gather(bg, return_exceptions=True)


async def test_8_goal_too_long_after_a_hint_tells_why_and_skip_ends_it(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, "code", repo="site", what="x" * 3900), wt(2))
    w.code.refuse = "no_such_repo"
    s = await w.boot()
    pid = await approved(w, s)
    c1 = await until(lambda: card(s, pid, "stuck"), what="first stuck card")
    w.code.refuse = None
    assert (await press(s, c1, "retry", "h" * 300))[0].startswith("Done.")
    c2 = await until(lambda: s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1 AND kind='stuck' AND status='open'"
                                               " AND message_id IS NOT NULL AND id<>?2", pid, c1["id"]), what="second stuck card")
    assert PC.STUCK["goal_too_long"][0] in w.msgs[c2["message_id"]].text
    assert (await press(s, c2, "skip"))[0].startswith("Done.")
    await until(lambda: _ps(s, pid, "finished"), what="finished after Skip")


# =============================================================================================================
# (9) a plan with a cycle; a report that fails three times; a closing that fails
# =============================================================================================================
async def report_failed_card(s, pid):
    c = await until(lambda: card(s, pid, "report"), what="report card")
    assert s.w.msgs[c["message_id"]].actions() == ["make", "cancel"]
    return c


async def test_9_plan_with_a_cycle_is_refused_with_a_reason_and_three_failures_give_a_report_card(w):
    await on(w)
    seen = []

    async def cyclic(x):
        for _ in range(4):
            r = await x.call("project_plan", {k: v for k, v in mk_plan(wt(1, needs=[2]), wt(2, needs=[1])).items() if k != "carried"})
            seen.append(r.error)
        return None, ""
    w.hooks["report"] = cyclic
    s = await w.boot()
    row, p = await start_meeting(w, s)
    c = await report_failed_card(s, p["id"])
    assert "cycle" in seen[0] and "Tries left: 2" in seen[0] and "Tries left: 1" in seen[1] and seen[2] == "project_plan_failed"
    assert (await s.px.repo.get(p["id"]))["status"] == "report_failed"
    assert "report_failed" in w.msgs[c["message_id"]].text.replace("\\", "")
    assert await s.ctx.db.fetchval("SELECT count(*) FROM project_tasks") == 0
    # Make report starts again, and a good plan gives the approve card
    w.hooks.clear()
    assert (await press(s, c, "make"))[0].startswith("Done.")
    await approve_card(s, p["id"])
    assert (await s.px.repo.get(p["id"]))["status"] == "awaiting_approval"


async def test_9_a_report_run_that_never_hands_in_a_plan_fails_after_three_tries(w):
    await on(w)

    async def silent(x):
        return None, "I forgot"
    w.hooks["report"] = silent
    s = await w.boot()
    row, p = await start_meeting(w, s)
    await report_failed_card(s, p["id"])
    assert len(starts(w, ("report", None))) == 3
    assert await s.ctx.db.fetchval("SELECT status FROM project_versions WHERE project_id=?1 AND n=1", p["id"]) == "failed"


async def test_9_provider_down_eight_times_fails_the_report_with_a_card(w):
    await on(w)
    w.hooks["report"] = provider_down
    b = asyncio.ensure_future(bumper(w))
    try:
        s = await w.boot()
        row, p = await start_meeting(w, s)
        await report_failed_card(s, p["id"])
        assert len(starts(w, ("report", None))) == 8
    finally:
        b.cancel()


async def test_9_a_closing_that_fails_three_times_still_ends_the_project(w):
    await on(w)
    w.hooks["closing"] = provider_down
    b = asyncio.ensure_future(bumper(w))
    try:
        s = await w.boot()
        pid = await approved(w, s)
        await until(lambda: _ps(s, pid, "finished"), timeout=30, what="finished although the closing text failed")
        m = [m for m in w.msgs.values() if m.file and m.file[0] == f"P-{pid} result.md"]
        assert m and "could not be written" in m[0].file[1].decode() and len(starts(w, ("closing", None))) == 3
    finally:
        b.cancel()


@pytest.mark.parametrize("field,value", [
    ("title", "T" * 300), ("what", "w" * 6000), ("done_when", "d" * 3000), ("num", 25), ("outside_what", "o" * 600), ("tasks", 21)])
async def test_9_schema_maximum_never_ends_in_an_approve_that_errors(w, field, value):
    """The tool schema allows more than the database does. Either project_plan refuses, or the card can be approved."""
    await on(w)

    def plan(x):
        if field == "tasks":
            ts = [wt(i) for i in range(1, 22)]
        elif field == "num":
            ts = [wt(value)]
        elif field == "outside_what":
            ts = [wt(1, outside={"kind": "call", "what": value})]
        else:
            ts = [wt(1, **{field: value})]
        return mk_plan(*ts)
    w.plan = plan
    s = await w.boot()
    row, p = await start_meeting(w, s)
    await until(lambda: s.ctx.db.fetchval("SELECT count(*) FROM project_cards WHERE project_id=?1 AND message_id IS NOT NULL", p["id"]),
                what="a card")
    c = await s.ctx.db.fetchrow("SELECT * FROM project_cards WHERE project_id=?1", p["id"])
    if c["kind"] == "approve":
        out = await press(s, c, "approve")
        assert out[0].startswith("Done."), out
        assert (await s.px.repo.get(p["id"]))["status"] == "active"
        assert not [r for r in w.log_rows if r[1] in ("button.handler_failed", "project.unknown_token")], w.log_rows[-3:]
    else:
        assert c["kind"] == "report"  # refused by the tool: the owner got the report card


# =============================================================================================================
# (10) every state in which nothing moves says why
# =============================================================================================================
async def thread_text(w, pid_row):
    return "\n".join(m.text for m in w.chans[pid_row].sent)


async def test_10_reporting_says_that_a_report_is_being_written(w):
    await on(w)
    w.hooks["report"] = hang
    s = await w.boot()
    row, p = await start_meeting(w, s)
    await until(lambda: starts(w, ("report", None)), what="report running")
    await asyncio.sleep(0.5)
    assert "Writing the project report" in await thread_text(w, row["thread_id"]), "T1 of spec 10.2 is never sent"


async def test_10_reporting_held_by_a_gate_says_why(w):
    await on(w)
    w.ceiling = True
    s = await w.boot()
    row, p = await start_meeting(w, s)
    await asyncio.sleep(0.6)
    assert await pstatus(s, p["id"]) == "reporting" and w.max_active == 0
    t = await thread_text(w, row["thread_id"])
    assert "ceiling" in t.lower() or "report" in t.lower(), "the owner sees nothing while the report waits for the daily ceiling"


async def test_10_waiting_for_the_owner_pings_the_approver_role_and_names_the_task(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1))

    async def ask(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "need_owner", "question": "Which colour?"})
            return None, ""
    w.hooks[("round", 1)] = ask
    s = await w.boot()
    pid = await approved(w, s)
    q = await until(lambda: card(s, pid, "question"), what="question card")
    assert "Question" in w.msgs[q["message_id"]].text and f"<@&{ROLE}>" in w.msgs[q["message_id"]].kw["content"]
    row = await s.px.repo.get(pid)
    await until(lambda: _waits(w, row["thread_id"], pid), what="'waits for you' message")


async def _waits(w, th, pid):
    return any(f"P-{pid} waits for you" in m.text and "T1" in m.text for m in w.chans[th].sent)


async def test_10_a_task_that_will_try_again_later_shows_when(w):
    await on(w)
    calls = {"n": 0}

    async def once_down(x):
        calls["n"] += 1
        if calls["n"] == 1:
            return "provider_timeout", ""
    w.hooks[("round", 1)] = once_down
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: shows(s, pid, "next try after"), what="the status says when the next try is")
    w.offset += 2000
    await until(lambda: _ps(s, pid, "finished"), what="finished")


async def test_10_paused_by_command_is_shown(w):
    await on(w)
    gate = asyncio.Event()

    async def slow(x):
        await gate.wait()
    w.plan = lambda x: mk_plan(wt(1), wt(2, needs=[1]))
    w.hooks[("round", 1)] = slow
    s = await w.boot()
    pid = await approved(w, s)
    await until(lambda: starts(w, ("round", 1)), what="running")
    assert "Done." in (await command(s, PCm.project_pause, pid))[0]
    await until(lambda: shows(s, pid, "paused"), what="status says paused")
    gate.set()
    await asyncio.sleep(0.4)
    assert (await tasks(s, pid))[2] == "waiting" and await pstatus(s, pid) == "paused"
    assert "Done." in (await command(s, PCm.project_resume, pid))[0]
    await until(lambda: _ps(s, pid, "finished"), what="resumed and finished")


async def test_10_code_task_behind_a_pull_request_of_another_project_says_it_is_in_line(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, "code", repo="site"))
    s = await w.boot()
    p1 = await approved(w, s, "First")
    await until(lambda: w.code.starts, what="first job")
    await w.code.job("CT-HQ-0001", "open", pr=7)
    await until(lambda: _eq(tasks(s, p1), 1, "waiting_owner"), what="first PR open")
    p2 = await approved(w, s, "Second")
    await asyncio.sleep(0.6)
    assert (await tasks(s, p2))[1] == "ready" and len(w.code.starts) == 1
    row = await s.px.repo.get(p2)
    await until(lambda: shows(s, p2, "In line") or _waits(w, row["thread_id"], p2), what="a status that says why the code task does not start")


# =============================================================================================================
# trust: a tainted round cannot write; text of the project never reaches a log line
# =============================================================================================================
async def test_a_round_cannot_reach_a_writer_or_the_wrong_project_tool(w):
    await on(w)
    seen = {}

    async def tries(x):
        seen["write"] = await x.call("reminder_create", {})
        seen["offered"] = sorted(sp.name for sp in x.ctx.tools.for_agent(x.ctx.personas.get(x.req.agent_id), x.req.tools_override))
        seen["plan"] = await x.call("project_plan", {})
        seen["tools_override"], seen["tainted"], seen["trigger"] = x.req.tools_override, x.req.start_tainted, x.req.trigger
        seen["check_action"] = await x.call("project_step", {"action": "accept"})
        seen["missing"] = await x.call("project_step", {"action": "done", "title": "t"})
        return None, ""
    w.hooks[("round", 1)] = tries
    s = await w.boot()
    await approved(w, s)
    await until(lambda: "missing" in seen, what="the round ran")
    assert not seen["write"].ok and seen["write"].error == "tool_not_allowed" and s.writes == []
    assert seen["offered"] == ["project_step"] or set(seen["offered"]) <= {"project_step", "knowledge_read_index", "knowledge_read", "knowledge_search"}
    assert not seen["plan"].ok
    assert seen["tainted"] is True and seen["trigger"] == "project_task"
    assert seen["check_action"].error == "project_step_refused:wrong_action"
    assert seen["missing"].error.startswith("project_step_refused:missing_field")
    assert "project_step" in seen["tools_override"] and "reminder_create" not in seen["tools_override"]


async def test_project_text_never_reaches_a_log_line(w):
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, title=f"Title {SECRET}"), wt(2, outside={"kind": "owner", "what": f"Do {SECRET} by hand"}))
    bad = [
        dict(action="propose", service="github", tool=f"x{SECRET}", args_json="{}", why=SECRET),
        dict(action="propose", service="github", tool="issue_write", args_json='{"owner":"acme","repo":"site","title":5,"%s":1}' % SECRET, why=SECRET),
        dict(action="propose", service="github", tool="issue_write", args_json="{not json " + SECRET, why=SECRET),
        dict(action="propose", service="github", tool="issue_write", args_json='{"owner":"a b %s","repo":"site","title":"t"}' % SECRET, why=SECRET),
        dict(action="propose", service=f"s{SECRET}"[:16], tool="issue_write", args_json="{}", why=SECRET),
        dict(action="continue", note=f"{SECRET} " + uuid.uuid4().hex),
    ]

    async def r1(x):
        i = x.t["rounds"]
        if i < len(bad):
            await x.call("project_step", bad[i])
            return None, ""
        await x.call("project_step", {"action": "done", "title": f"R {SECRET}", "result": f"Result {SECRET}"})
        return None, ""

    async def r2(x):
        await x.call("project_step", {"action": "done", "title": "R", "result": f"Result {SECRET}"})
        return None, ""
    w.hooks[("round", 1)], w.hooks[("round", 2)] = r1, r2
    w.hooks[("check", 1)] = lambda x: _ret_once(x)
    s = await w.boot()
    pid = await approved(w, s, f"Topic {SECRET}")
    await until(lambda: _in(tasks(s, pid), 1, ("done", "stuck")), what="T1 ended")
    o = await until(lambda: card(s, pid, "owner"), what="owner card")
    await press(s, o, "done")
    await until(lambda: _in(tasks(s, pid), 2, ("done",)), what="T2 done")
    logs = settled_logs(w)
    assert SECRET not in logs, [ln for ln in logs.splitlines() if SECRET in ln][:3]
    # nothing in the closing or the cards got into the system log either, but the owner may read the text in cards and files
    assert any(SECRET in m.text or (m.file and SECRET.encode() in m.file[1]) for m in w.msgs.values())


async def _ret_once(x):
    if x.t["returns"] == 0 and x.t["num"] == 1 and x.t["rounds"] < 3:
        await x.call("project_step", {"action": "return", "note": f"fix {SECRET}"})
        return None, ""


async def test_every_card_kind_ignores_a_non_founder_and_texts_stay_in_cards(w):
    """Whatever the kind of card, a click by someone who is not a Founder changes no row."""
    await on(w)
    w.plan = lambda x: mk_plan(wt(1, outside={"kind": "owner", "what": "Sign the contract on paper"}), wt(2), wt(3, "code", repo="site", needs=[2], use_results=True))

    async def ask(x):
        if x.t["rounds"] == 0:
            await x.call("project_step", {"action": "need_owner", "question": "Which colour?"})
            return None, ""
    w.hooks[("round", 2)] = ask
    s = await w.boot()
    pid = await approved(w, s)
    q = await until(lambda: card(s, pid, "question"), what="question")
    o = await until(lambda: card(s, pid, "owner"), what="owner")
    await press(s, q, "answer", "blue")
    g = await until(lambda: card(s, pid, "goal"), what="goal")
    async def snap():
        return (await s.ctx.db.fetch("SELECT id, status, outcome, decided_by FROM project_cards WHERE id IN (?1,?2,?3) ORDER BY id", o["id"], g["id"], q["id"]),
                await s.ctx.db.fetch("SELECT num, status, owner_words, goal, rounds FROM project_tasks WHERE num IN (1,3) ORDER BY num"))
    before = await snap()
    for c, acts in ((o, ["done"]), (g, ["approve", "reject"]), (q, ["answer"])):
        for a in acts:
            out = await press(s, c, a, "x", uid=OTHER, force=True)
            assert "Only founders" in out[0], (c["kind"], a, out)
    assert before == await snap()
    assert [r["status"] for r in before[0]].count("open") == 2 and before[1][0]["status"] == "waiting_owner"



async def test_the_step_tool_never_fires_a_host_entry(w):
    """Calling project_step(propose) through the registry reaches no host-only entry: those run later, from settle or a click."""
    await on(w)
    s = await w.boot()
    fired, seen = [], {}
    for obj, name in ((s.ctx.mcp, "project_check"), (s.ctx.mcp, "project_run"), (w.code, "start_project"), (s.px.repo, "claim"), (s.px.outside, "approve")):
        def spy(*a, _n=name, **k):
            fired.append(_n)
            raise AssertionError(_n)
        setattr(obj, name, spy)

    async def hook(x):
        r = await x.call("project_step", {"action": "propose", "service": "github", "tool": "issue_write",
                                          "args_json": json.dumps(ARGS), "why": "x"})
        seen["ok"], seen["fired"] = r.ok, list(fired)
        await x.call("project_step", {"action": "done", "title": "t", "result": "r"}) if False else None
        return None, ""
    w.hooks[("round", 1)] = hook
    await approved(w, s)
    await until(lambda: "ok" in seen, what="the round ran")
    assert seen == {"ok": True, "fired": []}
    names = set(s.ctx.tools._tools)
    assert not names & {"project_check", "project_run", "start_project", "claim"}
    assert all(s.ctx.tools.is_override_only(n) for n in names if n.startswith("project_"))
