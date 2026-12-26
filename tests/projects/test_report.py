"""T94-14: Report job on a real migrated database, with a fake engine, gateway, threads and surface (spec 4.1, 4.2, 4.8)."""
import itertools
import json
import logging
from types import SimpleNamespace as NS

import pytest

from core.interfaces import AgentResult, Usage
from core.projects import plan as P
from core.projects.cost import Cost
from core.projects.docs import Docs
from core.projects.repo import ProjectRepo
from core.projects.report import WORDS, Report
from core.projects.service import Projects

_t = itertools.count(900)
LINK = "https://docs.google.com/document/d/abcdefghijklmnopqrstuvwxyz/edit"
SECRET_TOPIC = "ZQXW-meeting-secret-topic"
SECRET_PLAN = "ZQXW-plan-secret-body"


def mk_plan(*tasks, carried=()):
    return {"about": SECRET_PLAN + " " + "x" * 30, "structure": "s", "decisions": "d", "risks": "r", "unknowns": "u",
            "finished": "done when done", "sources": "src", "carried": list(carried), "tasks": list(tasks)}


def wt(num=1, kind="work", **kw):
    t = {"num": num, "kind": kind, "title": f"Task {num}", "what": "Do the work properly", "done_when": "it is done",
         "maker": "mali", "checker": "ton", "needs": []}
    if kind == "code":
        t.update(maker="praw", repo="some-repo")
        t.pop("checker")
    return {**t, **kw}


class Settings:
    def __init__(self):
        self.v = {"projects.enabled": "on", "projects.default_budget_usd": "20", "library.drive_founder": "r" * 12,
                  "qa.lenses": "off"}

    async def get(self, key):
        return self.v[key]

    def is_disabled(self, pid):
        return False


class Personas:
    P = [NS(id="praw", name="Praw", role="host", dept="hq"), NS(id="mali", name="Mali", role="writer", dept="mkt")]

    def get(self, i):
        return next((p for p in self.P if p.id == i), None)

    def all(self):
        return self.P


class Engine:
    """script: list of callables (req, env) -> error | None, run in order; the last one repeats."""
    def __init__(self, env):
        self.env, self.script, self.reqs = env, [], []

    async def run(self, req):
        self.reqs.append(req)
        step = self.script[min(len(self.reqs) - 1, len(self.script) - 1)]
        err = await step(req, self.env)
        return AgentResult(err is None, "", [], Usage(), [], req.run_id, err)


class Gateway:
    def __init__(self):
        self.ok, self.calls = True, []

    async def drive_project(self, persona, tool, args, pid):
        self.calls.append((tool, args))
        if not self.ok:
            return False, "", "service_unavailable"
        if tool == "create_drive_folder":
            return True, "Created (ID: folderfolder1234)", None
        return True, f"ok\nLink: {LINK}", None


class Surface:
    def __init__(self):
        self.closed = []

    async def close_card(self, card):
        self.closed.append(card["id"])


class Threads:
    async def history(self, tid, n):
        return [("Mali", "hello")]


class Log:
    def __init__(self):
        self.lines = []

    def write_log(self, *a, **k):
        self.lines.append((a, k))


@pytest.fixture
def env(db):
    st = Settings()
    ctx = NS(db=db, settings=st, personas=Personas(), threads=Threads(), sinks=NS(null=lambda: "null"), surface=NS(),
             mcp=Gateway(), config=NS(prompts_dir="prompts"), log=Log(), budget=NS(), loopguard=None)
    px = Projects(ctx)
    px.repo, px.surface, px.cost = ProjectRepo(db, 30), Surface(), Cost(px)
    px.docs, px.report = Docs(px), Report(px)
    ctx.engine = Engine(NS(px=px))
    return px


def row(**kw):
    return {"id": "b1", "guild_id": 1, "parent_channel_id": 2, "thread_id": next(_t), "owner_agent": "praw",
            "topic": SECRET_TOPIC, "closed_at": "2026-12-24T10:00:00.000Z", **kw}


async def stores(req, env, plan=None):
    px = env.px
    p = await px.repo.get(await px.ctx.db.fetchval("SELECT project_id FROM project_runs WHERE ref=?1", req.run_id))
    v = await px.repo.open_version(p["id"])
    plan = plan or mk_plan(wt(1))
    assert await px.repo.store_plan(p["id"], v["n"], plan, P.plan_sha(p["id"], v["n"], v["budget_micro"], plan))


async def good(req, env):
    await stores(req, env)


async def nothing(req, env):
    return None


def fail(token):
    async def f(req, env):
        return token
    return f


async def start(px, normal=True, **kw):
    r = row(**kw)
    await px.report.meeting_closed(r, normal)
    return r, await px.repo.live_by_thread(r["thread_id"])


async def state(px, pid):
    p, v = await px.repo.get(pid), await px.repo.open_version(pid)
    return p["status"], v and v["status"]


async def cards(px, pid, kind=None):
    return await px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 ORDER BY rowid", pid)


async def test_normal_close_gives_one_report_also_on_double_hook(env):
    px = env
    px.ctx.engine.script = [good]
    r, p = await start(px)
    assert p["status"] == "reporting" and p["lang"] == "en" and p["budget_micro"] == 20_000_000
    await px.report.meeting_closed(r, True)  # the hook twice
    assert (await px.ctx.db.fetchval("SELECT count(*) FROM project_versions WHERE project_id=?1", p["id"])) == 1
    await px.report.run(p["id"])
    await px.report.run(p["id"])  # a second tick finds nothing to do
    assert await state(px, p["id"]) == ("awaiting_approval", "waiting")
    cs = await cards(px, p["id"])
    assert [c["kind"] for c in cs] == ["approve"] and cs[0]["version"] == 1
    assert len(px.ctx.engine.reqs) == 1


async def test_request_fields(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    await px.report.run(p["id"])
    q = px.ctx.engine.reqs[0]
    assert (q.agent_id, q.trigger, q.tools_override, q.start_tainted, q.max_output_tokens, q.timeout_s) == \
        ("praw", "project_report", ("project_plan",), True, 32000, 420)
    assert q.human_user_id is None and q.human_actor is None and q.thread_id == q.channel_id == p["thread_id"]
    assert q.sink == "null" and q.context == [("Mali", "hello")] and "project_plan" in q.system_extra
    assert f"Topic: {SECRET_TOPIC}" in q.text and "Language: English" in q.text and "mali | Mali | writer | mkt" in q.text
    assert (await px.ctx.db.fetchrow("SELECT kind, status FROM project_runs WHERE ref=?1", q.run_id)) == {"kind": "report", "status": "ok"}


async def test_thai_topic_and_default_budget(env):
    px = env
    _, p = await start(px, topic="ประชุมแผนการตลาด")
    assert p["lang"] == "th"
    assert "Language: Thai" in (await px.report._request(p, await px.repo.open_version(p["id"]), "rid")).text


async def test_error_then_good_plan_uses_tries(env):
    px = env
    px.ctx.engine.script = [nothing, good]
    _, p = await start(px)
    await px.report.run(p["id"])
    v = await px.repo.open_version(p["id"])
    assert (v["status"], v["tries"], v["error"]) == ("drafting", 1, "no_plan")
    await px.report.run(p["id"])
    assert await state(px, p["id"]) == ("awaiting_approval", "waiting")
    assert "Error of the last try: no_plan" in px.ctx.engine.reqs[1].text


async def test_three_tries_give_report_failed_and_a_card(env):
    px = env
    px.ctx.engine.script = [nothing]
    _, p = await start(px)
    for _ in range(3):
        await px.report.run(p["id"])
    assert (await px.repo.get(p["id"]))["status"] == "report_failed"
    assert (await px.repo.version(p["id"], 1))["status"] == "failed"
    assert [c["kind"] for c in await cards(px, p["id"])] == ["report"]


async def test_eight_failed_runs_give_report_failed_provider_failure_uses_no_try(env):
    px = env
    px.ctx.engine.script = [fail("provider_unavailable")]
    _, p = await start(px)
    for i in range(7):
        await px.report.run(p["id"])
        q = await px.repo.get(p["id"])
        assert q["fails"] == i + 1 and q["next_at"] and (await px.repo.open_version(p["id"]))["tries"] == 0
    await px.report.run(p["id"])
    v = await px.repo.version(p["id"], 1)
    assert (v["status"], v["error"]) == ("failed", "run_failed")
    q = await px.repo.get(p["id"])
    assert (q["status"], q["fails"], q["next_at"]) == ("report_failed", 0, None)
    assert [c["kind"] for c in await cards(px, p["id"])] == ["report"]
    runs = await px.ctx.db.fetch("SELECT status FROM project_runs WHERE project_id=?1", p["id"])
    assert {r["status"] for r in runs} == {"failed"} and len(runs) == 8


async def test_not_started_errors_change_nothing(env):
    px = env
    px.ctx.engine.script = [fail("loop_paused"), fail("restarting"), good]
    _, p = await start(px)
    await px.report.run(p["id"])
    await px.report.run(p["id"])
    q, v = await px.repo.get(p["id"]), await px.repo.open_version(p["id"])
    assert (q["fails"], v["tries"]) == (0, 0)
    assert [r["status"] for r in await px.ctx.db.fetch("SELECT status FROM project_runs")] == ["cut", "cut"]
    await px.report.run(p["id"])
    assert await state(px, p["id"]) == ("awaiting_approval", "waiting")


async def test_resume_after_restart_at_document_and_card(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    # a plan was stored, then the process died: the next run starts at the document and never calls the engine
    await px.ctx.db.execute("UPDATE project_versions SET change_request=NULL WHERE project_id=?1", p["id"])
    plan = mk_plan(wt(1))
    await px.repo.store_plan(p["id"], 1, plan, P.plan_sha(p["id"], 1, 20_000_000, plan))
    await px.report.run(p["id"])
    assert px.ctx.engine.reqs == []
    v = await px.repo.version(p["id"], 1)
    assert (v["status"], v["doc_link"]) == ("waiting", LINK)
    assert [c["kind"] for c in await cards(px, p["id"])] == ["approve"]
    await px.report.run(p["id"])
    assert len(await cards(px, p["id"])) == 1


async def test_drive_down_no_link_card_still_made_and_file_has_every_field(env):
    px = env
    px.ctx.mcp.ok = False
    plan = mk_plan(wt(1, outside={"kind": "owner", "what": "send the *mail*"}), wt(2, kind="code", needs=[1]), carried=[])
    async def f(req, env):
        await stores(req, env, plan)
    px.ctx.engine.script = [f]
    _, p = await start(px)
    await px.report.run(p["id"])
    v = await px.repo.version(p["id"], 1)
    assert v["doc_link"] is None and v["status"] == "waiting" and len(await cards(px, p["id"])) == 1
    name, data = await px.report.file(p["id"], 1)
    assert name == f"P-{p['id']}-v1.md"
    md = data.decode()
    assert P.plan_sha(p["id"], 1, 20_000_000, plan)[:12] in md and "send the \\*mail\\*" in md and "T2 -> some-repo" in md
    assert "Do the work properly" in md and "it is done" in md and "mali" in md
    # with a link set the file is the same bytes
    await px.ctx.db.execute("UPDATE project_versions SET doc_link=?2 WHERE project_id=?1", p["id"], LINK)
    assert (await px.report.file(p["id"], 1))[1] == data


async def test_file_is_the_version_asked_for(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    await px.report.run(p["id"])
    cid = (await cards(px, p["id"]))[0]["id"]
    await px.repo.set_message(cid, 77)
    assert await px.report.change(cid, "discord:1", "make it smaller", 30_000_000) == "ok"
    v2 = await px.repo.open_version(p["id"])
    assert v2["n"] == 2 and v2["change_request"] == "make it smaller" and v2["budget_micro"] == 30_000_000
    assert (await px.repo.version(p["id"], 1))["status"] == "replaced"
    c = await px.repo.card(cid)
    assert (c["status"], c["outcome"]) == ("done", "changes") and px.surface.closed == [cid]
    assert "P-%d-v1.md" % p["id"] == (await px.report.file(p["id"], 1))[0]
    assert await px.report.change(cid, "discord:1", "again", None) == "old_card"  # a second click does nothing
    assert (await px.repo.open_version(p["id"]))["n"] == 2
    px.ctx.engine.script = [good]
    await px.report.run(p["id"])
    assert "Previous plan:" in px.ctx.engine.reqs[-1].text and "make it smaller" in px.ctx.engine.reqs[-1].text


async def test_change_bad_usd(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    await px.report.run(p["id"])
    cid = (await cards(px, p["id"]))[0]["id"]
    assert await px.report.change(cid, "discord:1", "x", 500_000) == "bad_usd"
    assert (await px.repo.card(cid))["status"] == "open" and (await px.repo.open_version(p["id"]))["n"] == 1


async def test_abnormal_close_makes_report_failed_card_then_make_report(env):
    px = env
    r, p = await start(px, normal=False)
    assert p["status"] == "report_failed" and [c["kind"] for c in await cards(px, p["id"])] == ["report"]
    await px.report.meeting_closed(r, False)
    assert len(await cards(px, p["id"])) == 1
    cid = (await cards(px, p["id"]))[0]["id"]
    assert await px.report.make(cid, "discord:1") == "ok"
    assert await px.report.make(cid, "discord:1") == "old_card"
    assert await state(px, p["id"]) == ("reporting", "drafting")
    # a continued meeting that closes normally on a report_failed project drafts a new version
    px.ctx.engine.script = [good]
    await px.report.run(p["id"])
    assert (await px.repo.get(p["id"]))["status"] == "awaiting_approval"


async def test_continued_meeting_rows_of_the_table(env):
    px = env
    px.ctx.engine.script = [good]
    r, p = await start(px)
    await px.report.run(p["id"])
    old = (await cards(px, p["id"]))[0]
    await px.repo.set_message(old["id"], 78)
    # awaiting_approval, normal: open version replaced, card closed, new version drafting, project reporting
    r2 = {**r, "closed_at": "2026-12-24T11:00:00.000Z"}
    await px.report.meeting_closed(r2, False)  # abnormal: nothing
    assert await state(px, p["id"]) == ("awaiting_approval", "waiting")
    await px.report.meeting_closed(r2, True)
    assert await state(px, p["id"]) == ("reporting", "drafting")
    assert (await px.repo.card(old["id"]))["status"] == "closed" and px.surface.closed == [old["id"]]
    await px.report.meeting_closed(r2, True)  # same close again: still one new version
    assert (await px.repo.open_version(p["id"]))["n"] == 2
    await px.report.run(p["id"])
    assert (await px.repo.get(p["id"]))["status"] == "awaiting_approval"


async def approved(px, p):
    card = (await px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND kind='approve' AND status='open'", p["id"]))[0]
    assert (await px.repo.approve(card["id"], "discord:1"))[0] == "ok"


@pytest.mark.parametrize("pause_first", [False, True])
async def test_continued_meeting_of_a_running_project_pauses_and_drafts(env, pause_first):
    px = env
    px.ctx.engine.script = [good]
    r, p = await start(px)
    await px.report.run(p["id"])
    await approved(px, p)
    if pause_first:
        assert await px.repo.pause(p["id"], "discord:1") == "ok"
    await px.report.meeting_closed({**r, "closed_at": "2026-12-24T12:00:00.000Z"}, True)
    q = await px.repo.get(p["id"])
    assert (q["status"], q["pause_reason"]) == ("paused", "revise_held" if pause_first else "revise")
    v = await px.repo.open_version(p["id"])
    assert (v["n"], v["status"], v["change_request"], v["budget_micro"]) == (2, "drafting", WORDS, 20_000_000)
    assert "Finished tasks" in (await px.report._request(q, v, "rid")).text
    # Keep the old plan: back where it was
    assert await px.report.keep(p["id"], "discord:1") == "ok"
    q = await px.repo.get(p["id"])
    assert (q["status"], q["pause_reason"]) == (("paused", "command") if pause_first else ("active", None))


async def test_revise_keeps_project_paused_while_report_is_made(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    await px.report.run(p["id"])
    await approved(px, p)
    assert await px.report.revise(p["id"], "discord:1", "add a task", None) == "ok"
    await px.report.run(p["id"])
    q = await px.repo.get(p["id"])
    assert (q["status"], q["pause_reason"]) == ("paused", "revise")
    assert (await px.repo.open_version(p["id"]))["status"] == "waiting"
    assert [c["kind"] for c in await cards(px, p["id"])] == ["approve", "approve"]
    assert await px.report.revise(999, "discord:1", "x", None) == "not_found"
    await px.repo.cancel(p["id"], "discord:1")
    assert await px.report.revise(p["id"], "discord:1", "x", None) == "bad_state"


async def test_revise_failure_leaves_project_paused_with_report_card(env):
    px = env
    px.ctx.engine.script = [good]
    _, p = await start(px)
    await px.report.run(p["id"])
    await approved(px, p)
    await px.report.revise(p["id"], "discord:1", "add a task", None)
    px.ctx.engine.script = [nothing]
    for _ in range(3):
        await px.report.run(p["id"])
    q = await px.repo.get(p["id"])
    assert (q["status"], q["pause_reason"]) == ("paused", "revise")
    assert (await cards(px, p["id"]))[-1]["kind"] == "report"


async def test_switch_off_does_nothing(env):
    px = env
    px.ctx.settings.v["projects.enabled"] = "off"
    r = row()
    await px.report.meeting_closed(r, True)
    assert await px.repo.live_by_thread(r["thread_id"]) is None


async def test_meeting_text_never_reaches_a_log(env, caplog):
    px = env
    caplog.set_level(logging.DEBUG)
    px.ctx.engine.script = [good, fail("provider_timeout")]
    _, p = await start(px)
    await px.report.run(p["id"])
    px.ctx.mcp.ok = False
    await start(px, normal=False)
    blob = json.dumps(px.ctx.log.lines, default=str) + caplog.text
    assert px.ctx.log.lines and SECRET_TOPIC not in blob and SECRET_PLAN not in blob


async def test_engine_exception_is_a_failed_run_not_a_crash(env):
    px = env
    async def boom(req, env):
        raise RuntimeError(SECRET_TOPIC)
    px.ctx.engine.script = [boom]
    _, p = await start(px)
    await px.report.run(p["id"])
    assert (await px.repo.get(p["id"]))["fails"] == 1
    assert SECRET_TOPIC not in json.dumps(px.ctx.log.lines, default=str)


async def test_a_key_in_the_meeting_topic_is_stored_masked_and_not_in_the_folder_name(env):
    """TASK-098 Gate 2 G2T098-01."""
    key = "ghp_" + "a1B2" * 9
    await env.report.meeting_closed(row(topic=f"Rotate {key}"), True)
    p = await env.repo.get(1)
    assert p["topic"] == "Rotate ***"
    await env.docs.save(p, "x.md", "text")
    assert env.ctx.mcp.calls[0][1]["folder_name"] == "P-1 Rotate ***"
