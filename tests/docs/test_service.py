"""T100-06: the library service (spec 10-12, 17 row 06; G1T100-04, 05, 07, 08, 10, 11, 12). No live call."""
import asyncio
import gzip
import json
import sqlite3
import time
import types

import pytest
import pytest_asyncio

from core.code import checks as c
from core.docs import service as SV
from core.docs import split
from core.interfaces import ProviderError
from core.tools_builtin.service import ToolErr
from tests.docs._service_env import (FOUNDER, GUIDE, HQ, MEMBER, PRIVATE_ROOM, ROOM, URL, World, doc)

OTHER = "https://docs.example.com/other.md"


@pytest_asyncio.fixture
async def w(tmp_path, monkeypatch):
    world = await World(tmp_path, monkeypatch).open()
    yield world
    await world.close()


def token(t):
    return pytest.raises(ToolErr, match=f"^{t}$")


def changed(n, tag="new"):
    """GUIDE with its first n of 4 sections replaced by text of the same length."""
    out = GUIDE
    for word in ("apples", "bananas", "cherries", "dates")[:n]:
        out = out.replace(word, (tag * 4)[:len(word)])
    return out


async def test_propose_needs_founder_approval(w):
    sid = await w.propose(actor=MEMBER)
    await w.ticks()
    assert await w.rows("parts") == 0 and not w.provider.texts and "library has nothing" in (await w.found("apples")).text
    v = await w.proposed(sid)
    with token("not_allowed"):
        await w.svc.decide(v["card_id"], "approve", MEMBER)
    assert [r["place"] for r in w.svc.surface.sent] == ["card"] and w.svc.surface.sent[0]["channel_id"] == HQ
    assert await w.svc.decide(v["card_id"], "approve", FOUNDER) == "approved"
    assert await w.svc.decide(v["card_id"], "approve", FOUNDER) == "old"  # a double press acts once
    await w.ticks()
    assert (await w.live(sid))["decided_by"] == FOUNDER.ref and len((await w.found("apples")).hits) >= 1
    assert w.log.events("docs.decided")[0][0] == "NOTICE" and w.log.events("docs.refused")[0][0] == "WARNING"
    audit = await w.ctx.db.fetch("SELECT action, actor FROM audit_log WHERE ref = ?1 ORDER BY id", f"D{sid}")
    assert [(a["action"], a["actor"]) for a in audit] == [("propose", MEMBER.ref), ("decide", FOUNDER.ref), ("activate", "agent:_docs")]
    assert w.svc.surface.sent[-1]["text"] == f"D{sid} Guide พร้อมค้นหาแล้ว"


async def test_refuse_first_copy_removes_the_source(w):
    sid = await w.propose()
    assert await w.approve(sid, "refuse") == "refused"
    assert await w.source(sid) is None and w.packages() == [] and await w.rows("docs_versions") == 0
    await w.ticks()
    assert "Founder ไม่อนุมัติเอกสาร Guide" in [r["text"] for r in w.svc.surface.sent]


async def test_approval_bound_to_hash(w):
    sid = await w.propose()
    v = await w.proposed(sid)
    pkg = w.tmp / "data" / "docs" / "pkg" / f"{v['id']}.jsonl.gz"
    line = json.loads(gzip.decompress(pkg.read_bytes()))
    pkg.write_bytes(gzip.compress((json.dumps(line | {"b": "other"}) + "\n").encode()))
    assert await w.approve(sid) == "changed"
    assert (await w.proposed(sid))["decided_by"] is None


async def test_text_changed_after_approval_is_not_indexed(w):
    sid = await w.propose()
    await w.approve(sid)
    for p in (w.tmp / "data" / "docs" / "pkg").iterdir():
        p.unlink()
    w.web[URL] = changed(4)  # fetched again: another text, so a Founder is asked and nothing is indexed
    await w.ticks()
    assert await w.rows("parts") == 0 and await w.live(sid) is None and await w.proposed(sid) is not None


async def test_lost_package_with_the_same_text_is_fetched_again(w):
    sid = await w.propose()
    await w.approve(sid)
    for p in (w.tmp / "data" / "docs" / "pkg").iterdir():
        p.unlink()
    await w.ticks()
    assert await w.live(sid) is not None and len(w.packages()) == 1


async def test_swap_old_or_new_never_mix(w):
    sid = await w.add()
    old = await w.live(sid)
    w.web[URL] = changed(1, "kiwi")
    w.later(days=8)
    await w.svc._weekly()
    seen = []

    async def look():
        r = await w.found("apples kiwikiwiki grow")
        seen.append({h.head for h in r.hits if "kiwi" in h.extract} or "old")
    real = w.svc.index.add

    async def add(ver, parts):
        await real(ver, parts)
        await look()
    w.svc.index.add = add
    await w.ticks()
    assert seen and all(s == "old" for s in seen)  # written, not live: the old copy only
    new = await w.live(sid)
    assert new["id"] != old["id"] and new["auto"] == 1 and await w.rows("docs_versions") == 1
    w.svc.index.add = real
    hits = (await w.found("apples kiwikiwiki grow")).hits
    assert any("kiwi" in h.extract for h in hits) and not any("apples" in h.extract for h in hits)
    w.later(minutes=1)
    await w.ticks()
    assert await w.rows("vers") == 1  # the old parts are gone


async def test_weekly_refresh_changed_parts_only(w):
    sid = await w.add()
    sent, calls = len(w.provider.texts), len(w.calls)
    assert sent == 4
    w.later(days=6)
    await w.ticks()
    assert len(w.calls) == calls  # not due
    w.later(days=2)
    await w.ticks()
    src = await w.source(sid)
    assert len(w.calls) == calls + 1 and w.calls[-1][1]["max_redirects"] == 0 and src["checked_at"].startswith("2027-01-04")
    w.web[URL] = changed(1, "kiwi")
    w.later(days=8)
    await w.ticks()
    assert len(w.provider.texts) == sent + 1 and (await w.live(sid))["changed_pct"] <= 50
    assert (await w.source(sid))["next_check"].startswith("2027-01-19")
    assert [r["place"] for r in w.svc.surface.sent].count("room") == 1  # no second "ready" for a refresh


async def test_over_half_changed_asks_again(w):
    sid = await w.add()
    checked = (await w.source(sid))["checked_at"]
    w.web[URL] = changed(3)
    w.later(days=8)
    await w.ticks()
    held = await w.proposed(sid)
    assert held["changed_pct"] > 50 and (await w.live(sid))["changed_pct"] is None
    assert (await w.source(sid))["checked_at"] == checked  # a held copy keeps the old date
    assert any("apples" in h.extract for h in (await w.found("apples")).hits)
    text = await w.svc.read_text(await w.svc.version(id=held["id"]))
    assert "## Guide > Alpha" in text and "Delta" not in text  # only the new parts
    # a newer copy replaces the waiting one and closes its card
    w.web[URL] = changed(4)
    w.later(days=8)
    await w.ticks()
    assert [v["id"] for v in w.svc.surface.closed] == [held["id"]] and await w.rows("docs_versions", "status='proposed'") == 1
    assert await w.approve(sid) == "approved"
    await w.ticks()
    assert (await w.live(sid))["auto"] == 0


async def test_refused_copy_not_asked_twice(w):
    sid = await w.add()
    w.web[URL] = changed(4)
    w.later(days=8)
    await w.ticks()
    assert await w.approve(sid, "refuse") == "refused"
    assert await w.live(sid) is not None
    w.later(days=8)
    await w.ticks()
    assert await w.proposed(sid) is None and await w.rows("docs_versions", "status='refused'") == 1


@pytest.mark.parametrize("answer", [{"ok": False, "error": "too_many_redirects"},
                                    {"ok": True, "final_url": "https://evil.example.com/x"}])
async def test_address_moved(w, answer):
    sid = await w.add()
    old = await w.source(sid)
    if answer["ok"]:  # the fake writes a body only for text: a moved host is told apart before the parse
        real = w.svc.files.fetch

        async def moved(kind, **kw):
            got = await real(kind, **kw)
            got.host = "evil.example.com"
            return got
        w.svc.files.fetch = moved
    else:
        w.web[URL] = answer
    w.later(days=8)
    await w.ticks()
    src = await w.source(sid)
    assert (src["error"], src["fails"], src["checked_at"]) == ("address_moved", 1, old["checked_at"])
    assert await w.live(sid) is not None and len(w.packages()) == 1


async def test_refresh_refuses_same_host_redirect(w):
    sid = await w.add()
    w.web[URL] = {"ok": False, "error": "too_many_redirects"}
    with token("address_moved"):
        await w.svc.refresh(sid, FOUNDER)
    assert w.calls[-1][1]["max_redirects"] == 0


def weekly(n):
    """Ten sections of the same length, the first n of them rewritten: each step is about a fifth for two more."""
    return doc(*[(f"S{i}", f"{'new' if i < n else 'old'} {i} " * 20) for i in range(10)])


async def test_small_changes_add_up_and_ask(w):
    w.web[URL] = weekly(0)
    sid = await w.add()
    pcts = []
    for n in (2, 4, 6):
        w.web[URL] = weekly(n)
        w.later(days=8)
        await w.ticks()
        v = await w.proposed(sid) or await w.live(sid)
        pcts.append((v["status"], v["changed_pct"]))
    assert [s for s, _ in pcts] == ["live", "live", "proposed"] and pcts[0][1] < pcts[1][1] <= 50 < pcts[2][1]


async def test_approval_restarts_the_sum(w):
    w.web[URL] = weekly(0)
    sid = await w.add()
    for n in (2, 4, 6):
        w.web[URL] = weekly(n)
        w.later(days=8)
        await w.ticks()
    assert await w.approve(sid) == "approved"
    await w.ticks()
    w.web[URL] = weekly(8)
    w.later(days=8)
    await w.ticks()
    v = await w.live(sid)
    assert (v["auto"], v["status"]) == (1, "live") and v["changed_pct"] < 30


async def test_private_document_sends_nothing(w):
    sid = await w.add(channel=PRIVATE_ROOM)
    assert (await w.source(sid))["vectors"] == 0 and w.provider.texts == [] and await w.rows("vectors") == 0
    assert (await w.found("apples", ("public", "ch-222"))).hits and not (await w.found("apples")).hits
    public = await w.add(OTHER) if w.web.setdefault(OTHER, GUIDE) else None
    assert (await w.source(public))["vectors"] == 1 and len(w.provider.texts) == 4


async def test_spend_cap_and_refresh_reset(w):
    sid = await w.propose()
    await w.approve(sid)
    await w.ctx.db.execute("UPDATE docs_versions SET spent_micro = 10000000")
    await w.ticks()
    assert w.provider.texts == [] and await w.live(sid) is not None and w.log.events("docs.embed_stopped")[0][0] == "WARNING"
    await w.ticks()
    hq = [r["text"] for r in w.svc.surface.sent if r["place"] == "hq"]
    assert len(hq) == 1 and "spend_cap" in hq[0]
    assert await w.svc.refresh(sid, FOUNDER) == "same"
    await w.ticks()
    assert len(w.provider.texts) == 4 and (await w.live(sid))["spent_micro"] > 0


@pytest.mark.parametrize("code,retry,wait", [("unavailable", True, "12:10"), ("auth", False, "18:00")])
async def test_embed_errors_wait(w, code, retry, wait):
    w.provider.fail = ProviderError(code, retryable=retry)
    sid = await w.add()
    assert (await w.live(sid))["next_at"][11:16] == wait
    calls = len(w.provider.texts)
    await w.ticks()
    assert len(w.provider.texts) == calls  # nothing before next_at


async def test_refused_part_is_skipped(w):
    w.provider.fail = ProviderError("bad_request")
    await w.add()
    assert await w.rows("parts", "skip = 1") == 4 and len(w.provider.texts) == 4


async def test_failed_and_refresh_reset(w):
    sid = await w.propose()
    await w.approve(sid)

    async def broken(*a):
        raise OSError("x")
    w.svc.index.add = broken
    for minutes in (0, 2, 6, 31, 61):
        w.later(minutes=minutes)
        await w.svc.tick()
    v = await w.ctx.db.fetchrow("SELECT * FROM docs_versions WHERE source_id = ?1", sid)
    assert (v["status"], v["attempts"], v["error"]) == ("failed", 5, "OSError")
    assert w.log.events("docs.index_failed")[0][0] == "ERROR"
    await w.svc.tick()
    assert [r["place"] for r in w.svc.surface.sent].count("hq") == 1
    del w.svc.index.add
    await w.svc.refresh(sid, FOUNDER)
    await w.ticks()
    assert await w.live(sid) is not None


async def test_remove_deletes_everything(w):
    (w.tmp / "upload.md").write_text(GUIDE)
    attachment = types.SimpleNamespace(size=len(GUIDE), url=URL, filename="guide.md")
    sid = await w.propose(None, kind="file", attachment=attachment)
    await w.approve(sid)
    await w.ticks()
    assert w.originals() == [f"D{sid}.bin"] and await w.rows("parts") == 4
    with token("not_allowed"):
        await w.svc.remove(sid, MEMBER)
    assert await w.svc.remove(sid, FOUNDER) is True
    assert not (await w.found("apples")).hits  # at once
    assert w.originals() == [] and w.packages() == []
    await w.ticks()
    w.later(seconds=31)
    await w.ticks()
    assert [await w.rows(t) for t in ("parts", "vers", "vectors", "docs_versions", "docs_sources")] == [0] * 5
    assert await w.svc.remove(sid, FOUNDER) is False


async def test_remove_then_add_again(w):
    sid = await w.add()
    await w.svc.remove(sid, FOUNDER)
    w.web[URL] = changed(4)
    again = await w.add()
    hits = (await w.found("grow")).hits
    assert hits and all("apples" not in h.extract for h in hits)
    assert await w.live(again) is not None


async def test_same_upload_twice_leaves_nothing_behind(w):
    attachment = types.SimpleNamespace(size=len(GUIDE), url=URL, filename="guide.md")
    sid = await w.propose(None, kind="file", attachment=attachment)
    before = w.packages()
    with token("already_in_library"):
        await w.propose(None, kind="file", attachment=attachment)
    assert w.originals() == [f"D{sid}.bin"] and w.packages() == before  # no second original, no .tmp- file


async def test_notice_titles_are_escaped(w):
    sid = await w.propose(title="<@123456789012345678> **all**")
    await w.approve(sid)
    await w.ticks()
    text = next(r["text"] for r in w.svc.surface.sent if r["place"] == "room")
    assert "<@123456789012345678>" not in text and "**" not in text and "all" in text


async def test_a_failed_download_is_not_a_fault_of_ours(w):
    sid = await w.propose()
    await w.approve(sid)
    for p in (w.tmp / "data" / "docs" / "pkg").iterdir():
        p.unlink()
    del w.web[URL]
    await w.svc.tick()
    assert w.log.events("docs.fetch_failed")[0][0] == "WARNING" and not w.log.events("docs.index_failed")


async def test_duplicate_and_limits(w):
    await w.propose()
    with token("already_in_library"):
        await w.propose()
    for i in range(5):
        w.web[f"https://docs.example.com/{i}.md"] = doc((f"S{i}", "text " * 20))
        await w.propose(f"https://docs.example.com/{i}.md", actor=MEMBER)
    with token("daily_limit"):
        await w.propose(OTHER, actor=MEMBER)
    await w.ctx.db.execute("UPDATE audit_log SET at = '2026-01-01T00:00:00.000Z'")
    for i in range(5, 19):
        w.web[f"https://docs.example.com/{i}.md"] = GUIDE
        await w.propose(f"https://docs.example.com/{i}.md")
    with token("too_many_open"):
        await w.propose(OTHER)


async def test_failed_proposals_are_limited(w):
    for i in range(10):
        with token("http_error:404"):
            await w.propose(f"https://docs.example.com/none{i}", actor=MEMBER)
    calls = len(w.calls)
    with token("daily_limit"):
        await w.propose(actor=MEMBER)
    assert len(w.calls) == calls  # nothing fetched
    await w.propose()  # a Founder has no daily limit
    assert w.log.events("docs.fetch_failed")[0][0] == "WARNING"


async def test_part_limit_and_disk_floor(w, monkeypatch):
    monkeypatch.setattr(SV, "PARTS_CAP", 5)
    await w.propose()
    w.web[OTHER] = GUIDE
    with token("too_many_parts"):
        await w.propose(OTHER)
    assert len(w.packages()) == 1 and await w.rows("docs_sources") == 1
    sid = 1
    await w.approve(sid)
    w.library.space = 1 << 30
    await w.ticks()
    assert await w.rows("parts") == 0
    w.library.space = 1 << 40
    await w.ticks()
    assert await w.live(sid) is not None


async def test_founder_builds_while_off(w):
    await w.on("off")
    with token("docs_disabled"):
        await w.propose(actor=MEMBER)
    with token("docs_disabled"):
        await w.propose(agent_id="praw")  # a persona, also for a Founder
    assert await w.svc.initial(None, "") == [] and w.calls == []
    sid = await w.add()
    assert (await w.live(sid))["run_off"] == 1 and len(w.provider.texts) == 4
    await w.on()
    assert await w.svc.initial(None, "") == ["docs_search", "docs_contents", "docs_read", "docs_propose"]


async def test_loop_pause_waits(w):
    w.ctx.loopguard.global_rule = "spend"
    sid = await w.add()
    assert await w.live(sid) is not None and w.provider.texts == []
    calls = len(w.calls)
    w.later(days=8)
    await w.ticks()
    assert len(w.calls) == calls
    w.ctx.loopguard.global_rule = None
    await w.ticks()
    assert len(w.calls) == calls + 1 and len(w.provider.texts) == 4


async def test_build_leaves_budget_for_chat(w):
    w.ctx.budget.over = True
    sid = await w.add()
    assert await w.live(sid) is not None and w.provider.texts == [] and set(w.ctx.budget.shares) == {0.8}


@pytest.mark.parametrize("channel,error", [(999, "dm_not_allowed"), (998, "room_not_allowed"), (997, "no_room")])
async def test_propose_without_room_is_refused(w, channel, error):
    async def refuse(tctx):
        raise ToolErr(error)
    w.library.room_scope = refuse
    with token(error):
        await w.propose(channel=channel)
    assert w.calls == [] and await w.rows("docs_sources") == 0


async def test_collection_is_always_public(w):
    pages = "".join(f"---\ntitle: Page {i}\nurl: https://platform.claude.com/docs/en/p{i}\n---\n\ntext {i}\n\n" for i in range(300))
    w.web["https://platform.claude.com/llms-full.txt"] = pages
    sid = await w.propose(None, kind="claude", channel=999, title="Mine")
    src = await w.source(sid)
    assert (src["scope"], src["title"], src["licence"]) == ("public", "Claude documentation", None)
    with token("already_in_library"):
        await w.propose(None, kind="claude")


@pytest.mark.parametrize("title", ["OWASP Cheat Sheet Series", " owasp  cheat sheet SERIES ", "Claude documentation"])
async def test_collection_title_is_reserved(w, title):
    with token("invalid_source"):
        await w.propose(title=title)
    assert w.calls == []
    w.web[URL] = doc(("A", "b"), title=title.strip())  # and as the document's own heading
    with token("invalid_source"):
        await w.propose()
    assert await w.rows("docs_sources") == 0 and w.packages() == []


async def test_split_does_not_block_the_loop(w):
    body = "".join(f"## Section {i}\n\n" + "ordinary words and more words. " * 60 + "\n\n" for i in range(2700))
    assert len(body) > 5_000_000
    w.web[URL] = "# Big\n\n" + body
    worst, stop = 0.0, False

    async def ticker():
        nonlocal worst
        while not stop:
            start = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - start)
    t = asyncio.ensure_future(ticker())
    await asyncio.sleep(0.02)
    sid = await w.propose()
    await w.approve(sid)
    await w.svc._words()
    stop = True
    await t
    assert await w.live(sid) is not None and worst < 0.25, worst


async def test_room_notice_dropped_when_room_opened(w):
    sid = await w.propose(channel=PRIVATE_ROOM)
    await w.approve(sid)
    w.library.rooms[PRIVATE_ROOM] = "public"
    await w.ticks()
    assert not [r for r in w.svc.surface.sent if r["place"] == "room"]
    assert await w.rows("docs_posts", "place='room' AND status='gone'") == 1


async def test_post_is_tried_again_then_gone(w):
    await w.propose()
    w.svc.surface.error = RuntimeError("x")
    for seconds in (0, 61, 301, 3601):
        w.later(seconds=seconds)
        await w.svc.tick()
    assert await w.rows("docs_posts", "status='gone' AND tries=4") == 1 and len(w.log.events("docs.post_failed")) == 4
    w.later(days=15)
    await w.svc.tick()
    assert await w.rows("docs_posts") == 0


async def test_damage_in_use_rebuilds(w):
    sid = await w.add()
    await w.svc.index.db.execute("DELETE FROM parts")  # rows lost without their words
    real = w.svc.index.ready

    async def damaged(live):
        e = sqlite3.DatabaseError("malformed")
        e.sqlite_errorcode = 11
        w.svc.index.ready = real
        raise e
    w.svc.index.ready = damaged
    with token("index_unavailable"):
        await w.found("apples")
    assert w.log.events("docs.index_damaged")[0][0] == "ERROR"
    calls = len(w.provider.texts)
    await w.ticks()
    assert await w.live(sid) is not None and len(w.provider.texts) == calls + 4  # a new file: its vectors again
    assert (await w.found("apples")).hits


async def test_index_that_cannot_open_is_tried_later(w):
    await w.svc.index.close()
    (w.tmp / "data" / "docs" / "index.db").unlink()
    (w.tmp / "data" / "docs" / "index.db").mkdir()
    w.svc = w.service()
    await w.svc.open_index()
    assert w.svc.index is None and w.log.events("docs.index_failed")[0][0] == "ERROR"
    with token("index_unavailable"):
        await w.found("apples")
    (w.tmp / "data" / "docs" / "index.db").rmdir()
    await w.svc.tick()
    assert w.svc.index is None
    w.later(minutes=10)
    await w.svc.tick()
    assert w.svc.index is not None


async def test_listing(w):
    sid = await w.add()
    w.web[OTHER] = GUIDE
    await w.propose(OTHER, channel=PRIVATE_ROOM)
    assert await w.svc.listing(("public",)) == [{"id": sid, "title": "Guide", "state": "live", "held": False, "parts": 4,
                                                "have": 4, "want": 4, "date": "2026-12-27"}]
    assert [d["state"] for d in await w.svc.listing()] == ["live", "proposed"]


def test_docs_paths_are_protected():
    for p in ("core/docs/service.py", "core/discord/docs_cards.py", "core/library/service.py", "tests/docs/test_service.py"):
        assert c.protected(p), p
        assert c.path_rule(p, grow=True) == "protected_path", p          # a self-grow row
        assert c.path_rule(p, self_row=True, grow=True) == "protected_path", p  # a fix row (fix_checks.fix_path)
