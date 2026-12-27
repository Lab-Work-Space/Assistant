"""T94-18: CodeWatch on a real migrated database, with a fake code service (GitHub), fake clock and surface (spec 8.2 to 8.4)."""
import hashlib
import itertools
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from test_report import Log, Personas, Settings, mk_plan, wt

from core.code.service import CI_GOAL_RE
from core.interfaces import ToolResult
from core.projects.codewatch import CI_GOAL, CodeWatch, base_goal
from core.projects.cost import Cost
from core.projects.repo import ProjectRepo
from core.projects.service import Projects

F = "discord:1"
_t = itertools.count(7000)
_n = itertools.count(1)
SECRET = "ZQXW-codewatch-secret-title"
URL = "https://github.com/acme/app/pull/7"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def adv(self, s):
        self.t += timedelta(seconds=s)


class Code:
    """Fake CodeService: start_project does what the real one does to the project task; pr_state is scripted."""
    def __init__(self, db):
        self.db, self.starts, self.states, self.state_calls, self.refuse, self.cancels = db, [], [], [], None, []

    async def start_project(self, gctx, args, project):
        self.starts.append((gctx, args, project))
        if self.refuse:
            return ToolResult(ok=False, error=f"code_refused:{self.refuse}")
        code = args.get("task") or f"CT-HQ-{next(_n):04d}"
        await self.db.execute("UPDATE project_tasks SET status='running', code=?2, reason=NULL, ci_followups=ci_followups+?3 WHERE id=?1",
                              project.task_id, code, int(project.follow))
        return ToolResult(ok=True, data={"code": code})

    async def pr_state(self, code, checks=True):
        self.state_calls.append((code, checks))
        return self.states.pop(0) if self.states else None

    async def cancel(self, code, actor):
        self.cancels.append((code, actor))
        return "ok"


class Surface:
    def __init__(self):
        self.said, self.statuses = [], []

    async def say(self, tid, text, mention=False):
        self.said.append((tid, text))

    async def status(self, pid):
        self.statuses.append(pid)


@pytest.fixture
def env(db):
    ctx = NS(db=db, settings=Settings(), personas=Personas(), log=Log(), budget=NS(over_ceiling=lambda: _false()), loopguard=None,
             code=Code(db))
    px = Projects(ctx)
    px.repo, px.surface, px.cost = ProjectRepo(db, 30), Surface(), Cost(px)
    px.codewatch = CodeWatch(px)
    px.codewatch.clock = Clock()
    return px


async def _false():
    return False


async def active(px, *tasks):
    repo = px.repo
    p = await repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="Topic", lang="en",
                          status="reporting", budget_micro=20_000_000)
    assert await repo.store_plan(p["id"], 1, mk_plan(*(tasks or (wt(1, "code", title=SECRET),))), "a" * 64)
    card = await repo.publish(p["id"], 1)
    assert (await repo.approve(card["id"], F))[0] == "ok"
    return p["id"]


async def put(px, pid, status="running", num=1, code="CT-HQ-0001", **cols):
    sets = {"status": status, "code": code, **cols}
    if status == "stuck":
        sets.setdefault("reason", "code_failed")
    await px.ctx.db.execute(f"UPDATE project_tasks SET {', '.join(f'{k}=?{i + 3}' for i, k in enumerate(sets))} WHERE project_id=?1 AND num=?2",
                            pid, num, *sets.values())


async def ct(px, code="CT-HQ-0001", status="open", pr=7, error=None, repo="some-repo"):
    n = code[-4:]
    await px.ctx.db.execute(
        "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, status, error, pr_number, pr_url,"
        " origin, origin_channel_id) VALUES (?1,'HQ','praw','praw','acme',?2,'main',?3,'goal goal goal',?4,?5,?6,?7,'discord',2)",
        code, repo, f"ai/ct-hq-{n}-x", status, error, pr, URL if pr else None)


async def task(px, pid, num=1):
    return {t["num"]: t for t in await px.repo.tasks(pid)}[num]


async def cards(px, pid, kind=None):
    return await px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND (?2 IS NULL OR kind=?2) ORDER BY created_at, rowid", pid, kind)


# ---------------------------------------------------------------------------------------- database part of 8.4
@pytest.mark.parametrize("st", ["cloning", "running", "shipping"])
async def test_running_job_changes_nothing(env, st):
    pid = await active(env)
    await put(env, pid)
    await ct(env, status=st, pr=None)
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "running" and env.ctx.code.state_calls == [] and env.surface.said == []


async def test_open_first_seen_waits_for_owner_and_says_t8(env):
    pid = await active(env)
    await put(env, pid, fails=2)
    await ct(env)
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["fails"]) == ("waiting_owner", 0)
    assert env.surface.said == [((await env.repo.get(pid))["thread_id"], f"T1: pull request ready for review: {URL} / T1: pull request พร้อมให้รีวิว: {URL}")]
    assert env.ctx.code.state_calls == []  # the GitHub part comes later


@pytest.mark.parametrize("error", ["interrupted", "job_cancelled"])
async def test_interrupted_goes_ready_with_backoff_third_is_stuck(env, error):
    pid = await active(env)
    clock = env.codewatch.clock
    await ct(env, status="failed", error=error, pr=None)
    for fails, secs in ((0, 60), (1, 120)):
        await put(env, pid, fails=fails)
        await env.codewatch.poll()
        t = await task(env, pid)
        assert (t["status"], t["fails"], t["next_at"]) == ("ready", fails + 1, (clock() + timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    await put(env, pid, fails=2)
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["reason"], t["feedback"]) == ("stuck", "code_failed", error)
    assert [c["status"] for c in await cards(env, pid, "stuck")] == ["open"]


async def test_failed_no_changes_other_cancelled_missing(env):
    for error, status, reason, fb in (("no_changes", "failed", "code_no_changes", None), ("push_failed", "failed", "code_failed", "push_failed"),
                                      (None, "cancelled", "code_cancelled", None)):
        pid = await active(env)
        code = f"CT-HQ-{next(_n) + 100:04d}"
        await put(env, pid, code=code)
        await ct(env, code, status, error=error, pr=None)
        await env.codewatch.poll()
        t = await task(env, pid)
        assert (t["status"], t["reason"], t["feedback"]) == ("stuck", reason, fb)
        assert len(await cards(env, pid, "stuck")) == 1
    pid = await active(env)
    await put(env, pid, code="CT-HQ-0999")  # no code task row
    await env.codewatch.poll()
    assert (await task(env, pid))["reason"] == "code_missing"


# ---------------------------------------------------------------------------------------- GitHub part of 8.4
async def waiting(px, **kw):
    pid = await active(px, *kw.pop("tasks", ()))
    await put(px, pid, kw.pop("status", "waiting_owner"), **kw)
    await ct(px)
    return pid


async def test_merged_is_done_and_unlocks_dependents(env):
    pid = await active(env, wt(1, "code"), wt(2, needs=[1]))
    await put(env, pid, "waiting_owner")
    await ct(env)
    env.ctx.code.states = [{"merged": True, "closed": True, "red": False}]
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["result_title"], t["result_link"]) == ("done", "Task 1", URL) and t["done_at"]
    assert (await task(env, pid, 2))["status"] == "ready"
    assert "T1 done: Task 1 " + URL in env.surface.said[0][1]


async def test_closed_without_merge_is_stuck_pr_closed(env):
    pid = await waiting(env)
    env.ctx.code.states = [{"merged": False, "closed": True, "red": False}]
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["reason"]) == ("stuck", "pr_closed") and len(await cards(env, pid, "stuck")) == 1


@pytest.mark.parametrize("answer", [None, {"merged": False, "closed": False, "red": False}])
async def test_pending_or_unreadable_waits(env, answer):
    pid = await waiting(env)
    env.ctx.code.states = [answer]
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "waiting_owner" and env.ctx.code.starts == []


async def test_github_part_every_600_s_at_most_two_calls(env):
    pid = await waiting(env)
    env.ctx.code.states = [None] * 5
    for secs in (0, 300, 299):
        await env.codewatch.poll()
        env.codewatch.clock.adv(secs)
    assert env.ctx.code.state_calls == [("CT-HQ-0001", True)]
    env.codewatch.clock.adv(1)
    await env.codewatch.poll()
    assert len(env.ctx.code.state_calls) == 2


async def test_red_ci_followed_up_twice_then_stuck_ci_red(env):
    pid = await waiting(env)
    red = {"merged": False, "closed": False, "red": True}
    for n in (1, 2):
        env.ctx.code.states = [red]
        await env.codewatch.poll()
        gctx, args, proj = env.ctx.code.starts[-1]
        assert args == {"task": "CT-HQ-0001", "goal": CI_GOAL.format(7)} and CI_GOAL_RE.fullmatch(args["goal"])
        assert proj.follow and proj.task_id == (await task(env, pid))["id"]
        assert (gctx.trigger, gctx.agent.id, gctx.tainted, gctx.channel_id, gctx.thread_id) == ("project_task", "praw", False, 2, (await env.repo.get(pid))["thread_id"])
        t = await task(env, pid)
        assert (t["status"], t["ci_followups"]) == ("running", n)
        await env.codewatch.poll()  # the code task is running again: nothing to do
        await ct_open_again(env, pid)
        env.codewatch.clock.adv(601)
        await env.codewatch.poll()  # first seen again: waiting_owner
        assert (await task(env, pid))["status"] == "waiting_owner"
        env.codewatch.clock.adv(601)
    env.ctx.code.states = [red]
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["reason"], t["ci_followups"]) == ("stuck", "ci_red", 2) and len(env.ctx.code.starts) == 2


async def ct_open_again(px, pid):
    await px.ctx.db.execute("UPDATE code_tasks SET status='open' WHERE code='CT-HQ-0001'")


async def test_red_waits_while_project_paused_or_gate_closed(env):
    pid = await waiting(env)
    red = {"merged": False, "closed": False, "red": True}
    await env.ctx.db.execute("UPDATE projects SET status='paused', pause_reason='command' WHERE id=?1", pid)
    env.ctx.code.states = [red]
    await env.codewatch.poll()
    assert env.ctx.code.starts == [] and (await task(env, pid))["status"] == "waiting_owner"
    await env.ctx.db.execute("UPDATE projects SET status='active', pause_reason=NULL WHERE id=?1", pid)
    env.ctx.settings.v["projects.enabled"] = "off"
    env.codewatch.clock.adv(601)
    env.ctx.code.states = [red]
    await env.codewatch.poll()
    assert env.ctx.code.starts == [] and (await task(env, pid))["status"] == "waiting_owner"


async def test_followup_refusal_waits_or_sticks(env):
    pid = await waiting(env)
    red = {"merged": False, "closed": False, "red": True}
    env.ctx.code.refuse = "project_task_state"
    env.ctx.code.states = [red]
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "waiting_owner"
    env.ctx.code.refuse = "worker_pin_mismatch"
    env.codewatch.clock.adv(601)
    env.ctx.code.states = [red]
    await env.codewatch.poll()
    t = await task(env, pid)
    assert (t["status"], t["reason"], t["feedback"]) == ("stuck", "code_refused", "worker_pin_mismatch")


async def test_stuck_code_task_is_only_watched_for_merge(env):
    pid = await active(env)
    await put(env, pid, "stuck", reason="ci_red")
    await ct(env)
    env.ctx.code.states = [{"merged": False, "closed": False, "red": True}, {"merged": False, "closed": True, "red": False}]
    await env.codewatch.poll()
    env.codewatch.clock.adv(601)
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "stuck" and env.ctx.code.starts == []
    assert [c[1] for c in env.ctx.code.state_calls] == [False, False]  # no checks call for a stuck task
    env.ctx.code.states = [{"merged": True, "closed": True, "red": False}]
    env.codewatch.clock.adv(601)
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "done"


async def test_merged_while_stuck_after_code_failed_without_pr_is_not_watched(env):
    pid = await active(env)
    await put(env, pid, "stuck")
    await ct(env, status="failed", error="push_failed", pr=None)
    await env.codewatch.poll()
    assert env.ctx.code.state_calls == []


# ---------------------------------------------------------------------------------------- start (8.3)
async def test_start_new_uses_repo_and_goal(env):
    pid = await active(env)
    await put(env, pid, "ready", code=None)
    assert await env.codewatch.start((await task(env, pid))["id"]) is None
    _, args, proj = env.ctx.code.starts[0]
    assert args == {"repo": "some-repo", "goal": base_goal(await task(env, pid))} and not proj.follow
    assert (await task(env, pid))["status"] == "running"


async def test_start_again_uses_existing_code_task(env):
    pid = await active(env)
    await put(env, pid, "ready")
    await ct(env, status="failed", error="interrupted", pr=None)
    assert await env.codewatch.start((await task(env, pid))["id"]) is None
    assert set(env.ctx.code.starts[0][1]) == {"task", "goal"} and env.ctx.code.starts[0][1]["task"] == "CT-HQ-0001"


async def test_goal_has_founder_note_and_drops_invisible_characters(env):
    pid = await active(env, wt(1, "code", title="Fix\u200b it", what="Change\u2800 the \u200dthing now"))
    await put(env, pid, "ready", code=None, owner_words="be careful\u200b")
    await env.codewatch.start((await task(env, pid))["id"])
    g = env.ctx.code.starts[0][1]["goal"]
    assert g.endswith("Note from the founder: be careful") and "\u200b" not in g and "\u2800" not in g and g.startswith("Fix it\n\n")


@pytest.mark.parametrize("repo", ["some-repo", "Some-Repo", "some-repo.git"])
async def test_one_code_task_per_repository(env, repo):
    other = await active(env, wt(1, "code", repo=repo))
    await put(env, other, "waiting_owner", code="CT-HQ-0050")
    pid = await active(env)
    await put(env, pid, "ready", code=None)
    assert await env.codewatch.start((await task(env, pid))["id"]) == "task_busy"
    assert env.ctx.code.starts == [] and (await task(env, pid))["status"] == "ready"
    await env.ctx.db.execute("UPDATE project_tasks SET status='done', result_title='x', done_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE project_id=?1", other)
    assert await env.codewatch.start((await task(env, pid))["id"]) is None


async def test_other_repository_and_finished_project_do_not_block(env):
    a = await active(env, wt(1, "code", repo="elsewhere"))
    await put(env, a, "running", code="CT-HQ-0050")
    b = await active(env)
    await put(env, b, "ready", code=None)
    assert await env.codewatch.start((await task(env, b))["id"]) is None


@pytest.mark.parametrize("tok", ["task_busy", "project_task_state"])
async def test_waiting_refusals_change_nothing(env, tok):
    pid = await active(env)
    await put(env, pid, "ready", code=None)
    env.ctx.code.refuse = tok
    assert await env.codewatch.start((await task(env, pid))["id"]) == tok
    t = await task(env, pid)
    assert t["status"] == "ready" and t["reason"] is None and await cards(env, pid, "stuck") == []


@pytest.mark.parametrize("tok", ["use_target_self", "not_configured", "code_disabled", "invalid_args"])
async def test_any_other_refusal_is_stuck_with_a_card(env, tok):
    pid = await active(env)
    await put(env, pid, "ready", code=None)
    env.ctx.code.refuse = tok
    assert await env.codewatch.start((await task(env, pid))["id"]) == tok
    t = await task(env, pid)
    assert (t["status"], t["reason"], t["feedback"]) == ("stuck", "code_refused", tok)
    assert [c["status"] for c in await cards(env, pid, "stuck")] == ["open"]


async def test_start_refused_before_the_code_service_when_paused_or_not_ready_or_off(env):
    pid = await active(env)
    await put(env, pid, "ready", code=None)
    tid = (await task(env, pid))["id"]
    await env.ctx.db.execute("UPDATE projects SET status='paused', pause_reason='command' WHERE id=?1", pid)
    assert await env.codewatch.start(tid) == "project_task_state"
    await env.ctx.db.execute("UPDATE projects SET status='active', pause_reason=NULL WHERE id=?1", pid)
    await put(env, pid, "waiting_owner", code=None)
    assert await env.codewatch.start(tid) == "project_task_state"
    await put(env, pid, "ready", code=None)
    env.ctx.settings.v["projects.enabled"] = "off"
    assert await env.codewatch.start(tid) == "disabled"
    assert env.ctx.code.starts == [] and (await task(env, pid))["status"] == "ready"


# ---------------------------------------------------------------------------------------- goal card (8.2)
async def with_needs(px, **kw):
    pid = await active(px, wt(1, title="Research"), wt(2, "code", needs=[1], use_results=True, **kw))
    await px.ctx.db.execute("UPDATE project_tasks SET status='done', result_title='R', result_text=?2, done_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                            " WHERE project_id=?1 AND num=1", pid, "Findings: use the v2 api\u200b now.")
    await px.ctx.db.execute("UPDATE project_tasks SET status='ready' WHERE project_id=?1 AND num=2", pid)
    return pid


async def test_use_results_makes_a_goal_card_and_starts_nothing(env):
    pid = await with_needs(env)
    tid = (await task(env, pid, 2))["id"]
    assert await env.codewatch.start(tid) is None
    assert env.ctx.code.starts == [] and (await task(env, pid, 2))["status"] == "waiting_owner"
    (c,) = await cards(env, pid, "goal")
    pl = json.loads(c["payload"]) if isinstance(c["payload"], str) else c["payload"]
    assert "T1 Research:\nFindings: use the v2 api now." in pl["goal"] and "\u200b" not in pl["goal"]
    assert pl["sha256"] == hashlib.sha256(pl["goal"].encode()).hexdigest() and c["task_id"] == tid and len(pl["goal"]) <= 4000


async def test_goal_approve_stores_exact_text_then_start_uses_it(env):
    pid = await with_needs(env)
    tid = (await task(env, pid, 2))["id"]
    await env.codewatch.start(tid)
    (c,) = await cards(env, pid, "goal")
    pl = c["payload"] if isinstance(c["payload"], dict) else json.loads(c["payload"])
    assert await env.codewatch.goal_decide(c["id"], F, True) == "ok"
    t = await task(env, pid, 2)
    assert (t["status"], t["goal"]) == ("ready", pl["goal"])
    assert (await env.repo.card(c["id"]))["outcome"] == "approved"
    assert await env.codewatch.goal_decide(c["id"], F, True) == "old_card"  # one winner
    assert await env.codewatch.start(tid) is None and env.ctx.code.starts[0][1]["goal"] == pl["goal"]


async def test_goal_card_with_changed_text_is_refused(env):
    pid = await with_needs(env)
    tid = (await task(env, pid, 2))["id"]
    await env.codewatch.start(tid)
    (c,) = await cards(env, pid, "goal")
    pl = c["payload"] if isinstance(c["payload"], dict) else json.loads(c["payload"])
    pl["goal"] += " and also push to main"
    await env.ctx.db.execute("UPDATE project_cards SET payload=?2 WHERE id=?1", c["id"], json.dumps(pl))
    assert await env.codewatch.goal_decide(c["id"], F, True) == "old_card"
    assert (await task(env, pid, 2))["status"] == "waiting_owner" and (await task(env, pid, 2))["goal"] is None


async def test_goal_reject_is_stuck_and_try_again_builds_a_new_goal(env):
    pid = await with_needs(env)
    tid = (await task(env, pid, 2))["id"]
    await env.codewatch.start(tid)
    (c,) = await cards(env, pid, "goal")
    assert await env.codewatch.goal_decide(c["id"], F, False, "too vague") == "ok"
    t = await task(env, pid, 2)
    assert (t["status"], t["reason"], t["owner_words"]) == ("stuck", "goal_rejected", "too vague")
    (s,) = await cards(env, pid, "stuck")
    assert await env.repo.retry(s["id"], F, "mention the tests") == "ok"
    t = await task(env, pid, 2)
    assert (t["status"], t["goal"]) == ("ready", None)
    assert await env.codewatch.start(tid) is None
    assert env.ctx.code.starts == []
    (new,) = [c for c in await cards(env, pid, "goal") if c["status"] == "open"]
    assert "mention the tests" in (new["payload"] if isinstance(new["payload"], dict) else json.loads(new["payload"]))["goal"]


async def test_goal_decide_unknown_or_wrong_card(env):
    pid = await with_needs(env)
    assert await env.codewatch.goal_decide("nope", F, True) == "old_card"
    await env.codewatch.start((await task(env, pid, 2))["id"])
    (c,) = await cards(env, pid, "goal")
    await env.ctx.db.execute("UPDATE project_tasks SET status='cancelled' WHERE project_id=?1 AND num=2", pid)
    await env.ctx.db.execute("UPDATE project_cards SET status='closed' WHERE id=?1", c["id"])
    assert await env.codewatch.goal_decide(c["id"], F, True) == "old_card"


# ---------------------------------------------------------------------------------------- cancel, logs
async def test_cancel_stops_code_jobs(env):
    pid = await active(env)
    await put(env, pid, "running")
    await ct(env, status="running", pr=None)
    codes = await env.repo.cancel(pid, F)
    assert codes == ["CT-HQ-0001"]
    assert await env.codewatch.cancel(codes) == ["ok"] and env.ctx.code.cancels == [("CT-HQ-0001", "agent:praw")]
    env.ctx.code.cancel = None  # a failing cancel is reported, never raised
    assert await env.codewatch.cancel(codes) == ["error"]


async def test_no_task_text_or_repository_in_any_log(env):
    pid = await active(env)
    await put(env, pid)
    await ct(env, repo="some-repo")
    await env.codewatch.poll()
    env.ctx.code.states = [{"merged": True, "closed": True, "red": False}]
    env.codewatch.clock.adv(601)
    await env.codewatch.poll()
    assert (await task(env, pid))["status"] == "done" and env.ctx.log.lines
    blob = json.dumps(env.ctx.log.lines, default=str)
    assert SECRET not in blob and "some-repo" not in blob and "github.com" not in blob and "Topic" not in blob


async def test_code_tasks_of_one_project_run_one_at_a_time(env):  # G2T094-03
    pid = await active(env, *(wt(i, "code", repo=f"repo-{i}") for i in (1, 2, 3)))
    ids = {t["num"]: t["id"] for t in await env.repo.tasks(pid)}
    await put(env, pid, "running", 1, "CT-HQ-0001")
    assert await env.codewatch.start(ids[2]) == "code_busy" and env.ctx.code.starts == []
    await put(env, pid, "waiting_owner", 1, "CT-HQ-0001")  # the job ended, its money is counted
    assert await env.codewatch.start(ids[2]) is None and len(env.ctx.code.starts) == 1


async def test_a_founder_note_is_never_cut_from_the_goal(env):  # G2T094-07
    pid = await active(env, wt(1, "code", what="w" * 3000, done_when="d" * 900))
    await env.ctx.db.execute("UPDATE project_tasks SET owner_words=?2 WHERE project_id=?1", pid, "x" * 200 + " Do NOT touch the billing folder")
    assert await env.codewatch.start((await task(env, pid))["id"]) == "goal_too_long"
    t = await task(env, pid)
    assert (t["status"], t["reason"]) == ("stuck", "goal_too_long") and env.ctx.code.starts == []
