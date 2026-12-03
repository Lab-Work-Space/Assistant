"""TASK-083 templates (spec 3.8), taint by action (3.9), the analysis `library` source (3.5) and the real-engine taint path.
Gate 1 G1T083-01, -02, -03, -05, -09 (host side)."""
import io
import json
import os
import zipfile
from types import SimpleNamespace as NS

import pytest

from core.agents.engine import LIB_UNTAINTED, untainted
from core.interfaces import AttachmentRef, ToolResult
from core.library import service as L
from core.tools_builtin import audioconv, pins, service, vision
from core.tools_builtin.service import BuiltinTools, ToolErr
from tests.library.harness import CDN, FOUNDER_CH, HUMAN, PUBLIC_CH, att, build, make_docx, msg, para
from tests.tools_builtin._toolkit import child

MARK = "ZZMARKERZZ"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
async def e(tmp_path, db, monkeypatch):
    return await build(tmp_path, db, monkeypatch)


def tpl_ctx(e, name="Offer.docx", text="please save this as a template", **kw):
    t = e.tctx(**kw)
    t.attachments = (AttachmentRef("a1", name, DOCX, len(e.data), CDN),)
    t.human_text = text
    return t


async def add_template(e, body=None, title="Offer letter", chan=PUBLIC_CH, name="Offer.docx"):
    e.data = make_docx(body or para("Dear {{name}}, your fee is {{fee}}."))
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": title}, tpl_ctx(e, name=name, chan=chan))
    return r


def fill_args(**kw):
    return {"action": "template_fill", "id": "F00001", "values": [{"field": "name", "value": "Somchai"}, {"field": "fee", "value": "5,000"}], **kw}


def rb(path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read("word/document.xml").decode()


# ---- save into templates (3.8, G1T083-03) ------------------------------------------------------------------------
async def test_template_save_stores_fields_and_lists_them(e):
    r = await add_template(e)
    assert r.ok and r.content == "saved F00001, drive not_configured", r.error
    row = await e.ctx.db.fetchrow("SELECT f.fields, c.slug, c.name FROM library_files f JOIN library_categories c ON c.id=f.category_id")
    assert json.loads(row["fields"]) == ["name", "fee"] and (row["slug"], row["name"]) == ("templates", "Templates")
    r, t = await e.call({"action": "templates"})
    assert t.tainted and "F00001 · Offer letter · docx · 2 fields" in r.content
    r, t = await e.call({"action": "template_fields", "id": "F00001"})
    assert t.tainted and "name, fee" in r.content
    e.data = b"x"
    await e.call({"action": "save", "attachment": "a1", "category": "Job", "title": "x", "create_category": True})
    assert (await e.call({"action": "template_fields", "id": "F00002"}))[0].error == "not_template"


async def test_template_save_needs_approver_the_word_and_a_docx_xlsx_with_fields(e):
    e.ctx.approver_policy.ok = False
    assert (await add_template(e)).error == "not_approver"  # G1T083-03
    e.ctx.approver_policy.ok = True
    e.data = make_docx(para("{{a}}"))
    for alias in ("template", "Templates", "เทมเพลต", "แม่แบบ"):
        t = tpl_ctx(e, text="save as TEMPLATE" if alias != "เทมเพลต" else "เก็บเป็นเทมเพลต")
        r, _ = await e.call({"action": "save", "attachment": "a1", "category": alias, "title": "t"}, t)
        assert r.ok or r.content.startswith("already"), (alias, r.error)
    assert await e.ctx.db.fetchval("SELECT count(*) FROM library_categories") == 1  # every alias resolves to the reserved category
    e.data = b"y"
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e, text="just save it"))
    assert r.error == "templates_need_request"
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e, name="x.pdf"))
    assert r.error == "template_bad_type"
    e.data = make_docx(para("no placeholders here"))
    assert (await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e)))[0].error == "template_no_fields"
    e.data = b"not a zip at all"
    assert (await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e)))[0].error == "template_invalid"
    e.data = make_docx(para("{{a}}") * 1, extra={"word/vbaProject.bin": "x"})
    assert (await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e)))[0].error == "template_invalid"


async def test_template_too_large_and_child_output_validation(e, monkeypatch):
    e.data = make_docx(para("{{a}}"))
    monkeypatch.setattr(L, "TEMPLATE_MAX", 10)
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e))
    assert r.error == "template_too_large"
    monkeypatch.setattr(L, "TEMPLATE_MAX", 20 << 20)
    for bad in ({"ok": True, "fields": ["a", "a"]}, {"ok": True, "fields": ["bad name"]}, {"ok": True, "fields": "a"},
                {"ok": True, "fields": [f"f{i}" for i in range(201)]}, {"ok": True}):
        async def parse(*a, _bad=bad, **k):
            return _bad
        e.b.parse = parse
        r, _ = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": "t"}, tpl_ctx(e))
        assert r.error == "parse_failed", bad
    assert await e.ctx.db.fetchval("SELECT count(*) FROM library_files") == 0


# ---- template_fill (3.8) ------------------------------------------------------------------------------------------
async def test_fill_posts_the_document(e):
    await add_template(e)
    r, t = await e.call(fill_args(filename="offer-1"))
    assert (r.ok, r.content) == (True, "posted offer-1.docx, %d bytes; filled 2; unused 0" % len(t.sink.files[0][1])), r.error
    name, data = t.sink.files[0]
    assert name == "offer-1.docx" and "Somchai" in docx_text(data) and "5,000" in docx_text(data) and t.tainted is False
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
    r, t = await e.call(fill_args(values=[{"field": "name", "value": "A"}, {"field": "fee", "value": "B"}, {"field": "zzz", "value": "C"}]))
    assert r.content.endswith("filled 2; unused 1") and t.sink.files[0][0] == "document.docx"


async def test_fill_missing_values_and_validation(e):
    await add_template(e)
    r, t = await e.call(fill_args(values=[{"field": "name", "value": "A"}]))
    assert (r.ok, r.error, r.content) == (False, "template_missing", "missing 1 fields; call template_fields") and t.sink.files == []
    r, t = await e.call(fill_args(values=[{"field": "name", "value": "A"}], allow_missing=True))
    assert r.ok and "{{fee}}" not in docx_text(t.sink.files[0][1])
    assert (await e.call(fill_args(values=[{"field": "name", "value": "A"}, {"field": "name", "value": "B"}])))[0].error == "invalid_arguments"
    assert (await e.call({"action": "template_fill", "id": "F00001"}))[0].error == "missing:values"
    r, _ = await e.call(fill_args(values=[{"field": "name", "value": "x" * 2001}]))
    assert not r.ok  # schema bound
    r, _ = await e.call(fill_args(filename="../x"))
    assert not r.ok


async def test_fill_values_are_masked(e):
    await add_template(e)
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    r, t = await e.call(fill_args(values=[{"field": "name", "value": secret}, {"field": "fee", "value": "1"}]))
    assert r.ok and secret not in docx_text(t.sink.files[0][1])


async def test_fill_output_postchecks(e):
    await add_template(e)
    real = e.b.parse

    async def evil(rd, tool_dir, kind, inp, extra=None, **kw):
        out = await real(rd, tool_dir, kind, inp, extra, **kw)
        with open(os.path.join(extra["work"], "out.docx"), "wb") as fh:
            fh.write(e.mode)
        return out
    e.b.parse = evil
    e.mode = b"not a zip"
    assert (await e.call(fill_args()))[0].error == "template_invalid"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "x")
        z.writestr("extra/evil.bin", "x")
    e.mode = buf.getvalue()
    assert (await e.call(fill_args()))[0].error == "template_invalid"  # member set differs from the template
    for bad in ({"ok": True, "missing": ["bad name"], "filled": 0, "unused": 0}, {"ok": True, "missing": [], "filled": -1, "unused": 0},
                {"ok": True, "missing": [], "filled": 0, "unused": "x"}, {"ok": True, "missing": ["a", "a"], "filled": 0, "unused": 0}):
        async def parse(*a, _bad=bad, **k):
            return _bad
        e.b.parse = parse
        assert (await e.call(fill_args()))[0].error == "parse_failed", bad


async def test_fill_and_save_rules(e):
    await add_template(e)
    a = fill_args(save_category="Job A", create_category=True, title="Offer for Somchai", tags=["offer"])
    r, t = await e.call(a)
    assert r.ok and r.content.endswith("; saved F00002") and len(t.sink.files) == 1, r.error
    row = await e.ctx.db.fetchrow("SELECT * FROM library_files WHERE id=2")
    assert (row["source"], row["orig_name"], row["ext"], row["size"]) == ("template_fill", "document.docx", "docx", len(t.sink.files[0][1]))
    assert row["mime"] == DOCX and docx_text(rb(os.path.join(e.lib.root, "public", "job-a", "F00002.docx"))).count("Somchai") == 1
    r, _ = await e.call(a)  # the same bytes again
    assert r.ok and r.content.endswith("; already saved as F00002"), r.content
    r, t = await e.call(fill_args(save_category="Job A"))
    assert r.error == "missing:title" and t.sink.files == []
    r, t = await e.call(fill_args(save_category="Nope", title="x"))
    assert r.error == "category_not_found" and t.sink.files == []
    # G1T083-01: save_category follows the save taint rule, and refuses BEFORE anything is posted
    t = e.tctx()
    t.tool_tainted = True
    r, t = await e.call(fill_args(save_category="Job A", title="x"), t)
    assert r.error == "tainted_run" and t.sink.files == []
    assert (await e.call(fill_args(save_category="Job A", title="x"), trigger="task_assigned"))[0].error == "not_human_request"
    # start-taint alone is fine
    r, _ = await e.call(fill_args(values=[{"field": "name", "value": "Other"}, {"field": "fee", "value": "1"}], save_category="Job A", title="x"),
                        e.tctx(tainted=True))
    assert r.ok and "saved F00003" in r.content


async def test_fill_save_into_templates_needs_an_approver_the_word_and_fields(e):
    await add_template(e)
    e.ctx.approver_policy.ok = False
    t = e.tctx()
    t.human_text = "save the result as a template"  # even with the word, a non-approver is refused (G1T083-03)
    r, t = await e.call(fill_args(save_category="templates", title="x"), t)
    assert r.error == "not_approver" and t.sink.files == []
    r, _ = await e.call(fill_args())  # everyone in scope may fill
    assert r.ok
    e.ctx.approver_policy.ok = True
    t = e.tctx()
    t.human_text = "fill it and keep it"
    r, t = await e.call(fill_args(save_category="templates", title="Filled copy"), t)
    assert r.error == "templates_need_request" and t.sink.files == []  # S-T1
    t = e.tctx()
    t.human_text = "save the result as a template"
    r, t = await e.call(fill_args(save_category="templates", title="Filled copy"), t)
    assert r.error == "template_no_fields" and t.sink.files == [] and await e.ctx.db.fetchval("SELECT count(*) FROM library_files") == 1  # S-T3
    t = e.tctx()
    t.human_text = "save the result as a template"
    r, t = await e.call(fill_args(values=[{"field": "name", "value": "{{extra}}"}, {"field": "fee", "value": "1"}], save_category="templates",
                                  title="Derived"), t)
    assert r.ok and "saved F00002" in r.content
    assert json.loads(await e.ctx.db.fetchval("SELECT fields FROM library_files WHERE id=2")) == ["extra"]


async def test_fill_over_the_discord_limit(e):
    await add_template(e)
    e.guild.filesize_limit = 10
    r, t = await e.call(fill_args())
    assert r.error == "too_large_for_discord" and t.sink.files == []
    r, t = await e.call(fill_args(save_category="Job A", create_category=True, title="x"))
    assert r.ok and t.sink.files == [] and "too large for Discord" in r.content and "saved F00002" in r.content


async def test_templates_are_scoped(e):
    await add_template(e, chan=FOUNDER_CH)
    assert (await e.call(fill_args(), chan=PUBLIC_CH))[0].error == "not_found"
    r, _ = await e.call({"action": "templates"}, chan=PUBLIC_CH)
    assert "F00001" not in r.content
    assert (await e.call(fill_args(), chan=FOUNDER_CH))[0].ok
    await add_template(e, title="Public one", name="P.docx")  # public templates are visible in private rooms
    r, _ = await e.call({"action": "templates"}, chan=FOUNDER_CH)
    assert "Public one" in r.content


# ---- G1T083-02: untainted actions never carry stored free text ------------------------------------------------------
@pytest.mark.parametrize("action,untaint", [(a, a in LIB_UNTAINTED) for a in
                                            ("save", "search", "list", "categories", "info", "send", "delete", "recent", "templates",
                                             "template_fields", "template_fill")])
def test_engine_untainted_per_action(action, untaint):
    assert untainted("file_library", {"action": action}) is untaint
    assert LIB_UNTAINTED == {"save", "send", "delete", "recent", "template_fill"}
    assert untainted("file_library") is False and untainted("file_library", {"action": None}) is False


async def test_marker_never_reaches_an_untainted_result(e):
    """Plant a marker in a category name, title, orig_name and template field name; no untainted action may echo it."""
    seen = []

    def check(r, t, tainted_expected=False):
        seen.append(r.content + "|" + (r.error or ""))
        assert MARK not in (r.content or "") and MARK not in (r.error or ""), (r.content, r.error)
        assert t.tainted is tainted_expected

    e.data = make_docx(para("{{" + MARK + "}} {{ok}}"))
    r, t = await e.call({"action": "save", "attachment": "a1", "category": "templates", "title": MARK + "tpl"}, tpl_ctx(e, name=MARK + ".docx"))
    check(r, t)
    e.data = b"file one"
    tt = e.tctx()
    tt.attachments = (AttachmentRef("a1", MARK + ".pdf", "application/pdf", len(e.data), CDN),)
    r, t = await e.call({"action": "save", "attachment": "a1", "category": MARK + "cat", "title": MARK + "title", "description": MARK,
                         "create_category": True}, tt)
    check(r, t)
    r, t = await e.call({"action": "save", "attachment": "a1", "category": MARK + "cat", "title": MARK + "title"}, tt)  # dedupe path
    check(r, t)
    r, t = await e.call({"action": "send", "id": "F00002"})
    check(r, t)
    e.chans[PUBLIC_CH].msgs = {300000000000000001: msg(300000000000000001, [att(MARK + ".pdf", 5)])}
    r, t = await e.call({"action": "recent"})
    check(r, t)
    for args in (fill_args(values=[{"field": "ok", "value": "1"}]), fill_args(values=[{"field": MARK, "value": "1"}]),
                 fill_args(values=[{"field": MARK, "value": "1"}, {"field": "ok", "value": "1"}, {"field": "zz", "value": "1"}]),
                 fill_args(values=[{"field": "ok", "value": "1"}, {"field": MARK, "value": "1"}], save_category=MARK + "cat", title=MARK)):
        r, t = await e.call(args)
        check(r, t)
    for args in ({"action": "send", "id": "F00099"}, {"action": "send", "id": "F00001"}, {"action": "delete", "id": "F00099"}):
        r, t = await e.call(args)
        check(r, t)
    r, t = await e.call({"action": "delete", "id": "F00002"})
    check(r, t)
    assert any("missing 1 fields; call template_fields" in s for s in seen)
    # the tainting actions are the ones that may show stored text, and they taint
    for args in ({"action": "categories"}, {"action": "templates"}, {"action": "template_fields", "id": "F00001"},
                 {"action": "search", "query": "tpl"}, {"action": "list", "category": "templates"}, {"action": "info", "id": "F00001"}):
        r, t = await e.call(args)
        assert r.ok and t.tainted is True and t.tool_tainted is True, args


async def test_untainted_actions_do_not_set_tool_taint(e):
    await e.call({"action": "save", "attachment": "a1", "category": "A", "title": "t", "create_category": True})
    for args in ({"action": "send", "id": "F00001"}, {"action": "recent"}, {"action": "delete", "id": "F00001"}):
        t = e.tctx()
        await e.call(args, t)
        assert t.tainted is False and t.tool_tainted is False


# ---- the library as an analysis source (3.5, G1T083-04/05) -------------------------------------------------------------
async def stored(e, chan=PUBLIC_CH, data=b"%PDF-1.4 stored"):
    e.data = data
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "Job", "title": "t", "create_category": True}, chan=chan)
    assert r.ok, r.error
    return int(r.content.split()[1][1:].rstrip(","))


async def stage_err(e, t, ref="F00001", max_bytes=1 << 20):
    with e.b.rundir() as rd:
        with pytest.raises(ToolErr) as x:
            await e.b.fetch(t, rd, ("library", ref), max_bytes=max_bytes)
    return x.value.token


async def test_stage_copies_and_refuses_in_order(e):
    await stored(e)
    with e.b.rundir() as rd:
        r = await e.b.fetch(e.tctx(), rd, ("library", "F00001"), max_bytes=1 << 20)
        body = os.path.join(rd.dl, "body")
        st, src = os.stat(body), os.stat(os.path.join(e.lib.root, "public", "job", "F00001.pdf"))
        assert r == {"ok": True, "content_type": "application/pdf", "bytes": len(e.data), "final_url": ""}
        assert rb(body) == e.data and st.st_nlink == 1 and src.st_nlink == 1 and st.st_ino != src.st_ino  # a copy, never a hardlink
    assert await stage_err(e, e.tctx(), max_bytes=3) == "too_large"
    with e.b.rundir() as rd:
        await e.b.fetch(e.tctx(), rd, ("library", "F00001"), max_bytes=len(e.data))  # equal size is fine
    assert await stage_err(e, e.tctx(), ref="F00077") == "not_found"
    e.ctx.settings.is_disabled = lambda pid: True
    assert await stage_err(e, e.tctx()) == "not_allowed"
    e.ctx.settings.is_disabled = lambda pid: False
    await e.ctx.settings.set("tools.library.enabled", "off", "cli:test")
    assert await stage_err(e, e.tctx()) == "tool_disabled"
    await e.ctx.settings.set("tools.library.enabled", "on", "cli:test")
    os.unlink(os.path.join(e.lib.root, "public", "job", "F00001.pdf"))
    assert await stage_err(e, e.tctx()) == "file_missing"


async def test_stage_scope_and_sink_checks(e):
    await stored(e, chan=FOUNDER_CH)
    assert await stage_err(e, e.tctx(chan=PUBLIC_CH)) == "not_found"
    with e.b.rundir() as rd:
        await e.b.fetch(e.tctx(chan=FOUNDER_CH), rd, ("library", "F00001"), max_bytes=1 << 20)
    t = e.tctx(chan=FOUNDER_CH)
    t.sink.channel_id = PUBLIC_CH
    assert await stage_err(e, t) == "room_not_allowed"


def test_pick_source_exclusive_and_library_schema():
    pick = lambda a, **k: BuiltinTools.pick_source(None, a, **k)  # noqa: E731
    assert pick({"library": "F00001"}) == ("library", "F00001")
    for bad in ({"library": "F00001", "url": "https://x.example/"}, {"library": "F00001", "attachment": "a1"},
                {"library": "F00001", "workspace": "CT-DEV-0001", "path": "a"}, {"library": "F00001", "path": "x"}, {}):
        with pytest.raises(ToolErr):
            pick(bad)


def test_library_in_six_analysis_schemas_not_link_or_compression(e=None):
    from core.tools_builtin import loader
    from core.config import PROJECT_ROOT
    tools, _ = loader.load(PROJECT_ROOT)
    for n in ("analysis_image", "analysis_pdf", "analysis_docs", "data_analyze", "analysis_audio", "analysis_video"):
        assert tools[n][0]["parameters"]["properties"]["library"] == {"type": "string", "pattern": "^F[0-9]{5,9}$"}, n
    for n in ("analysis_link", "compression"):
        assert "library" not in tools[n][0]["parameters"]["properties"], n


async def test_audio_and_video_accept_library_and_image_many_refuses(e, monkeypatch):
    await stored(e, data=b"not media")
    env = NS(tctx=e.tctx(), app=e.ctx, svc=e.b)
    audio, video, image = (e.b.tools[n][1] for n in ("analysis_audio", "analysis_video", "analysis_image"))
    monkeypatch.setattr(audioconv, "stt_precheck", lambda app: None)
    with pytest.raises(ToolErr) as x:
        await audio.run({"library": "F00001"}, env)
    assert x.value.token == "audio_type"  # it staged the file and sniffed it: `library` was accepted
    with pytest.raises(ToolErr) as x:
        await audio.run({"library": "F00001", "attachment": "a1"}, env)
    assert x.value.token == "invalid_source"

    async def ok(app, tctx):
        return None
    monkeypatch.setattr(vision, "precheck", ok)
    monkeypatch.setattr(pins, "require", lambda n: "/x/" + n)
    with pytest.raises(ToolErr) as x:
        await video.run({"library": "F00001"}, env)
    assert x.value.token == "video_type"
    for bad in ({"library": "F00001", "attachment": "a1"}, {"library": "F00001", "url": "https://x.example/v.mp4"}, {}):
        with pytest.raises(ToolErr) as x:
            await video.run(bad, env)
        assert x.value.token == "invalid_source"
    with pytest.raises(ToolErr) as x:
        await video.run({"library": "F00099"}, env)
    assert x.value.token == "not_found"
    for bad in ({"attachments": ["a1"], "library": "F00001"}, {"history": 3, "library": "F00001"}):
        with pytest.raises(ToolErr) as x:
            await image.run(bad, env)
        assert x.value.token == "invalid_source"
    with pytest.raises(ToolErr) as x:
        await image.run({"preview": "p1", "library": "F00001"}, env)
    assert x.value.token == "invalid_source"


async def test_pdf_docs_data_read_the_library_and_out_of_scope_is_not_found(e):
    await stored(e, chan=FOUNDER_CH)
    for name in ("analysis_pdf", "analysis_docs", "data_analyze"):
        mod = e.b.tools[name][1]
        env = NS(tctx=e.tctx(chan=PUBLIC_CH), app=e.ctx, svc=e.b)
        with pytest.raises(ToolErr) as x:
            await mod.run({"library": "F00001"}, env)
        assert x.value.token == "not_found", name
        env = NS(tctx=e.tctx(chan=FOUNDER_CH), app=e.ctx, svc=e.b)
        try:
            r = await mod.run({"library": "F00001"}, env)
            assert r.error not in ("not_found", "invalid_source", "file_missing"), name
        except ToolErr as x:
            assert x.token not in ("not_found", "invalid_source", "file_missing"), name


# ---- the real engine path (rule 29): G1T083-01 ----------------------------------------------------------------------------
async def test_engine_path_start_taint_saves_and_a_read_blocks_the_save(e):
    from tests.test_agent_engine import C, Sink as ESink, T, U, make, persona as epersona, req, tool
    from core.interfaces import StreamEvent

    class S(ESink):
        channel_id = PUBLIC_CH

    async def reader(ctx, a):
        return ToolResult(True, "some file text")
    save_call = {"action": "save", "attachment": "a1", "category": "Job", "title": "t", "create_category": True}
    done = StreamEvent("done", stop_reason="end")
    ref = AttachmentRef("a1", "Contract.pdf", "application/pdf", len(e.data), CDN)

    async def run(script_calls, **kw):
        eng, ctx, ad, log = make([[*script_calls, U(), done], [T("ok"), U(), done]], p=epersona(("*",)), tools=[tool("other_read", reader), e.spec])
        r = await eng.run(req(S(), guild_id=GID_, channel_id=PUBLIC_CH, attachments=(ref,), tools_override=("file_library", "other_read"), **kw))
        return r, ad.calls[1]["messages"][-1].content

    from tests.library.harness import GID as GID_
    r, out = await run([C("file_library", save_call)], start_tainted=True, text="save this contract")
    assert "saved F00001" in out and r.tainted is True  # the run started tainted by its own attachment, and the save still worked
    e.data = b"different bytes"
    ref = AttachmentRef("a1", "Contract.pdf", "application/pdf", len(e.data), CDN)
    r, out = await run([C("other_read", {}, id="c1"), C("file_library", {**save_call, "title": "t2"}, id="c2")], text="save this")
    assert "tainted_run" in out and await e.ctx.db.fetchval("SELECT count(*) FROM library_files") == 1
    r, out = await run([C("file_library", {"action": "search", "query": "t"}, id="c1"), C("file_library", {**save_call, "title": "t3"}, id="c2")],
                       text="save this")
    assert out.count("tainted_run") == 1 and await e.ctx.db.fetchval("SELECT count(*) FROM library_files") == 1
    r, out = await run([C("file_library", {**save_call, "title": "t4"}, id="c1"), C("file_library", {"action": "search", "query": "t"}, id="c2")],
                       text="save this")  # save first, then read: allowed
    assert await e.ctx.db.fetchval("SELECT count(*) FROM library_files") == 2
    # an MCP read and a web search are ordinary tainting tools: same engine rule
    for name in ("mcp_read", "search_web", "analysis_pdf"):
        assert untainted(name, {"action": "save"}) is False
