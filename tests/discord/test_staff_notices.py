"""TASK-098 T98-27 (spec 3.5, 6.6; AS-6, G1T098-11): the post about a new member and its Remove button. Fake Discord."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import discord
import pytest

from core.discord import staff_notices as SN
from core.discord.buttons import Router, make_custom_id
from core.interfaces import Actor
from core.staff.remove import takeover
from tests.discord_fakes import FakeLog
from tests.staff.test_hire import hired

HQ, BOT, FOUNDER, OTHER, G = 555, 950, 400000000000000001, 400000000000000002, 111
NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


class Chan:
    def __init__(self, cid):
        self.id, self.sent, self.fail, self.edits = cid, [], [], []

    async def send(self, content=None, **kw):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append({"content": content, **kw})
        return NS(id=7000 + len(self.sent))


def mk(ctx):
    chans, closed = {}, set()

    async def fetch_channel(cid):
        return chans.setdefault(cid, Chan(cid))

    async def founder(actor):
        return False

    log = FakeLog()
    ctx.log, ctx.approver_policy = log, NS(is_founder=founder)
    app = NS(ctx=ctx, log=log, chans=chans, closed=closed,
             cfg=NS(approval_channel_id=HQ, discord_guild_id=G, owner_discord_user_id=FOUNDER),
             gate=NS(channel_ok=lambda ch: ch.id not in closed, approver_role_id=None),
             intake=NS(user=NS(id=BOT), get_channel=lambda cid: None, fetch_channel=fetch_channel))
    app.router = Router(log, ctx.db, lambda: BOT)
    s = SN.Notices(app)
    s.register()
    return app, s


def inter(app, uid, mid, kind=discord.InteractionType.component, cid=""):
    out, edits = [], []

    async def rec(*a, **k):
        out.append((a, k))

    async def edit(**k):
        edits.append(k)
    i = NS(type=kind, data={"custom_id": cid}, user=NS(id=uid, bot=False, roles=[]), guild_id=G, channel_id=HQ, channel=NS(id=HQ),
           client=app.intake, message=NS(id=mid, author=app.intake.user, edit=edit), out=out, edits=edits, modals=[],
           response=NS(send_message=rec, defer=rec), followup=NS(send=rec))

    async def send_modal(m):
        i.modals.append(m)
    i.response.send_modal = send_modal
    return i


def said(i):
    return [a[0] for a, _ in i.out if a]


async def world(db, **over):
    ctx, ad, repo, rid = await hired(db, **over)
    assert await ctx.hr.create(rid) == "hired"
    app, s = mk(ctx)
    pid = f"legal-s{rid}"
    nid = (await db.fetchrow("SELECT id FROM staff_notices WHERE kind='hired'"))["id"]
    return ctx, ad, repo, app, s, pid, nid


async def press(app, uid, nid, mid, reason="not needed"):
    """A click and, when a form opens, its submit."""
    c = inter(app, uid, mid, cid=make_custom_id("staff", "remove", nid))
    await app.router.dispatch(c)
    (form,) = c.modals
    form.children[0]._underlying.value = reason
    form.children[0]._input_value = reason
    sub = inter(app, uid, mid, kind=discord.InteractionType.modal_submit)
    await form.callback(sub)
    return sub


def fired(db, pid):
    return db.fetchval("SELECT status FROM personas_runtime WHERE id=?1", pid)


async def test_the_post_shows_the_profile_the_asker_and_the_reason(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    ad_calls = len(ad.calls)
    await s.tick(NOW)
    (post,) = app.chans[HQ].sent
    m = await repo.member(pid)
    text = post["content"]
    for part in (pid, "legal", "(<@123456789012345678>)", "Source: chat", m["skill"][:10], m["why"][:10],
                 "outside text", "without a click"):
        assert part in text, part
    assert len(text) <= 2000 and post["allowed_mentions"].to_dict() == {"parse": []}
    assert post["file"].filename == f"{pid}.md"
    data = post["file"].fp.read().decode()
    assert m["profile"] in data and "claude-sonnet-5-6" in data and "tools:" in data
    (btn,) = post["view"].children
    assert btn.custom_id == make_custom_id("staff", "remove", nid)
    # the answer of the chat request goes to its own room as it was stored
    answer = await db.fetchrow("SELECT * FROM staff_notices WHERE kind='answer'")
    (a,) = app.chans[answer["channel_id"]].sent
    assert a["content"] == answer["text"] and answer["status"] == "sent"
    await s.tick(NOW)
    assert len(app.chans[HQ].sent) == 1 and len(ad.calls) == ad_calls  # once only, no model call
    assert m["skill"] not in str(app.log.rows) and m["why"] not in str(app.log.rows)  # ids and codes only


async def test_as6_cancel(db):
    """Removed before the notice arrived: still posted once, marked removed, without a button."""
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await ctx.growth.staff.fire(pid, "x", Actor("cli", "admin"))
    await s.tick(NOW)
    await s.tick(NOW + timedelta(hours=2))
    (post,) = app.chans[HQ].sent
    assert "removed before the notice arrived" in post["content"] and "view" not in post


async def test_as6_restart(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    app2, s2 = mk(ctx)  # a new process over the same rows
    await s2.tick(NOW)
    assert len(app2.chans[HQ].sent) == 1
    app3, s3 = mk(ctx)
    await s3.tick(NOW)
    assert HQ not in app3.chans


async def test_as6_gate(db):
    """Not gated: with the switch off the notice still goes out, with no model call."""
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    calls = len(ad.calls)
    await s.tick(NOW)
    assert len(app.chans[HQ].sent) == 1 and len(ad.calls) == calls


async def test_as6_orphan(db):
    """A room that cannot be reached: tried for ever, at most every hour, one warning per try."""
    ctx, ad, repo, app, s, pid, nid = await world(db)
    app.closed.add(HQ)
    assert not await s.can_post()
    now, waits = NOW, []
    for _ in range(10):
        await s.tick(now)
        row = await repo.notice(nid)
        nxt = datetime.fromisoformat(row["next_at"].replace("Z", "+00:00"))
        waits.append(int((nxt - now).total_seconds()))
        now = nxt
    assert waits[:3] == [60, 120, 240] and waits[-1] == 3600 and row["status"] == "unsent"
    assert len([1 for m, f in app.log.rows if m == "staff.notice_failed" and f["notice"] == nid]) == 10
    app.closed.clear()
    assert await s.can_post()
    await s.tick(now)
    assert len(app.chans[HQ].sent) == 1


async def test_an_answer_is_closed_after_eight_tries(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    answer = await db.fetchrow("SELECT * FROM staff_notices WHERE kind='answer'")
    app.closed.add(answer["channel_id"])
    for i in range(9):
        await s.tick(NOW + timedelta(hours=2 * i))
    row = await repo.notice(answer["id"])
    assert (row["status"], row["tries"]) == ("closed", 7)


async def test_remove_is_founder_only_and_acts_once(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await s.tick(NOW)
    mid = (await repo.notice(nid))["message_id"]
    sub = await press(app, OTHER, nid, mid)
    assert "Only founders" in said(sub)[0] and await fired(db, pid) == "active"
    c = inter(app, FOUNDER, mid, cid=make_custom_id("staff", "remove", nid))
    await app.router.dispatch(c)
    assert c.modals and await fired(db, pid) == "active"  # the click alone removes nobody
    sub = await press(app, FOUNDER, nid, mid)
    assert await fired(db, pid) == "fired" and "is removed" in said(sub)[0] and sub.edits[-1]["view"] is None
    again = await press(app, FOUNDER, nid, mid)
    assert "already gone" in said(again)[0]
    rows = await db.fetch("SELECT action, field, actor FROM audit_log WHERE ref=?1 AND field='hr' ORDER BY id", pid)
    assert [(r["action"], r["actor"]) for r in rows] == [("hire", "agent:fahsai"), ("fire", f"discord:{FOUNDER}")]
    assert "not needed" not in str(app.log.rows)


async def test_a_click_on_another_message_or_client_is_inactive(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await s.tick(NOW)
    mid = (await repo.notice(nid))["message_id"]
    cid = make_custom_id("staff", "remove", nid)
    other_message = inter(app, FOUNDER, 1, cid=cid)
    other_client = inter(app, FOUNDER, mid, cid=cid)
    other_client.client = NS(user=NS(id=BOT + 1))  # a persona's bot, with its own copy of the message
    other_client.message.author = other_client.client.user
    for c in (other_message, other_client):
        await app.router.dispatch(c)
        assert not c.modals
    assert await fired(db, pid) == "active"


async def test_model_text_stays_visible_text(db):
    """G1T098-11: a masked link and a spoiler in name and skill."""
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await db.execute("UPDATE staff_members SET skill='[skill](http://x.test) ||hide||'")
    await db.execute("UPDATE personas_runtime SET name='[n](http://x.test)' WHERE id=?1", pid)
    await s.tick(NOW)
    text = app.chans[HQ].sent[0]["content"]
    assert "[skill](" not in text and "[n](" not in text and "||hide||" not in text and "hide" in text




async def test_a_crash_after_the_post_posts_again_and_only_the_stored_copy_works(db, monkeypatch):
    ctx, ad, repo, app, s, pid, nid = await world(db)

    async def crash(*a):
        raise RuntimeError("down")
    with monkeypatch.context() as m:
        m.setattr(SN.StaffRepo, "sent", crash)
        await s.tick(NOW)
    await s.tick(NOW + timedelta(hours=2))
    first, second = [p for p in app.chans[HQ].sent if "view" in p]
    assert first["nonce"] == second["nonce"]  # Discord drops it inside its window
    mid = (await repo.notice(nid))["message_id"]
    c = inter(app, FOUNDER, mid - 1, cid=make_custom_id("staff", "remove", nid))
    await app.router.dispatch(c)
    assert not c.modals


async def test_a_closed_approvals_room_stops_the_hire(db):
    ctx, ad, repo, rid = await hired(db)
    app, s = mk(ctx)
    ctx.hr.can_post = s.can_post
    app.closed.add(HQ)  # closed between the profile run and the hire
    assert await ctx.hr.create(rid) == "notice_blocked" and not await db.fetch("SELECT * FROM staff_members")


async def test_the_button_works_after_a_restart_and_no_persona_bot_is_used(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)

    class Bot:
        def __getattr__(self, name):
            raise AssertionError(f"a persona bot was used: {name}")
    app.bots = {p.id: Bot() for p in ctx.personas.all()}
    await s.tick(NOW)
    assert len(app.chans[HQ].sent) == 1
    mid = (await repo.notice(nid))["message_id"]
    app2, _ = mk(ctx)
    sub = await press(app2, FOUNDER, nid, mid)
    assert await fired(db, pid) == "fired" and "is removed" in said(sub)[0]


async def test_a_failing_submit_is_answered_and_logged(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await s.tick(NOW)
    ctx.growth = None
    sub = await press(app, FOUNDER, nid, (await repo.notice(nid))["message_id"])
    assert said(sub) and app.log.events("button.handler_failed") == [{"kind": "staff", "error": "AttributeError"}]


async def test_remove_moves_the_open_work_and_names_who_took_it(db):
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await s.tick(NOW)
    mid = (await repo.notice(nid))["message_id"]
    await db.execute("INSERT INTO tasks (guild_id, origin_channel_id, title, created_by_kind, created_by_id, assignee_agent,"
                     " code, dept) VALUES (1,2,'t','human','1',?1,'LEG-0001','LEG')", pid)
    sub = await press(app, FOUNDER, nid, mid)
    head = ctx.personas.get("thara").name
    assert f"1 open tasks went to {head}" in said(sub)[0]
    a = await db.fetchrow("SELECT actor, new_value FROM audit_log WHERE scope='task' AND field='assignee'")
    assert (a["actor"], a["new_value"]) == (f"discord:{FOUNDER}", "thara")


@pytest.mark.parametrize("denied", ["view_channel", "send_messages", "attach_files"])
async def test_nobody_is_hired_when_the_post_with_its_file_is_not_permitted(db, denied):  # G2T098A-01
    ctx, ad, repo, rid = await hired(db)
    app, s = mk(ctx)
    ch = app.chans[HQ] = Chan(HQ)
    ch.guild = NS(me=object())
    perms = {"view_channel": True, "send_messages": True, "attach_files": True}
    ch.permissions_for = lambda me: NS(**perms)
    assert await s.can_post()
    perms[denied] = False
    ctx.hr.can_post = s.can_post
    assert await ctx.hr.create(rid) == "notice_blocked" and not await db.fetch("SELECT * FROM staff_members")


async def test_remove_counts_the_work_that_the_sweep_moved_first(db):  # G2T098A weakness
    ctx, ad, repo, app, s, pid, nid = await world(db)
    await s.tick(NOW)
    mid = (await repo.notice(nid))["message_id"]
    await db.execute("INSERT INTO tasks (guild_id, origin_channel_id, title, created_by_kind, created_by_id, assignee_agent,"
                     " code, dept) VALUES (1,2,'t','human','1',?1,'LEG-0001','LEG')", pid)
    fire = ctx.growth.staff.fire

    async def fire_then_sweep(p, reason, actor):
        await fire(p, reason, actor)
        await takeover(ctx, p)  # the 15 s sweep gets in between
    ctx.growth.staff.fire = fire_then_sweep
    sub = await press(app, FOUNDER, nid, mid)
    assert f"1 open tasks went to {ctx.personas.get('thara').name}" in said(sub)[0]
