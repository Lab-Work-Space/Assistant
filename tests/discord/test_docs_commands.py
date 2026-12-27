"""T100-09 (spec 10.1): /docs add, list, remove, refresh and test against the real service."""
import re
import types
from pathlib import Path

import discord
import pytest

from core.discord import docs_commands as D
from tests.discord.test_docs_cards import Followup, Intake, Response, app_of
from tests.docs._service_env import FOUNDER, GUIDE, HQ, MEMBER, PRIVATE_ROOM, ROOM, URL, World, doc

SPEC = (Path(__file__).parents[2] / "docs/specs/2026-12-27-docs-rag-spec.md").read_text(encoding="utf-8")


def inter(app, actor=MEMBER, channel=ROOM, guild=1):
    f = Followup()

    async def said_now(content, ephemeral=False):  # the gate refuses before any defer
        f.said.append((content, {"ephemeral": ephemeral}))
    r = Response()
    r.send_message, r.is_done = said_now, lambda: False
    return types.SimpleNamespace(type=discord.InteractionType.application_command, guild_id=guild, channel_id=channel,
                                 channel=app.intake.get_channel(channel),
                                 user=types.SimpleNamespace(id=int(actor.user_id), bot=False), response=r, followup=f)


def said(i):
    return i.followup.said[-1][0]


@pytest.fixture
async def w(tmp_path, monkeypatch):
    w = await World(tmp_path, monkeypatch).open()
    w.app = app_of(w)
    yield w
    await w.close()


async def run(w, fn, *args, actor=MEMBER, channel=ROOM, **kw):
    i = inter(w.app, actor, channel)
    await fn(w.app, i, *args, **kw)
    assert i.response.deferred is True
    return i


def test_reply_texts_equal_spec():
    block = SPEC.split("### 10.1 Commands")[1].split("```text\n")[1].split("```")[0]
    want = dict(re.findall(r'^([A-Z_]+) *= "(.*)"$', block, re.M))
    assert len(want) == 16
    for name, text in want.items():
        assert getattr(D, name) == text, name


async def test_add_link(w):
    i = await run(w, D.docs_add, link=URL, title="คู่มือ")
    row = await w.ctx.db.fetchrow("SELECT * FROM docs_sources")
    assert said(i) == D.PROPOSED.format(id=row["id"])
    assert (row["kind"], row["title"], row["proposed_by"], row["room_id"]) == ("page", "คู่มือ", MEMBER.ref, ROOM)
    assert said(await run(w, D.docs_add, link=URL)) == D.EXISTS


async def test_add_file_and_library_and_collection_arguments(w, monkeypatch):
    seen = []

    async def propose(tctx, kind, **kw):
        seen.append((tctx, kind, kw))
        return 3
    monkeypatch.setattr(w.svc, "propose", propose)
    att = types.SimpleNamespace(filename="a.md", content_type="text/markdown", size=5, url="https://cdn.discordapp.com/a.md")
    for kw in ({"file": att}, {"library": "F00042"}, {"collection": "owasp"}):
        assert said(await run(w, D.docs_add, **kw)) == D.PROPOSED.format(id=3)
    (t, k1, a1), (_, k2, a2), (_, k3, a3) = seen
    assert (k1, k2, k3) == ("file", "file", "owasp")
    assert (a1["attachment"].url, a1["attachment"].size, a2["library_id"], a3["url"]) == (att.url, 5, "F00042", None)
    assert (t.origin, t.guild_id, t.channel_id, t.sink.channel_id, t.agent.id) == ("discord", 1, ROOM, ROOM, "praw")


async def test_exactly_one_source(w):
    for kw in ({}, {"link": URL, "collection": "claude"}, {"link": URL, "library": "F1"}):
        assert said(await run(w, D.docs_add, **kw)) == D.ONE
    assert not w.calls


async def test_refusals_map_to_texts(w):
    assert said(await run(w, D.docs_add, link="http://docs.example.com/x.md")) == D.FAILED.format(token="https_only")
    for token, text in (("too_many_open", D.FULL), ("daily_limit", D.DAILY), ("docs_disabled", D.CLOSED)):
        async def propose(*a, token=token, **kw):
            raise D.ToolErr(token)
        w.svc.propose = propose
        assert said(await run(w, D.docs_add, link=URL)) == text


async def test_token_from_a_child_is_reduced(w):
    async def propose(*a, **kw):
        raise D.ToolErr("<@&1> @everyone " + "x" * 3000)
    w.svc.propose = propose
    text = said(await run(w, D.docs_add, link=URL))
    assert "@" not in text and len(text) < 100


async def test_closed_reply_when_off(w):
    sid = await w.add()
    await w.on("off")
    n = len(w.calls)
    for fn, kw in ((D.docs_add, {"link": URL + "?b"}), (D.docs_list, {})):
        assert said(await run(w, fn, **kw)) == D.CLOSED
    assert len(w.calls) == n
    assert f"D{sid} " in said(await run(w, D.docs_list, actor=FOUNDER))  # spec 12: a Founder still can


async def test_origin_and_not_ready(w):
    i = inter(w.app, guild=7)
    await D.docs_list(w.app, i)
    assert i.response.deferred is None and i.followup.said[0][1]["ephemeral"] is True
    w.app.ctx.docs = None
    assert said(await run(w, D.docs_list)) == D.NOT_READY


async def test_list_shows_only_what_the_room_may_see(w):
    assert said(await run(w, D.docs_list)) == D.EMPTY
    public = await w.add()
    w.web[URL + "?p"] = GUIDE
    private = await w.add(URL + "?p", channel=PRIVATE_ROOM)
    ids = lambda i: [int(n) for n in re.findall(r"^D(\d+)", said(i), re.M)]  # noqa: E731
    assert ids(await run(w, D.docs_list)) == [public]
    assert ids(await run(w, D.docs_list, channel=PRIVATE_ROOM)) == [public, private]
    assert ids(await run(w, D.docs_list, channel=999)) == [public]  # an unknown room sees public only
    assert ids(await run(w, D.docs_list, actor=FOUNDER, channel=HQ)) == [public, private]
    assert ids(await run(w, D.docs_list, channel=HQ)) == [public]
    assert "ใช้งานได้" in said(await run(w, D.docs_list))


async def test_remove_and_refresh(w):
    sid = await w.add()
    for fn in (D.docs_remove, D.docs_refresh):
        assert said(await run(w, fn, sid)) == D.FOUNDER
        assert said(await run(w, fn, 99, actor=FOUNDER)) == D.NONE.format(id=99)
    assert await w.source(sid)
    i = await run(w, D.docs_refresh, sid, actor=FOUNDER)
    assert said(i) == D.SAME.format(id=sid)
    w.web[URL] = doc(("New", "completely different words here " * 30))
    assert said(await run(w, D.docs_refresh, sid, actor=FOUNDER)) == D.HELD_REPLY.format(id=sid)
    w.web.pop(URL)
    assert said(await run(w, D.docs_refresh, sid, actor=FOUNDER)) == D.REFRESH_FAILED.format(id=sid, token="http_error:404")
    assert said(await run(w, D.docs_remove, sid, actor=FOUNDER)) == D.REMOVED.format(id=sid)
    assert not await w.source(sid)


async def test_test_command(w, monkeypatch):
    seen = []

    async def measure(svc, mode):
        seen.append(mode)
        return "\n".join("x" * 300 for _ in range(10))
    monkeypatch.setattr(D.measure, "run", measure)
    assert said(await run(w, D.docs_test, "words")) == D.FOUNDER and not seen
    i = await run(w, D.docs_test, "full", actor=FOUNDER)
    assert seen == ["full"] and len(i.followup.said) == 2 and all(len(c) <= 2000 for c, _ in i.followup.said)


def test_registered(tmp_path):
    app = types.SimpleNamespace(intake=Intake())
    D.register_docs_commands(app)
    (g,) = app.intake.commands
    subs = {c.name: c for c in g.subcommands}
    assert g.name == "docs" and set(subs) == {"add", "list", "remove", "refresh", "test"}
    opts = {o.name: o for o in subs["add"].options}
    assert set(opts) == {"link", "file", "library", "collection", "title"} and not any(o.required for o in opts.values())
    assert opts["file"].input_type == discord.SlashCommandOptionType.attachment
    assert [c.value for c in opts["collection"].choices] == ["owasp", "claude"]
    assert subs["remove"].options[0].min_value == 1
