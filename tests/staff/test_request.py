"""TASK-098 T98-24 (spec 6.1; AS-2): a person asks for staff in chat, up to a usable member. Real engine, fake provider."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest

from core.interfaces import Actor, ToolContext
from core.staff.hire import end_request
from core.staff.profile import Profiles
from core.staff.request import Requests, offer
from tests.staff.test_check import REQ
from tests.staff.test_hire import hired, no_lessons, rows
from tests.staff.test_profile import DONE, add, hand_in, world
from tests.test_agent_engine import C, T, U, Sink, req as human
from core.growth.ext import Growth
from core.growth.personas import StaffService
import types

USER = "12345678901234567"
ASK = [C("staff_request", dict(REQ)), U()]


async def env(db, script=()):
    ctx, ad, repo, prof = await world(db, script)
    ctx.growth = Growth(None, None, StaffService(ctx))
    ctx.growth.overlays = types.SimpleNamespace(prompt_block=no_lessons)
    return ctx, ad, repo, Requests(ctx, prof, ctx.hr)


def tc(ctx, pid="thara", *, trigger="human_message", tainted=False, run="r" * 32):
    return ToolContext(agent=ctx.personas.get(pid), run_id=run, guild_id=1, channel_id=10, thread_id=None,
                       trigger=trigger, human_user_id=int(USER), sink=Sink(), origin="discord",
                       human_actor=Actor("discord", USER), tainted=tainted)


async def ask(ctx, args=None, pid="thara", **kw):
    spec = ctx.tools.for_agent(ctx.personas.get("praw"), ("staff_request",))[0]
    return await spec.handler(tc(ctx, pid, **kw), dict(REQ) if args is None else args)


def now(**kw):
    return datetime.now(timezone.utc) + timedelta(**kw)


async def test_a_chat_request_ends_in_a_usable_member(db):
    ctx, ad, repo, rq = await env(db, [ASK, DONE, hand_in(), DONE, [T("hello"), U()]])
    res = await ctx.engine.run(human(Sink(), agent_id="thara"))
    assert res.ok and "staff_request" in {t.name for t in ad.calls[0]["tools"]}
    (r,) = await rows(db, "staff_requests")
    assert (r["origin"], r["status"], r["head"], r["dept"], r["asked_by"], r["channel_id"], r["outside_text"]) == (
        "chat", "writing", "thara", "legal", f"discord:{USER}", 10, 0)
    audit = await db.fetchrow("SELECT * FROM audit_log WHERE action='request' AND scope='persona'")
    assert (audit["ref"], audit["actor"]) == (f"R-{r['id']}", f"discord:{USER}")
    await rq.tick(now())
    r = await repo.request(r["id"])
    assert r["status"] == "hired"
    assert (await ctx.engine.run(human(Sink(), agent_id=r["persona"]))).text == "hello"


@pytest.mark.parametrize("pid,offered", [("thara", True), ("fahsai", True), ("praw", True), ("anan", False)])
async def test_the_tool_is_offered_to_heads_fahsai_and_praw(db, pid, offered):
    ctx, *_ = await env(db)
    assert bool(await offer(ctx, ctx.personas.get(pid))) is offered


@pytest.mark.parametrize("trigger", ["task_assigned", "brainstorm_turn", "voice_note", "project_task"])
async def test_no_other_trigger_is_offered_the_tool(db, trigger):
    ctx, ad, *_ = await env(db, [DONE])
    await ctx.engine.run(human(Sink(), agent_id="thara", trigger=trigger, human_actor=None, human_user_id=None))
    assert "staff_request" not in {t.name for t in ad.calls[0]["tools"]}


async def test_members_and_the_switch_off_get_no_tool(db):
    ctx, ad, repo, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    member = ctx.personas.get(f"legal-s{rid}")
    assert await offer(ctx, member) == []
    assert (await ask(ctx, pid=member.id)).error == "staff_request_refused:not_allowed_here"
    await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    assert await offer(ctx, ctx.personas.get("thara")) == []
    assert (await ask(ctx)).error == "staff_request_refused:switch_off"


async def test_who_may_ask_for_which_department(db):
    ctx, ad, repo, _ = await env(db)
    assert (await ask(ctx, pid="anan")).error == "staff_request_refused:not_allowed_here"
    assert (await ask(ctx, trigger="brainstorm_turn")).error == "staff_request_refused:needs_human"
    assert (await ask(ctx, {**REQ, "dept": "marketing"})).error == "staff_request_refused:wrong_head"
    assert (await ask(ctx, pid="fahsai")).error == "staff_request_refused:dept_unknown"  # no dept named
    assert (await ask(ctx, {**REQ, "why": "x"})).error == "staff_request_refused:field_length field=why"
    assert await rows(db, "staff_requests") == []
    assert (await ask(ctx, {**REQ, "dept": "legal"}, pid="fahsai", tainted=True)).ok
    (r,) = await rows(db, "staff_requests")
    assert (r["head"], r["outside_text"]) == ("thara", 1)  # the asker is recorded as the department's head


async def test_the_company_has_three_open_chat_requests(db):
    ctx, ad, repo, _ = await env(db)
    assert (await ask(ctx)).ok
    assert (await ask(ctx)).error == "staff_request_refused:already_asked"
    for skill in ("Tax review", "Privacy review"):
        assert (await ask(ctx, {**REQ, "skill": skill})).ok
    assert (await ask(ctx, {**REQ, "skill": "Court filings"})).error == "staff_request_refused:busy"


# ---- AS-2: the chat profile run -----------------------------------------------------------------------------------
async def test_as2_cancel_switch_off_hires_nobody_also_with_a_stored_answer(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    await Requests(ctx, Profiles(ctx, ctx.hr), ctx.hr).tick(now())
    assert (await repo.request(rid))["status"] == "dropped" and await rows(db, "staff_members") == []


async def test_as2_restart_a_stored_answer_is_hired_without_a_new_run(db):
    ctx, ad, repo, rid = await hired(db)
    n = len(ad.calls)
    fresh = Requests(ctx, Profiles(ctx, ctx.hr), ctx.hr)
    await fresh.tick(now())
    await fresh.tick(now())
    assert (await repo.request(rid))["status"] == "hired" and len(ad.calls) == n
    assert len(await rows(db, "staff_members")) == 1


async def test_as2_gate_a_chat_request_waits_and_ends_after_24_hours(db):
    ctx, ad, repo, rq = await env(db)
    rid = await add(repo)

    async def over():
        return True
    ctx.budget.over_ceiling = over
    await rq.tick(now())
    assert (await repo.request(rid))["status"] == "writing" and not ad.calls
    await rq.tick(now(hours=25))
    r = await repo.request(rid)
    assert (r["status"], r["code"]) == ("dropped", "gate") and not ad.calls


async def test_as2_orphan_the_head_is_gone_and_the_asker_is_told(db):
    ctx, ad, repo, rq = await env(db)
    rid = await add(repo)
    await ctx.settings.set("approval.head.leg", "none", "cli:test")
    await rq.tick(now())
    r = await repo.request(rid)
    assert (r["status"], r["code"]) == ("refused", "no_head") and not ad.calls
    assert [n["kind"] for n in await rows(db, "staff_notices")] == ["answer"]
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE action='refuse'") == 1


async def test_one_hire_that_raises_does_not_stop_the_others(db):  # G2T098A-05
    ctx, ad, repo, rq = await env(db)
    a, b = await add(repo), await add(repo, skill="Tax review")
    for r in (a, b):
        await repo.update_request(r, answer="{}")
    seen = []

    async def create(rid):
        seen.append(rid)
        if rid == a:
            raise RuntimeError("x")
    ctx.hr.create = create
    await rq.tick(now(hours=30))
    assert seen == [a, b]
    assert {r["status"] for r in await repo.requests()} == {"dropped"}  # the 24 h limit is reached for both


async def test_the_name_of_the_holder_of_a_skill_is_shown_as_text(db):  # D3
    ctx, ad, repo, rq = await env(db)
    from tests.staff.test_check import PROFILE
    rid = await add(repo)
    await repo.update_request(rid, answer=json.dumps(PROFILE))
    assert await ctx.hr.create(rid) == "hired"
    pid = f"legal-s{rid}"
    ctx.personas._by_id[pid] = dataclasses.replace(ctx.personas.get(pid), name="[x](http://a.example) ||s||")
    spec = ctx.tools.for_agent(ctx.personas.get("praw"), ("staff_request",))[0]
    got = await spec.handler(tc(ctx, "thara"), dict(REQ))
    again = await add(repo)
    assert await end_request(ctx, await repo.request(again), "refused", "skill_covered")
    told = (await db.fetchrow("SELECT text FROM staff_notices WHERE kind='answer' ORDER BY rowid DESC"))["text"]
    for text in (got.content, told):
        assert pid in text and "\\[x\\]" in text and "[x]" not in text and "||s||" not in text
