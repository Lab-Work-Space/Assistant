"""TASK-083 file_library: scope (spec 3.0), save (3.1), categories (3.2), indexes (3.3), read/send/delete/recent (3.4), disk (3.7).
Real SQLite, real LibraryService and BuiltinTools, fake Discord and fetch. Gate 1 G1T083-01, -04, -05, -07, -08, -11."""
import asyncio
import errno
import hashlib
import os
import stat
from types import SimpleNamespace as NS

import pytest

from core.library import service as L
from core.tools_builtin import net
from tests.library.harness import (CAT_ID, CDN, FOUNDER2_CH, FOUNDER_CH, GID, HUMAN, OTHER, PUBLIC_CH, Chan, att, build, msg)

URL = "https://x.example/files/a.pdf"


def rd(path, mode="r"):
    with open(path, mode) as fh:
        return fh.read()


@pytest.fixture
async def e(tmp_path, db, monkeypatch):
    return await build(tmp_path, db, monkeypatch)


def save(**kw):
    return {"action": "save", "attachment": "a1", "category": "Job A", "title": "Contract", "create_category": True, **kw}


async def rows(e, sql="SELECT * FROM library_files ORDER BY id"):
    return await e.ctx.db.fetch(sql)


# ---- scope (3.0, G1T083-04) -----------------------------------------------------------------------------------
async def test_scope_public_and_private_category_and_unsynced(e):
    t = e.tctx(PUBLIC_CH)
    assert (await e.lib.room_scope(t))[0::2] == ("public", "public")
    s, _, k = await e.lib.room_scope(e.tctx(FOUNDER_CH))
    assert (s, k) == (f"cat-{e.chans[FOUNDER_CH].category.id}", "private")
    assert (await e.lib.room_scope(e.tctx(FOUNDER2_CH)))[0] == s  # rooms of one private category share a scope
    e.chans[FOUNDER2_CH].permissions_synced = False  # G1T083-04a: a channel with its own overwrites is its own scope
    assert (await e.lib.room_scope(e.tctx(FOUNDER2_CH)))[0] == f"ch-{FOUNDER2_CH}"


async def test_scope_private_room_in_public_category_and_thread_and_refusals(e):
    cid = 1100000000000000010
    e.chans[cid] = Chan(cid, e.guild, public=False, category=NS(id=7, permissions_for=lambda r: NS(view_channel=True)))
    assert (await e.lib.room_scope(e.tctx(cid)))[0] == f"ch-{cid}"
    tid = 1100000000000000011
    e.chans[tid] = Chan(tid, e.guild, public=False, parent=e.chans[PUBLIC_CH], ctype="public_thread")  # thread: parent decides
    e.chans[tid].public = False
    assert (await e.lib.room_scope(e.tctx(tid)))[0] == "public"
    e.chans[tid].type = "private_thread"
    with pytest.raises(L.ToolErr) as x:
        await e.lib.room_scope(e.tctx(tid))
    assert x.value.token == "room_not_allowed"


async def test_scope_fail_closed_cases(e):
    async def tok(t):
        with pytest.raises(L.ToolErr) as x:
            await e.lib.room_scope(t)
        return x.value.token
    assert await tok(e.tctx(guild_id=None)) == "dm_not_allowed"
    assert await tok(e.tctx(origin="cli", guild_id=None)) == "no_room"
    assert await tok(e.tctx(origin="cli")) == "no_room"
    e.lib.app = None
    assert await tok(e.tctx()) == "no_room"
    e.lib.app = e.app
    e.guild.default_role = None
    assert await tok(e.tctx()) == "room_not_allowed"  # unknown visibility
    e.guild.default_role = object()
    e.app.gate.channel_ok = lambda ch: False
    assert await tok(e.tctx()) == "room_not_allowed"
    e.app.gate.channel_ok = lambda ch: True
    assert await tok(e.tctx(chan=1100000000000000099)) == "room_not_allowed"  # unknown channel
    e.guild.id = 42
    assert await tok(e.tctx()) == "room_not_allowed"  # another guild


async def test_sink_channel_mismatch_refused_for_every_action(e):
    """G1T083-04b: a run whose sink posts elsewhere (delegate, task, voice hold) never sees this room's files."""
    r, _ = await e.call(save())
    assert r.ok
    for args in ({"action": "send", "id": "F00001"}, {"action": "search", "query": "a"}, {"action": "list", "category": "Job A"},
                 {"action": "categories"}, {"action": "recent"}, save(title="Other")):
        t = e.tctx()
        t.sink.channel_id = FOUNDER_CH
        r, _ = await e.call(args, t)
        assert (r.ok, r.error) == (False, "room_not_allowed"), args
    t = e.tctx()
    t.sink = NS()  # no channel_id at all: fail closed
    assert (await e.call({"action": "categories"}, t))[0].error == "room_not_allowed"
    t = e.tctx()
    t.sink.channel_id = FOUNDER_CH
    with pytest.raises(L.ToolErr) as x:
        await e.b.fetch(t, NS(dl="/x"), ("library", "F00001"), max_bytes=100)
    assert x.value.token == "room_not_allowed"


# ---- save: trigger and taint (3.1 step 1, G1T083-01) --------------------------------------------------------
async def test_save_trigger_checks(e):
    assert (await e.call(save(), trigger="task_assigned"))[0].error == "not_human_request"
    assert (await e.call(save(), human_actor=None))[0].error == "not_human_request"
    assert (await e.call(save(), human_user_id=None))[0].error == "not_human_request"
    assert await rows(e) == []


async def test_start_taint_does_not_block_save_but_tool_taint_does(e):
    t = e.tctx(tainted=True)  # attachments / previews / other authors' lines taint the run before any tool runs
    r, t = await e.call(save(), t)
    assert r.ok and t.tainted is True and t.tool_tainted is False
    t = e.tctx()
    t.tool_tainted = True
    r, _ = await e.call(save(title="Other", attachment="a1"), t)
    assert (r.ok, r.error) == (False, "tainted_run")


async def test_search_then_save_is_tainted_run_and_save_leaves_no_taint(e):
    t = e.tctx()
    r, t = await e.call(save(), t)
    assert r.ok and t.tainted is False and t.tool_tainted is False  # save result is untainted
    e.data = b"other bytes"
    t2 = e.tctx()
    r, t2 = await e.call({"action": "search", "query": "contract"}, t2)
    assert r.ok and t2.tainted is True and t2.tool_tainted is True
    r, _ = await e.call(save(), t2)
    assert r.error == "tainted_run"


async def test_url_save_never_leaks_into_run_urls(e):
    norm = net.check_url(URL)[0]
    t = e.tctx(urls={norm}, attachments=())
    r, t = await e.call({"action": "save", "url": URL, "category": "Job A", "title": "T", "create_category": True}, t)
    assert r.ok and t.urls == {norm}  # the fetch worked on a copy
    (src, mb), = e.fetches
    assert src == ("url", URL)
    t = e.tctx(urls=set(), attachments=())
    r, _ = await e.call({"action": "save", "url": URL, "category": "Job A", "title": "T2"}, t)
    assert r.error == "url_not_in_chat" or e.fetches[-1][0] == ("url", URL)
    # a URL a tool added (search results, link fetch) arrives together with tool_tainted, so it is never saveable
    t = e.tctx(urls={norm}, attachments=())
    t.tool_tainted = True
    r, _ = await e.call({"action": "save", "url": URL, "category": "Job A", "title": "T3"}, t)
    assert r.error == "tainted_run"


async def test_exactly_one_source_and_required_args(e):
    assert (await e.call({"action": "save", "category": "x", "title": "t"}))[0].error == "invalid_source"
    assert (await e.call(save(url=URL)))[0].error == "invalid_source"
    assert (await e.call({"action": "save", "attachment": "a1", "title": "t"}))[0].error == "missing:category"
    assert (await e.call({"action": "save", "attachment": "a1", "category": "c"}))[0].error == "missing:title"
    assert (await e.call(save(attachment="a2")))[0].error == "attachment_not_found"
    assert (await e.call({"action": "search"}))[0].error == "missing:query"
    assert (await e.call({"action": "send"}))[0].error == "missing:id"


# ---- save: happy path, files, index (3.1 steps 5-11, 3.3) -----------------------------------------------------
async def test_save_public_end_to_end(e):
    r, t = await e.call(save(description="the signed one", tags=["legal", "ใบสัญญา"]))
    assert (r.ok, r.content) == (True, "saved F00001, drive not_configured")
    row, = await rows(e)
    assert (row["scope"], row["ext"], row["orig_name"], row["title"], row["source"]) == ("public", "pdf", "Contract.pdf", "Contract", "attachment")
    assert row["sha256"] == hashlib.sha256(e.data).hexdigest() and row["size"] == len(e.data)
    assert (row["saved_by_user"], row["saved_by_agent"], row["room_id"], row["run_id"]) == (HUMAN, "praw", PUBLIC_CH, "a" * 32)
    p = os.path.join(e.lib.root, "public", "job-a", "F00001.pdf")
    assert rd(p, "rb") == e.data and stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(p)).st_mode) == 0o700
    day = row["created_at"][:10]
    top = rd(os.path.join(e.lib.root, "public", "_index.md"))
    assert top == ("# Library: public\nGenerated by the bot from the database. Do not edit; changes are overwritten.\n\n"
                   f"- [Job A](job-a/_index.md) — 1 files · updated {day}\n")
    cat = rd(os.path.join(e.lib.root, "public", "job-a", "_index.md"))
    assert cat == ("# Job A (job-a)\nGenerated by the bot from the database. Do not edit; changes are overwritten.\n\n"
                   f"- [F00001 · Contract](F00001.pdf) — the signed one | tags: legal, ใบสัญญา | Contract.pdf · pdf · {L.human_size(len(e.data))}"
                   f" · {day} · by praw for user {HUMAN} · drive: not_configured\n")
    assert (await e.ctx.db.fetchval("SELECT new_value FROM audit_log WHERE scope='tool' AND action='add'")) == "F00001"
    assert e.lib.ctx.log.ev("tools.library")[-1][2]["scope_kind"] == "public"


async def test_dedupe_per_category_and_unknown_category(e):
    assert (await e.call(save()))[0].content == "saved F00001, drive not_configured"
    r, _ = await e.call(save(title="Again"))
    assert (r.ok, r.content) == (True, "already saved as F00001") and len(await rows(e)) == 1
    r, _ = await e.call(save(category="Other job"))
    assert r.content.startswith("saved F00002")  # same bytes, another category
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "Nope", "title": "t"})
    assert r.error == "category_not_found"
    assert (await e.call(save(category="   ")))[0].error in ("category_bad_name", "invalid_arguments")


async def test_category_slugs_thai_collision_and_reserved(e):
    r, _ = await e.call(save(category="งานลูกค้า"))
    cat = await e.ctx.db.fetchrow("SELECT * FROM library_categories")
    nk = L.name_key("งานลูกค้า")
    assert cat["slug"] == "c-" + hashlib.sha256(nk.encode()).hexdigest()[:8] and cat["name"] == "งานลูกค้า"
    for name, slug in (("A B", "a-b"), ("A_B", "a-b-2"), ("a.b", "a-b-3")):
        e.data = name.encode()
        r, _ = await e.call(save(category=name))
        assert r.ok, r.error
        assert await e.ctx.db.fetchval("SELECT slug FROM library_categories WHERE name=?1", name) == slug
    # lookup by display name (case-insensitive) or by an exact lowercase slug (DEFECT-2)
    e.data = b"zz"
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "a-b", "title": "x"})
    assert r.ok and await e.ctx.db.fetchval("SELECT count(*) FROM library_files WHERE category_id=(SELECT id FROM library_categories WHERE slug='a-b')") == 2
    e.data = b"zzz"
    r, _ = await e.call(save(category="Templates!"))  # never takes the reserved slug
    assert await e.ctx.db.fetchval("SELECT slug FROM library_categories WHERE name='Templates!'") == "templates-2"


async def test_bad_category_names(e):
    r, _ = await e.call(save(category="x" * 60))
    assert r.ok
    assert (await e.call(save(category="x" * 61)))[0].ok is False  # schema bound
    r, _ = await e.call(save(category="[]()|/"))
    assert r.error == "category_bad_name"
    r, _ = await e.call(save(category="a/b"))  # '/' is stripped, depth stays 1
    assert r.ok
    assert await e.ctx.db.fetchval("SELECT slug FROM library_categories WHERE name='a b'") == "a-b"


async def test_ext_and_orig_name_cleaning_g1t083_11(e):
    name = "re‮port[1](x)|\r\n.PDF"
    t = e.tctx()
    t.attachments = (NS(id="a1", filename=name, content_type="Application/PDF", size=len(e.data), url=CDN),)
    r, _ = await e.call(save(), t)
    row, = await rows(e)
    assert r.ok and row["orig_name"] == "report 1 x .PDF" and "‮" not in row["orig_name"] and row["ext"] == "pdf"
    assert row["mime"] == "application/pdf"
    e.data, e.ctype = b"b", "not a mime"
    t = e.tctx()
    t.attachments = (NS(id="a1", filename="x.ex!t", content_type="not a mime", size=1, url=CDN),)
    r, _ = await e.call(save(category="B"), t)
    row = (await rows(e))[-1]
    assert row["ext"] == "bin" and row["mime"] == "application/octet-stream"
    e.data = b"c"
    t = e.tctx()
    t.attachments = (NS(id="a1", filename="[]()|", content_type="", size=1, url=CDN),)
    await e.call(save(category="C"), t)
    assert (await rows(e))[-1]["orig_name"] == "file"


async def test_title_description_tags_are_masked_and_validated(e):
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    r, _ = await e.call(save(title=f"key {secret}", description=f"d {secret}"))
    row, = await rows(e)
    assert secret not in row["title"] and secret not in row["description"]
    assert (await e.call(save(tags=["UPPER"])))[0].ok is False  # schema refuses before the tool runs


# ---- disk floor (3.7, G1T083-07) and file placement (G1T083-08) ----------------------------------------------
def fake_free(monkeypatch, *values):
    seq = list(values)
    monkeypatch.setattr(os, "statvfs", lambda p: NS(f_bavail=seq.pop(0) if len(seq) > 1 else seq[0], f_frsize=1))


async def test_disk_floor_before_and_after_the_fetch(e, monkeypatch):
    fake_free(monkeypatch, L.FREE_FLOOR + 5)  # attachment is len(data) > 5 bytes
    assert (await e.call(save()))[0].error == "disk_low" and e.fetches == []
    fake_free(monkeypatch, L.FREE_FLOOR + 1000, L.FREE_FLOOR - 1)  # reserve ok, then the floor re-check after the fetch fails
    r, _ = await e.call(save())
    assert r.error == "disk_low" and len(e.fetches) == 1 and await rows(e) == []
    fake_free(monkeypatch, L.FREE_FLOOR)  # url: nothing above the floor
    t = e.tctx(urls={net.check_url(URL)[0]}, attachments=())
    assert (await e.call({"action": "save", "url": URL, "category": "A", "title": "t", "create_category": True}, t))[0].error == "disk_low"


async def test_two_concurrent_url_saves_share_the_headroom(e, monkeypatch):
    fake_free(monkeypatch, L.FREE_FLOOR + (10 << 20))
    real = e.b.fetch

    async def slow(tctx, rd, source, *, max_bytes, accept="*/*"):
        await asyncio.sleep(0.2)
        return await real(tctx, rd, source, max_bytes=max_bytes, accept=accept)
    e.b.fetch = slow
    norm = net.check_url(URL)[0]
    a = {"action": "save", "url": URL, "category": "A", "title": "t", "create_category": True}
    res = await asyncio.gather(e.call(a, e.tctx(urls={norm}, attachments=())), e.call(a, e.tctx(urls={norm}, attachments=())))
    got = sorted(r.error or "ok" for r, _ in res)
    assert got == ["disk_low", "ok"] and [mb for _, mb in e.fetches] == [10 << 20]  # at most 10 MB together
    assert e.lib._reserved == 0  # released in finally


async def test_reservation_released_on_failure(e, monkeypatch):
    fake_free(monkeypatch, L.FREE_FLOOR + (50 << 20))
    for _ in range(3):
        await e.call(save(attachment="a2"))
    assert e.lib._reserved == 0


async def test_failed_rename_deletes_the_row(e, monkeypatch):
    real = os.rename

    def boom(src, dst, **kw):
        if str(dst).endswith(".part"):
            raise OSError(errno.EIO, "x")
        return real(src, dst, **kw)
    monkeypatch.setattr(os, "rename", boom)
    r, _ = await e.call(save())
    assert r.error == "save_failed" and await rows(e) == []
    assert not [n for n in os.listdir(os.path.join(e.lib.root, "public", "job-a")) if n.endswith(".part")]


async def test_exdev_falls_back_to_a_stream_copy(e, monkeypatch):
    real, hit = os.rename, []

    def xdev(src, dst, **kw):
        if str(dst).endswith(".part") and not hit:
            hit.append(1)
            raise OSError(errno.EXDEV, "x")
        return real(src, dst, **kw)
    monkeypatch.setattr(os, "rename", xdev)
    r, _ = await e.call(save())
    p = os.path.join(e.lib.root, "public", "job-a", "F00001.pdf")
    assert r.ok and hit and rd(p, "rb") == e.data and stat.S_IMODE(os.stat(p).st_mode) == 0o600


async def test_swapped_final_entry_fails_the_save(e, monkeypatch):
    """G1T083-08: after the rename the final name is lstat-ed and compared with the checked fd."""
    real = os.rename

    def swap(src, dst, **kw):
        real(src, dst, **kw)
        if kw.get("src_dir_fd") is not None and not str(dst).startswith("."):
            os.unlink(dst, dir_fd=kw["dst_dir_fd"])
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=kw["dst_dir_fd"])
            os.write(fd, b"attacker")
            os.close(fd)
    monkeypatch.setattr(os, "rename", swap)
    r, _ = await e.call(save())
    assert r.error == "save_failed" and await rows(e) == []
    assert not os.path.exists(os.path.join(e.lib.root, "public", "job-a", "F00001.pdf"))


async def test_symlinked_category_dir_refused_at_save_and_delete(e, tmp_path):
    assert (await e.call(save()))[0].ok
    d = os.path.join(e.lib.root, "public", "job-a")
    other = tmp_path / "elsewhere"
    other.mkdir()
    os.rename(d, str(tmp_path / "moved"))
    os.symlink(str(other), d)
    e.data = b"second"
    r, _ = await e.call(save(title="Two"))
    assert r.error == "save_failed" and os.listdir(other) == [] and len(await rows(e)) == 1
    r, _ = await e.call({"action": "delete", "id": "F00001"})
    assert r.error == "save_failed" and os.listdir(other) == []
    os.unlink(d)
    os.rename(str(tmp_path / "moved"), d)
    # a symlink where a NEW category dir should be created is refused too
    os.symlink(str(other), os.path.join(e.lib.root, "public", "new-cat"))
    assert (await e.call(save(category="New cat", title="three")))[0].error == "save_failed" and os.listdir(other) == []


async def test_part_sweep_removes_only_old_regular_part_files(e, tmp_path):
    assert (await e.call(save()))[0].ok
    d = os.path.join(e.lib.root, "public", "job-a")
    old, new, keep = os.path.join(d, ".old.part"), os.path.join(d, ".new.part"), os.path.join(d, "keep.txt")
    victim = tmp_path / "victim"
    victim.write_text("x")
    for p in (old, new, keep):
        with open(p, "w") as fh:
            fh.write("x")
    os.utime(old, (1, 1))
    os.utime(keep, (1, 1))
    os.symlink(str(victim), os.path.join(d, ".link.part"))
    assert e.lib.sweep() == 1
    assert not os.path.exists(old) and os.path.exists(new) and os.path.exists(keep) and victim.exists()


# ---- recent (3.4) and save from recent ------------------------------------------------------------------------
async def test_recent_lists_ids_without_names_and_save_resolves_only_in_own_channel(e):
    e.app.bots = {"somo": NS(user=NS(id=555))}
    ch = e.chans[PUBLIC_CH]
    ch.msgs = {
        200000000000000001: msg(200000000000000001, [att("SECRET-NAME.pdf", 2048), att("evil.exe", 5, url="https://evil.example/x")], author=HUMAN),
        200000000000000002: msg(200000000000000002, [att("x.docx", 1 << 20)], author=555),
        200000000000000003: msg(200000000000000003, [att("weird.xyz", 5)], author=OTHER),
    }
    r, _ = await e.call({"action": "recent"})
    lines = r.content.splitlines()
    assert r.ok and len(lines) == 3 and "SECRET-NAME" not in r.content and "evil" not in r.content and "weird" not in r.content
    assert any(ln.startswith("200000000000000003.1 · member · ") and " · file · " in ln for ln in lines)
    assert any(ln.startswith("200000000000000002.1 · bot:somo · ") and " · docx · 1.0 MB" in ln for ln in lines)
    assert any(ln.startswith("200000000000000001.1 · you · ") and " · pdf · 2.0 KB" in ln for ln in lines)
    assert not any(".2 " in ln for ln in lines)  # the non-CDN second attachment is not listed
    t = e.tctx(attachments=())
    r, _ = await e.call({"action": "save", "recent": "200000000000000001.1", "category": "Job A", "title": "From chat", "create_category": True}, t)
    assert r.ok, r.error
    (src, _), = e.fetches
    assert src == ("attachment", "a1") and (await rows(e))[0]["source"] == "recent" and (await rows(e))[0]["orig_name"] == "SECRET-NAME.pdf"
    for bad in ("200000000000000001.2", "200000000000000009.1", "200000000000000001.5"):  # non-CDN, unknown message, past the list
        e.data = bad.encode()
        r, _ = await e.call({"action": "save", "recent": bad, "category": "Job A", "title": "x"}, e.tctx(attachments=()))
        assert r.error == "recent_not_found", bad
    # another room's message id is not in this channel
    e.chans[FOUNDER_CH].msgs = {200000000000000050: msg(200000000000000050, [att()])}
    r, _ = await e.call({"action": "save", "recent": "200000000000000050.1", "category": "Job A", "title": "x"}, e.tctx(attachments=()))
    assert r.error == "recent_not_found"


# ---- search / list / info / categories (3.4) and scope isolation ----------------------------------------------
async def test_search_filters_scope_escapes_like_and_pages(e):
    for i in range(25):
        e.data = f"file {i}".encode()
        assert (await e.call(save(title=f"Item {i:02d}", description="100% sure_thing")))[0].ok
    e.data = b"decoy"
    await e.call(save(title="Decoy", description="1000 sure thing"))
    r, t = await e.call({"action": "search", "query": "100%"})
    assert t.tainted and r.content.count("F000") == 20 and "Decoy" not in r.content and r.content.startswith("<untrusted")
    r, _ = await e.call({"action": "search", "query": "100%", "skip": 20})
    assert r.content.count("F000") == 5
    r, _ = await e.call({"action": "search", "query": "sure_thing"})  # '_' is literal: the decoy has no underscore
    assert "Decoy" not in r.content
    r, _ = await e.call({"action": "search", "query": "item 03", "category": "job-a"})
    assert "Item 03" in r.content and r.content.count("F000") == 1
    r, _ = await e.call({"action": "search", "query": "x", "category": "nope"})
    assert r.error == "category_not_found"
    r, _ = await e.call({"action": "list", "category": "Job A"})
    assert r.content.count("F000") == 20
    r, _ = await e.call({"action": "info", "id": "F00001"})
    assert "sha256" in r.content and "Item 00" in r.content
    r, t = await e.call({"action": "categories"})
    assert t.tainted and "Job A (job-a) · public · 26 files" in r.content


async def test_private_files_visible_only_inside_their_scope(e):
    r, _ = await e.call(save(), chan=FOUNDER_CH)
    assert r.ok
    row, = await rows(e)
    assert row["scope"].startswith("cat-")
    assert await e.ctx.db.fetchval("SELECT count(*) FROM library_files WHERE scope='public'") == 0
    for args in ({"action": "info", "id": "F00001"}, {"action": "send", "id": "F00001"}, {"action": "delete", "id": "F00001"}):
        r, _ = await e.call(args, chan=PUBLIC_CH)
        assert r.error == "not_found", args  # existence is never leaked
    r, _ = await e.call({"action": "search", "query": "contract"}, chan=PUBLIC_CH)
    assert r.content.count("F0") == 0
    r, _ = await e.call({"action": "search", "query": "contract"}, chan=FOUNDER2_CH)
    assert "F00001" in r.content  # the same private category
    e.chans[FOUNDER2_CH].permissions_synced = False
    r, _ = await e.call({"action": "info", "id": "F00001"}, chan=FOUNDER2_CH)
    assert r.error == "not_found"  # its own scope now
    e.chans[FOUNDER2_CH].permissions_synced = True
    # public files are visible in the private room; the private room's own category does not leak into public lists
    e.data = b"pub"
    await e.call(save(category="Pub"), chan=PUBLIC_CH)
    r, _ = await e.call({"action": "categories"}, chan=FOUNDER_CH)
    assert "Pub (pub) · public" in r.content and "Job A (job-a) · private" in r.content
    r, _ = await e.call({"action": "categories"}, chan=PUBLIC_CH)
    assert "Job A" not in r.content


async def test_same_category_name_in_two_scopes_is_two_categories(e):
    await e.call(save(), chan=PUBLIC_CH)
    e.data = b"x"
    await e.call(save(), chan=FOUNDER_CH)
    assert await e.ctx.db.fetchval("SELECT count(*) FROM library_categories WHERE slug='job-a'") == 2


# ---- send (3.4) -----------------------------------------------------------------------------------------------
async def test_send_posts_the_file_and_works_in_a_tainted_run(e):
    await e.call(save())
    t = e.tctx(tainted=True)
    t.tool_tainted = True
    r, t = await e.call({"action": "send", "id": "F00001"}, t)
    assert (r.ok, r.content) == (True, f"posted F00001, {len(e.data)} bytes")
    assert t.sink.files == [("Contract.pdf", e.data)]


async def test_send_limit_fallback_413_and_file_missing(e):
    await e.call(save())
    e.guild.filesize_limit = 5
    r, _ = await e.call({"action": "send", "id": "F00001"})
    assert (r.ok, r.error) == (False, "too_large_for_discord")
    await e.ctx.db.execute("UPDATE library_files SET drive_status='done', drive_file_id='FILEID123456', drive_link='https://drive.google.com/file/d/FILEID123456/view' WHERE id=1")
    r, _ = await e.call({"action": "send", "id": "F00001"})
    assert r.ok and r.content == "too large for Discord (0 MB > 0 MB); Drive copy: https://drive.google.com/file/d/FILEID123456/view"
    e.guild.filesize_limit = 10 << 20
    t = e.tctx()
    t.sink.err = type("E", (Exception,), {"status": 413})()
    r, _ = await e.call({"action": "send", "id": "F00001"}, t)
    assert r.ok and "Drive copy:" in r.content
    t = e.tctx()
    t.sink.err = RuntimeError("boom")
    assert (await e.call({"action": "send", "id": "F00001"}, t))[0].error == "discord_not_ready"
    os.unlink(os.path.join(e.lib.root, "public", "job-a", "F00001.pdf"))
    assert (await e.call({"action": "send", "id": "F00001"}))[0].error == "file_missing"


# ---- delete (3.4) ---------------------------------------------------------------------------------------------
async def test_delete_owner_approver_and_not_owner(e):
    await e.call(save())
    e.ctx.approver_policy.ok = False
    r, _ = await e.call({"action": "delete", "id": "F00001"}, human_user_id=OTHER, human_actor=NS(kind="discord", user_id=str(OTHER)))
    assert r.error == "not_owner" and len(await rows(e)) == 1
    e.ctx.approver_policy.ok = True  # an approver may delete anyone's file
    r, _ = await e.call({"action": "delete", "id": "F00001"}, human_user_id=OTHER, human_actor=NS(kind="discord", user_id=str(OTHER)))
    assert r.ok and "Drive copy kept" in r.content and await rows(e) == []
    assert not os.path.exists(os.path.join(e.lib.root, "public", "job-a", "F00001.pdf"))
    assert "F00001" not in rd(os.path.join(e.lib.root, "public", "job-a", "_index.md"))
    await e.call(save(title="again"))  # the saver deletes their own file
    r, _ = await e.call({"action": "delete", "id": "F00002"})
    assert r.ok
    assert (await e.call({"action": "delete", "id": "F00002"}))[0].error == "not_found"
    assert await e.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE scope='tool' AND action='delete'") == 2


async def test_delete_in_a_tainted_run_needs_the_id_in_the_humans_words(e):
    await e.call(save())
    t = e.tctx(tainted=True)
    t.human_text = "delete the contract please"
    assert (await e.call({"action": "delete", "id": "F00001"}, t))[0].error == "tainted_run"
    t = e.tctx(tainted=True)
    t.human_text = "delete F000011 now"  # a longer number is not the id
    assert (await e.call({"action": "delete", "id": "F00001"}, t))[0].error == "tainted_run"
    t = e.tctx(tainted=True)
    t.human_text = "delete f00001 now"
    assert (await e.call({"action": "delete", "id": "F00001"}, t))[0].ok
    assert (await e.call({"action": "delete", "id": "F00001"}, trigger="task_assigned"))[0].error == "not_human_request"


# ---- G1T083-05: visibility is checked before any other row-dependent outcome -------------------------------------
async def test_out_of_scope_giant_template_row_is_not_found_everywhere(e, monkeypatch):
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "Templates", "title": "T"}, chan=FOUNDER_CH)  # no 'template' word
    assert r.error == "templates_need_request"
    sc = f"cat-{CAT_ID}"
    cat = await e.lib.category(sc, "templates", False, 1, lazy_templates=True)
    await e.ctx.db.execute(
        "INSERT INTO library_files (category_id, scope, ext, orig_name, mime, title, size, sha256, source, saved_by_user, saved_by_agent, room_id, run_id, fields)"
        " VALUES (?1,?5,'docx','t.docx','application/zip','Big',?2,?3,'attachment',1,'praw',5,?4,'[\"a\"]')", cat["id"], 1 << 30, "0" * 64, "b" * 32, sc)
    for args in ({"action": "info", "id": "F00001"}, {"action": "send", "id": "F00001"}, {"action": "delete", "id": "F00001"},
                 {"action": "template_fields", "id": "F00001"},
                 {"action": "template_fill", "id": "F00001", "values": [{"field": "a", "value": "1"}]}):
        r, _ = await e.call(args, chan=PUBLIC_CH)
        assert r.error == "not_found", args
    t = e.tctx(chan=PUBLIC_CH)
    with pytest.raises(L.ToolErr) as x:
        await e.b.fetch(t, NS(dl=str(e.lib.root)), ("library", "F00001"), max_bytes=10)
    assert x.value.token == "not_found"  # not too_large
    from core.tools_builtin import audioconv, pins, vision

    async def ok(app, tctx):
        return None
    monkeypatch.setattr(vision, "precheck", ok)
    monkeypatch.setattr(audioconv, "stt_precheck", lambda app: None)
    monkeypatch.setattr(pins, "require", lambda n: "/x/" + n)
    for name, args in (("analysis_video", {"library": "F00001"}), ("analysis_pdf", {"library": "F00001"}), ("analysis_audio", {"library": "F00001"})):
        with pytest.raises(L.ToolErr) as x:
            await e.b.tools[name][1].run(args, NS(tctx=e.tctx(chan=PUBLIC_CH), app=e.ctx, svc=e.b))
        assert x.value.token == "not_found", name  # never video_too_large / too_large for a row the room cannot see
    # in scope the order is: visible -> not_template / too_large / not_owner
    r, _ = await e.call({"action": "send", "id": "F00001"}, chan=FOUNDER_CH)
    assert r.error == "too_large_for_discord"
    r, _ = await e.call({"action": "info", "id": "F00099"}, chan=FOUNDER_CH)
    assert r.error == "not_found"
