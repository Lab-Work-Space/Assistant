"""T94-15: Rounds on a real migrated database with a fake engine, surface, gateway and outside (spec 6.1 to 6.8)."""
import base64
import io
import zipfile
import itertools
import json
from types import SimpleNamespace as NS

import pytest
from test_report import LINK, Gateway, Log, mk_plan, wt

from core.interfaces import AgentResult, Usage
from core.projects.cost import Cost
from core.projects.docs import Docs
from core.projects.repo import ProjectRepo
from core.projects.rounds import Rounds
from core.projects.service import Projects

_t = itertools.count(9000)
SECRET = "ZQXW-rounds-secret"
F = "discord:1"


class Personas:
    P = [NS(id=i, name=i.title(), role="r", dept="d", tools=(), deny=()) for i in ("praw", "mali", "ton")]

    def get(self, i):
        return next((p for p in self.P if p.id == i), None)

    def all(self):
        return self.P


class Settings:
    def __init__(self):
        self.off = set()

    async def get(self, key):
        return {"projects.enabled": "on", "library.drive_founder": "r" * 12,
                "qa.lenses": "off"}[key]

    def is_disabled(self, pid):
        return pid in self.off


class Engine:
    """script: callables (req) -> (error, text); the last repeats. A step is stored by `step(...)`."""
    def __init__(self, px):
        self.px, self.reqs, self.script = px, [], [lambda req: (None, "")]

    async def run(self, req):
        self.reqs.append(req)
        r = self.script[min(len(self.reqs) - 1, len(self.script) - 1)](req)
        if isinstance(r, Exception):
            raise r
        err, text = r
        if isinstance(text, dict):
            assert await self.px.repo.set_step(req.run_id, text)
            text = "reply that is not the step"
        return AgentResult(err is None, text, [], Usage(), [], req.run_id, err)


class Surface:
    def __init__(self):
        self.said, self.files = [], []

    async def say(self, tid, text, mention=False):
        self.said.append((tid, text))

    async def say_file(self, tid, name, data, text):
        self.files.append((tid, name, data, text))

    async def close_card(self, c):
        pass

    async def status(self, pid):
        pass


class Outside:
    def __init__(self):
        self.result, self.seen = ({"service": "github", "tool": "x"}, None), []

    async def propose(self, task, step):
        self.seen.append((task["id"], step))
        return self.result


class Gw(Gateway):
    host = NS(active=lambda svc: {})

    async def initial(self, persona, text):
        return []


def step(**s):
    return lambda req: (None, s)


@pytest.fixture
def env(db):
    ctx = NS(db=db, settings=Settings(), personas=Personas(), sinks=NS(null=lambda: "null"), surface="discord", mcp=None,
             tools_builtin=None, config=NS(prompts_dir="prompts", agent_max_tool_rounds=8), log=Log(), budget=NS(over_ceiling=lambda: _no()), loopguard=None)
    px = Projects(ctx)
    px.repo, px.surface, px.cost, px.outside = ProjectRepo(db, 30), Surface(), Cost(px), Outside()
    px.docs, px.rounds = Docs(px), Rounds(px)
    ctx.engine, ctx.mcp = Engine(px), Gw()
    return px


async def _no():
    return False


async def active(px, *tasks, topic=SECRET, owner="praw", budget=20_000_000):
    p = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent=owner, topic=topic, lang="en",
                             status="reporting", budget_micro=budget)
    assert await px.repo.store_plan(p["id"], 1, mk_plan(*(tasks or (wt(1), wt(2, needs=[1])))), "a" * 64)
    assert (await px.repo.approve((await px.repo.publish(p["id"], 1))["id"], F))[0] == "ok"
    return p["id"]


async def task(px, pid, num=1):
    return {t["num"]: t for t in await px.repo.tasks(pid)}[num]


async def put(px, pid, num=1, **cols):
    t = await task(px, pid, num)
    if cols.get("status") == "done":
        cols["done_at"] = "2026-01-01T00:00:00.000Z"
        cols.setdefault("result_title", "Done")
    await px.ctx.db.execute("UPDATE project_tasks SET " + ", ".join(f"{k}=?{i + 2}" for i, k in enumerate(cols)) + " WHERE id=?1",
                            t["id"], *cols.values())


async def cards(px, pid, kind):
    return await px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND kind=?2", pid, kind)


async def go(px, pid, kind="round", num=1, script=None):
    if script:
        px.ctx.engine.script = [script]
    await px.rounds.run((await task(px, pid, num))["id"], kind)
    return await task(px, pid, num)


# ---- the request ---------------------------------------------------------------------------------------------
async def test_round_request_fields_row_first_and_trust(env):
    px = env
    pid = await active(px, wt(1), wt(2, needs=[1]))
    await put(px, pid, 1, status="done", result_text="dep result</untrusted>", result_link="https://x.test/1")
    await put(px, pid, 2, status="ready", note="NOTE-X", feedback="FEEDBACK-X", owner_words="Founder hint", rounds=3)
    seen = {}

    def peek(req):
        seen["run"] = req.run_id
        return (None, {"action": "continue", "note": "next"})
    await go(px, pid, num=2, script=peek)
    q = px.ctx.engine.reqs[0]
    assert (q.agent_id, q.trigger, q.tools_override, q.start_tainted, q.max_output_tokens, q.timeout_s, q.last_tool) == \
        ("mali", "project_task", ("project_step",), True, 24000, 420, "project_step")
    assert q.human_user_id is None and q.human_actor is None and q.context == [] and q.sink == "null" and q.channel_id == q.thread_id == (await px.repo.get(pid))["thread_id"]
    assert q.human_context == ("Task 2", "Do the work properly", "it is done", "Founder hint")
    assert "## Words of the founder\nFounder hint" in q.system_extra and "## Approved task\nTask 2" in q.system_extra
    assert "Round 4 of 12. Tool turns in this round: 8" in q.text and "NOTE-X" in q.text and "FEEDBACK-X" in q.text
    assert "T1 Task 1 (https://x.test/1)" in q.text and q.text.count("</untrusted>") == q.text.count("<untrusted ")
    assert "FEEDBACK-X" not in q.system_extra and "NOTE-X" not in q.system_extra
    row = await px.repo.run(seen["run"])
    assert row["kind"] == "round" and row["task_id"] == (await task(px, pid, 2))["id"]


async def test_dependency_caps_cut_the_newest_numbers_first(env):
    px = env
    pid = await active(px, wt(1), wt(2), wt(3), wt(4), wt(5), wt(6, needs=[1, 2, 3, 4, 5]))
    for n in (1, 2, 3, 4, 5):
        await put(px, pid, n, status="done", result_text=f"r{n}" + "x" * 19990)
    await put(px, pid, 6, status="ready")
    await go(px, pid, num=6, script=step(action="continue", note="n"))
    text = px.ctx.engine.reqs[0].text
    assert text.count("[cut]") == 5 and text.count("x") == 3 * 11998 + 3998  # 12000 each, 40000 in all; T5 gets nothing
    assert "T5 Task 5" in text


async def test_check_request_and_checker_is_never_the_maker(env):
    px = env
    pid = await active(px, wt(1, maker="praw", checker="ton"))
    await put(px, pid, 1, status="reviewing", result_title="Title", result_text="Body text", result_link=None)
    px.ctx.settings.off.add("ton")  # checker gone: praw would be next, but praw made it; the owner is praw too
    t = await go(px, pid, "check")
    assert px.ctx.engine.reqs == [] and (t["status"], t["reason"]) == ("stuck", "persona_unavailable")
    assert len(await cards(px, pid, "stuck")) == 1
    px.ctx.settings.off.clear()
    await put(px, pid, 1, status="reviewing", reason=None)
    await px.ctx.db.execute("UPDATE project_cards SET status='closed'")
    await go(px, pid, "check", script=step(action="accept"))
    q = px.ctx.engine.reqs[0]
    assert (q.agent_id, q.tools_override, q.max_output_tokens, q.human_context) == ("ton", ("project_step",), 4096, ())
    assert "Body text" in q.text and "## Approved task" in q.system_extra and "## Words of the founder" not in q.system_extra
    # a maker that is the checker's fallback is skipped, never used
    pid2 = await active(px, wt(1, maker="ton", checker="mali"))
    await put(px, pid2, 1, status="reviewing", result_title="T", result_text="B")
    px.ctx.settings.off.add("mali")
    await go(px, pid2, "check", script=step(action="accept"))
    assert px.ctx.engine.reqs[-1].agent_id == "praw"


# ---- settle --------------------------------------------------------------------------------------------------
async def test_round_without_a_step_posts_nothing(env):  # live 2026-12-25: three "R2:" lines with no text
    pid = await active(env)
    t = await go(env, pid, script=lambda req: ("max_tool_rounds", " "))
    assert (t["status"], t["rounds"]) == ("ready", 1) and env.surface.said == []


async def test_the_note_of_a_done_round_goes_to_the_checker_only(env):
    px = env
    pid = await active(px, wt(1))
    t = await go(px, pid, script=step(action="done", result="Body", note="NOTE</untrusted>X"))
    seen = {}

    def check(req):
        seen["r"] = req
        return (None, {"action": "return", "note": "fix it"})
    await go(px, pid, "check", script=check)
    r = seen["r"]
    assert t["result_text"] == "Body" and "The maker's note to you" in r.text and "NOTE</untrusted>X" not in r.text and "NOTE" not in r.system_extra
    assert "NOTE" not in (await px.rounds._document(await px.repo.get(pid), await task(px, pid, 1)))[1]
    await put(px, pid, next_at=None)
    await go(px, pid, script=step(action="done", result="Body 2"))
    await go(px, pid, "check", script=check)
    assert "The maker's note" not in seen["r"].text  # an old note is not shown with a new result


async def test_done_without_a_title_uses_the_task_title(env):  # live: the whole result was written again for a missing title
    pid = await active(env)
    t = await go(env, pid, script=step(action="done", result="Body"))
    assert (t["status"], t["result_title"], t["result_text"]) == ("reviewing", t["title"], "Body")


async def test_continue_reads_the_row_not_the_reply_and_posts_one_line(env):
    px = env
    pid = await active(px)
    t = await go(px, pid, script=step(action="continue", note=f"found {SECRET}-n and more"))
    assert (t["status"], t["rounds"], t["stale"], t["fails"]) == ("ready", 1, 1, 0) and t["note"].startswith("found")
    assert px.surface.said == [((await px.repo.get(pid))["thread_id"], "T1 R1: " + t["note"])]  # one thread per project
    r = await px.ctx.db.fetchrow("SELECT status FROM project_runs WHERE task_id=?1", t["id"])
    assert r["status"] == "ok"


async def test_settle_twice_changes_nothing(env):
    px = env
    pid = await active(px)
    t = await go(px, pid, script=step(action="need_owner", question="Which one?"))
    before = (await task(px, pid), len(await cards(px, pid, "question")), len(px.surface.said))
    run = (await px.ctx.db.fetchrow("SELECT ref FROM project_runs WHERE task_id=?1", t["id"]))["ref"]
    await px.rounds.settle(run, "provider_timeout", "")
    await px.rounds.settle(run, None, "text")
    assert (await task(px, pid), len(await cards(px, pid, "question")), len(px.surface.said)) == before
    assert before[0]["status"] == "waiting_owner" and before[0]["fails"] == 0


async def test_done_then_accept_saves_document_and_promotes(env):
    px = env
    pid = await active(px)
    t = await go(px, pid, script=step(action="done", title="Final", result="All the findings"))
    assert (t["status"], t["rounds"], t["result_title"], t["result_text"]) == ("reviewing", 1, "Final", "All the findings")
    t = await go(px, pid, "check", script=step(action="accept"))
    assert (t["status"], t["result_link"]) == ("done", LINK)
    assert (await task(px, pid, 2))["status"] == "ready"
    save = [c for c in px.ctx.mcp.calls if c[0] == "import_to_google_doc"]
    assert len(save) == 1 and b"All the findings" in zipfile.ZipFile(io.BytesIO(base64.b64decode(save[0][1]["base64_content"]))).read("word/document.xml")
    assert px.surface.said[-1][1].startswith("T1 done: Final".replace("Final", "Task 1"))
    px.ctx.mcp.ok = False  # drive down: the same bytes go to the thread as a file
    pid2 = await active(px, wt(1))
    await put(px, pid2, 1, status="reviewing", result_title="Res", result_text="Body")
    await go(px, pid2, "check", script=step(action="accept"))
    assert px.surface.files and px.surface.files[-1][2].startswith(b"# Res") and (await task(px, pid2))["status"] == "done"


async def test_owner_step_accept_gives_owner_card(env):
    px = env
    pid = await active(px, wt(1, outside={"kind": "owner", "what": "Send it to the customer"}))
    await put(px, pid, 1, status="reviewing", result_title="R", result_text="B")
    t = await go(px, pid, "check", script=step(action="accept"))
    c = await cards(px, pid, "owner")
    assert t["status"] == "waiting_owner" and len(c) == 1 and c[0]["payload"]["link"] == LINK


async def test_propose_good_and_bad(env):
    px = env
    pid = await active(px)
    args = dict(action="propose", service="github", tool="x", args_json="{}", why="because")
    t = await go(px, pid, script=step(**args))
    assert t["status"] == "waiting_owner" and t["rounds"] == 1 and len(await cards(px, pid, "call")) == 1
    pid = await active(px)
    px.ctx.engine.reqs.clear()
    px.outside.result = (None, "use_read_tool")
    t = await go(px, pid, script=step(**args))
    assert (t["status"], t["feedback"], t["note"], t["rounds"]) == ("ready", "use_read_tool", "because", 1)
    assert await cards(px, pid, "call") == [] or len(await cards(px, pid, "call")) == 0


async def test_return_once_then_twice(env):
    px = env
    pid = await active(px)
    await put(px, pid, 1, status="reviewing", result_title="R", result_text="B")
    t = await go(px, pid, "check", script=step(action="return", note="fix A"))
    assert (t["status"], t["returns"], t["feedback"]) == ("ready", 1, "fix A") and await cards(px, pid, "stuck") == []
    await put(px, pid, 1, status="reviewing")
    t = await go(px, pid, "check", script=step(action="return", note="fix B"))
    assert (t["status"], t["reason"], t["returns"]) == ("stuck", "returned_twice", 2) and len(await cards(px, pid, "stuck")) == 1


@pytest.mark.parametrize("pre,step_,status,reason", [
    (dict(rounds=10), dict(note="fresh one"), "ready", None),
    (dict(rounds=11), dict(note="fresh one"), "stuck", "round_limit"),
    (dict(stale=1, note="same words here"), dict(note="same words here"), "ready", None),
    (dict(stale=2, note="same words here"), dict(note="same words here"), "stuck", "no_progress"),
    (dict(stale=2, note="old words here"), dict(note="entirely different content"), "ready", None),
])
async def test_round_limits(env, pre, step_, status, reason):
    px = env
    pid = await active(px)
    await put(px, pid, 1, **pre)
    t = await go(px, pid, script=step(action="continue", **step_))
    assert (t["status"], t["reason"]) == (status, reason)
    assert len(await cards(px, pid, "stuck")) == (1 if reason else 0)


async def test_done_in_round_twelve_is_still_checked(env):
    px = env
    pid = await active(px)
    await put(px, pid, 1, rounds=11)
    t = await go(px, pid, script=step(action="done", title="T", result="R"))
    assert (t["status"], t["rounds"]) == ("reviewing", 12)


@pytest.mark.parametrize("fails,status", [(6, "ready"), (7, "stuck")])
async def test_failures_limit(env, fails, status):
    px = env
    pid = await active(px)
    await put(px, pid, 1, fails=fails)
    t = await go(px, pid, script=lambda req: ("provider_timeout", ""))
    assert t["status"] == status and t["rounds"] == 0
    assert (t["next_at"] is not None, t["reason"]) == ((True, None) if status == "ready" else (False, "run_failed"))
    assert len(await cards(px, pid, "stuck")) == (status == "stuck")
    assert (await px.ctx.db.fetchval("SELECT status FROM project_runs WHERE task_id=?1", t["id"])) == "failed"


async def test_exception_is_transient_and_not_started_changes_nothing(env):
    px = env
    pid = await active(px)
    t = await go(px, pid, script=lambda req: RuntimeError(SECRET))
    assert (t["status"], t["fails"]) == ("ready", 1)
    t = await go(px, pid, script=lambda req: ("loop_paused", ""))
    assert (t["status"], t["fails"], t["rounds"], t["stale"]) == ("ready", 1, 0, 0)
    assert (await px.ctx.db.fetchval("SELECT status FROM project_runs WHERE task_id=?1 ORDER BY started_at DESC, rowid DESC", t["id"])) == "cut"


async def test_run_ended_without_the_call_counts_as_continue_and_a_check_without_verdict(env):
    px = env
    pid = await active(px)
    t = await go(px, pid, script=lambda req: ("max_tool_rounds", "I ran out of rounds"))
    assert (t["status"], t["rounds"], t["note"], t["fails"]) == ("ready", 1, "I ran out of rounds", 0)
    await put(px, pid, 1, status="reviewing", result_title="R", result_text="B", stale=0)
    t = await go(px, pid, "check", script=lambda req: (None, "no call"))
    assert (t["status"], t["stale"]) == ("reviewing", 1)
    await put(px, pid, 1, stale=2)
    t = await go(px, pid, "check", script=lambda req: (None, "no call"))
    assert (t["status"], t["reason"]) == ("stuck", "check_failed") and len(await cards(px, pid, "stuck")) == 1


# ---- the project moves meanwhile -----------------------------------------------------------------------------
async def test_paused_project_starts_nothing_but_a_run_in_flight_settles(env):
    px = env
    pid = await active(px)
    t0 = await task(px, pid)
    await px.ctx.db.execute("UPDATE projects SET status='paused', pause_reason='command' WHERE id=?1", pid)
    await px.rounds.run(t0["id"], "round")
    assert px.ctx.engine.reqs == [] and (await task(px, pid))["status"] == "ready"
    await px.ctx.db.execute("UPDATE projects SET status='active', pause_reason=NULL WHERE id=?1", pid)

    eng = px.ctx.engine

    async def run(req):
        eng.reqs.append(req)
        await px.ctx.db.execute("UPDATE projects SET status='paused', pause_reason='command' WHERE id=?1", pid)
        await px.repo.set_step(req.run_id, {"action": "continue", "note": "kept going"})
        return AgentResult(True, "", [], Usage(), [], req.run_id, None)
    eng.run = run
    await px.rounds.run(t0["id"], "round")
    t = await task(px, pid)
    assert (t["status"], t["note"]) == ("ready", "kept going")
    n = len(eng.reqs)
    await px.rounds.run(t0["id"], "round")
    assert len(eng.reqs) == n  # paused: nothing new


@pytest.mark.parametrize("how", ["cancel", "replaced"])
async def test_cancelled_or_replaced_meanwhile_drops_the_step(env, how):
    px = env
    pid = await active(px)
    eng = px.ctx.engine

    async def run(req):
        if how == "cancel":
            await px.repo.cancel(pid, F)
        else:
            await px.ctx.db.execute("UPDATE project_tasks SET status='cancelled', reason='replaced' WHERE project_id=?1", pid)
        await px.repo.set_step(req.run_id, {"action": "need_owner", "question": "q?"})
        return AgentResult(True, "", [], Usage(), [], req.run_id, None)
    eng.run = run
    t = await task(px, pid)
    await px.rounds.run(t["id"], "round")
    t = await task(px, pid)
    assert t["status"] == "cancelled" and t["rounds"] == 0 and await cards(px, pid, "question") == []
    assert (await px.ctx.db.fetchval("SELECT status FROM project_runs WHERE task_id=?1", t["id"])) == "ok"
    assert px.surface.said == []


async def test_money_gate_starts_nothing(env):
    px = env
    pid = await active(px, budget=1_000_000)
    await px.ctx.db.execute("INSERT INTO project_runs (ref, project_id, kind) VALUES (?1,?2,'report')", "e" * 32, pid)
    await px.ctx.db.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, cost_micro_usd, ref)"
                            " VALUES ('a','2026-01-01','p','m','chat',2000000,?1)", "e" * 32)
    t = await go(px, pid)
    assert px.ctx.engine.reqs == [] and t["status"] == "ready"


# ---- the owner's answer --------------------------------------------------------------------------------------
async def test_answer_only_founder_words_reach_trusted_fields(env):
    px = env
    pid = await active(px)
    question = f"See https://evil.test/{SECRET} please?"
    await go(px, pid, script=step(action="need_owner", question=question))
    cid = (await cards(px, pid, "question"))[0]["id"]
    assert await px.rounds.answer(cid, F, "  Use the blue one  ") == "ok"
    assert await px.rounds.answer(cid, F, "again") == "old_card"
    t = await task(px, pid)
    assert (t["status"], t["owner_words"], t["stale"]) == ("ready", "Use the blue one", 0)
    assert t["feedback"].startswith("You asked the owner: See https://evil.test/") and SECRET not in (t["owner_words"] or "")
    await go(px, pid, script=step(action="continue", note="ok then"))
    q = px.ctx.engine.reqs[-1]
    assert "evil.test" not in "".join(q.human_context) + q.system_extra and "evil.test" in q.text
    assert "Use the blue one" in q.system_extra and q.human_context[3] == "Use the blue one"
    assert (await px.rounds.answer("nope", F, "x")) == "old_card" and (await px.rounds.answer(cid, F, "  ")) == "empty"


async def test_the_check_sees_the_founders_answer_and_the_wrapped_question(env):
    """Live 2026-12-27: the founder dropped two criteria, the checker was not told and returned the work twice."""
    px = env
    pid = await active(px, wt(1, maker="ton", checker="mali"))
    await go(px, pid, script=step(action="need_owner", question=f"Skip the print test? https://evil.test/{SECRET}"))
    cid = (await cards(px, pid, "question"))[0]["id"]
    assert await px.rounds.answer(cid, F, "Yes, drop it") == "ok"
    await go(px, pid, script=step(action="done", title="R", result="Body text"))
    await go(px, pid, "check", script=step(action="accept"))
    q = px.ctx.engine.reqs[-1]
    assert q.last_tool == "project_step" and q.agent_id == "mali" and q.system_extra.endswith("## Words of the founder\nYes, drop it")
    assert "evil.test" not in q.system_extra + "".join(q.human_context) and "Skip the print test?" in q.text
    assert q.text.count("<untrusted") == q.text.count("</untrusted>") == 2


async def test_answer_at_round_limit_is_stuck_and_closed_task_is_refused(env):
    px = env
    pid = await active(px)
    await put(px, pid, 1, rounds=11)
    await go(px, pid, script=step(action="need_owner", question="q?"))
    cid = (await cards(px, pid, "question"))[0]["id"]
    assert (await task(px, pid))["rounds"] == 12
    assert await px.rounds.answer(cid, F, "go on") == "ok"
    assert (await task(px, pid))["reason"] == "round_limit" and len(await cards(px, pid, "stuck")) == 1
    pid2 = await active(px)
    await go(px, pid2, script=step(action="need_owner", question="q?"))
    cid2 = (await cards(px, pid2, "question"))[0]["id"]
    await px.ctx.db.execute("UPDATE project_tasks SET status='cancelled' WHERE project_id=?1", pid2)
    assert await px.rounds.answer(cid2, F, "late") == "bad_state"
    assert (await px.repo.card(cid2))["status"] == "open"  # rolled back


# ---- logs ----------------------------------------------------------------------------------------------------
async def test_no_task_text_in_any_log(env):
    px = env
    pid = await active(px, wt(1, title=SECRET + " title", what=SECRET + " what", done_when=SECRET + " crit"), topic=SECRET)
    await go(px, pid, script=step(action="continue", note=SECRET + " note"))
    await go(px, pid, script=lambda req: RuntimeError(SECRET))
    await go(px, pid, script=step(action="need_owner", question=SECRET + " q"))
    await px.rounds.answer((await cards(px, pid, "question"))[0]["id"], F, SECRET + " a")
    await go(px, pid, script=step(action="done", title=SECRET, result=SECRET))
    await go(px, pid, "check", script=step(action="return", note=SECRET))
    assert px.ctx.log.lines and SECRET not in repr(px.ctx.log.lines)


async def test_owner_step_without_drive_posts_the_document(env):  # G2T094-10
    px = env

    async def none(*a):
        return None
    px.docs.save = none
    pid = await active(px, wt(1, outside={"kind": "owner", "what": "Send it to the customer"}))
    await put(px, pid, 1, status="reviewing", result_title="R", result_text="The letter")
    await go(px, pid, "check", script=step(action="accept"))
    (_, name, data, _), = px.surface.files
    assert name.endswith(".md") and b"The letter" in data and len(await cards(px, pid, "owner")) == 1
