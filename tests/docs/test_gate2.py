"""Security Gate 2 of TASK-100 (docs/security/2026-12-27-gate2-docs-rag.md): one section per finding, G2T100-01 to 16."""
import asyncio
import concurrent.futures
import dataclasses
import gzip
import hashlib
import json
import sqlite3
import threading
import tracemalloc
import types

import pytest
import pytest_asyncio

from core.agent_tools import registry as R
from core.docs import embed, fetch as F, index as IX, service as SV, split
from core.interfaces import Actor, ProviderError, ToolResult, ToolSpec
from core.tools_builtin.service import ToolErr
from tests.discord_fakes import HUMAN
from tests.docs import test_tools as TT
from tests.docs._service_env import GUIDE, MEMBER, PRIVATE_ROOM, URL, World, doc
from tests.docs.test_search import add, one, vec
from tests.docs.test_search import svc as base_svc  # noqa: F401
from tests.docs.test_tools import w as tools_world  # noqa: F401
from tests.test_agent_engine import C, Sink, T, U, make, req
from tests.test_reply_gate import PRAW_BOT, M, make as gate_make

SECRET = "The salary table of the board says 100"


@pytest_asyncio.fixture
async def w(tmp_path, monkeypatch):
    x = await World(tmp_path, monkeypatch).open()
    yield x
    await x.close()


def token(name):
    return pytest.raises(ToolErr, match=f"^{name}$")


def peak_of(fn):
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# ---- G2T100-01: a small file cannot use up the memory ------------------------------------------------------------------
def test_long_heading_uses_no_memory():
    text = "# " + "a" * 200_000 + "\n" + "".join(f"## {i}\nx\n" for i in range(300))
    out = []
    assert peak_of(lambda: out.extend(split.split_page("k", "t", text))) < 20 << 20  # 60 MB when each section keeps the H1
    assert len(out) == 300 and max(len(p.head) for p in out) <= 300


def test_many_parts_stop_early():
    with token("too_many_parts"):
        split.split_page("k", "t", "# a\nb\n" * 150_000)
    with token("too_many_parts"):
        split.split_page("k", "t", "# a\n" * 150_000)  # sections without text


def test_built_text_is_bounded(monkeypatch):
    text = "# " + "h" * 300 + "\n" + "## s\nx\n" * 100  # about 31,000 characters of parts from 1,000 of text
    assert len(split.split_page("k", "t", text)) == 100
    monkeypatch.setattr(split, "BUILT_CAP", 5_000)
    with token("too_large"):
        split.split_page("k", "t", text)


async def test_measure_bounds_all_pages_together(w, monkeypatch):
    pages = [F.Page(str(i), URL, "T", "x" * 2000) for i in range(10)]
    seen = []
    real = w.svc._parts

    async def parts(page, *a):
        seen.append(page.key)
        return await real(page, *a)

    w.svc._parts = parts
    monkeypatch.setattr(split, "BUILT_CAP", 5_000)
    with token("too_large"):
        await w.svc._measure(pages)
    assert len(seen) == 3
    monkeypatch.setattr(split, "BUILT_CAP", 1 << 26)
    monkeypatch.setattr(SV, "PARTS_CAP", 2)
    seen.clear()
    with token("too_many_parts"):
        await w.svc._measure(pages)
    assert len(seen) == 3


ORDINARY = ("intro\n\n# Guide ##\n\n## Setup\n\n" + "word " * 900 + "\n\n```py\n" + "x = 1\n" * 600 + "```\n\n## Setup\n\n"
            "ภาษาไทย " + "ก" * 3000 + "\n\n### " + "h" * 280 + "\n\nBearer x\n")


def test_ordinary_documents_split_as_before():
    """The digest was taken with the splitter of commit cb25ce8, before the fix."""
    parts = split.split_page("k", "Guide", ORDINARY)
    assert len(parts) == 8
    assert hashlib.sha256(repr([tuple(p) for p in parts]).encode()).hexdigest() == \
        "5ff75c5f5c688e5280f3a61d8512a9a5114270cc85425052e1a2a85ef026bd7f"


async def test_check_is_not_due_again_after_a_kill(w):
    sid = await w.add()
    w.web[URL] = GUIDE + "x"
    w.later(days=8)

    async def killed(pages):
        raise asyncio.CancelledError

    w.svc._measure = killed
    with pytest.raises(asyncio.CancelledError):
        await w.svc._weekly()
    assert (await w.source(sid))["next_check"] > w.svc._now()


async def test_busy_check_stays_due(w):
    sid = await w.add()
    w.later(days=8)
    due = (await w.source(sid))["next_check"]

    async def busy(*a, **k):
        raise ToolErr("busy")

    w.svc.files.fetch = busy
    await w.svc._weekly()
    assert (await w.source(sid))["next_check"] == due


# ---- G2T100-02: the marks stay with the room ---------------------------------------------------------------------------
class Room:
    """The real gate, engine, registry, tools and knowledge store; a scripted model and one fake clock."""

    def __init__(self, world, tmp_path, script):
        self.now = 1000.0
        self.eng, ectx, self.adapter, _ = make(script, cfg_over={"agent_max_tool_rounds": 6,
                                                                 "context_buffer_ttl_s": 1800})
        ectx.tools = world.reg

        async def initial(persona, text):
            return list(TT.NAMES)

        ectx.docs = types.SimpleNamespace(initial=initial, private_live=lambda t: SV.DocsService.private_live(world.svc, t))
        self.gate, self.app, gctx, _, _ = gate_make(tmp_path / "g", world.svc.ctx.db)
        gctx.engine = self.eng
        self.eng.clock = self.gate.buffer.clock = self.gate.clock = lambda: self.now

        def sink(ch, p):
            s = Sink()
            s.channel_id = ch.id
            return s

        gctx.sinks = types.SimpleNamespace(for_channel=sink, for_dm=None)
        self.seen = []
        real = world.reg.invoke

        async def invoke(t, c, allowed):
            r = await real(t, c, allowed)
            self.seen.append((c.name, r.ok, r.error))
            return r

        world.reg.invoke = invoke

    async def say(self, text="praw go", pid="praw", **kw):
        self.seen.clear()
        await self.gate.dispatch(self.app, M(text, **kw), pid, "mention")
        return list(self.seen)


async def salary(world, vectors=0):
    refs = await add(world.svc, 1, one(SECRET), scope="ch-5", vectors=vectors)
    await add(world.svc, 2, one("public words", v=vec((1, 1.0))), scope="public")
    return refs["Intro"]


REMEMBER = C("knowledge_write", {"area": "memory", "title": "D1", "hook": "x", "tags": [], "body": SECRET})
END = [T("ok"), U()]


def round_of(*calls):
    return [[*calls], END]


async def test_private_mark_lasts_for_the_next_message(tools_world, tmp_path):
    ref = await salary(tools_world)
    room = Room(tools_world, tmp_path, [
        [C("docs_read", {"ref": ref})], [T(SECRET), U()],
        *round_of(REMEMBER),
        *round_of(C("docs_search", {"queries": [SECRET]})),
    ])
    assert await room.say("praw what does D1 say?") == [("docs_read", True, None)]
    assert await room.say("praw remember that") == [("knowledge_write", False, "private_source")]
    assert SECRET in room.adapter.calls[-2]["messages"][0].content  # the gate did carry the first answer over
    assert not list((tmp_path / "knowledge" / "memory").glob("*.md"))
    sent = len(tools_world.svc.ctx.providers["google"].texts)
    assert (await room.say())[0][1] is True
    assert len(tools_world.svc.ctx.providers["google"].texts) == sent  # words only: no query vector


async def test_private_mark_follows_the_answer_and_then_ends(tools_world, tmp_path):
    """Each marked answer enters the context again, so the time counts from the last one."""
    ref = await salary(tools_world)
    remind = C("task_create", {})
    tools_world.reg.register(ToolSpec("task_create", "d", {"type": "object", "additionalProperties": False,
                                                           "properties": {}}, _done))
    room = Room(tools_world, tmp_path, [[C("docs_read", {"ref": ref})], END, [T("summary"), U()], *round_of(remind),
                                        *round_of(remind)])
    room.eng.ctx.personas.p = dataclasses.replace(room.eng.ctx.personas.p, tools=("*",))
    await room.say()
    room.now += 25 * 60
    await room.say("praw summarise")
    room.now += 25 * 60
    assert await room.say() == [("task_create", False, "private_source")]
    room.now += 1800 + 120
    assert await room.say() == [("task_create", True, None)]


async def _done(ctx, a):
    return ToolResult(ok=True, content="done")


async def test_mark_is_read_before_every_call_and_stays_in_its_room(tools_world, tmp_path):
    ref = await salary(tools_world)
    tools_world.reg.register(ToolSpec("task_create", "d", {"type": "object", "additionalProperties": False,
                                                           "properties": {}}, _done))
    other: list = []
    eng, ectx, _, _ = make([[C("docs_read", {"ref": ref})], END,
                            *round_of(C("task_create", {})), *round_of(C("task_create", {}))])
    ectx.tools = tools_world.reg

    async def initial(persona, text):
        return list(TT.NAMES)

    ectx.docs = types.SimpleNamespace(initial=initial)
    assert (await eng.run(req(Sink(), channel_id=5))).ok
    real = tools_world.reg.invoke

    async def invoke(t, c, allowed):
        r = await real(t, c, allowed)
        other.append((t.channel_id, r.error))
        return r

    tools_world.reg.invoke = invoke
    await eng.run(req(Sink(), channel_id=6))
    await eng.run(req(Sink(), channel_id=5, thread_id=99))  # a thread has its own context in the gate
    assert other == [(6, None), (5, None)]

    # a run that is already going when another run of the room reads
    eng._marks.clear()

    async def read_elsewhere():
        eng._marks[5] = (eng.clock() + 60, 0)

    ad = eng.ctx.providers["google"]
    ad.script = [[read_elsewhere, C("task_create", {})], END]
    other.clear()
    await eng.run(req(Sink(), channel_id=5))
    assert other == [(5, "private_source")]


async def test_dm_answer_is_not_context_of_the_dm(tools_world, tmp_path):
    """`respond` to a DM posts with the bot and the gate never buffers it, so the DM needs no mark."""
    ref = await salary(tools_world)
    room = Room(tools_world, tmp_path, [[C("docs_read", {"ref": ref})],
                                        [C("respond", {"type": "chat", "content": SECRET,
                                                       "target": {"kind": "dm", "id": str(HUMAN)}})], END])
    assert ("respond", True, None) in await room.say()
    assert list(room.gate.buffer._d) == [M("x").channel.id]


@pytest.mark.parametrize("name,args", [("web_search", {}), ("analysis_image", {}), ("analysis_video", {}),
                                       ("browser_chrome", {}), ("analysis_docs", {"media": "1"}),
                                       ("mcp_search_web_search", {}), ("analysis_audio", {"hint": "1"})])
async def test_words_only_read_blocks_provider_questions(tools_world, name, args):
    ran = []

    async def handler(ctx, a):
        ran.append(1)
        return ToolResult(ok=True, content="done")

    spec = ToolSpec(name, "d", {"type": "object", "additionalProperties": False,
                                "properties": {"media": {"type": "string"}, "hint": {"type": "string"}}}, handler)
    tools_world.reg.register(spec)
    for words_only, ok in ((True, False), (False, True)):
        t = tools_world.tctx(private_read=True, words_only_read=words_only)
        r = await tools_world.reg.invoke(t, TT.ToolCall("c", name, args), [spec])
        assert (r.ok, r.error) == (ok, None if ok else "private_source")
    assert ran == [1]


def test_hint_tells_the_truth():
    assert "new message" not in R.PRIVATE_HINT and "another room" in R.PRIVATE_HINT


# ---- G2T100-03: open cards do not stop refreshes ----------------------------------------------------------------------
async def test_open_cards_do_not_stop_a_refresh(w, monkeypatch):
    monkeypatch.setattr(SV, "PARTS_CAP", 10)
    sid = await w.add()  # 4 parts
    w.web["https://docs.example.com/big.md"] = doc(*[(f"S{i}", "text " * 20) for i in range(6)])
    big = await w.propose("https://docs.example.com/big.md", actor=MEMBER)  # 6 parts: the library is full
    w.web[URL] = GUIDE.replace("apples", "a1")
    w.later(days=8)
    await w.ticks()
    assert (await w.source(sid))["error"] is None
    assert await w.approve(big) == "approved"  # 4 indexed and these 6
    w.web["https://docs.example.com/one.md"] = doc(("S", "x " * 20))
    with token("too_many_parts"):
        await w.propose("https://docs.example.com/one.md")


# ---- G2T100-04: no private title in the approval channel -------------------------------------------------------------
TITLE = "Salary cut of one person in May"


async def test_private_title_stays_out_of_the_approval_channel(w, monkeypatch):
    from core.discord import docs_cards
    w.web[URL] = f"# {TITLE}\n\nsecret body\n"
    sid = await w.propose(channel=PRIVATE_ROOM, actor=MEMBER)
    posted = []

    class Chan:
        async def send(self, **kw):
            posted.append(kw)
            return types.SimpleNamespace(id=1)

    async def chan(channel_id):
        return Chan()

    w.ctx.docs, w.ctx.personas = w.svc, None
    surface = docs_cards.DocsSurface(types.SimpleNamespace(ctx=w.ctx, cfg=w.ctx.config, log=w.log))
    surface._chan = chan
    await surface.send({"place": "card", "version_id": (await w.proposed(sid))["id"], "nonce": "n"})
    embed_ = posted[0]["embeds"][0]
    assert f"D{sid}: private document" in embed_.title and "Salary" not in embed_.title + embed_.description
    await w.approve(sid)
    await w.ticks()
    del w.web[URL]
    for days in (8, 2, 2):
        w.later(days=days)
        await w.ticks()
    v = await w.svc.version(id=(await w.live(sid))["id"])
    async with w.ctx.db.transaction() as tx:
        await w.svc._hq(tx, "x", "y")
    await w.svc._word_failed({**v, "attempts": 4}, OSError())
    await w.svc._embed_stopped(v, "spend_cap", None)
    await w.ticks(1)
    hq = [r["text"] for r in w.svc.surface.sent if r["place"] == "hq" and r["text"] != "y"]
    assert len(hq) == 3 and all(f"D{sid} private document" in t and "Salary" not in t for t in hq), hq


# ---- G2T100-05: a call that timed out is counted -----------------------------------------------------------------------
async def test_timeouts_are_recorded_and_the_cap_ends_them(w, monkeypatch):
    monkeypatch.setattr(embed, "spend_cap_micro", lambda tokens: 200)
    w.provider.fail = ProviderError("timeout", retryable=True)
    sid = await w.add()
    assert w.ctx.budget.recs and (await w.live(sid))["spent_micro"] > 0
    for _ in range(10):
        w.later(minutes=11)
        await w.ticks(1)
    calls = len(w.provider.texts)
    w.later(minutes=11)
    await w.ticks(2)
    assert len(w.provider.texts) == calls
    assert any("spend_cap" in (r["text"] or "") for r in w.svc.surface.sent)


# ---- G2T100-06: a line of the package is checked before it is parsed ---------------------------------------------------
def parse(tmp_path, line: bytes):
    import os
    with gzip.open(tmp_path / "p.gz", "wb") as f:
        f.write(line)
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        return F._parse_package(fd, "p.gz", F.SOURCES["page"], URL)
    finally:
        os.close(fd)


@pytest.mark.parametrize("field", ["k", "u", "t", "b"])
def test_line_with_lists_is_not_parsed(tmp_path, monkeypatch, field):
    o = {"k": "1", "u": URL, "t": "T", "b": "x", field: [[]] * 1000}
    monkeypatch.setattr(F.json, "loads", lambda *a: pytest.fail("parsed"))
    with token("parse_failed"):
        parse(tmp_path, (json.dumps(o) + "\n").encode())


def test_large_honest_line_is_read(tmp_path):
    body = 'say "x" \\ ไทย\n\t\x01 ' * 100_000
    pages, _, _ = parse(tmp_path, (json.dumps({"k": "1", "u": URL, "t": "T", "b": body}, ensure_ascii=False) + "\n").encode())
    assert pages[0].text == body


# ---- O1 of the test report: the list says what it leaves out ----------------------------------------------------------
async def test_listing_has_every_document(tools_world):
    for n in range(1, 26):
        await add(tools_world.svc, n, one(f"text {n}"))
    assert [d["id"] for d in await SV.DocsService.listing(tools_world.svc)] == list(range(1, 26))


async def test_mark_counts_from_when_the_context_was_taken(tools_world, tmp_path):
    """A run can wait for a free slot while its context already holds the private answer."""
    ref = await salary(tools_world)
    room = Room(tools_world, tmp_path, [[C("docs_read", {"ref": ref})], END, *round_of(REMEMBER)])
    await room.say()
    room.now += 1800  # the answer is still in the context

    class Slot:
        async def __aenter__(self):
            room.now += 600

        async def __aexit__(self, *a):
            return None

    room.eng._sem = Slot()
    assert await room.say("praw remember that") == [("knowledge_write", False, "private_source")]


def test_a_heading_is_cut_before_it_is_joined():
    path = max((p for p, _ in split._sections("# " + "a" * 10_000 + "\nx")), key=len)
    assert [len(h) for h in path] == [300]


def engine_of(world, script, **kw):
    eng, ectx, adapter, _ = make(script, **kw)
    ectx.tools = world.reg
    world.reg.register(ToolSpec("task_create", "d", {"type": "object", "additionalProperties": False, "properties": {}},
                                _done))

    async def initial(persona, text):
        return list(TT.NAMES)

    ectx.docs = types.SimpleNamespace(initial=initial)
    said = []
    real = world.reg.invoke

    async def invoke(t, c, allowed):
        r = await real(t, c, allowed)
        said.append((c.name, r.error))
        return r

    world.reg.invoke = invoke
    return eng, adapter, said


async def test_mark_is_seen_while_the_reading_run_still_goes(tools_world):
    ref = await salary(tools_world)
    marks = []

    async def look():
        marks.append(dict(eng._marks))

    eng, _, _ = engine_of(tools_world, [[C("docs_read", {"ref": ref})], [look, T("ok"), U()]])
    await eng.run(req(Sink(), channel_id=5))
    assert list(marks[0]) == [5]


async def test_the_last_tool_round_reads_the_mark_too(tools_world):
    async def read_elsewhere():
        eng._marks[5] = (eng.clock() + 60, 0)

    again = [C("docs_search", {"queries": ["public"]})]
    eng, _, said = engine_of(tools_world, [again, [read_elsewhere, C("task_create", {})]],
                             cfg_over={"agent_max_tool_rounds": 1})
    await salary(tools_world, vectors=1)
    await eng.run(req(Sink(), channel_id=5, last_tool="task_create"))
    assert said[-1] == ("task_create", "private_source")


async def test_open_cards_do_not_stop_a_restore(w, monkeypatch):
    monkeypatch.setattr(SV, "PARTS_CAP", 10)
    sid = await w.add()  # 4 parts
    w.web["https://docs.example.com/big.md"] = doc(*[(f"S{i}", "text " * 20) for i in range(6)])
    await w.propose("https://docs.example.com/big.md", actor=MEMBER)
    monkeypatch.setattr(SV, "PARTS_CAP", 9)  # with the open card counted there is no room for the restored 4
    for p in (w.tmp / "data" / "docs" / "pkg").iterdir():
        p.unlink()
    w.web[URL] = GUIDE.replace("apples", "a1")
    w.svc.on_damage(OSError())  # the index is built again from the packages
    await w.ticks()
    assert await w.proposed(sid) is not None  # the changed text is asked about


# ---- G2T100-09, 10: threads of meetings, and the review of an approval ---------------------------------------------------
async def test_a_meeting_thread_finds_public_documents_only(tools_world):
    ref = await salary(tools_world)
    await tools_world.svc.ctx.db.execute(
        "INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent, participants,"
        " token_budget, initiated_by_kind, initiated_by_id) VALUES ('brainstorm', 1, 5, 77, 't', 'praw', '[\"praw\",\"tek\"]',"
        " 1000, 'human', '1')")
    eng, ad, said = engine_of(tools_world, [[C("docs_read", {"ref": ref})], [T("ok"), U()]] * 2)
    await eng.run(req(Sink(), channel_id=77, thread_id=77))
    assert said == [("docs_read", "not_found")] and not eng._marks
    await eng.run(req(Sink(), channel_id=5))
    assert said[1:] == [("docs_read", None)] and 5 in eng._marks


async def test_a_project_thread_stays_public_after_its_meeting_is_deleted(tools_world, monkeypatch):
    ref, db = await salary(tools_world), tools_world.svc.ctx.db
    real = db.fetchval

    async def fetchval(sql, *args):  # a project row needs a report and a version; only the lookup matters here
        if "brainstorm_threads" in sql:
            return 1 if "FROM projects WHERE thread_id = ?1" in sql and args == (77,) else None
        return await real(sql, *args)
    monkeypatch.setattr(db, "fetchval", fetchval)
    eng, ad, said = engine_of(tools_world, [[C("docs_read", {"ref": ref})], [T("ok"), U()]])
    await eng.run(req(Sink(), channel_id=77, thread_id=77))
    assert said == [("docs_read", "not_found")]


async def test_the_review_of_an_approval_does_not_take_the_mark_of_the_room(tools_world):
    ran = []

    async def handler(ctx, a):
        ran.append(ctx.private_read)
        return ToolResult(ok=True, content="done")
    tools_world.reg.register(ToolSpec("approval_decide", "d", {"type": "object", "additionalProperties": False, "properties": {}}, handler))
    eng, ad, said = engine_of(tools_world, [[C("approval_decide", {})], [T("ok"), U()]] * 2)
    eng._marks[5] = (eng.clock() + 1000, 0)
    await eng.run(req(Sink(), channel_id=5, tools_override=("approval_decide",)))
    assert not ran
    await eng.run(req(Sink(), channel_id=5, trigger="approval_review", human_user_id=None, human_actor=None,
                      tools_override=("approval_decide",)))
    assert ran == [False]


# ---- G2T100-14, 15, 16: a mark is not lost on a card or in a draft --------------------------------------------------------
def reply_to(author=PRAW_BOT, embeds=(), attachments=()):
    res = types.SimpleNamespace(author=types.SimpleNamespace(id=author), embeds=list(embeds), attachments=list(attachments))
    return types.SimpleNamespace(resolved=res)


CARD = types.SimpleNamespace(title="D1", description=SECRET)
FILE = types.SimpleNamespace(url="https://cdn.discordapp.com/a/b.txt", filename="b.txt", content_type="text/plain", size=9)


@pytest.mark.parametrize("ref", [reply_to(embeds=[CARD]), reply_to(attachments=[FILE])])
async def test_reply_to_an_old_card_carries_the_mark(tools_world, tmp_path, ref):
    await salary(tools_world)
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER), *round_of(REMEMBER)])  # a new engine: no mark in memory
    assert await room.say("praw remember that", ref=ref) == [("knowledge_write", False, "private_source")]
    assert await room.say("praw again") == [("knowledge_write", False, "private_source")]  # the answer is in the context
    assert all(room.eng._marks.popitem()[1])  # words only too


@pytest.mark.parametrize("ref,scope", [(reply_to(embeds=[CARD]), "public"), (reply_to(embeds=[CARD]), "ch-9"),
                                       (reply_to(), "ch-5"), (reply_to(author=HUMAN, embeds=[CARD]), "ch-5")])
async def test_reply_without_a_private_card_is_not_marked(tools_world, tmp_path, ref, scope):
    await add(tools_world.svc, 1, one(SECRET), scope=scope)  # this room is ch-5
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER)])
    assert await room.say("praw remember that", ref=ref) == [("knowledge_write", True, None)]


async def test_a_card_in_a_dm_or_a_meeting_thread(tools_world):
    """A DM sees public documents only, but `respond` can send a private answer there. A meeting never saw one."""
    await add(tools_world.svc, 1, one("public words"), scope="public")
    dm, thread = tools_world.tctx(guild_id=None), tools_world.tctx(channel_id=77, thread_id=77)
    assert not await SV.DocsService.private_live(tools_world.svc, dm)
    await add(tools_world.svc, 2, one(SECRET), scope="ch-5")
    assert await SV.DocsService.private_live(tools_world.svc, dm) and await SV.DocsService.private_live(tools_world.svc, thread)
    await tools_world.svc.ctx.db.execute(
        "INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent, participants,"
        " token_budget, initiated_by_kind, initiated_by_id) VALUES ('brainstorm', 1, 5, 77, 't', 'praw', '[\"praw\",\"tek\"]',"
        " 1000, 'human', '1')")
    assert not await SV.DocsService.private_live(tools_world.svc, thread)


class Rooms:
    """room_scope as in core/library/service.py: it raises for a room that cannot be judged."""

    def __init__(self, scope):
        self.scope = scope

    async def room_scope(self, tctx):
        if self.scope is None:
            raise ToolErr("room_not_allowed")
        return self.scope, None, "private"


async def approval_card(db, room):
    await db.execute("INSERT INTO approvals (code, level, dept, route_reason, kind, title, summary, requested_by, origin, origin_channel_id, channel_id,"
                     " expires_at) VALUES ('APR-HQ-0001', 'hq', 'HQ', 'no_dept', 'generic', 't', ?1, 'praw', 'discord', 5, ?2, '2030-01-01T00:00:00.000Z')", SECRET, room)


async def test_a_reply_to_an_approval_card_in_another_room_is_marked(tools_world, tmp_path):
    """G2T100-17: `approval_request` runs after a private read; its card stands in the approval channel."""
    await salary(tools_world)
    tools_world.svc.ctx.library = Rooms("ch-777")
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER), *round_of(REMEMBER)])
    card = M("x").channel.id
    await approval_card(tools_world.svc.ctx.db, card + 1)  # it stands in another channel: nothing changes here
    assert await room.say("praw remember that", ref=reply_to(embeds=[CARD])) == [("knowledge_write", True, None)]
    await tools_world.svc.ctx.db.execute("UPDATE approvals SET channel_id = ?1", card)
    assert await room.say("praw remember that", ref=reply_to(embeds=[CARD])) == [("knowledge_write", False, "private_source")]


async def test_a_card_in_a_room_that_cannot_be_judged_is_marked(tools_world, tmp_path):
    """G2T100-18: for a read an unknown room means public documents only; for a card it must not mean "no mark"."""
    await salary(tools_world)
    tools_world.svc.ctx.library = Rooms(None)
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER)])
    assert await room.say("praw remember that", ref=reply_to(embeds=[CARD])) == [("knowledge_write", False, "private_source")]


async def test_a_card_is_marked_while_the_copy_is_not_live(tools_world, tmp_path):
    await salary(tools_world)
    await tools_world.svc.ctx.db.execute("UPDATE docs_versions SET status = 'failed', live_at = NULL, error = 'x' WHERE source_id = 1")
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER)])
    assert await room.say("praw remember that", ref=reply_to(embeds=[CARD])) == [("knowledge_write", False, "private_source")]


async def test_a_proposal_that_no_founder_approved_marks_nothing(tools_world):
    """Any member can propose; that must not limit the cards of every DM and approval channel."""
    await add(tools_world.svc, 1, one(SECRET), scope="ch-5", checked=None)
    assert not await SV.DocsService.private_live(tools_world.svc, tools_world.tctx())
    assert not await SV.DocsService.private_live(tools_world.svc, tools_world.tctx(guild_id=None))


async def test_a_card_of_a_persona_that_is_not_logged_in_is_marked(tools_world, tmp_path):
    """G2T100-19: its bot is not in `persona_by_user_id`."""
    await salary(tools_world)
    ref = reply_to(author=555, embeds=[CARD])
    ref.resolved.author.bot = True
    room = Room(tools_world, tmp_path, [*round_of(REMEMBER)])
    assert await room.say("praw remember that", ref=ref) == [("knowledge_write", False, "private_source")]


@pytest.mark.parametrize("handler", ["default", "task"])
async def test_the_other_two_handlers_pass_the_card_on(db, tmp_path, handler):  # noqa: F811
    from core.discord import client, threads
    from tests.test_discord_layer import persona, world
    w, runs = world(tmp_path), []

    class Stop(Exception):
        pass

    class Eng:
        async def run(self, r):
            runs.append(r.reply_to_card)
            raise Stop

    w.ctx.engine, w.ctx.db = Eng(), db
    w.ctx.personas = types.SimpleNamespace(get=lambda i: persona(i, i), all=lambda: [])
    w.ctx.sinks = types.SimpleNamespace(for_channel=lambda ch, p: None)
    w.app.persona_by_user_id[PRAW_BOT] = "praw"

    async def nothing(*a):
        pass

    if handler == "task":
        await db.execute("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent,"
                         " participants, token_budget, initiated_by_kind, initiated_by_id) VALUES ('task', 1, 5, 77, 't', 'praw',"
                         " '[\"praw\"]', 1000, 'human', '1')")
        w.ctx.task_service = types.SimpleNamespace(orch=types.SimpleNamespace(after_task_turn=nothing))
        w.app.client_for = lambda pid: types.SimpleNamespace(user=types.SimpleNamespace(id=PRAW_BOT))
    ch = types.SimpleNamespace(id=77, parent_id=5)
    for embeds in ([CARD], []):
        m = M("go", ch=ch, ref=reply_to(embeds=embeds))
        if handler == "task":
            assert await threads.task_followup(w.app, m)
        else:
            with pytest.raises(Stop):
                await client.default_message_handler(w.app, m)
    assert runs == [True, False]


async def test_two_drafts_of_one_run_get_two_names(tools_world, tmp_path):
    room = Room(tools_world, tmp_path, [[draft("one"), draft("two")], END])
    assert [ok for _, ok, _ in await room.say()] == [True, True]
    names = sorted(p.stem for p in (tmp_path / "knowledge" / "drafts").glob("draft-*.md"))
    assert len(names) == 2 and names[1] == names[0] + "-2"


def draft(title, body=SECRET):
    return C("knowledge_write", {"area": "drafts", "title": title, "hook": "x", "tags": [], "body": body})


@pytest.mark.parametrize("how", ["knowledge_read", "knowledge_search"])
async def test_a_draft_written_after_a_private_read_keeps_the_mark(tools_world, tmp_path, how):
    ref = await salary(tools_world)
    room = Room(tools_world, tmp_path, [[C("docs_read", {"ref": ref}), draft("D1 salary")], END])
    assert await room.say() == [("docs_read", True, None), ("knowledge_write", True, None)]
    (f,) = (p for p in (tmp_path / "knowledge" / "drafts").glob("*.md") if p.name != "_index.md")
    args = {"area": "drafts", "file": f.name} if how == "knowledge_read" else {"query": "salary"}
    room = Room(tools_world, tmp_path, [*round_of(C(how, args), REMEMBER)])  # restart
    assert await room.say() == [(how, True, None), ("knowledge_write", False, "private_source")]
    assert all(room.eng._marks.popitem()[1])


async def test_a_marked_draft_is_not_read_in_a_meeting_thread(tools_world, tmp_path):
    ref = await salary(tools_world)
    room = Room(tools_world, tmp_path, [[C("docs_read", {"ref": ref}), draft("D1 salary")], END])
    await room.say()
    (f,) = (p for p in (tmp_path / "knowledge" / "drafts").glob("*.md") if p.name != "_index.md")
    await tools_world.svc.ctx.db.execute(
        "INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent, participants,"
        " token_budget, initiated_by_kind, initiated_by_id) VALUES ('brainstorm', 1, 5, 77, 't', 'praw', '[\"praw\",\"tek\"]',"
        " 1000, 'human', '1')")
    eng, _, said = engine_of(tools_world, [[C("knowledge_read", {"area": "drafts", "file": f.name}),
                                            C("knowledge_search", {"query": "salary"})], END])
    seen = []
    real = tools_world.reg.invoke

    async def invoke(t, c, allowed):
        r = await real(t, c, allowed)
        seen.append(r.content)
        return r

    tools_world.reg.invoke = invoke
    await eng.run(req(Sink(), channel_id=77, thread_id=77, human_user_id=HUMAN, human_actor=Actor("discord", str(HUMAN))))
    assert said == [("knowledge_read", "not_found"), ("knowledge_search", None)]
    assert "salary" not in seen[1].lower() and not eng._marks


async def test_a_draft_without_a_private_read_stays_unmarked(tools_world, tmp_path):
    room = Room(tools_world, tmp_path, [*round_of(draft("plan")),
                                        *round_of(C("knowledge_search", {"query": "plan"}), REMEMBER)])
    await room.say()
    assert await room.say() == [("knowledge_search", True, None), ("knowledge_write", True, None)]


async def test_the_file_name_of_a_draft_does_not_show_its_title(tools_world, tmp_path):
    room = Room(tools_world, tmp_path, [*round_of(draft("Salary cut of Somchai in May"))])
    await room.say()
    index = (tmp_path / "knowledge" / "drafts" / "_index.md").read_text()
    assert "salary" not in index.lower() and "](draft-" in index


# ---- the bot stops while the index is being opened ---------------------------------------------------------------------
@pytest.mark.parametrize("cancel", [True, False])
async def test_stop_during_the_opening_leaves_no_connection(w, monkeypatch, cancel):
    await w.svc.stop()
    real, made, entered, go = IX._open, [], threading.Event(), threading.Event()

    def slow(path, rebuild):
        entered.set()
        assert go.wait(10)
        made.append(real(path, rebuild))
        return made[-1]

    monkeypatch.setattr(IX, "_open", slow)
    task = asyncio.ensure_future(w.svc.start())
    assert await asyncio.to_thread(entered.wait, 10)
    if cancel:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await w.svc.stop()
    go.set()
    await asyncio.gather(task, return_exceptions=True)

    def closed():
        try:
            made[0][0].total_changes
        except IndexError:
            return False
        except sqlite3.ProgrammingError as e:
            return "closed" in str(e)
        return False
    for _ in range(200):
        if closed():
            break
        await asyncio.sleep(0.01)
    assert closed() and w.svc.index is None and w.svc._task is None


async def test_a_cancel_just_after_the_opening_closes_on_the_right_thread(tmp_path, monkeypatch):
    made, real = [], IX._open

    def keep(path, rebuild):
        made.append(real(path, rebuild))
        return made[-1]
    monkeypatch.setattr(IX, "_open", keep)

    async def finished_then_cancelled(fut):
        concurrent.futures.wait([fut])
        raise asyncio.CancelledError
    monkeypatch.setattr(IX.asyncio, "wrap_future", finished_then_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await IX.Index.open(str(tmp_path / "docs" / "index.db"))
    monkeypatch.undo()
    for _ in range(200):
        try:
            made[0][0].total_changes
        except sqlite3.ProgrammingError:
            return
        await asyncio.sleep(0.01)
    made[0][0].close()
    raise AssertionError("left open")
