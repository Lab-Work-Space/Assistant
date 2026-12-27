"""TASK-099 (plan 8, spec 18.1): the automatic starts, one test per cell. AS-1, the triage run; AS-2, the fix and its proof; AS-3, the reviews; AS-4, the live
mark; AS-5, stop and revert; AS-6, the Discord posts (AS-7 is PR 2).

The second half (T99-13) is end to end: the real start-up path (`core.__main__.amain`), the real ctx, log call, FixService loop, engine,
prompts, SQLite, git, FixSurface and /fix commands. Fake: Discord clients, the model, GitHub and the worker inside the code job."""
import asyncio
import json
import os
import sys
import types
from datetime import timedelta
from pathlib import Path

import pytest

from core.code import service as S
from core.budget.report import SpendReport
from core.code import workspace as W
from core.growth import fixes as FX
from core.interfaces import StreamEvent, Usage
from core.jobs import repo as jobs_repo
from core.jobs.kinds.code_task import acode
from core.jobs.runner import PgJobRunner
from core.sandbox import cgroup
from tests.acceptance_b1 import harness as H
from tests.code.test_fix_task import Be
from tests.code.test_code_service import sh
from tests.code.test_fix_checks import GOOD_TEST, OLD
from tests.code.test_fix_task import FIXED, seed_tree
from tests.discord.test_fix_notices import FORBIDDEN, Clock as Ahead, World as Rooms, error, surface
from tests.discord_fakes import APPROVAL, APPROVER_ROLE, HUMAN
from tests.growth.test_fix_after_merge import RUN_SHA, Gh, git
from tests.code.test_fix_review import OK, hub, proven, reviews, steps
from tests.code.test_fix_task import CODE
from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures)
from tests.code.test_fix_task import env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_after_merge import bad_fix, commit, deployed, feed, gh, merge, pings, pr_open, reverts, watch
from tests.growth.test_fix_intake import sig
from tests.growth.test_fix_limits import spend, used, waiting
from tests.growth.test_fix_triage import NOTICE, env  # noqa: F401  (env is a fixture)


async def test_as1_off(env):
    await waiting(env)
    await env.on("off")
    await env.tick()
    await env.on()
    await env.db.execute("UPDATE fix_state SET stopped=1, reason='founder'")
    await env.tick()
    assert env.ad.calls == [] and await env.runs() == [] and (await env.group())["status"] == "new"


async def test_as1_restart(env):
    await env.on()
    env.ad.script = [[asyncio.Event().wait], NOTICE]
    env.fx.on_signal(sig())
    await env.tick(wait=False)
    while not env.ad.calls:
        await asyncio.sleep(0)
    for t in list(env.fx._busy):  # the process dies in the middle of the run
        t.cancel()
    await asyncio.gather(*env.fx._busy, return_exceptions=True)
    assert await env.runs() == ["running"]
    env.fx = env.service()
    await env.fx.start()
    for _ in range(200):
        if (await env.group())["status"] == "settled":
            break
        await asyncio.sleep(0.01)
    env.fx._task.cancel()
    g = await env.group()
    assert g["status"] == "settled" and g["attempts"] == 0 and g["hits"] == 1
    assert await env.runs() == ["cut", "ok"]


async def test_as1_cost(env):
    await waiting(env)
    await env.db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, started_at) VALUES (?1,1,'cause','ok',"
                         "'2026-01-01T00:00:00.000Z')", "a" * 32)
    await spend(env, "a" * 32 + ":0", 5_000_000)
    await env.tick()
    await env.db.execute("DELETE FROM usage_events")
    await env.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    env.ctx.budget._today = (None, 0)
    await spend(env, "other", 10_000)
    await env.tick()
    await env.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    env.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await env.tick()
    assert env.ad.calls == [] and (await env.group())["status"] == "new"


async def test_as1_orphan(env):
    await env.on()

    async def dismiss():
        await env.db.execute("UPDATE fix_groups SET status='dismissed'")
    env.ad.script = [[dismiss, *NOTICE]]
    await env.feed()
    g = await env.group()
    assert g["status"] == "dismissed" and g["verdict"] is None and await env.posts() == []


# ---- AS-2: the fix and its proof
async def test_as2_off(fix):
    await fix.fault()
    await fix.set("fixes.enabled", "off")
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0
    await fix.set("fixes.enabled", "on")
    await fix.start()
    await fix.set("fixes.enabled", "off")  # while the job runs
    await fix.job(fix.worker())
    await fix.step()
    assert (await fix.row())["error"] == "review_wait" and (await fix.group())["status"] == "review"
    fix.untouched()


async def test_as2_restart(fix):
    fix.s.disabled.add("qin")  # the reviews are AS-3
    await fix.fault()
    await fix.step()
    fix.fx = fix.service()  # a stored cause goes straight to start_fix
    await fix.fx.start()
    fix.fx._task.cancel()
    await fix.step()
    assert len(fix.engine.reqs) == 1 and await fix.jobs() == 1
    fix.fx = fix.service()
    await fix.start()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("building", 1) and await fix.jobs() == 1
    await fix.job(fix.worker())
    fix.fx = fix.service()
    await fix.start()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("review", 1) and await fix.jobs() == 1 and len(fix.engine.reqs) == 1
    fix.untouched()


@pytest.mark.parametrize("state", ["cloning", "running"])
async def test_as2_restart_in_a_task(fix, state):
    """The process dies with the task live: `recover` ends it as interrupted, which uses the attempt (spec 6.4); one task stays live."""
    await fix.fault()
    await fix.start()
    await fix.db.execute("UPDATE code_tasks SET status=?1", state)
    await fix.svc.recover()
    fix.fx = fix.service()
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("cause", 1) and await fix.jobs() == 1
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("building", 2) and await fix.jobs() == 2
    assert [r["status"] for r in await fix.db.fetch("SELECT status FROM code_tasks ORDER BY code")] == ["failed", "running"]


async def test_as2_cost(fix):
    await fix.fault()
    rid = "a" * 32
    await fix.db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, started_at) VALUES (?1,1,'triage','ok',"
                         "'2026-01-01T00:00:00.000Z')", rid)
    await spend(fix, f"{rid}:0", 5_000_000)
    await fix.start()
    await fix.db.execute("DELETE FROM usage_events")
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    fix.ctx.budget._today = (None, 0)
    await spend(fix, "other", 10_000)
    await fix.start()
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0 and (await fix.group())["status"] == "fault"
    fix.ctx.loopguard = None
    await used(fix, 5)  # the sixth of the day
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0 and (await fix.group())["status"] == "fault"


@pytest.mark.parametrize("sql", ["UPDATE code_tasks SET status='cancelled'", "DELETE FROM code_tasks"])
async def test_as2_orphan(fix, sql):
    await fix.fault()
    await fix.start()
    await fix.db.execute(sql)
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["park_reason"]) == ("parked", "cancelled") and (await fix.tasks())[0]["state"] == "failed"


# ---- AS-3: the reviews and the rework
async def test_as3_off(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await fix.set("fixes.enabled", "off")
    await steps(fix, 3)
    assert reviews(fix) == [] and (await fix.group())["status"] == "review"
    await fix.set("fixes.enabled", "on")
    await steps(fix, 2)
    await fix.set("fixes.enabled", "off")  # both verdicts are in
    await steps(fix, 3)
    assert h.calls == [] and (await fix.row())["error"] == "review_wait"


async def test_as3_restart(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await fix.step()
    await fix.db.execute("INSERT INTO fix_runs (run_id, group_id, role, started_at) VALUES (?1,1,'security','2027-01-10T03:00:00.000Z')",
                         "e" * 32)  # died with the process
    fix.fx = fix.service()
    await fix.fx.start()
    fix.fx._task.cancel()
    assert h.calls == []
    await steps(fix, 1)
    assert await fix.db.fetchval("SELECT status FROM fix_runs WHERE run_id=?1", "e" * 32) == "cut"
    assert [r.agent_id for r in reviews(fix)] == ["qin", "anan"] and h.calls == []
    await steps(fix, 2)
    assert (await fix.group())["status"] == "pr" and len(h.of("POST")) == 1


async def test_as3_cost(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await spend(fix, "CT-DEV-0001", 5_000_000)
    await steps(fix, 2)
    await fix.db.execute("DELETE FROM usage_events")
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    fix.ctx.budget._today = (None, 0)
    await spend(fix, "other", 10_000)
    await steps(fix, 2)
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await steps(fix, 2)
    assert reviews(fix) == [] and h.calls == [] and (await fix.group())["status"] == "review"


@pytest.mark.parametrize("gone", ["reviewer", "branch", "workspace"])
async def test_as3_orphan(fix, gone):
    h = hub(fix)
    await proven(fix, OK, OK, OK, OK)
    if gone == "reviewer":
        fix.s.disabled.update({"qin", "anan"})
    elif gone == "branch":  # what _prepare writes when the fork branch or its PR is gone
        await fix.db.execute("UPDATE code_tasks SET status='closed', error='task_closed', pr_number=7")
    else:
        W.rm("CT-DEV-0001")
    for wait in (0, 61, 301, 90_000):
        fix.clock.t += timedelta(seconds=wait)
        await fix.step()
    g = await fix.group()
    assert g["status"] == "parked" and h.calls == [] and reviews(fix) == []
    (t,) = await fix.tasks()
    assert (t["qa"], t["sec"]) == (None, None)


# ---- AS-4: the live mark
async def test_as4_off(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    await fix.set("fixes.enabled", "off")
    await fix.fx.stop("founder", None, "discord:1")
    await deployed(fix, h, msha)
    assert (await fix.group())["status"] == "live"  # still recorded


async def test_as4_restart(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    await deployed(fix, h, msha)
    at = (await fix.tasks())[0]["deployed_at"]
    fix.clock.t += timedelta(hours=1)
    fix.fx = fix.service()
    await steps(fix, 3)
    assert (await fix.tasks())[0]["deployed_at"] == at and len(await fix.posts("1:live%")) == 2  # once: thread and HQ


async def test_as4_cost(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    calls = len(fix.engine.reqs)
    await spend(fix, CODE, 5_000_000)
    await deployed(fix, h, msha)
    assert (await fix.group())["status"] == "live" and len(fix.engine.reqs) == calls


async def test_as4_orphan(fix):
    """`not_live` is never `live`."""
    h = await pr_open(fix)
    msha = await merge(fix, h)
    fix.clock.t += timedelta(hours=3)
    await watch(fix)
    await steps(fix, 2)
    await deployed(fix, h, msha)
    assert (await fix.group())["park_reason"] == "not_live" and (await fix.tasks())[0]["deployed_at"] is None
    assert await fix.posts("1:live%") == []


# ---- AS-5: stop and revert
async def test_as5_off(fix):
    """Runs while off or stopped, for each bad fix."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await bad_fix(fix, {"core/tasks/b.py": "B = 2\n"}, event="sub.failed")
    await fix.set("fixes.enabled", "off")
    await fix.fx.stop("founder", None, "discord:1")
    await feed(fix)
    await feed(fix, "sub.failed")
    await steps(fix, 4)
    assert len(h.opened()) == 2 and await pings(fix) == ["1:stopped:1", "2:stopped:1"]


@pytest.mark.parametrize("after", [0, 1, 2])
async def test_as5_restart(fix, after):
    """One revert and one ping per bad fix, whichever tick the process dies after."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    fix.fx.on_signal(sig(event="add.failed", at=FX._iso(fix.clock.t + timedelta(seconds=60))))
    await steps(fix, after)
    fix.fx = fix.service()
    if not after:  # the signal died with the process: it comes again
        await feed(fix)
    await steps(fix, 3)
    fix.fx = fix.service()
    await feed(fix)
    await steps(fix, 3)
    assert len(h.opened()) == 1 and len(await reverts(fix)) == 1 and await pings(fix) == ["1:stopped:1"]


async def test_as5_cost(fix):
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await spend(fix, "other", 50_000_000)
    await feed(fix)
    await steps(fix, 3)
    assert len(h.opened()) == 1 and fix.engine.reqs == [] and await fix.jobs() == 0


async def test_as5_orphan(fix):
    """Already reverted: no PR."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 1\n"})
    await feed(fix)
    await steps(fix, 3)
    assert h.opened() == [] and (await reverts(fix))[0]["error"] == "already_reverted"


# ---- AS-6: the Discord posts
async def test_as6_off(fix):
    """The stop notice is still sent while fixing is off."""
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await fix.set("fixes.enabled", "off")
    await feed(fix)
    rooms = Rooms()
    await surface(fix.db, rooms).drain()
    assert any("หยุดการแก้อัตโนมัติแล้ว" in t for t in rooms.texts(555))


async def test_as6_restart(fix):
    """Delivered, but the process died before it knew: the row is sent again with the same nonce, and Discord keeps one message."""
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await feed(fix)
    rooms, clock = Rooms(), Ahead()
    rooms.chan(555).lost = [error()]
    await surface(fix.db, rooms).drain()
    (row,) = await fix.db.fetch("SELECT key, nonce, status, tries FROM fix_posts WHERE key='1:stopped:1'")
    assert (row["status"], row["tries"], [m["nonce"] for m in rooms.chan(555).sent]) == ("unsent", 1, [row["nonce"]])
    clock.add(61)
    await surface(fix.db, rooms, clock).drain()  # a new process
    assert await fix.db.fetchval("SELECT status FROM fix_posts WHERE key='1:stopped:1'") == "sent"
    assert [m["nonce"] for m in rooms.chan(555).sent] == [row["nonce"]]


async def test_as6_cost(fix):
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await feed(fix)
    calls = len(fix.engine.reqs)
    await surface(fix.db, Rooms()).drain()
    assert len(fix.engine.reqs) == calls


async def test_as6_orphan(fix):
    """The channel is gone: the rows are given up, the fix state still moves."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await feed(fix)
    rooms = Rooms()
    rooms.chan(555).fail = [FORBIDDEN] * 20
    await surface(fix.db, rooms).drain()
    await steps(fix, 3)
    assert await fix.db.fetchval("SELECT count(*) FROM fix_posts WHERE place='hq' AND status='unsent'") == 0
    assert len(h.opened()) == 1


# ======================================================================================================================
# End to end through the real entry points
# ======================================================================================================================
SENTINEL = "PrivateCustomerName"
EVENT = "add.failed"
TRIAGE = "fault: ฟังก์ชันบวกเลขคำนวณผิดแน่นอน"
CAUSE_TEXT = "ฟังก์ชัน add ลบแทนที่จะบวกเลขสองตัว"
CAUSE_REPLY = f"files: core/tasks/ports.py\ncause: {CAUSE_TEXT}"
ACCEPT = "accept: ตรวจแล้วไม่พบปัญหา"
FOUNDER = HUMAN


class Model(H.Prov):
    """The scripted model: the role is read from the real prompt file the engine sends as the system text."""

    def __init__(self):
        super().__init__()
        self.calls, self.gate, self.cause_reply, self.verdict = [], {}, CAUSE_REPLY, ACCEPT

    async def stream(self, *, model, system, messages, tools, **kw):
        system = system if isinstance(system, str) else json.dumps(system, ensure_ascii=False)
        role = next((r for r, mark in (("triage", "You sort one kind of warning"), ("cause", "You find the cause of one fault"),
                                       ("qa", "You check a change to this bot"), ("security", "You check the security of a change"))
                     if mark in system), None)
        if role is None:
            async for ev in super().stream(model=model, system=system, messages=messages, tools=tools, **kw):
                yield ev
            return
        text = "".join(m.content for m in messages)
        self.calls.append((role, list(tools or ()), text))
        if role in self.gate:
            await self.gate[role].wait()
        if role == "triage":
            reply = TRIAGE if f"event: {EVENT}" in text else "notice: รายงานการทำงานปกติ"
        else:
            reply = self.cause_reply if role == "cause" else self.verdict
        yield StreamEvent("text", text=reply)
        yield StreamEvent("usage", usage=Usage(5, 5))


class Real:
    """The bot as `python -m core` builds it, twice or more over one database and one Discord."""

    def __init__(self, tmp_path, remote, monkeypatch):
        self.tmp, self.remote, self.mp = tmp_path, remote, monkeypatch
        self.model, self.world, self.run = Model(), H.World(), None
        self.hub = Gh(types.SimpleNamespace(remote=remote))
        self.jobs, self.worker_gate, self.head = 0, None, "0" * 39 + "1"
        self.platform = sys.platform
        root = tmp_path / "root" / ".git"
        root.mkdir(parents=True)
        venv = tmp_path / "venv" / "bin"
        venv.mkdir(parents=True)
        (venv / "python").write_text("")
        monkeypatch.setattr(H, "World", lambda: self.world)
        monkeypatch.setattr(FX, "TICK_S", 0.05)
        # two parts that cannot run on this fake host would log a real ERROR at every start, and a new ERROR after a deploy reverts
        # the fix (spec 10.2): no cgroups here, and the fake Discord cannot take the spend report
        monkeypatch.setattr(cgroup, "setup", lambda: False)
        monkeypatch.setattr(SpendReport, "start", lambda self: None)
        monkeypatch.setattr(S, "WATCH_S", 0.1)
        monkeypatch.setattr(S, "CHECK_S", 0)
        monkeypatch.setattr(S, "get_backend", lambda *a: Be(tmp_path / "data"))
        real = self

        async def run_job(runner, row):  # the job subprocess, in this process with a fake worker
            pl = row["payload"]
            pl = json.loads(pl) if isinstance(pl, str) else pl
            real.jobs += 1
            while real.worker_gate is not None and not real.worker_gate.is_set():
                if runner._stopping:  # a killed job process: cancelled, and on_done still runs
                    done = await jobs_repo.finish(runner.pool, str(row["id"]), "cancelled", None, None, None)
                    return await runner._kinds[row["kind"]].on_done(done)
                await asyncio.sleep(0.02)

            def worker(x):
                # a rework round must change something
                for rel, text in {"core/tasks/ports.py": FIXED + "# round\n" * (real.jobs - 1), pl["fix"]["test_path"]: GOOD_TEST}.items():
                    Path(x.src, rel).parent.mkdir(parents=True, exist_ok=True)
                    Path(x.src, rel).write_text(text)
                return {"ok": True}
            sys.platform = real.platform
            try:
                res = await acode(pl, lambda m: None, worker=worker, backend=real.ctx.code.backend)
            finally:
                sys.platform = "linux"
            done = await jobs_repo.finish(runner.pool, str(row["id"]), "succeeded", None, None, res)
            await runner._kinds[row["kind"]].on_done(done)
        monkeypatch.setattr(PgJobRunner, "_run", run_job)
        build = S.CodeService.__init__

        def code_service(svc, ctx, **kw):
            build(svc, ctx, **kw)
            svc.environ = {"SELF_FORK_TOKEN": "github_pat_AAAAAAAAAAAA", "SELF_PR_TOKEN": "github_pat_CCCCCCCCCCCC",
                           "MCP_GITHUB_TOKEN": "github_pat_BBBBBBBBBBBB"}
            svc.sp_opener, svc.root, svc.pin_check = real.hub, tmp_path / "root", lambda: False
            svc.status_path, svc.status_owner = str(tmp_path / "status.json"), os.getuid()
        monkeypatch.setattr(S.CodeService, "__init__", code_service)

    async def boot(self):
        """Start (or restart) the process. The running checkout is `self.head`."""
        if self.run is not None:
            await self.end()
        (self.tmp / "root" / ".git" / "HEAD").write_text(self.head + "\n")
        self.run = await H.launch(self.tmp, self.mp, personas=["praw", "phupha", "tek", "qin", "anan"], prov=self.model,
                                  JOB_POLL_INTERVAL_S="0.05", OWNER_DISCORD_USER_ID=FOUNDER, SELF_APP_SLUG="emp-self",
                                  SELF_APP_BOT_ID=4242, CODE_COMMIT_EMAIL="bot@users.noreply.github.com",
                                  ARTIFACT_WORKER_VENV=self.tmp / "venv")
        assert not self.run.task.done(), "the bot refused to start"
        sys.platform = "linux"
        await self.until(lambda: self.ctx.fixes._task is not None)

    async def end(self):
        """A process exit: amain stops the jobs and closes the database; the two loops end with the event loop."""
        loops = [t for t in (self.ctx.fixes._task, self.ctx.fixes._posting, self.ctx.code._watcher, *self.ctx.fixes._busy) if t]
        for t in loops:
            t.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        await self.run.stop()

    @property
    def ctx(self):
        return self.run.app.ctx

    @property
    def db(self):
        return self.ctx.db

    async def on(self):
        for key in ("code.enabled", "code.self_enabled", "fixes.enabled"):
            await self.ctx.settings.set(key, "on", f"discord:{FOUNDER}")

    def fault(self, system="tasks", event=EVENT, level="ERROR", **fields):
        """A log call of the product, with a real exception raised inside core/."""
        try:
            FX._shift("not a time", 1)
        except ValueError as e:
            self.ctx.log.write_log(system, event, level, error=type(e).__name__, code=SENTINEL, **fields)

    async def until(self, cond, seconds=30, why=""):
        for _ in range(int(seconds / 0.05)):
            got = cond()
            got = await got if asyncio.iscoroutine(got) else got
            if got:
                return got
            await asyncio.sleep(0.05)
        groups = [dict(g) for g in await self.db.fetch("SELECT status, park_reason, event, token, attempts FROM fix_groups")] if self.run else []
        codes = [dict(r) for r in await self.db.fetch("SELECT code, status, error, deploy FROM code_tasks")] if self.run else []
        raise AssertionError(f"never happened {why}: groups={groups} code_tasks={codes} roles={[c[0] for c in self.model.calls]} "
                             f"log={self.bad_events()}")

    async def group(self, event=EVENT):
        return await self.db.fetchrow("SELECT * FROM fix_groups WHERE event=?1", event)

    async def status_is(self, *want, event=EVENT):
        async def cond():
            g = await self.group(event)
            return g if g is not None and g["status"] in want else None
        return await self.until(cond, why=f"status {want}")

    async def posted(self, text):
        return await self.until(lambda: [m for _, _, m in self.world.all if m.content and text in m.content], why=f"post {text}")

    def texts(self):
        return [(cid, m.content, bool(getattr(m.mentions, "roles", None))) for _, cid, m in self.world.all if m.content]

    def bad_events(self):
        """Errors of the fix pipeline are dropped as signals, so only the log file shows a swallowed one."""
        rows = [json.loads(x) for x in self.run.log_text().splitlines() if x.strip()]
        return [(r["event"], r.get("fields")) for r in rows
                if r["event"] in ("fix.tick_failed", "fix.run_failed", "fix.post_failed", "code.ship_failed",
                                  "code.self_watch_failed", "fix.init_failed")]

    async def merge(self, n=7):
        """A Founder squash-merges PR `n` on the remote."""
        branch = next(b for b, m in self.hub.prs.items() if m == n)
        work = str(self.tmp / f"merge{n}")
        sh("clone", "-q", "-b", "master", self.remote, work)
        sh("merge", "--squash", "-q", "origin/" + branch, cwd=work)
        sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "merge", cwd=work)
        sh("push", "-q", "origin", "master", cwd=work)
        self.hub.merged[n] = git(self, "rev-parse", "master")
        return self.hub.merged[n]

    async def deploy(self, msha):
        """The host installs the merge commit and restarts the bot."""
        self.hub.contains.add((msha, RUN_SHA))
        self.head = RUN_SHA
        await self.boot()

    async def command(self, name, *args, uid=FOUNDER):
        """The registered /fix subcommand, as Discord would call it."""
        fix = next(c for c in self.run.app.intake.commands if c.name == "fix")
        sub = next(c for c in fix.subcommands if c.name == name)
        i = self.run.interaction(ch=self.run.ch(APPROVAL), user_id=uid, roles=[APPROVER_ROLE], kind="application_command")
        await sub.callback(types.SimpleNamespace(interaction=i), *args)
        return [t for _, t, _ in i.out if t][-1]

    def sent_to_github(self):
        """Everything the fix pipeline sent out: API bodies, branch names, commit messages and authors."""
        out = [json.dumps(c[2], ensure_ascii=False) for c in self.hub.calls if c[2]]
        for ref in git(self, "for-each-ref", "--format=%(refname:short)", "refs/heads/ai").split():
            out += [ref, git(self, "log", "--format=%an %ae %cn %ce%n%B", f"master..{ref}")]
        return out


@pytest.fixture
async def real(tmp_path, remote, monkeypatch):  # noqa: F811
    sh("--git-dir=" + remote, "branch", "master", "main")  # the self base is master
    seed_tree(remote, tmp_path)
    before = sys.platform
    r = Real(tmp_path, remote, monkeypatch)
    try:
        await r.boot()
        yield r
    finally:
        for gate in (*r.model.gate.values(), r.worker_gate):
            if gate is not None:
                gate.set()
        try:
            if r.run is not None:
                await r.end()
        except BaseException as e:  # a CancelledError here would break the tests that follow
            raise AssertionError(f"the bot did not stop: {type(e).__name__}") from e
        finally:
            sys.platform = before


def assert_nothing_private(r):
    sent = r.sent_to_github()
    assert any("Fix FG-" in x for x in sent)
    for private in (SENTINEL, CAUSE_TEXT, "ฟังก์ชันบวกเลข", EVENT, "ValueError", "_shift", "ตรวจแล้วไม่พบปัญหา", "add_failed"):
        assert [x for x in sent if private in x] == [], private


async def test_startup_registers_fixes_and_switch_off_does_nothing(real):
    """The seams of the real start-up, then: with the switch off the bot behaves as before."""
    from core.discord.fix_notices import FixSurface

    ctx = real.ctx
    assert isinstance(ctx.fixes, FX.FixService) and ctx.log.fix == ctx.fixes.on_signal
    assert isinstance(ctx.fixes.surface, FixSurface) and not ctx.fixes._task.done()
    fix = next(c for c in real.run.app.intake.commands if c.name == "fix")
    assert sorted(c.name for c in fix.subcommands) == ["dismiss", "resume", "retry", "status", "stop"]
    assert await ctx.settings.get("fixes.enabled") == "off"
    assert [p for p in ("phupha", "tek", "qin", "anan") if ctx.personas.get(p) is None] == []
    assert ctx.mcp is not None and ctx.loopguard.global_rule is None  # both are read with a default, so a wrong name would be silent
    assert ctx.sinks.null() is not None and ctx.budget._day() and await ctx.budget.over_ceiling() is False
    before = len(real.texts())
    real.fault()
    await asyncio.sleep(0.5)
    for table in ("fix_groups", "fix_tasks", "fix_runs", "fix_posts", "fix_state"):
        assert await ctx.db.fetchval(f"SELECT count(*) FROM {table} WHERE {'stopped=1' if table == 'fix_state' else '1'}") == 0, table
    assert real.model.calls == [] and len(real.texts()) == before and real.hub.calls == [] and real.bad_events() == []
    # the names a model or another server may choose, judged against the real registries
    reg = ctx.fixes._registered
    assert reg("tool", next(iter(ctx.tools._tools))) is True and reg("tool", "nope") is False
    assert reg("provider", "google") is True and reg("service", "nope") is False


async def test_e2e_log_line_to_live_recurrence_stop_revert(real):
    """Run 1: one log call, then nothing but the bot's own loop, a Founder's merge and a restart."""
    await real.on()
    real.fault()
    g = await real.status_is("pr")
    assert g["system"] == "tasks" and g["verdict"] == "fault" and g["token"] == "ValueError:fixes:_shift" and g["attempts"] == 1
    assert [c[0] for c in real.model.calls if f"event: {EVENT}" in c[2]] == ["triage", "cause", "qa", "security"]
    assert all(tools == [] for _, tools, _ in real.model.calls) and real.jobs == 1
    # the spend of fix runs is found by the budget query of spec 11.3: the engine stores run_id as the ref
    refs = await real.db.fetch("SELECT ref, cost_micro_usd FROM usage_events WHERE substr(ref,1,32) IN (SELECT run_id FROM fix_runs)")
    assert len(refs) >= 4, refs
    fg, branch = f"FG-{g['id']}", next(iter(real.hub.prs))
    await real.posted("เปิด PR #7")
    await real.posted("PR #7 รอ Founder ตรวจและ merge")
    assert git(real, "show", f"{branch}:core/tasks/ports.py") == FIXED.strip()
    assert git(real, "show", "master:core/tasks/ports.py") == OLD.strip()  # nothing merged without a Founder
    msha = await real.merge()
    await real.status_is("merged")
    await real.deploy(msha)
    await real.status_is("live")
    await real.posted("แก้เสร็จและใช้งานจริงแล้ว")
    assert await S.fix_stopped(real.db) is False
    real.fault()  # it comes back
    g = await real.status_is("parked")
    assert g["park_reason"] == "recurred" and await S.fix_stopped(real.db) is True
    await real.posted("หยุดการแก้อัตโนมัติแล้ว")
    await real.posted(f"เพื่อย้อนการแก้ของ {fg}")
    assert len(real.hub.opened()) == 2 and real.jobs == 1
    revert = next(b for b in real.hub.prs if "revert" in b)
    assert git(real, "show", f"{revert}:core/tasks/ports.py") == OLD.strip()
    # posts: HQ opener first, the thread in order, a mention only on the stop notice
    said = [(cid == APPROVAL, t, p) for cid, t, p in real.texts()]
    order = ("พบข้อผิดพลาดใหม่", "ภูผาตรวจแล้ว", "เทคพบสาเหตุ", "เปิด PR #7", "รอ Founder ตรวจ", "PR #7 merge แล้ว", "ใช้งานจริงแล้ว",
             "หยุดการแก้อัตโนมัติแล้ว", "เพื่อย้อนการแก้", "PR #8 ที่ย้อนการแก้")
    at = [next((i for i, (_, t, _) in enumerate(said) if mark in t), None) for mark in order]
    assert None not in at and at == sorted(at), list(zip(order, at))
    assert said[at[0]][0] is True and said[at[1]][0] is False and said[at[7]][0] is True
    assert [t for _, t, p in said if p and (fg in t or "PR #" in t)] == [said[at[7]][1]]
    assert_nothing_private(real)
    assert real.bad_events() == []


async def test_e2e_founder_commands_in_the_middle(real):
    """Run 2: /fix stop during the review, status, resume, dismiss while busy, then stop again after live: still reverted."""
    real.model.gate["qa"] = asyncio.Event()
    await real.on()
    assert "เฉพาะ Founder" in await real.command("stop", uid=HUMAN + 1)
    real.fault()
    gid = (await real.status_is("review"))["id"]
    await real.until(lambda: any(c[0] == "qa" for c in real.model.calls))
    assert await real.command("stop") == "หยุดการแก้อัตโนมัติแล้ว" and await real.command("stop") == "หยุดอยู่แล้ว"
    real.model.gate.pop("qa").set()
    await asyncio.sleep(1)
    assert (await real.group())["status"] == "review" and real.hub.calls == []
    assert git(real, "for-each-ref", "--format=%(refname:short)", "refs/heads/ai") == ""
    status = await real.command("status")
    assert "Founder สั่งหยุด" in status and f"FG-{gid} review" in status and "วันนี้แก้ 1/5" in status and SENTINEL not in status
    assert await real.command("resume") == "เปิดการแก้อัตโนมัติแล้ว"
    await real.status_is("pr")
    assert "กำลังทำงานอยู่" in await real.command("dismiss", gid) and (await real.group())["status"] == "pr"
    msha = await real.merge()
    await real.status_is("merged")
    await real.deploy(msha)
    await real.status_is("live")
    assert await real.command("stop") == "หยุดการแก้อัตโนมัติแล้ว"
    real.fault()
    g = await real.status_is("parked")
    assert g["park_reason"] == "recurred"
    await real.posted(f"เพื่อย้อนการแก้ของ FG-{gid}")
    assert await real.db.fetchval("SELECT reason FROM fix_state") == "founder"  # the first reason stays
    assert "กำลังย้อนโค้ดอยู่" in await real.command("retry", gid)  # its revert PR still waits for a Founder
    await real.merge(8)
    assert git(real, "show", "master:core/tasks/ports.py") == OLD.strip()

    async def retried():
        return await real.command("retry", gid) == f"FG-{gid} จะถูกตรวจใหม่"
    await real.until(retried, why="retry after the revert is merged")
    await asyncio.sleep(0.5)
    assert (await real.group())["status"] == "new"  # stopped: nothing starts
    assert await real.command("dismiss", gid) == f"ปิด FG-{gid} แล้ว" and len(real.hub.opened()) == 2 and real.jobs == 1
    assert_nothing_private(real)
    assert real.bad_events() == []


async def test_e2e_guarded_fault_waits_for_founder(real):
    real.model.cause_reply = f"files: core/code/fix_checks.py\ncause: {CAUSE_TEXT}"
    await real.on()
    real.fault()
    g = await real.status_is("parked")
    assert g["park_reason"] == "guarded" and real.jobs == 0 and real.hub.calls == []
    await real.posted("ต้องแก้ในส่วนที่คุ้มครองไว้")
    assert [p for _, t, p in real.texts() if "คุ้มครอง" in t] == [True]


@pytest.mark.parametrize("state", ["triage", "cause", "building", "review", "pr"])
async def test_e2e_process_restart_at_each_state(real, state):
    """A real restart while each step is running: the fix still ends in one PR, with at most one more attempt."""
    if state == "building":
        real.worker_gate = asyncio.Event()
    elif state != "pr":
        real.model.gate["qa" if state == "review" else state] = asyncio.Event()
    await real.on()
    real.fault()
    role = {"review": "qa", "building": None}.get(state, state)
    if state == "pr":
        await real.status_is("pr")
    else:
        await real.until(lambda: real.jobs if role is None else any(c[0] == role and f"event: {EVENT}" in c[2] for c in real.model.calls))
    await real.end()  # the step is still running when the process goes
    real.run, real.worker_gate = None, None
    real.model.gate.clear()
    await real.boot()
    g = await real.status_is("pr")
    assert g["attempts"] == (2 if state == "building" else 1) and len(real.hub.opened()) == 1
    assert await real.db.fetchval("SELECT count(*) FROM code_tasks WHERE status NOT IN ('failed','cancelled')") == 1
    await asyncio.sleep(0.5)
    assert len([t for _, t, _ in real.texts() if "พบข้อผิดพลาดใหม่" in t and EVENT in t]) == 1
    assert len([t for _, t, _ in real.texts() if "เปิด PR #7" in t]) == 1 and len([t for _, t, _ in real.texts() if "รอ Founder ตรวจ" in t]) == 1


# ---- the "also try" list
async def test_burst_of_a_thousand_signals(real):
    import threading

    real.model.gate["triage"] = asyncio.Event()
    await real.on()

    def burst():
        for _ in range(100):
            real.fault()
    threads = [threading.Thread(target=burst) for _ in range(10)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        await asyncio.sleep(0.01)

    async def counted():
        g = await real.group()
        return g is not None and g["hits"] == 1000
    await real.until(counted, why="1000 hits")
    assert await real.db.fetchval("SELECT count(*) FROM fix_groups WHERE event=?1", EVENT) == 1
    assert await real.db.fetchval("SELECT count(*) FROM fix_runs WHERE status='running'") <= 1
    real.model.gate.pop("triage").set()
    await real.status_is("pr")
    assert len([c for c in real.model.calls if c[0] == "triage" and f"event: {EVENT}" in c[2]]) == 1 and real.jobs == 1


async def test_same_fault_from_two_loggers_does_not_revert_a_good_fix(real):
    """The product logs the fault and a `core.*` library logger logs the same exception: after the fix both are quiet or both are the
    old fault. A second group for it, first seen before the fix, must not count as a new error."""
    import logging

    def both():
        real.fault()
        try:
            FX._shift("not a time", 1)
        except ValueError:
            logging.getLogger("core.tasks.ports").exception("add.crashed for %s", SENTINEL)
    await real.on()
    both()
    await real.status_is("pr")
    assert [g["event"] for g in await real.db.fetch("SELECT event FROM fix_groups WHERE event LIKE 'add.%' ORDER BY event")] \
        == ["add.crashed", "add.failed"]
    msha = await real.merge()
    await real.status_is("merged")
    await real.deploy(msha)
    await real.status_is("live")
    try:
        FX._shift("not a time", 1)
    except ValueError:
        logging.getLogger("core.tasks.ports").exception("add.crashed for %s", SENTINEL)
    await asyncio.sleep(1)
    assert await S.fix_stopped(real.db) is False and (await real.group())["status"] == "live"


async def test_fault_inside_the_fix_service_makes_no_signal(real):
    boom = {"n": 0}
    real_store = real.ctx.fixes._store

    async def store(*a):
        if a[1] == EVENT:
            boom["n"] += 1
            raise RuntimeError("inside")
        return await real_store(*a)
    real.ctx.fixes._store = store
    await real.on()
    real.fault()
    await real.until(lambda: boom["n"] == 1)
    await asyncio.sleep(0.3)
    assert await real.db.fetchval("SELECT count(*) FROM fix_groups WHERE system='fixes' OR event LIKE 'fix.%'") == 0
    assert not real.ctx.fixes._task.done()
    real.ctx.fixes._store = real_store
    real.fault()
    await real.status_is("pr")


async def test_new_error_is_not_lost_when_the_database_is_locked_once(fix):
    """AS-5 and plan 9: a new ERROR inside the 30 minutes stops fixing, also when the first try to stop meets a locked database."""
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    real_bad, calls = fix.fx._bad_fix, []

    async def locked(*a):
        calls.append(a)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return await real_bad(*a)
    fix.fx._bad_fix = locked
    await feed(fix, "brand.new_error")
    await feed(fix, "brand.new_error")  # it keeps happening
    await steps(fix, 3)
    assert calls and await S.fix_stopped(fix.db), "a new error after a deploy was dropped for good: fixing never stopped"


async def test_recurrence_is_seen_on_the_next_signal_after_a_locked_database(fix):
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    real_bad, calls = fix.fx._bad_fix, []

    async def locked(*a):
        calls.append(a)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return await real_bad(*a)
    fix.fx._bad_fix = locked
    await feed(fix)
    await feed(fix)
    assert (await fix.group())["park_reason"] == "recurred" and await S.fix_stopped(fix.db)


async def test_thai_text_at_the_length_limits(real):
    real.model.cause_reply = "files: core/tasks/ports.py\ncause: " + "ก้" * 150
    real.model.verdict = "return: " + "ผู้" * 133 + "ว"
    await real.on()
    real.fault()
    g = await real.status_is("parked")  # both return twice: rejected
    assert g["park_reason"] == "rejected" and len(g["cause"]) == 300 and real.jobs == 2 and real.hub.calls == []
    await real.posted("ผู้ตรวจไม่ผ่านสองครั้ง")
    back = (await real.posted("ผู้ตรวจส่งงานกลับไปแก้"))[0].content
    assert len(back) <= 2000 and await real.db.fetchval("SELECT max(length(text)) FROM fix_posts") <= 1800
    assert await real.db.fetchval("SELECT length(findings) FROM fix_tasks") <= 1000
    assert real.bad_events() == []


# ---- the overflow row of spec 4.2 step 5, at the watch of spec 10.2
async def overflow(fix, caught="E10"):
    """Eleven exception classes from one log call: the eleventh is counted in the row `other`. No model runs meanwhile."""
    gh(fix)
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    for n in range(11):
        fix.fx.on_signal(sig(event="add.failed", at=FX._iso(fix.clock.t), error=f"E{n}"))
        await fix.step()
    tokens = [r["token"] for r in await fix.db.fetch("SELECT token FROM fix_groups ORDER BY id")]
    assert len(tokens) == 11 and tokens[-1] == "other" and caught not in tokens


async def test_known_overflow_fault_is_not_a_new_error_after_a_deploy(fix):
    await overflow(fix)
    gid, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"}, event="sub.failed")
    fix.fx = fix.service()  # the deploy restarts the process
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await feed(fix, "add.failed", error="E10")  # seen before the deploy, counted under `other`
    assert not await S.fix_stopped(fix.db), "a fault that already has its row stopped fixing and reverted a good fix"
    assert (await fix.group(gid))["status"] == "live"


async def test_recurrence_of_a_fix_of_the_overflow_row_is_seen(fix):
    await overflow(fix)
    gid, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"}, event="sub.failed")
    await fix.db.execute("DELETE FROM fix_groups WHERE token='other'")
    await fix.db.execute("UPDATE fix_groups SET event='add.failed', token='other' WHERE id=?1", gid)  # the fix of the overflow row
    fix.clock.t += timedelta(hours=1)  # past the 30 minutes: only recurrence can catch it
    await feed(fix, "add.failed", error="E10")
    assert (await fix.group(gid))["park_reason"] == "recurred" and await S.fix_stopped(fix.db), "the fault came back and was not seen"
