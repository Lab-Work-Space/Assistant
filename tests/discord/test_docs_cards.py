"""T100-09 (spec 10.2, 10.3; G1T100-02, 03, 12): the approval card, its buttons and the posts, against the real service."""
import asyncio
import re
import types
from pathlib import Path

import discord
import pytest

from core.discord import docs_cards as C
from core.discord.buttons import Router, make_custom_id
from tests.docs._service_env import FOUNDER, GUIDE, HQ, MEMBER, PRIVATE_ROOM, ROOM, URL, World, doc

ROOT = Path(__file__).parents[2]
SPEC = (ROOT / "docs/specs/2026-12-27-docs-rag-spec.md").read_text(encoding="utf-8")
GATE = (ROOT / "docs/security/2026-12-27-gate1-task100.md").read_text(encoding="utf-8")
CMD = discord.InteractionType.component


class Msg:
    def __init__(self, mid, kw):
        self.id, self.kw, self.edits = mid, kw, []

    async def edit(self, **kw):
        self.edits.append(kw)


class Chan:
    def __init__(self, cid):
        self.id, self.msgs, self.nonces, self.fail, self.type = cid, {}, {}, None, discord.ChannelType.text

    async def send(self, content=None, **kw):
        if self.fail:
            err, self.fail = self.fail, None
            raise err
        kw["content"] = content
        if kw["nonce"] in self.nonces:  # Discord answers a repeated nonce with the first message
            return self.nonces[kw["nonce"]]
        m = self.nonces[kw["nonce"]] = Msg(5000 + len(self.msgs) + self.id, kw)
        self.msgs[m.id] = m
        return m

    def get_partial_message(self, mid):
        return self.msgs[mid]


class Intake:
    def __init__(self):
        self.chans, self.commands, self.user = {}, [], types.SimpleNamespace(id=900)

    def get_channel(self, cid):
        return self.chans.setdefault(int(cid), Chan(int(cid)))

    def add_application_command(self, cmd):
        self.commands.append(cmd)


class Followup:
    def __init__(self):
        self.said = []

    async def send(self, content=None, **kw):
        assert kw.get("ephemeral") is True
        self.said.append((content, kw))


class Response:
    def __init__(self):
        self.deferred = None

    async def defer(self, ephemeral=False):
        self.deferred = ephemeral


def app_of(w):
    log = w.log
    gate = types.SimpleNamespace(channel_ok=lambda ch: ch is not None, approver_role_id=77)
    persona = types.SimpleNamespace(id="praw", name="Praw", dept="HQ")
    ctx = w.ctx
    ctx.docs, ctx.personas = w.svc, {"praw": persona}
    ctx.approver_policy.surface = "discord"  # as the real Discord policy
    return types.SimpleNamespace(ctx=ctx, cfg=w.ctx.config, intake=Intake(), intake_persona="praw", gate=gate, log=log)


def inter(app, actor=FOUNDER, channel=HQ, typ=CMD, message=None):
    f = Followup()
    return types.SimpleNamespace(type=typ, guild_id=1, channel_id=channel, channel=app.intake.get_channel(channel),
                                 user=types.SimpleNamespace(id=int(actor.user_id), bot=False), response=Response(),
                                 followup=f, message=message)


def said(i):
    return i.followup.said[-1][0]


@pytest.fixture
async def w(tmp_path, monkeypatch):
    w = await World(tmp_path, monkeypatch).open()
    w.app = app_of(w)
    w.surface = w.svc.surface = C.DocsSurface(w.app)
    w.handler = C.make_docs_handler(w.app)
    yield w
    await w.close()


async def card(w, url=URL, **kw):
    """Proposes and lets the runner post. -> (source id, version row, message)."""
    sid = await w.propose(url, **kw)
    await w.ticks(1)
    v = await w.proposed(sid)
    return sid, v, w.app.intake.get_channel(HQ).msgs[v["message_id"]]


def buttons(msg):
    return {c.custom_id.split(":")[2]: c.label for c in msg.kw["view"].children} if msg.kw.get("view") else {}


def body(msg):
    return msg.kw["embeds"][0].description


# ---- texts ------------------------------------------------------------------------------------------------------
def test_card_texts_equal_spec():
    block = SPEC.split("### 10.2 The card")[1].split("```text\n")[1].split("```")[0]
    want = dict(re.findall(r'^([A-Z_]+) *= "(.*)"$', block, re.M))
    want.pop("PRIV")  # G1T100-03 replaces it
    assert set(want) == {"TITLE_NEW", "TITLE_HELD", "SEEN_PUBLIC", "SEEN_PRIVATE", "SEEN_GROUP", "HELD", "LATER", "OK_APPROVED",
                         "OK_REFUSED", "OLD_CARD", "CHANGED"}
    for name, text in want.items():
        assert getattr(C, name) == text, name
    assert C.BODY == re.search(r'^BODY = """(.*?)"""', block, re.M | re.S)[1]
    for label, action in re.findall(r'"([^"]+)" \((\w+)\)', block.split("BUTTONS = ")[1].split("\n")[0]):
        assert (label, action) in [(b[0], b[1]) for b in C.BUTTONS]
    assert "Read / อ่านข้อความ" in GATE and ("Read / อ่านข้อความ", "read") in [(b[0], b[1]) for b in C.BUTTONS]


def test_priv_text_equals_spec():
    assert C.PRIV == re.search(r'`PRIV = "([^"]+)"`', GATE)[1]
    assert C.NO_PREVIEW == re.search(r"is replaced by `([^`]+)`", GATE)[1]


# ---- the card ---------------------------------------------------------------------------------------------------
async def test_public_card(w):
    sid, v, m = await card(w)
    assert m.kw["content"] is None and m.kw["allowed_mentions"].to_dict() == {"parse": []}
    assert m.kw["enforce_nonce"] is True and "suppress_embeds" not in m.kw
    assert m.kw["embeds"][0].title == C.TITLE_NEW.format(id=sid, title="Guide")
    text = body(m)
    assert f"`{URL}`" in text and C.SEEN_PUBLIC in text and v["sha256"][:12] in text and "apples grow" in text
    assert f"<@{FOUNDER.user_id}>" in text and C.LATER in text and C.PRIV not in text and C.HELD not in text
    assert re.search(r"about / ประมาณ \$\d+\.\d{4}\n", text)
    assert buttons(m) == {"approve": "Approve / อนุมัติ", "refuse": "Refuse / ไม่อนุมัติ", "read": "Read / อ่านข้อความ"}
    for c in m.kw["view"].children:
        assert c.custom_id == make_custom_id("docs", c.custom_id.split(":")[2], v["card_id"])


async def test_card_shows_final_address(w):
    short, final = "https://s.example.com/x", "https://docs.example.com/final_[1].md"
    from core.docs import fetch as F

    async def redirected(url, root, **kw):
        with open(f"{root}/dl/body", "wb") as f:
            f.write(GUIDE.encode())
        return {"ok": True, "final_url": final, "content_type": "text/markdown", "charset": "utf-8"}
    F.net.fetch = redirected  # monkeypatched by World already, restored at teardown
    _, _, m = await card(w, short)
    stored = (await w.ctx.db.fetchrow("SELECT address FROM docs_sources"))["address"]
    assert f"`{stored}`" in body(m) and "final" in stored and short not in body(m)


async def test_private_card_has_no_document_text(w):
    _, _, m = await card(w, channel=PRIVATE_ROOM)
    text = body(m)
    assert "apples" not in text and C.NO_PREVIEW in text and C.PRIV in text
    assert C.SEEN_PRIVATE.format(room=PRIVATE_ROOM) in text
    assert list(buttons(m)) == ["approve", "vectors", "refuse", "read"]


async def test_vectors_button_only_first_private(w):
    sid, v, m = await card(w, channel=PRIVATE_ROOM)
    await w.handler(inter(w.app), "vectors", v["card_id"])
    await w.ticks()
    assert (await w.source(sid))["vectors"] == 1 and await w.live(sid)
    w.web[URL] = doc(("New", "completely different words here " * 30))
    assert await w.svc.refresh(sid, FOUNDER) == "held"
    await w.ticks(1)
    m2 = w.app.intake.get_channel(HQ).msgs[(await w.proposed(sid))["message_id"]]
    assert list(buttons(m2)) == ["approve", "refuse", "read"] and C.PRIV not in body(m2) and C.HELD in body(m2)
    assert m2.kw["embeds"][0].title.startswith(f"D{sid} changed by ")


async def test_collection_first_card_has_no_read(w):
    from tests.docs.test_parse_child import sheets, tar
    from core.docs import fetch as F

    async def archive(url, root, **kw):
        with open(f"{root}/dl/body", "wb") as f:
            f.write(tar(sheets(80)))
        return {"ok": True, "final_url": url, "content_type": "application/gzip", "charset": None}
    F.net.fetch = archive
    _, _, m = await card(w, None, kind="owasp")
    assert list(buttons(m)) == ["approve", "refuse"]


async def test_untrusted_title_escaped(w):
    w.web[URL] = doc(("A", "words " * 20), title="<@&1> [x](https://evil.example) @everyone ``` **b**")
    _, _, m = await card(w)
    title = m.kw["embeds"][0].title
    assert "<@&1>" not in title and "[x](" not in title and "**b**" not in title and len(title) <= 256


async def test_post_retry_same_nonce(w):
    hq = w.app.intake.get_channel(HQ)
    hq.fail = OSError("down")
    sid = await w.propose()
    await w.ticks(1)
    row = await w.ctx.db.fetchrow("SELECT * FROM docs_posts")
    assert row["status"] == "unsent" and not hq.msgs
    w.later(seconds=61)
    await w.ticks(1)
    v = await w.proposed(sid)
    assert list(hq.nonces) == [row["nonce"]] and v["message_id"] in hq.msgs
    assert (await w.surface.send(row)) is True and len(hq.msgs) == 1  # a lost reply does not post twice


async def test_room_notice_without_persona_access(w):
    """The notice goes through the intake client, so no persona's bot needs access to the room."""
    sid, v, _ = await card(w, channel=ROOM)
    await w.handler(inter(w.app), "approve", v["card_id"])
    await w.ticks()
    (m,) = w.app.intake.get_channel(ROOM).msgs.values()
    assert m.kw["content"] == f"D{sid} Guide พร้อมค้นหาแล้ว" and m.kw["suppress_embeds"] is True
    assert m.kw["allowed_mentions"].to_dict() == {"parse": []} and m.kw["enforce_nonce"] is True


async def test_room_notice_dropped_when_room_opened(w):
    _, v, _ = await card(w, channel=PRIVATE_ROOM)
    await w.handler(inter(w.app), "approve", v["card_id"])
    w.library.rooms[PRIVATE_ROOM] = "public"
    await w.ticks()
    assert not w.app.intake.get_channel(PRIVATE_ROOM).msgs
    assert await w.rows("docs_posts", "place='room' AND status='gone'") == 1


async def test_thread_proposal_names_the_channel_that_finds_it(w):
    w.library.rooms[444] = "ch-222"  # a thread of the private room
    _, _, m = await card(w, channel=444)
    assert C.SEEN_PRIVATE.format(room=222) in body(m)


async def test_no_access_is_gone(w):
    w.app.gate.channel_ok = lambda ch: False
    await w.propose()
    await w.ticks(1)
    assert (await w.ctx.db.fetchrow("SELECT status FROM docs_posts"))["status"] == "gone"
    assert w.log.events("docs.post_failed")


# ---- clicks -----------------------------------------------------------------------------------------------------
async def test_card_founder_only_and_fresh(w):
    sid, v, m = await card(w)
    for action in ("approve", "vectors", "refuse", "read"):
        i = inter(w.app, MEMBER)
        await w.handler(i, action, v["card_id"])
        assert said(i) == C.FOUNDER and "file" not in i.followup.said[-1][1]
    assert (await w.proposed(sid))["status"] == "proposed" and not m.edits
    i = inter(w.app)
    await w.handler(i, "approve", v["card_id"])
    assert said(i) == C.OK_APPROVED and m.edits[-1]["view"] is None and FOUNDER.user_id in m.edits[-1]["content"]


async def test_double_press_acts_once(w):
    sid, v, _ = await card(w)
    a, b = inter(w.app), inter(w.app)
    await asyncio.gather(w.handler(a, "approve", v["card_id"]), w.handler(b, "approve", v["card_id"]))
    assert sorted([said(a), said(b)]) == sorted([C.OK_APPROVED, C.OLD_CARD])
    assert len(await w.ctx.db.fetch("SELECT 1 FROM audit_log WHERE action = 'decide'")) == 1


async def test_old_card(w):
    _, v, _ = await card(w)
    i = inter(w.app)
    await w.handler(i, "refuse", v["card_id"])
    assert said(i) == C.OK_REFUSED
    for action in ("approve", "read"):
        i = inter(w.app)
        await w.handler(i, action, v["card_id"])
        assert said(i) == C.OLD_CARD


async def test_changed_copy_is_not_approved(w):
    sid, v, _ = await card(w)
    w.svc.files.delete_package(v["id"])
    for action in ("approve", "read"):
        i = inter(w.app)
        await w.handler(i, action, v["card_id"])
        assert said(i) == C.CHANGED
    assert (await w.proposed(sid))["status"] == "proposed"


async def read(w, v):
    i = inter(w.app)
    await w.handler(i, "read", v["card_id"])
    f = i.followup.said[-1][1]["file"]
    return f.fp.read(), f.filename


async def test_read_button_founder_only_and_ephemeral(w):
    _, v, _ = await card(w, channel=PRIVATE_ROOM)
    i = inter(w.app, MEMBER)
    await w.handler(i, "read", v["card_id"])
    assert said(i) == C.FOUNDER and i.followup.said[-1][1] == {"ephemeral": True, "allowed_mentions": C.NONE}
    data, name = await read(w, v)  # Followup asserts ephemeral
    assert b"apples grow" in data and b"dates grow" in data and name.endswith(".txt")


async def test_read_shows_hidden_html_text(w):
    w.web[URL] = {"ok": True, "final_url": URL, "content_type": "text/html", "charset": "utf-8"}
    from core.docs import fetch as F

    async def page(url, root, **kw):
        html = ('<html><title>T</title><body><h1>T</h1><p>seen</p><p style="display:none">hidden-order</p>'
                '<div hidden>quiet-order</div><span style="font-size:0">tiny-order</span></body></html>')
        with open(f"{root}/dl/body", "wb") as f:
            f.write(html.encode())
        return {"ok": True, "final_url": url, "content_type": "text/html", "charset": "utf-8"}
    F.net.fetch = page
    _, v, _ = await card(w)
    data, _ = await read(w, v)
    assert all(x in data for x in (b"hidden-order", b"quiet-order", b"tiny-order"))


async def test_read_on_held_copy_shows_only_changes(w):
    sid = await w.add()
    w.web[URL] = doc(("Alpha", "apples grow on trees " * 8), ("Zeta", "zebras run over plains " * 40))
    assert await w.svc.refresh(sid, FOUNDER) == "held"
    await w.ticks(1)
    data, _ = await read(w, await w.proposed(sid))
    assert b"zebras" in data and b"apples" not in data


async def test_read_cut_at_8_mib(w, monkeypatch):
    _, v, _ = await card(w)

    async def big(row):
        return "ก" * 3_000_000  # 9,000,000 bytes
    monkeypatch.setattr(w.svc, "read_text", big)
    data, _ = await read(w, v)
    assert len(data) <= C.READ_MAX + 200 and data.decode("utf-8").endswith(C.CUT)


async def test_system_close_removes_buttons(w):
    sid, v, m = await card(w)
    await w.svc.remove(sid, FOUNDER)
    assert m.edits[-1]["view"] is None and m.edits[-1]["content"] == C.OLD_CARD


async def test_router_binds_docs_to_the_stored_card(w):
    _, v, m = await card(w)
    router = Router(w.log, w.ctx.db, lambda: 900)
    client = types.SimpleNamespace(user=types.SimpleNamespace(id=900))
    msg = types.SimpleNamespace(id=m.id, author=types.SimpleNamespace(id=900))
    ok = types.SimpleNamespace(message=msg, client=client)
    assert await router._bound(ok, "docs", v["card_id"])
    msg.id += 1
    assert not await router._bound(ok, "docs", v["card_id"])
    msg.id -= 1
    client.user.id = msg.author.id = 901  # not the intake client
    assert not await router._bound(ok, "docs", v["card_id"])
