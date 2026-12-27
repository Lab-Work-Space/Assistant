"""T94-14: Docs.save with a fake gateway on a real migrated database (spec 4.7, 9.7)."""
import base64
import hashlib
from types import SimpleNamespace as NS

import pytest

from core.projects.docs import Docs
from core.projects.gdoc_docx import to_docx
from core.projects.repo import ProjectRepo
from core.projects.service import Projects

LINK = "https://docs.google.com/document/d/abcdefghijklmnopqrstuvwxyz/edit"
ROOT = "r" * 12


class Gateway:
    def __init__(self):
        self.calls, self.folder_ok, self.doc = [], True, f"ok\nLink: {LINK}"

    async def drive_project(self, persona, tool, args, pid):
        self.calls.append((persona.id, tool, args, pid))
        if tool == "create_drive_folder":
            return (True, "Created (ID: folderfolder1234)", None) if self.folder_ok else (False, "", "scope_denied")
        return True, self.doc, None


@pytest.fixture
def px(db):
    st = NS(get=None)

    async def get(k):
        return st.root
    st.get, st.root = get, ROOT
    ctx = NS(db=db, settings=st, mcp=Gateway(), personas=NS(get=lambda i: NS(id=i)), log=NS(lines=[], write_log=lambda *a, **k: ctx.log.lines.append((a, k))))
    p = Projects(ctx)
    p.repo, p.docs = ProjectRepo(db, 30), Docs(p)
    return p


async def project(px, topic="Secret topic"):
    return await px.repo.create(guild_id=1, channel_id=2, thread_id=7, owner_agent="praw", topic=topic, lang="en",
                                status="reporting", budget_micro=5_000_000)


async def test_folder_made_once_then_reused_and_name_cleaned(px):
    p = await project(px)
    assert await px.docs.save(p, "a/b\\c", "# md") == LINK
    gw = px.ctx.mcp
    assert [c[1] for c in gw.calls] == ["create_drive_folder", "import_to_google_doc"]
    assert gw.calls[0][2] == {"folder_name": f"P-{p['id']} Secret topic", "parent_folder_id": ROOT}
    word = to_docx("# md")
    assert gw.calls[1][2] == {"file_name": "a-b-c.docx", "source_format": "docx", "folder_id": "folderfolder1234",
                              "base64_content": base64.b64encode(word).decode(), "base64_sha256": hashlib.sha256(word).hexdigest()}
    assert gw.calls[1][0] == "praw" and gw.calls[1][3] == p["id"]
    p = await px.repo.get(p["id"])
    assert (p["drive_root"], p["drive_folder_id"]) == (ROOT, "folderfolder1234")
    await px.docs.save(p, "x" * 300 + ".md", "z")
    assert len(gw.calls) == 3 and len(gw.calls[2][2]["file_name"]) == 120 and gw.calls[2][2]["file_name"].endswith(".docx")


async def test_changed_root_makes_a_new_folder(px):
    p = await project(px)
    await px.docs.save(p, "a.md", "x")
    px.ctx.settings.root = "q" * 12
    await px.docs.save(await px.repo.get(p["id"]), "a.md", "x")
    assert [c[1] for c in px.ctx.mcp.calls].count("create_drive_folder") == 2


@pytest.mark.parametrize("how", ["none", "folder", "nolink", "nogw", "raises"])
async def test_every_failure_gives_none_and_a_log_without_text(px, how):
    p = await project(px)
    if how == "none":
        px.ctx.settings.root = "none"
    elif how == "folder":
        px.ctx.mcp.folder_ok = False
    elif how == "nolink":
        px.ctx.mcp.doc = "ok no link here"
    elif how == "nogw":
        px.ctx.mcp = None
    else:
        px.ctx.mcp.drive_project = None
    assert await px.docs.save(p, "a.md", "BODYTEXT") is None
    assert [a[0][1] for a in px.ctx.log.lines] == ["project.doc_failed"]
    assert "Secret" not in str(px.ctx.log.lines) and "BODYTEXT" not in str(px.ctx.log.lines)


async def test_a_refused_word_file_goes_as_markdown_but_never_after_a_timeout(px):
    p, gw = await project(px), px.ctx.mcp
    orig, err = gw.drive_project, ["service_error"]

    async def drive(persona, tool, args, pid):
        r = await orig(persona, tool, args, pid)
        return (False, "", err[0]) if args.get("source_format") == "docx" else r
    gw.drive_project = drive
    assert await px.docs.save(p, "a.md", "- a") == LINK
    err[0], n = "tool_timeout", len(gw.calls)
    assert await px.docs.save(await px.repo.get(p["id"]), "a.md", "- a") is None and len(gw.calls) == n + 1


async def test_too_long_as_word_goes_as_markdown(px, monkeypatch):
    p = await project(px)
    monkeypatch.setattr("core.projects.docs.PROJECT_DOC_MAX", 100)
    await px.docs.save(p, "a.md", "- a")
    assert px.ctx.mcp.calls[1][2] == {"file_name": "a.md", "content": "- a", "source_format": "md", "folder_id": "folderfolder1234"}
