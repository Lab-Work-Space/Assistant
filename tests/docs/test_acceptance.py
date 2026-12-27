"""T100-11: the owner's request end to end. Real service, runner, index, engine, tools, cards and commands; fake network,
model, vectors and Discord."""
import asyncio
import json
import re

import pytest

from core.discord import docs_cards as C
from core.discord import docs_commands as D
from core.docs.tools import make_docs_tools
from core.interfaces import AttachmentRef
from core.tools_builtin.service import BuiltinTools
from tests.discord.test_docs_cards import app_of, inter as click
from tests.discord.test_docs_commands import inter as slash
from tests.docs._service_env import FOUNDER, HQ, MEMBER, PRIVATE_ROOM, ROOM, URL, World, doc
from tests.docs.test_search import vec
from tests.test_agent_engine import C as Call, Sink, T, U, make, req

WORDS = ("password", "injection", "cherries", "session", "salary")
OTHER_FOUNDER = type(FOUNDER)("discord", "900000000000000003")
SHEET = doc(("Password storage", "Store every password with a slow salted hash. " * 4),
            ("Injection", "Use parameterised queries against injection. " * 4),
            ("Sessions", "Rotate the session id after login. " * 4),
            ("Fruit", "cherries grow on trees " * 8), title="Security Sheet")
ASK = ["password hashing", "how to store a password", "ควรเก็บรหัสผ่านอย่างไร"]


@pytest.fixture
async def w(tmp_path, monkeypatch):
    w = await World(tmp_path, monkeypatch).open()
    w.ctx.tools_builtin.url_ok = lambda t, u: BuiltinTools.url_ok(None, t, u)

    async def embed(text, *, model, dims=768, timeout_s=10.0):  # one axis per topic, so that meaning search can miss
        w.provider.texts.append(text)
        hit = [(i, 1.0) for i, word in enumerate(WORDS) if word in text.lower() or (i == 0 and "รหัสผ่าน" in text)]
        return vec(*(hit or [(700, 1.0)]))

    w.provider.embed = embed
    wire(w)
    w.web[URL] = SHEET
    yield w
    await w.close()


def wire(w):
    w.app = app_of(w)
    w.svc.surface = C.DocsSurface(w.app)
    w.handler = C.make_docs_handler(w.app)


async def chat(w, *calls, text="hi", channel=ROOM):
    """A real engine run: the model asks for `calls`, then answers. -> what each tool told the model."""
    eng, ctx, adapter, _ = make([[Call(n, a, f"c{i}")] for i, (n, a) in enumerate(calls)] + [[T("ok"), U()]],
                                cfg_over={"agent_max_tool_rounds": len(calls) + 1})
    for spec in make_docs_tools(w.svc):
        ctx.tools.register(spec)
    ctx.docs = w.svc
    assert (await eng.run(req(Sink(), channel_id=channel, text=text))).ok
    return [m.content for m in adapter.calls[-1]["messages"] if m.role == "tool"]  # one list, grown by the engine


async def press(w, sid, action="approve", actor=FOUNDER):
    v = await w.proposed(sid)
    i = click(w.app, actor)
    await w.handler(i, action, v["card_id"])
    return i.followup.said[-1][0]


async def command(w, fn, *args, actor=MEMBER, channel=ROOM, **kw):
    i = slash(w.app, actor, channel)
    await fn(w.app, i, *args, **kw)
    return "\n".join(s for s, _ in i.followup.said)


def search(*q):
    return ("docs_search", {"queries": list(q or ASK)})


async def only_sid(w):
    return await w.ctx.db.fetchval("SELECT max(id) FROM docs_sources")


async def test_chat_proposal_to_removal(w):
    said, = await chat(w, ("docs_propose", {"url": URL}), text=f"please learn {URL}")
    sid = await only_sid(w)
    assert f"Proposed D{sid}" in said
    assert "nothing on this" in (await chat(w, search()))[0]  # not searchable before approval
    await w.ticks(1)
    hq = w.app.intake.get_channel(HQ)
    assert len(hq.msgs) == 1 and w.provider.texts == [t for t in w.provider.texts if t.startswith("task: search")]
    assert await press(w, sid) == C.OK_APPROVED
    await w.ticks()

    found, = await chat(w, search())
    first = found.split("\n1. ")[1].split("\n2. ")[0]
    assert "Password storage" in first and URL in first and "copy of 2026-12-27" in first
    ref = re.search(r"D\d+-[0-9a-f]{12}", first)[0]
    toc, part = await chat(w, ("docs_contents", {"ref": f"D{sid}"}), ("docs_read", {"ref": ref}))
    assert all(h in toc for h in ("Password storage", "Injection", "Sessions", "Fruit"))
    assert "slow salted hash" in part and URL in part and "copy of 2026-12-27" in part

    # one section of four changes: the new copy goes live by itself
    w.web[URL] = SHEET.replace("Rotate the session id after login.", "Expire the session quickly on logout.")
    w.later(days=8)
    await w.ticks(8)
    found, = await chat(w, search("session expiry"))
    assert "Expire the session" in found and "Rotate the session" not in found and "copy of 2027-01-04" in found

    # everything changes: held, the old copy and its date stay until a Founder decides
    w.web[URL] = doc(("Ads", "buy our unrelated product today " * 30), title="Security Sheet")
    w.later(days=8)
    await w.ticks(8)
    assert await w.proposed(sid)
    found, = await chat(w, search())
    assert "slow salted hash" in found and "unrelated product" not in found and "copy of 2027-01-04" in found
    assert await press(w, sid, "refuse") == C.OK_REFUSED
    assert await command(w, D.docs_remove, sid, actor=FOUNDER) == D.REMOVED.format(id=sid)
    assert "nothing on this" in (await chat(w, search()))[0]  # at once, before the index is cleared
    await w.ticks()
    w.later(minutes=1)  # ORPHAN_AFTER
    await w.ticks()
    assert await w.rows("parts") == 0 and await w.rows("vectors") == 0 and w.packages() == []


async def test_uploaded_thai_document_by_command(w):
    cdn = "https://cdn.discordapp.com/attachments/1/2/guide.md"
    w.web[cdn] = doc(("รหัสผ่าน", "ควรเก็บรหัสผ่านด้วยการแฮชแบบช้าและใส่เกลือ " * 5), title="คู่มือความปลอดภัย")
    file = AttachmentRef("a1", "guide.md", "text/markdown", len(w.web[cdn].encode()), cdn)
    said = await command(w, D.docs_add, file=file)
    sid = await only_sid(w)
    assert said == D.PROPOSED.format(id=sid)
    await w.ticks(1)
    assert await press(w, sid) == C.OK_APPROVED
    await w.ticks()
    found, = await chat(w, search("เก็บรหัสผ่านอย่างไร"))
    assert "แฮชแบบช้า" in found and "uploaded file" in found and "คู่มือความปลอดภัย" in found
    assert f"D{sid} คู่มือความปลอดภัย" in await command(w, D.docs_list)


async def test_private_room_document_stays_there(w):
    w.web[URL] = doc(("Pay", "salary table for staff " * 10), title="Pay Rules")
    assert await command(w, D.docs_add, link=URL, channel=PRIVATE_ROOM)
    sid = await only_sid(w)
    await w.ticks(1)
    assert await press(w, sid) == C.OK_APPROVED  # words only
    await w.ticks()
    assert w.provider.texts == []
    inside, = await chat(w, search("salary table"), channel=PRIVATE_ROOM)
    assert "salary table for staff" in inside and w.provider.texts == []
    ref = re.search(r"D\d+-[0-9a-f]{12}", inside)[0]
    found, toc, part, missing = await chat(w, search("salary table"), ("docs_contents", {"ref": f"D{sid}"}),
                                           ("docs_read", {"ref": ref}), ("docs_read", {"ref": "D999-" + "0" * 12}))
    assert "nothing on this" in found and "Pay" not in found and "still being prepared" not in found
    assert "not_found" in toc and part == missing
    assert await command(w, D.docs_list) == D.EMPTY
    assert "Pay Rules" in await command(w, D.docs_list, channel=PRIVATE_ROOM)


async def test_restart_in_the_middle_of_indexing(w):
    w.web[URL] = doc(*((f"Point {i}", f"session note number {i} " * 3) for i in range(450)), title="Long")
    sid = await w.propose()
    await w.ticks(1)
    want = (await w.proposed(sid))["parts"]
    await w.approve(sid)
    add, batches = w.svc.index.add, []

    async def die(ver, parts):
        if batches:
            raise asyncio.CancelledError  # the process ends after the first batch
        batches.append(1)
        await add(ver, parts)

    w.svc.index.add = die
    with pytest.raises(asyncio.CancelledError):
        await w.svc.tick()
    assert 0 < await w.rows("parts") < want
    assert "nothing on this" in (await chat(w, search("session note")))[0]  # half a document is never served
    await w.restart()
    wire(w)
    await w.ticks(1)
    assert await w.live(sid) and await w.rows("parts") == want and 0 < await w.rows("vectors") < want
    await w.restart()  # a second time, in the vector step
    wire(w)
    await w.ticks(8)
    assert await w.rows("vectors") == want
    assert len([t for t in w.provider.texts if t.startswith("title:")]) == want  # nothing paid twice


async def test_thai_question_and_unrelated_question(w):
    await w.add()
    found, none = await chat(w, search("ควรเก็บรหัสผ่านอย่างไร"), search("zebra migration"))
    first = found.split("\n1. ")[1].split("\n2. ")[0]
    assert "Password storage" in first and "words only" not in found  # no English word: meaning alone finds it
    assert "nothing on this" in none and "words only" not in none


async def test_collection_from_command_to_section(w, monkeypatch):
    from core.docs import fetch as F
    from tests.docs.test_parse_child import sheets, tar

    async def archive(url, root, **kw):
        with open(f"{root}/dl/body", "wb") as f:
            f.write(tar(sheets(80)))
        return {"ok": True, "final_url": url, "content_type": "application/gzip", "charset": None}

    monkeypatch.setattr(F.net, "fetch", archive)
    said = await command(w, D.docs_add, collection="owasp")
    sid = await only_sid(w)
    assert said == D.PROPOSED.format(id=sid)
    await w.ticks(1)
    assert await press(w, sid) == C.OK_APPROVED
    await w.ticks(12)
    pages, = await chat(w, ("docs_contents", {"ref": f"D{sid}"}))
    page = re.findall(r"D\d+-p[0-9a-f]{12}", pages)
    assert len(page) == 80
    sections, = await chat(w, ("docs_contents", {"ref": page[0]}))
    ref = re.search(r"D\d+-[0-9a-f]{12}", sections)[0]
    part, = await chat(w, ("docs_read", {"ref": ref}))
    assert f"{ref} | " in part and "copy of 2026-12-27" in part and "OWASP" in part


async def test_closed_budget_gate_still_serves_words(w):
    w.ctx.budget.over = True
    sid = await w.propose()
    await w.approve(sid)
    await w.ticks()
    found, = await chat(w, search("password hash"))
    assert "slow salted hash" in found and "Meaning search was not available" in found and w.provider.texts == []
    w.ctx.budget.over = False
    w.later(hours=1)
    await w.ticks()
    assert await w.rows("vectors") == await w.rows("parts") > 0


async def test_damaged_index_file_is_rebuilt(w):
    sid = await w.add()
    spent = (await w.live(sid))["spent_micro"]
    await w.svc.index.close()
    with open(w.svc.path, "wb") as f:
        f.write(b"not a database " * 1000)
    w.svc = w.service()
    await w.svc.open_index()
    wire(w)
    said, = await chat(w, search())
    assert "nothing on this" in said or "index_unavailable" in said
    await w.ticks(8)
    assert "slow salted hash" in (await chat(w, search()))[0]
    print("spent_micro", spent, (await w.live(sid))["spent_micro"])
    assert await w.live(sid) and ("docs.index_damaged", "ERROR") in [(m, level) for m, level, _ in w.log.rows]


@pytest.mark.parametrize("second", ["approve", "refuse"])
async def test_two_founders_press_at_once_and_old_card(w, second):
    async def both(actor):
        return actor.user_id in (FOUNDER.user_id, OTHER_FOUNDER.user_id)

    w.ctx.approver_policy.is_founder = both
    sid = await w.propose()
    await w.ticks(1)
    card = (await w.proposed(sid))["card_id"]
    a, b = click(w.app, FOUNDER), click(w.app, OTHER_FOUNDER)
    await asyncio.gather(w.handler(a, "approve", card), w.handler(b, second, card))
    said = [a.followup.said[-1][0], b.followup.said[-1][0]]
    assert said.count(C.OLD_CARD) == 1 and (C.OK_APPROVED in said) != (C.OK_REFUSED in said)
    assert await w.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE action = 'decide'") == 1
    late = click(w.app, FOUNDER)
    await w.handler(late, "approve", card)
    assert late.followup.said[-1][0] == C.OLD_CARD


async def test_switch_off(w):
    sid = await w.add()
    await w.on("off")
    said, = await chat(w, search())
    assert "slow salted hash" not in said and "tool_not_allowed" in said
    assert await command(w, D.docs_add, link=URL) == D.CLOSED == await command(w, D.docs_list)
    assert f"D{sid} " in await command(w, D.docs_list, actor=FOUNDER)
    calls = len(w.calls)
    w.later(days=8)
    await w.ticks()
    assert len(w.calls) == calls


async def test_address_that_disappeared_keeps_the_old_copy(w):
    sid = await w.add()
    del w.web[URL]
    assert await command(w, D.docs_refresh, sid, actor=FOUNDER) == D.REFRESH_FAILED.format(id=sid, token="http_error:404")
    found, = await chat(w, search())
    assert "slow salted hash" in found and "copy of 2026-12-27" in found


async def test_logs_have_no_content(w):
    mark = "zzmarker"
    url = f"https://docs.example.com/{mark}-path.md"
    w.web[url] = doc((f"{mark} head", f"{mark} password body " * 10), title=f"{mark} title")
    for channel in (ROOM, PRIVATE_ROOM):
        assert await command(w, D.docs_add, link=url, channel=channel, title=f"{mark} given {channel}")
        sid = await only_sid(w)
        await w.ticks(1)
        await press(w, sid)
        await w.ticks()
    assert await command(w, D.docs_add, link=f"https://docs.example.com/{mark}-gone.md")  # a failed fetch
    found, = await chat(w, search(f"{mark} password"), channel=PRIVATE_ROOM)
    assert mark in found
    del w.web[url]
    w.later(days=8)
    await w.ticks(8)  # failed weekly checks
    await command(w, D.docs_remove, sid, actor=FOUNDER)
    events = {m for m, _, _ in w.log.rows}
    assert {"docs.proposed", "docs.decided", "docs.live", "docs.search", "docs.fetch_failed", "docs.removed"} <= events
    assert mark not in json.dumps(w.log.rows, default=str, ensure_ascii=False)
