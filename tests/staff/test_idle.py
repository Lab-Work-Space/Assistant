"""TASK-098 T98-28 (spec 6.8; AS-7): the monthly post about members without work. Fake clock only."""
from datetime import date, timedelta

from core.staff.idle import idle_pass
from tests.discord.test_staff_notices import HQ, NOW, FOUNDER, fired, mk, press, said, world


async def made(db, **kw):
    """A hired member, the `hired` and `answer` notices already out of the way."""
    ctx, ad, repo, app, s, pid, nid = await world(db, **kw)
    await db.execute("UPDATE staff_notices SET status='closed'")
    return ctx, ad, repo, app, s, pid, date.fromisoformat((await repo.member(pid))["day"])


async def idle_rows(db):
    return await db.fetch("SELECT * FROM staff_notices WHERE kind='idle'")


async def used(db, pid, day):
    await db.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, input_tokens, output_tokens, units,"
                     " cache_read_tokens, cache_write_tokens, cost_micro_usd) VALUES (?1,?2,'p','m','chat',1,1,0,0,0,0)",
                     pid, day.isoformat())


async def test_29_days_is_not_listed_30_is(db):
    ctx, ad, repo, app, s, pid, day = await made(db)
    assert await idle_pass(ctx, (day + timedelta(29)).isoformat()) == 0 and not await idle_rows(db)
    assert await idle_pass(ctx, (day + timedelta(30)).isoformat()) == 1
    assert await fired(db, pid) == "active"  # nothing is removed by itself


async def test_work_counts_from_the_last_run(db):
    ctx, ad, repo, app, s, pid, day = await made(db)
    await used(db, pid, day + timedelta(20))
    assert await idle_pass(ctx, (day + timedelta(49)).isoformat()) == 0
    assert await idle_pass(ctx, (day + timedelta(50)).isoformat()) == 1


async def test_one_post_a_month_over_restarts_and_the_button_removes(db):
    ctx, ad, repo, app, s, pid, day = await made(db)
    today = day + timedelta(40)
    assert await idle_pass(ctx, today.isoformat()) == 1
    assert await idle_pass(ctx, today.isoformat()) == 0  # second pass, or a new process, in the same month
    calls = len(ad.calls)
    await s.tick(NOW)
    (post,) = app.chans[HQ].sent
    assert pid in post["content"] and day.isoformat() in post["content"] and "Nothing is removed by itself" in post["content"]
    (btn,) = post["view"].children
    assert btn.label.startswith("Remove / ") and len(btn.label) <= 80 and len(ad.calls) == calls
    (row,) = await idle_rows(db)
    assert await idle_pass(ctx, today.isoformat()) == 0 and row["status"] == "sent"
    assert await idle_pass(ctx, (today + timedelta(31)).isoformat()) == 1  # a new month
    sub = await press(app, FOUNDER, row["id"], row["message_id"])
    assert await fired(db, pid) == "fired" and "is removed" in said(sub)[0]


async def test_as7_cancel(db):
    """It only helps to remove, so it also posts with the switch off."""
    ctx, ad, repo, app, s, pid, day = await made(db)
    await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    assert await idle_pass(ctx, (day + timedelta(30)).isoformat()) == 1


async def test_as7_restart(db):
    ctx, ad, repo, app, s, pid, day = await made(db)
    await idle_pass(ctx, (day + timedelta(30)).isoformat())
    app2, s2 = mk(ctx)
    await s2.tick(NOW)
    await s2.tick(NOW + timedelta(1))
    assert len(app2.chans[HQ].sent) == 1 and await idle_pass(ctx, (day + timedelta(30)).isoformat()) == 0


async def test_as7_gate(db):
    ctx, ad, repo, app, s, pid, day = await made(db)
    calls = len(ad.calls)
    await idle_pass(ctx, (day + timedelta(30)).isoformat())
    await s.tick(NOW)
    assert len(ad.calls) == calls


async def test_as7_orphan(db):
    """A removed member is not listed, also when it was removed after the row was written."""
    ctx, ad, repo, app, s, pid, day = await made(db)
    await idle_pass(ctx, (day + timedelta(30)).isoformat())
    await db.execute("UPDATE personas_runtime SET status='fired' WHERE id=?1", pid)
    await s.tick(NOW)
    assert HQ not in app.chans and [r["status"] for r in await idle_rows(db)] == ["closed"]
    assert await idle_pass(ctx, (day + timedelta(70)).isoformat()) == 0


async def test_model_text_stays_visible_text_in_the_idle_post(db):
    """G1T098-11."""
    ctx, ad, repo, app, s, pid, day = await made(db)
    await db.execute("UPDATE personas_runtime SET name='[n](http://x.test) ||hide||' WHERE id=?1", pid)
    await idle_pass(ctx, (day + timedelta(30)).isoformat())
    await s.tick(NOW)
    text = app.chans[HQ].sent[0]["content"]
    assert "[n](" not in text and "||hide||" not in text and "hide" in text
