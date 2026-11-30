import json

import pytest

from tests.discord_fakes import ADMIN, ALLOWED, APPROVAL, Channel
from tests.reminders.conftest import BOT, FRIEND, OWNER, SETTINGS_CH, create, rows, set_setting, tctx


async def test_create_ok_and_shape(env):
    r = await create(env)
    assert r.ok and r.content == "RM-0001 set: 2026-12-01 (Tue / อังคาร) 13:30 Asia/Bangkok, repeat none, here"
    assert r.data["code"] == "RM-0001" and r.data["weekday"] == "Tue"
    (row,) = await rows(env)
    assert row["next_at"] == "2026-12-01T06:30:00.000Z" == row["try_at"] and row["channel_id"] == ALLOWED


async def test_repeat_first_occurrence_inclusive(env):
    r = await create(env, repeat="daily", at="2026-12-01T13:30")
    assert r.ok and (await rows(env))[0]["next_at"] == "2026-12-01T06:30:00.000Z"
    r = await create(env, repeat="weekly:thu", at="2026-12-01T13:30")
    assert (await rows(env))[1]["next_at"] == "2026-12-03T06:30:00.000Z"


@pytest.mark.parametrize("over,tok", [
    ({"at": "2026-12-01T10:00"}, "at_too_soon"),   # 0 s ahead
    ({"at": "2026-12-01T10:00", "repeat": "none"}, "at_too_soon"),
    ({"at": "2027-12-02T10:01"}, "at_too_far"),
    ({"at": "2027-02-29T10:00"}, "at_format"),
    ({"repeat": "weekly:xx"}, "repeat_invalid"),
    ({"text": "​ \u0007"}, "text_empty"),
])
async def test_errors(env, over, tok):
    r = await create(env, **over)
    assert not r.ok and r.error == tok


async def test_window_edges(env):
    assert (await create(env, at="2026-12-01T10:00")).error == "at_too_soon"  # now is 10:00:00 local
    assert (await create(env, at="2026-12-01T10:01")).ok  # exactly 60 s
    assert (await create(env, at="2027-12-01T10:00")).ok  # exactly 365 d
    assert (await create(env, at="2027-12-01T10:01")).error == "at_too_far"


async def test_missing_and_gates(env):
    assert (await env.svc.handle(tctx(env), {"action": "create", "text": "x"})).error == "missing:at"
    assert (await env.svc.handle(tctx(env), {"action": "create", "at": "2026-12-02T10:00"})).error == "missing:text"
    assert (await env.svc.handle(tctx(env), {"action": "cancel"})).error == "missing:code"
    assert (await create(env, tctx(env, trigger="voice_note"))).error == "not_allowed_here"
    assert (await create(env, tctx(env, origin="cli"))).error == "not_allowed_here"
    await set_setting(env.db, "reminders.enabled", "off")
    assert (await create(env)).error == "reminders_disabled"
    assert await env.svc.initial(tctx(env).agent, "x") == []


async def test_initial_on_and_fired(env):
    p = tctx(env).agent
    assert await env.svc.initial(p, "x") == [env.svc.spec]
    env.personas.fired.add("praw")
    assert await env.svc.initial(p, "x") == []


async def test_text_mask_control_and_bound(env):
    r = await create(env, text="a\x00b​c\nd Bearer abcdefghijklmnop12345 " + "x" * 480)
    assert r.ok
    t = (await rows(env))[0]["text"]
    assert "\x00" not in t and "​" not in t and "\n" in t and "abcdefghijklmnop12345" not in t and len(t) <= 500


async def test_masking_expansion_fits_check(env):  # G066-07
    r = await create(env, text=("Bearer x " * 55)[:500])
    assert r.ok and len((await rows(env))[0]["text"]) <= 500


async def test_mentions(env):
    ids = frozenset({FRIEND, BOT, OWNER})
    r = await create(env, tctx(env, mention_ids=ids), mentions=[str(FRIEND), str(BOT), str(OWNER)])
    assert r.ok and json.loads((await rows(env))[0]["mention_ids"]) == [FRIEND]
    assert (await create(env, tctx(env), mentions=[str(FRIEND)])).error == "mention_not_in_message"
    assert (await create(env, tctx(env, mention_ids=frozenset({999999999999999999})), mentions=["999999999999999999"])).error == "mention_not_member"
    assert (await create(env, tctx(env, mention_ids=ids), mentions=[str(FRIEND)], deliver="dm")).error == "mentions_in_dm"


async def test_targets(env):
    assert (await create(env, tctx(env, channel_id=APPROVAL))).error == "target_not_allowed"
    assert (await create(env, tctx(env, channel_id=ADMIN))).error == "target_not_allowed"
    assert (await create(env, tctx(env, channel_id=SETTINGS_CH))).error == "target_not_allowed"
    env.allowed.discard(ALLOWED)
    assert (await create(env)).error == "target_not_allowed"
    env.allowed.add(ALLOWED)
    th = Channel(777000000000000001, parent=env.chans[SETTINGS_CH])
    env.chans[th.id] = th
    env.allowed.add(SETTINGS_CH)
    assert (await create(env, tctx(env, channel_id=SETTINGS_CH, thread_id=th.id))).error == "target_not_allowed"  # by parent id
    r = await create(env, tctx(env, guild_id=None))  # a DM run
    assert r.ok and (await rows(env))[0]["target_kind"] == "dm" and r.data["deliver"] == "dm"
    del env.members[OWNER]
    assert (await create(env, deliver="dm")).error == "dm_not_allowed"


async def test_tainted_rules(env):  # OQ-2 + G066-01b
    t = tctx(env, tainted=True, mention_ids=frozenset({FRIEND}))
    assert (await create(env, t, mentions=[str(FRIEND)])).error == "tainted_run"
    assert (await create(env, t)).ok
    assert (await create(env, t)).error == "tainted_run"  # second create in a tainted run
    clean = tctx(env)
    assert (await create(env, clean)).ok and (await create(env, clean)).ok and clean.tainted_creates == 0
    two = tctx(env, mention_ids=frozenset({FRIEND}))
    assert (await create(env, two, mentions=[str(FRIEND)])).ok and (await create(env, two, mentions=[str(FRIEND)])).ok


async def test_url_rule(env):  # G066-01c
    own = tctx(env, urls={"https://example.com/a"})
    assert (await create(env, own, text="see https://example.com/a.")).ok
    assert (await create(env, tctx(env), text="see https://example.com/preview")).error == "url_not_in_message"
    assert (await create(env, tctx(env, urls={"http://10.0.0.1/x"}), text="http://10.0.0.1/x")).error == "url_not_in_message"
    assert (await create(env, tctx(env), text="see HTTPS://evil.example/x")).error == "url_not_in_message"  # G2T066-01


async def test_list_cancel_and_privacy(env):
    await create(env, text="guild text")
    await create(env, tctx(env, guild_id=None), text="secret dm text")
    out = (await env.svc.handle(tctx(env), {"action": "list"})).content
    assert "guild text" in out and "secret dm text" not in out and "RM-0002" in out and "dm" in out  # G066-10
    dm_run = (await env.svc.handle(tctx(env, guild_id=None), {"action": "list"})).content
    assert "secret dm text" in dm_run
    r = await env.svc.handle(tctx(env), {"action": "cancel", "code": "RM-0001"})
    assert r.ok and "guild text" not in r.content
    assert (await env.svc.handle(tctx(env), {"action": "cancel", "code": "RM-0001"})).error == "already_closed"
    assert (await env.svc.handle(tctx(env), {"action": "cancel", "code": "RM-0099"})).error == "not_found"
    other = tctx(env, human_user_id=FRIEND)
    assert (await env.svc.handle(other, {"action": "cancel", "code": "RM-0002"})).error == "not_found"  # same token as unknown
    assert (await rows(env, "id=1"))[0]["cancelled_by"] == f"discord:{OWNER}"


def test_untainted_by_action():
    from core.agents.engine import untainted
    assert untainted("reminder", {"action": "create"}) and untainted("reminder", {"action": "cancel"})
    assert not untainted("reminder", {"action": "list"}) and not untainted("reminder", None)
    assert untainted("calc") and not untainted("web_fetch")


async def test_engine_mention_ids_regex():
    import re
    rx = r"<@!?([0-9]{17,20})>"
    assert re.findall(rx, "hi <@444444444444444402> <@!444444444444444403> <@&444444444444444404> <@123>") == \
        ["444444444444444402", "444444444444444403"]
