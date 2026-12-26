"""TASK-098 T98-07: QA lenses in the project flow (spec 3.1, 3.2, 4.5 to 4.10, section 11 rows AS-3 to AS-5)."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from test_report import Log
from test_rounds import F, Engine, Gw, Outside, Personas, Surface, _no, active, cards, put, task, wt

from core.config import PROJECT_ROOT
from core.interfaces import AgentResult, Usage
from core.projects.cost import Cost
from core.projects.docs import Docs
from core.projects.lensflow import LensFlow
from core.projects.repo import ProjectRepo
from core.projects.rounds import Rounds, digest
from core.projects.runner import Runner
from core.projects.service import Projects

PLAIN = ("facts", "user")  # what the rule picks for the plain work below


def plain(num=1, **kw):
    return wt(num, title="Plain task", **kw)  # "Task 1" would be a figure


class Settings:
    def __init__(self):
        self.v, self.off = {"projects.enabled": "on", "library.drive_founder": "r" * 12, "qa.lenses": "on"}, set()

    async def get(self, key):
        return self.v[key]

    def is_disabled(self, pid):
        return pid in self.off


def finding(level="must_fix", **kw):
    return {"level": level, "place": "Row 1", "problem": "Wrong", "how": "Read it", **kw}


class Scripted(Engine):
    """Rounds end with `done`, checks accept, a lens hands in `found[lens]` (a list, an error string or a function)."""
    def __init__(self, px):
        super().__init__(px)
        self.found, self.result, self.hold, self.check = {}, "The plain result", None, {"action": "accept"}

    async def run(self, req):
        self.reqs.append(req)
        r = await self.px.repo.run(req.run_id)
        if r["kind"] == "lens":
            got = self.found.get(r["lens"], [])
            if callable(got):
                got = got()
            if self.hold:
                await self.hold.wait()
            if isinstance(got, str):
                return AgentResult(False, "", [], Usage(), [], req.run_id, got)
            step = {"action": "findings", "findings": got}
        else:
            step = {"action": "done", "result": self.result} if r["kind"] == "round" else self.check
        assert await self.px.repo.set_step(req.run_id, step)
        return AgentResult(True, "", [], Usage(), [], req.run_id, None)

    def lenses_run(self):
        return [r.system_extra.split("\n# ")[1].split(" /")[0] for r in self.reqs if r.last_tool == "project_findings"]


class Board(Surface):
    async def post_card(self, c):
        return 1


def clean(px):
    """The runner swallows step errors: a tick test that does not look would pass over a broken step."""
    assert [x for x in px.ctx.log.lines if x[0][1] == "project.tick_failed"] == []


def build(db, settings=None):
    """One process: everything new, only the database stays."""
    async def initial(persona, text):
        return [NS(name=n) for n in px.builtin]
    ctx = NS(db=db, settings=settings or Settings(), personas=Personas(), sinks=NS(null=lambda: "null"), surface="discord", mcp=None,
             tools_builtin=NS(initial=initial), log=Log(), budget=NS(over_ceiling=lambda: _no()), loopguard=None,
             config=NS(prompts_dir=str(PROJECT_ROOT / "prompts"), agent_max_tool_rounds=8, agent_max_concurrency=4))
    px = Projects(ctx)
    px.builtin = ["web_search", "calc"]
    px.repo, px.surface, px.cost, px.outside = ProjectRepo(db, 30), Board(), Cost(px), Outside()
    px.docs, px.rounds, px.lensflow, px.runner = Docs(px), Rounds(px), LensFlow(px), Runner(px)

    async def nothing(*a):
        pass
    px.codewatch, px.closing = NS(poll=nothing, start=nothing), NS(run=nothing)
    ctx.engine, ctx.mcp = Scripted(px), Gw()
    return px


@pytest.fixture
def px(db):
    return build(db)


async def checked(px, *tasks, **kw):
    """A project whose task 1 has passed its round and its first check."""
    pid = await active(px, *(tasks or (plain(),)), **kw)
    await again_checked(px, pid)
    return pid


async def again_checked(px, pid):
    for kind in ("round", "check"):
        await px.rounds.run((await task(px, pid))["id"], kind)


async def lenses(px, pid, *only, num=1):
    """Run the lenses of the open pass that have no verdict, one after the other."""
    t = await task(px, pid, num)
    for r in await px.repo.lens_rows(t["id"], t["lens_pass"]):
        if r["verdict"] is None and (not only or r["lens"] in only):
            await px.lensflow.run(t["id"], r["lens"])
    return await task(px, pid, num)


async def rows(px, pid, n=None):
    return await px.repo.lens_rows((await task(px, pid))["id"], n)


async def verdicts(px, pid):
    t = await task(px, pid)
    return {r["lens"]: r["verdict"] for r in await rows(px, pid, t["lens_pass"])}


async def run_rows(px, kind="lens"):
    return await px.ctx.db.fetch("SELECT * FROM project_runs WHERE kind=?1 ORDER BY rowid", kind)


async def due_now(px):
    await px.ctx.db.execute("UPDATE project_lenses SET next_at=NULL")


async def ticks(px, until, n=200):
    for _ in range(n):
        await px.runner.tick()
        assert len(px.runner.flight) <= 3
        await asyncio.sleep(0.01)
        px.runner.ended.clear()  # no GAP_S wait in a test
        clean(px)
        if await until():
            return
    raise AssertionError("did not get there")


# ---- 3.1: from the check to done ------------------------------------------------------------------------------------------
async def test_switch_off_is_one_check_as_today(px):
    px.ctx.settings.v["qa.lenses"] = "off"
    pid = await checked(px)
    t = await task(px, pid)
    assert (t["status"], t["lens_open"], t["lens_pass"]) == ("done", 0, 0) and await rows(px, pid) == [] and len(px.ctx.engine.reqs) == 2


async def test_accept_opens_a_pass_and_no_document_yet(px):
    pid = await checked(px)
    t = await task(px, pid)
    assert (t["status"], t["lens_open"], t["lens_pass"]) == ("reviewing", 1, 1) and await verdicts(px, pid) == dict.fromkeys(PLAIN)
    assert px.ctx.mcp.calls == [] and px.surface.said == []


async def test_all_accept_is_done_and_suggestions_only_too(px):
    px.ctx.engine.found = {"user": [finding("suggestion")]}
    pid = await checked(px)
    await lenses(px, pid, "facts")
    assert (await task(px, pid))["status"] == "reviewing"  # one is still open
    t = await lenses(px, pid)
    assert (t["status"], t["lens_open"], t["lens_returns"]) == ("done", 0, 0) and await verdicts(px, pid) == dict.fromkeys(PLAIN, "accept")
    assert [c[0] for c in px.ctx.mcp.calls].count("create_drive_folder") == 1 and "T1 done" in px.surface.said[-1][1]
    assert [r["status"] for r in await run_rows(px)] == ["ok", "ok"]


async def test_two_closes_at_once_give_one_result(px):
    pid = await checked(px)
    t = await task(px, pid)
    await px.ctx.db.execute("UPDATE project_lenses SET verdict='accept'")
    await asyncio.gather(px.lensflow.close(t["id"]), px.lensflow.close(t["id"]), LensFlow(px).close(t["id"]))
    assert (await task(px, pid))["status"] == "done" and sum("T1 done" in s for _, s in px.surface.said) == 1


async def test_one_return_holds_all_must_fix_of_the_pass(px):
    px.ctx.engine.found = {"facts": [finding(place="A", problem="one"), finding(place="B", problem="two"), finding("suggestion", problem="SUGG")],
                           "user": [finding(place="C", problem="three")]}
    pid = await checked(px)
    t = await lenses(px, pid)
    assert (t["status"], t["lens_open"], t["lens_returns"], t["returns"]) == ("ready", 0, 1, 0)
    assert t["feedback"].startswith("Reviewers found 3 points to fix.") and all(w in t["feedback"] for w in ("one", "two", "three", "A", "C"))
    assert "SUGG" not in t["feedback"] and "Facts and sources" in t["feedback"]
    said = [s for _, s in px.surface.said if "reviewers found" in s]
    assert len(said) == 1 and "found 3 points" in said[0] and "Facts and sources, The user's view" in said[0]
    await px.rounds.run(t["id"], "round")
    sent = px.ctx.engine.reqs[-1].text
    assert "Findings of the reviewers" in sent and "three" in sent and "SUGG" not in sent and "The plain result" in sent


async def test_two_reworks_then_stuck_and_try_again_resets(px):
    px.ctx.engine.found = {"facts": [finding()]}
    pid = await checked(px)
    for n in (1, 2):
        t = await lenses(px, pid)
        assert (t["status"], t["lens_returns"], t["returns"]) == ("ready", n, 0)
        await again_checked(px, pid)
    t = await lenses(px, pid)
    assert (t["status"], t["reason"], t["lens_returns"], t["lens_open"]) == ("stuck", "lens_open", 2, 0) and "Wrong" in t["feedback"]
    c = (await cards(px, pid, "stuck"))[0]
    assert await px.repo.retry(c["id"], F, "go") == "ok"
    t = await task(px, pid)
    assert (t["status"], t["lens_returns"], t["lens_pass"]) == ("ready", 0, 3)


async def test_round_limit_at_close(px):
    px.ctx.engine.found = {"facts": [finding()]}
    pid = await checked(px)
    await put(px, pid, rounds=12)
    t = await lenses(px, pid)
    assert (t["status"], t["reason"], t["lens_returns"]) == ("stuck", "round_limit", 1)


async def test_next_pass_runs_facts_the_objectors_and_what_is_new(px):
    px.ctx.engine.found = {"user": [finding()]}
    pid = await checked(px)
    await lenses(px, pid)
    px.ctx.engine.found, px.ctx.engine.result = {}, "Now it names a price of 5 baht"  # brings `figures` in
    await again_checked(px, pid)
    assert list(await verdicts(px, pid)) == ["facts", "figures", "user"]
    px.ctx.engine.found = {"figures": [finding()]}
    await lenses(px, pid)
    await again_checked(px, pid)
    assert list(await verdicts(px, pid)) == ["facts", "figures"]  # `user` accepted in pass 2


async def test_owner_step_after_the_lenses(px):
    pid = await checked(px, plain(outside={"kind": "owner", "what": "send it"}))
    assert await cards(px, pid, "owner") == []
    t = await lenses(px, pid)
    assert (t["status"], t["lens_open"]) == ("waiting_owner", 0) and len(await cards(px, pid, "owner")) == 1


async def test_no_check_during_a_pass(px):
    pid = await checked(px)
    t = await task(px, pid)
    await px.rounds.run(t["id"], "check")  # start test
    assert len(px.ctx.engine.reqs) == 2
    assert await px.repo.begin_run("e" * 32, pid, "check", t["id"])
    assert await px.repo.set_step("e" * 32, {"action": "return", "note": "late"})
    await px.rounds.settle("e" * 32, None, "")  # settle: discarded
    t = await task(px, pid)
    assert (t["status"], t["lens_open"], t["returns"]) == ("reviewing", 1, 0) and (await px.repo.run("e" * 32))["status"] == "ok"
    await ticks(px, lambda: done(px, pid))  # queue: only the lenses run
    assert [r["kind"] for r in await run_rows(px, "check")] == ["check", "check"]


async def done(px, pid):
    return (await task(px, pid))["status"] == "done"


async def test_unreadable_switch_leaves_the_run_for_the_next_tick(px):
    del px.ctx.settings.v["qa.lenses"]
    pid = await checked(px)
    r = (await run_rows(px, "check"))[0]
    assert r["status"] == "running" and (await task(px, pid))["status"] == "reviewing" and px.ctx.mcp.calls == []
    px.ctx.settings.v["qa.lenses"] = "on"
    await px.runner._lost([])
    assert (await task(px, pid))["lens_open"] == 1


async def test_switch_turned_off_during_a_pass_finishes_it_and_the_rework_is_checked_once(px):
    px.ctx.engine.found = {"facts": [finding()]}
    pid = await checked(px)
    px.ctx.settings.v["qa.lenses"] = "off"
    assert (await lenses(px, pid))["status"] == "ready"
    await again_checked(px, pid)
    t = await task(px, pid)
    assert (t["status"], t["lens_pass"]) == ("done", 1)


async def test_code_task_gets_no_pass(px):
    pid = await active(px, wt(1, kind="code"))
    await put(px, pid, status="reviewing")
    await px.rounds.run((await task(px, pid))["id"], "check")
    assert await rows(px, pid) == [] and px.ctx.engine.reqs == []


def test_digest_keeps_every_place_and_problem_within_4000():
    table = [{"lens": k, "verdict": "return", "findings": [finding(place=f"{k}{i}".ljust(120, "x"), problem=f"P{k}{i}".ljust(500, "y"),
              how="z" * 300) for i in range(8)]} for k in ("facts", "figures", "security", "user")]
    out = digest(table)
    assert len(out) <= 4000 and out.endswith("[shortened; the full list follows]")
    for k in ("facts", "figures", "security", "user"):
        for i in range(8):
            assert f"- {k}{i}x" in out and f"P{k}{i}y" in out
    assert "shortened" not in digest([{"lens": "facts", "verdict": "return", "findings": [finding()]}])


# ---- 4.10: shared places ---------------------------------------------------------------------------------------------------
async def test_two_projects_with_four_lenses_each_both_finish(px):
    px.ctx.engine.result = "Price 5 baht for a customer"  # all four
    pids = [await checked(px), await checked(px)]
    px.ctx.engine.hold = asyncio.Event()
    await px.runner.tick()
    await asyncio.sleep(0.02)
    assert len(px.runner.flight) == 3 and {p for p, _ in px.runner.flight.values()} == set(pids)
    assert {k[0] for k in px.runner.flight} == {"lens"}
    await px.runner.tick()  # `_lost` must see them as in flight
    assert [r["status"] for r in await run_rows(px)] == ["running"] * 3
    px.ctx.engine.hold.set()

    async def both():
        return await done(px, pids[0]) and await done(px, pids[1])
    await ticks(px, both)
    assert len(await run_rows(px)) == 8


# ---- 3.2: restart ------------------------------------------------------------------------------------------------------------
async def test_restart_with_stored_findings_settles_and_does_not_run_again(px, db):
    pid = await checked(px)
    t = await task(px, pid)
    assert await px.repo.begin_run("a" * 32, pid, "lens", t["id"], "facts", 1)
    assert await px.repo.set_step("a" * 32, {"action": "findings", "findings": []})
    new = build(db)
    await new.runner.recover()
    assert await verdicts(new, pid) == {"facts": "accept", "user": None}
    await ticks(new, lambda: done(new, pid))
    assert new.ctx.engine.lenses_run() == ["The user's view"]


async def test_restart_with_all_verdicts_set_is_closed_by_the_tick(px, db):
    pid = await checked(px)
    await px.ctx.db.execute("UPDATE project_lenses SET verdict='accept'")
    new = build(db)
    await new.runner.recover()
    await ticks(new, lambda: done(new, pid))
    assert new.ctx.engine.reqs == []


async def test_restart_with_a_saved_accept_opens_the_pass(px, db):
    pid = await active(px, plain())
    await px.rounds.run((await task(px, pid))["id"], "round")
    assert await px.repo.begin_run("f" * 32, pid, "check", (await task(px, pid))["id"])
    assert await px.repo.set_step("f" * 32, {"action": "accept"})
    new = build(db)
    await new.runner.recover()
    clean(new)
    assert (await task(new, pid))["lens_open"] == 1 and await verdicts(new, pid) == dict.fromkeys(PLAIN) and new.ctx.mcp.calls == []


async def test_restart_while_waiting_on_the_unchecked_card(px, db):
    pid, c = await unchecked(px)
    new = build(db)
    await new.runner.recover()
    await new.runner.tick()
    await asyncio.sleep(0.02)
    clean(new)
    assert (await task(new, pid))["status"] == "waiting_owner" and new.ctx.engine.reqs == []
    c = await new.repo.card(c["id"])
    assert (c["status"], c["message_id"]) == ("open", 1)


# ---- section 11, AS-3: first lens pass ----------------------------------------------------------------------------------------
async def in_flight(px):
    pid = await checked(px)
    px.ctx.engine.hold = asyncio.Event()
    await px.runner.tick()
    await asyncio.sleep(0.02)
    assert len(px.runner.flight) == 2
    return pid


async def stopped(px, pid):
    await px.runner.tick()
    await asyncio.sleep(0.02)
    await px.runner.tick()  # the lost rows are settled
    clean(px)
    assert not px.runner.flight and [r["status"] == "running" for r in await run_rows(px)].count(True) == 0
    assert all(r["verdict"] is None and r["tries"] == 0 for r in await rows(px, pid)) and len(await run_rows(px)) == 2


async def test_as3_cancel(px):
    pid = await in_flight(px)
    await px.repo.cancel(pid, F)
    await stopped(px, pid)


async def test_as3_cancel_by_a_new_version(px):
    pid = await in_flight(px)
    t = await task(px, pid)
    await px.ctx.db.execute("UPDATE project_tasks SET status='cancelled', reason='replaced' WHERE id=?1", t["id"])
    await stopped(px, pid)


async def test_as3_restart(px, db):
    pid = await checked(px)
    t = await lenses(px, pid, "user")
    assert await px.repo.begin_run("b" * 32, pid, "lens", t["id"], "facts", 1)  # died without findings
    new = build(db)
    await new.repo.recover()
    assert (await new.repo.run("b" * 32))["status"] == "cut"
    await ticks(new, lambda: done(new, pid))
    assert new.ctx.engine.lenses_run() == ["Facts and sources"] and (await rows(new, pid))[0]["tries"] == 0


@pytest.mark.parametrize("gate", ["ceiling", "budget", "pressure", "loop"])
async def test_as3_gate(px, gate):
    pid = await checked(px)
    if gate == "ceiling":
        async def yes():
            return True
        px.ctx.budget = NS(over_ceiling=yes)
    elif gate == "budget":
        await px.ctx.db.execute("UPDATE projects SET budget_micro=0")
    else:
        async def pressure():
            return gate == "pressure"
        px.ctx.loopguard = NS(global_rule="x" if gate == "loop" else None, pressure=pressure)
    t = await lenses(px, pid)
    await px.runner.tick()
    await asyncio.sleep(0.02)
    assert t["status"] == "reviewing" and await run_rows(px) == [] and all(r["tries"] == 0 for r in await rows(px, pid))


async def test_as3_gate_loop_paused_run_uses_no_try(px):
    px.ctx.engine.found = {"facts": "loop_paused"}
    pid = await checked(px)
    await lenses(px, pid, "facts")
    assert (await rows(px, pid))[0]["tries"] == 0 and (await run_rows(px))[0]["status"] == "cut"


async def test_as3_orphan(px):
    pid = await checked(px)
    t = await task(px, pid)

    def move_on():  # the result of a run that is older than the task's state is discarded
        return []
    px.ctx.engine.found, px.ctx.engine.hold = {"facts": move_on}, asyncio.Event()
    run = asyncio.ensure_future(px.lensflow.run(t["id"], "facts"))
    await asyncio.sleep(0.02)
    await px.ctx.db.execute("UPDATE project_tasks SET lens_pass=2 WHERE id=?1", t["id"])
    px.ctx.engine.hold.set()
    await run
    assert (await rows(px, pid, 1))[0]["verdict"] is None and (await run_rows(px))[0]["status"] == "ok"
    assert (await task(px, pid))["status"] == "reviewing"


# ---- AS-4: next pass after a rework -------------------------------------------------------------------------------------------
async def second_pass(px):
    px.ctx.engine.found = {"facts": [finding()]}
    pid = await checked(px)
    await lenses(px, pid)
    px.ctx.engine.found = {}
    await again_checked(px, pid)
    return pid


async def test_as4_cancel(px):
    pid = await second_pass(px)
    await px.repo.cancel(pid, F)
    n = len(px.ctx.engine.reqs)
    await lenses(px, pid)
    await px.runner.tick()
    assert len(px.ctx.engine.reqs) == n


async def test_as4_restart(px, db):
    pid = await second_pass(px)
    new = build(db)
    await new.runner.recover()
    t = await task(new, pid)
    assert (t["lens_pass"], t["lens_returns"], t["lens_open"]) == (2, 1, 1)
    await ticks(new, lambda: done(new, pid))
    assert new.ctx.engine.lenses_run() == ["Facts and sources"]
    assert "last pass" in new.ctx.engine.reqs[0].text


async def test_as4_gate(px):
    pid = await second_pass(px)
    await px.ctx.db.execute("UPDATE projects SET budget_micro=0")
    n = len(px.ctx.engine.reqs)
    await lenses(px, pid)
    assert len(px.ctx.engine.reqs) == n and (await task(px, pid))["lens_returns"] == 1


async def test_as4_orphan(px):
    px.ctx.engine.found = {"facts": [finding()]}
    pid = await checked(px)
    await lenses(px, pid)
    await px.ctx.db.execute("UPDATE project_tasks SET status='cancelled', reason='replaced' WHERE project_id=?1", pid)
    n = len(px.ctx.engine.reqs)
    await px.runner.tick()
    await asyncio.sleep(0.02)
    assert len(px.ctx.engine.reqs) == n and (await task(px, pid))["lens_pass"] == 1


# ---- AS-5: next try of a lens that could not run --------------------------------------------------------------------------------
async def failed_once(px, err="provider_timeout"):
    px.ctx.engine.found = {"facts": err}
    pid = await checked(px)
    await lenses(px, pid)
    return pid


async def unchecked(px):
    pid = await failed_once(px)
    for _ in range(2):
        await due_now(px)
        await lenses(px, pid)
    return pid, (await cards(px, pid, "unchecked"))[0]


async def test_as5_three_tries_then_the_card_and_never_done(px):
    pid = await failed_once(px)
    r = (await rows(px, pid))[0]
    after = datetime.fromisoformat(r["next_at"]) - datetime.now(timezone.utc)
    assert r["tries"] == 1 and timedelta(seconds=50) < after <= timedelta(seconds=60)
    await lenses(px, pid)  # not due yet
    assert (await rows(px, pid))[0]["tries"] == 1 and (await run_rows(px))[0]["status"] == "failed"
    await due_now(px)
    await lenses(px, pid)
    r = (await rows(px, pid))[0]
    assert r["tries"] == 2 and datetime.fromisoformat(r["next_at"]) - datetime.now(timezone.utc) > timedelta(seconds=290)
    await due_now(px)
    t = await lenses(px, pid)
    assert (t["status"], t["lens_open"]) == ("waiting_owner", 1) and await verdicts(px, pid) == {"facts": "unchecked", "user": "accept"}
    (c,) = await cards(px, pid, "unchecked")
    assert c["payload"] == {"pass": 1, "lenses": ["facts"], "search_off": False}
    await px.lensflow.close(t["id"])
    assert len(await cards(px, pid, "unchecked")) == 1 and px.ctx.mcp.calls == []


async def test_as5_try_again(px):
    pid, c = await unchecked(px)
    await px.ctx.db.execute("UPDATE project_tasks SET lens_returns=2")
    assert await px.repo.again(c["id"], F) == "ok" and await px.repo.again(c["id"], F) == "old_card"
    t = await task(px, pid)
    assert (t["status"], t["lens_open"], t["lens_returns"]) == ("reviewing", 1, 0)
    r = (await rows(px, pid))[0]
    assert (r["verdict"], r["tries"], r["next_at"]) == (None, 0, None)
    px.ctx.engine.found = {}
    assert (await lenses(px, pid))["status"] == "done"


async def test_as5_accept_unchecked(px):
    pid, c = await unchecked(px)
    assert await px.repo.waive(c["id"], F) == "ok" and await px.repo.waive(c["id"], F) == "old_card"
    await ticks(px, lambda: done(px, pid))
    assert await verdicts(px, pid) == {"facts": "waived", "user": "accept"} and (await rows(px, pid))[0]["decided_by"] == F


@pytest.mark.parametrize("press", ["again", "waive"])
async def test_as5_a_card_of_another_pass_changes_nothing(px, press):
    pid, c = await unchecked(px)
    await px.ctx.db.execute("UPDATE project_cards SET payload=json_set(payload, '$.pass', 2) WHERE id=?1", c["id"])
    assert await getattr(px.repo, press)(c["id"], F) == "bad_state"
    assert (await task(px, pid))["status"] == "waiting_owner" and (await px.repo.card(c["id"]))["status"] == "open"
    assert (await verdicts(px, pid))["facts"] == "unchecked"


async def test_as5_search_off(px):
    px.builtin = ["calc"]
    pid = await checked(px)
    for _ in range(3):
        await due_now(px)
        await lenses(px, pid)
    assert (await cards(px, pid, "unchecked"))[0]["payload"]["search_off"] is True
    assert px.ctx.engine.lenses_run() == ["The user's view"]


async def test_as5_cancel(px):
    pid, c = await unchecked(px)
    await px.repo.cancel(pid, F)
    n = len(px.ctx.engine.reqs)
    await due_now(px)
    await lenses(px, pid)
    await px.runner.tick()
    assert len(px.ctx.engine.reqs) == n and (await px.repo.card(c["id"]))["status"] == "closed"


async def test_as5_restart(px, db):
    pid = await failed_once(px)
    before = (await rows(px, pid))[0]
    new = build(db)
    await new.runner.recover()
    await new.runner.tick()
    await asyncio.sleep(0.02)
    r = (await rows(new, pid))[0]
    assert (r["tries"], r["next_at"]) == (1, before["next_at"]) and new.ctx.engine.reqs == []


async def test_as5_gate(px):
    pid = await failed_once(px)
    await px.ctx.db.execute("UPDATE projects SET budget_micro=0")
    await due_now(px)
    await lenses(px, pid)
    assert (await rows(px, pid))[0]["tries"] == 1


async def test_as5_orphan(px):
    pid, c = await unchecked(px)
    await px.repo.cancel(pid, F)
    assert await px.repo.again(c["id"], F) == "old_card" and await px.repo.waive(c["id"], F) == "old_card"
