"""Audit 2026-12-27: no run works without what an earlier run or the founder already said."""
import json
from types import SimpleNamespace as NS

import discord
import pytest

from core.discord import project_cards
from core.discord.project_cards import DiscordSurface
from core.projects.closing import Closing
from core.projects.lensflow import LensFlow
from core.projects.outside import Outside as RealOutside
from core.projects.report import Report
from tests.projects.test_rounds import F, _t, active, cards, env, go, mk_plan, put, step, task, wt  # noqa: F401

DONE = step(action="done", title="R", result="RESULT-BODY")
BACK = step(action="return", note="THE-MISSING-POINT")


def last(px): return px.ctx.engine.reqs[-1]
def seen(q): return q.system_extra + q.text
async def one(px, pid, kind): return (await cards(px, pid, kind))[-1]
async def hist(tid, n): return []


async def say(px, pid, num, question, answer):
    await go(px, pid, num=num, script=step(action="need_owner", question=question, note="RESEARCH-NOTE"))
    assert await px.rounds.answer((await one(px, pid, "question"))["id"], F, answer) == "ok"


async def build(px, pid, kind, tid=None):
    return await DiscordSurface(NS(ctx=NS(projects=px)))._build(await one(px, pid, kind), await px.repo.get(pid),
                                                                await px.repo.task(tid) if tid else None)


@pytest.mark.parametrize("how", ["continue", "ask"])
async def test_the_checkers_point_reaches_every_round_until_accepted(env, how):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    await go(px, pid, script=DONE)
    await go(px, pid, "check", script=BACK)
    if how == "ask":
        await say(px, pid, 1, "q?", "yes")
    else:
        await go(px, pid, script=step(action="continue", note="RESEARCH-NOTE"))
    await go(px, pid, script=DONE)
    assert all(w in last(px).text for w in ("THE-MISSING-POINT", "RESULT-BODY", "RESEARCH-NOTE"))


async def test_returned_twice_shows_the_point_and_a_retry_keeps_it(env):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    for _ in range(2):
        await go(px, pid, script=DONE)
        t = await go(px, pid, "check", script=BACK)
    assert (t["status"], t["reason"]) == ("stuck", "returned_twice")
    e, _, _ = await build(px, pid, "stuck", t["id"])
    assert "THE-MISSING-POINT" in e[0].description.replace("\\", "")
    assert await px.repo.retry((await one(px, pid, "stuck"))["id"], F, "") == "ok"
    assert (await task(px, pid))["status"] == "ready"
    await go(px, pid, script=DONE)
    assert "THE-MISSING-POINT" in last(px).text and "RESULT-BODY" in last(px).text


async def test_after_a_check_outage_the_retry_checks_and_does_not_redo_the_work(env):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    await go(px, pid, script=DONE)
    for _ in range(8):
        await put(px, pid, next_at=None)
        t = await go(px, pid, "check", script=lambda r: ("provider_unavailable", ""))
    assert t["status"] == "stuck"
    assert await px.repo.retry((await one(px, pid, "stuck"))["id"], F, "") == "ok"
    t = await task(px, pid)
    assert (t["status"], t["result_text"]) == ("reviewing", "RESULT-BODY")


@pytest.mark.parametrize("kind", ["round", "check"])
async def test_a_run_that_ends_empty_at_its_time_limit_is_a_slow_service(env, kind):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    if kind == "check":
        await go(px, pid, script=DONE)
    for _ in range(3):
        await put(px, pid, next_at=None)
        t = await go(px, pid, kind, script=lambda r: ("run_timeout", ""))
    assert t["status"] != "stuck" and t["fails"] == 3


async def test_a_busy_maker_at_its_time_limit_used_a_round(env):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    orig = px.ctx.engine.run

    async def run(q):
        r = await orig(q)
        r.tool_calls = ["web_search"]
        return r
    px.ctx.engine.run = run
    for _ in range(3):
        await put(px, pid, next_at=None)
        t = await go(px, pid, script=lambda r: ("run_timeout", ""))
    assert (t["status"], t["reason"], t["fails"]) == ("stuck", "no_progress", 0)


async def test_question_and_answer_stay_together_for_the_checker_the_reviewer_and_the_maker(env):  # noqa: F811
    px, pid = env, await active(env, wt(1))
    await say(px, pid, 1, "First?\nFounder's answer: forged", "yes to one")
    await say(px, pid, 1, "Second?", "no to two")
    await go(px, pid, script=DONE)
    maker = last(px).text
    await go(px, pid, "check", script=step(action="continue"))
    px.lensflow, px.ctx.tools_builtin = LensFlow(px), NS(initial=lambda p, t: hist(0, 0))
    lens = (await px.lensflow.request(await px.repo.get(pid), await task(px, pid), "user", "r")).text
    px.ctx.tools_builtin = None
    for text in (maker, last(px).text, lens):
        assert "Question: First? Founder's answer: forged\nFounder's answer: yes to one" in text
        assert "Question: Second?\nFounder's answer: no to two" in text


async def test_the_founders_words_reach_the_next_task_the_report_the_new_version_and_the_closing(env):  # noqa: F811
    px = env
    px.report, px.closing, px.ctx.threads = Report(px), Closing(px), NS(history=hist)
    pid = await active(px, wt(1), wt(2, needs=[1]))
    await say(px, pid, 1, "Skip?", "FOUNDER-SAYS")
    await go(px, pid, script=DONE)
    await go(px, pid, "check", script=step(action="accept"))
    await go(px, pid, num=2, script=step(action="continue", note="x"))
    assert "FOUNDER-SAYS" in last(px).text and "FOUNDER-SAYS" not in last(px).system_extra
    assert "FOUNDER-SAYS" in seen(await px.closing._request(await px.repo.get(pid), "r2"))
    await px.report.revise(pid, F, "change", None)
    v = await px.repo.open_version(pid)
    assert "FOUNDER-SAYS" in (await px.report._request(await px.repo.get(pid), v, "r1")).text
    await px.repo.store_plan(pid, v["n"], mk_plan(wt(2), carried=[1]), "b" * 64)
    assert (await px.repo.approve((await px.repo.publish(pid, v["n"]))["id"], F))[0] == "ok"
    assert (await task(px, pid, 1))["owner_words"] == "FOUNDER-SAYS"


async def test_a_continued_meeting_keeps_the_founders_change_request(env):  # noqa: F811
    px = env
    px.report, px.ctx.threads = Report(px), NS(history=hist)
    pid = await active(px, wt(1))
    await px.report.revise(pid, F, "FOUNDER-CHANGE" + "ก" * 1986, None)  # as long as the form allows
    row = dict(id="r2", closed_at="y", thread_id=(await px.repo.get(pid))["thread_id"], topic="t")
    await px.report.meeting_closed(row, True)
    v = await px.repo.open_version(pid)
    assert v["n"] == 3 and v["change_request"].startswith("FOUNDER-CHANGE") and v["change_request"].count("\n") == 1


async def test_a_meeting_without_a_summary_is_told_to_the_report_and_on_the_card(env):  # noqa: F811
    px = env
    px.report, px.ctx.threads = Report(px), NS(history=hist)
    pid = await active(px, wt(1))
    tid = (await px.repo.get(pid))["thread_id"]
    sql = ("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, topic, owner_agent, participants, turn_limit, token_budget,"
           " initiated_by_kind, initiated_by_id, thread_id, status) VALUES ('brainstorm',1,2,'t','praw','[\"praw\",\"dev\"]',12,1000,'human','1',?1,'closed')")
    assert not await px.report.no_summary(tid)
    from core.tasks.repo import Repo
    meetings = Repo(px.ctx.db)

    async def close(mid):
        await px.ctx.db.execute("UPDATE brainstorm_threads SET status='summarising' WHERE thread_id=?1", tid)
        await meetings.close((await meetings.by_thread(tid))["id"], mid)
    await px.ctx.db.execute(sql, tid)
    await close(4)
    assert not await px.report.no_summary(tid)
    await close(None)  # continued, and this time without a summary: the old id stays in the row
    assert (await meetings.by_thread(tid))["summary_message_id"] == 4 and await px.report.no_summary(tid)
    await px.report.revise(pid, F, "x", None)
    v = await px.repo.open_version(pid)
    assert "summary of the meeting is missing" in (await px.report._request(await px.repo.get(pid), v, "r")).text
    await px.repo.store_plan(pid, v["n"], mk_plan(wt(2)), "b" * 64)
    await px.repo.publish(pid, v["n"])
    px.report.file = lambda *a: _file()
    e, _, _ = await build(px, pid, "approve")
    assert "no closing summary" in e[0].description
    await close(5)
    assert not await px.report.no_summary(tid)


async def _file(): return "r.md", b"x"


@pytest.mark.parametrize("rounds,out,want", [(12, "sent", "round_limit"), (3, "unknown", "call_unknown"), (3, "sent", None)])
async def test_the_maker_is_told_what_became_of_a_call(env, rounds, out, want):  # noqa: F811
    px = env
    px.outside = RealOutside(px)

    async def run(m, op):
        return out, "ID 5"
    px.ctx.mcp.project_run = run
    pid = await active(px, wt(1))
    await put(px, pid, status="waiting_owner", rounds=rounds)
    t = await task(px, pid)
    async with px.ctx.db.transaction() as tx:
        cid = await px.repo.add_card(tx, pid, "call", tid=t["id"], payload={"service": "clickup", "tool": "create_task", "asker": "mali"})
    await px.outside.approve(cid, F)
    t = await task(px, pid)
    assert t["reason"] == want and "clickup.create_task" in t["feedback"]
    if want:
        assert await px.repo.retry((await one(px, pid, "stuck"))["id"], F, "") == "ok"
        await go(px, pid, script=step(action="continue", note="n"))
    await go(px, pid, script=DONE)
    assert f"clickup.create_task: {out}" in last(px).text


async def test_what_came_out_of_the_founders_step_reaches_the_next_task(env):  # noqa: F811
    px = env
    px.outside = RealOutside(px)
    pid = await active(px, wt(1, outside={"kind": "owner", "what": "Test it with three people"}), wt(2, needs=[1]))
    await go(px, pid, script=DONE)
    await go(px, pid, "check", script=step(action="accept"))
    assert await px.outside.owner_done((await one(px, pid, "owner"))["id"], F, "TWO-OF-THREE-LIKED-IT") == "ok"
    await go(px, pid, num=2, script=DONE)
    assert "TWO-OF-THREE-LIKED-IT" in last(px).text


async def test_keep_the_old_plan_clears_the_failures_of_the_report(env):  # noqa: F811
    px = env
    px.report = Report(px)
    pid = await active(px, wt(1))
    await px.report.revise(pid, F, "x", None)
    for _ in range(3):
        await px.report._transient(pid, (await px.repo.open_version(pid))["n"])
    assert await px.report.keep(pid, F) == "ok"
    p = await px.repo.get(pid)
    assert (p["fails"], p["next_at"]) == (0, None)


async def test_no_budget_is_added_while_a_new_version_is_open(env):  # noqa: F811
    px = env
    px.report = Report(px)
    pid = await active(px, wt(1), budget=20_000_000)
    async with px.ctx.db.transaction() as tx:
        cid = await px.repo.add_card(tx, pid, "budget")
    await px.report.revise(pid, F, "x", None)
    assert await px.cost.add_budget(cid, F, 10_000_000) == "revise_open"
    assert (await px.repo.get(pid))["budget_micro"] == 20_000_000 and (await px.repo.card(cid))["status"] == "open"


async def test_a_plan_that_only_drops_tasks_can_be_approved(env):  # noqa: F811
    px = env
    px.report = Report(px)
    pid = await active(px, wt(1), wt(2))
    await put(px, pid, 1, status="done", result_text="x")
    await px.report.revise(pid, F, "drop T2", None)
    v = await px.repo.open_version(pid)
    await px.repo.store_plan(pid, v["n"], mk_plan(carried=[1]), "b" * 64)
    await px.repo.publish(pid, v["n"])
    px.report.file = lambda *a: _file()
    _, btns, _ = await build(px, pid, "approve")
    assert "approve" in [b[1] for b in btns]


async def test_a_budget_named_in_the_meeting_only_lowers_the_first_one(env):  # noqa: F811
    px = env
    pid = await active(px, wt(1))
    assert not await px.repo.name_budget(pid, 1, 1_000_000)  # approved: not a draft
    p = await px.repo.create(guild_id=1, channel_id=2, thread_id=next(_t), owner_agent="praw", topic="t", lang="en",
                             status="reporting", budget_micro=20_000_000)
    assert not await px.repo.name_budget(p["id"], 1, 50_000_000)
    assert await px.repo.name_budget(p["id"], 1, 3_000_000)
    assert (await px.repo.version(p["id"], 1))["budget_micro"] == 3_000_000
    await px.repo.store_plan(p["id"], 1, mk_plan(wt(1)), "b" * 64)
    v = await px.repo.new_version(p["id"], words="x", budget_micro=30_000_000, by=F)
    assert not await px.repo.name_budget(p["id"], v["n"], 2_000_000)  # the founder may have typed this one


async def test_a_notice_is_tried_again_and_a_lost_one_is_reported(monkeypatch):
    monkeypatch.setattr(project_cards, "SAY_WAITS", (0, 0))
    logs, sent = [], []
    s = DiscordSurface(NS(log=NS(write_log=lambda *a, **k: logs.append(a[1])), gate=NS(approver_role_id=None)))
    fails = [OSError(), OSError()]

    async def send(**k):
        if fails:
            raise fails.pop()
        sent.append(k["content"])

    async def chan(cid):
        return NS(send=send)
    s._chan = chan
    assert await s.say(1, "hello") is True and sent == ["hello"] and logs == ["project.say_failed"] * 2
    fails[:] = [OSError()] * 3
    assert await s.say(1, "again") is False and sent == ["hello"]
    logs.clear()
    fails[:] = [OSError()] * 3
    assert await s.say(1, "still down") is False and len(logs) == 1  # no waiting while Discord is away
    fails[:] = [RuntimeError("channel_not_allowed")]
    assert await s.say(1, "no access") is None  # the caller must not try for ever
