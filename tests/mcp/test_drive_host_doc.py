"""T94-12: Gateway.drive_project (spec 4.7), the _search_after project_task join; drive_host never takes the doc tool."""
import base64
import dataclasses
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.mcp import policy as P
from core.mcp.gateway import Gateway
from core.mcp.host import HostError
from core.settings.service import SettingsService
from tests.library.harness import Log, persona

ROOT = Path(__file__).resolve().parents[2]
FND, PF = "FOUNDERROOT0002", "PROJFOLDER00001"
PRAW = persona("praw", "praw")
DOC = {"file_name": "P-1 plan.md", "content": "# Plan\n", "source_format": "md", "folder_id": PF}
FOLDER = {"folder_name": "P-1 topic", "parent_folder_id": FND}
DOC_TEXT = "Successfully imported 'P-1 plan' (ID: DOCID1234567890). Link: https://docs.google.com/document/d/DOCID1234567890/edit"


class Host:
    def __init__(self, pols):
        self.pols, self.calls, self.reply, self.running = pols, [], (True, DOC_TEXT), True

    def state(self, svc): return "running" if self.running else "stopped"
    def active(self, svc): return self.pols
    def config(self, svc): return NS(rate_per_min=60, call_timeout_s=5)

    async def call(self, svc, tool, args):
        self.calls.append((svc, tool, args))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
async def g(db):
    cfg = NS(database_path="x", discord_guild_id=1, intake_persona="praw", app_timezone="Asia/Bangkok",
             approval_channel_id=2, admin_notify_channel_id=3, settings_channel_id=4)
    st = SettingsService(db, cfg, Log())
    await st.set("library.drive_founder", FND, "cli:test")
    await db.execute("INSERT INTO projects (id, guild_id, channel_id, thread_id, owner_agent, topic, lang, status, drive_root, drive_folder_id) "
                     "VALUES (1, 1, 1, 1, 'praw', 't', 'en', 'reporting', ?1, ?2)", FND, PF)
    await db.execute("INSERT INTO projects (id, guild_id, channel_id, thread_id, owner_agent, topic, lang, status) "
                     "VALUES (2, 1, 1, 2, 'praw', 't', 'en', 'reporting')")
    pols = P.load_policy(ROOT / "mcp/google/policy.toml").tools
    host = Host(pols)
    gw = Gateway(NS(db=db, settings=st, log=Log()), host, {"google": pols}, P.load_access(ROOT / "mcp/access.toml"),
                 environ={"MCP_GOOGLE_USER_EMAIL": "ai@x.test"})
    gw.t_host, gw.t_pols, gw.t_st = host, pols, st
    return gw


async def test_doc_import_goes_through_with_forced_email_and_project_op(g, db):
    assert await g.drive_project(PRAW, "import_to_google_doc", DOC, 1) == (True, DOC_TEXT, None)
    svc, tool, sent = g.t_host.calls[0]
    assert (svc, tool, sent["folder_id"], sent["user_google_email"]) == ("google", "import_to_google_doc", PF, "ai@x.test")
    nv = json.loads((await db.fetch("SELECT new_value FROM audit_log WHERE scope='mcp'"))[-1]["new_value"])
    assert nv["op"] == "project"
    assert (await g.drive_project(PRAW, "create_drive_folder", FOLDER, 1))[2] is None


async def test_exact_keys_tools_and_types(g):
    bad = [("create_drive_file", DOC), ("list_drive_items", {"folder_id": PF}), ("import_to_google_doc", {**DOC, "x": "y"}),
           ("import_to_google_doc", {k: v for k, v in DOC.items() if k != "content"}), ("import_to_google_doc", {**DOC, "content": 5}),
           ("import_to_google_doc", {**DOC, "file_path": "/etc/passwd"}), ("import_to_google_doc", [])]
    for tool, args in bad:
        assert await g.drive_project(PRAW, tool, args, 1) == (False, "", "not_allowed"), (tool, args)
    assert g.t_host.calls == []


async def test_folder_scope_cannot_be_widened_by_the_caller(g):
    go = lambda tool, a, pid=1: g.drive_project(PRAW, tool, a, pid)  # noqa: E731
    assert (await go("import_to_google_doc", {**DOC, "folder_id": FND}))[2] == "scope_denied"  # the root itself
    assert (await go("import_to_google_doc", {**DOC, "folder_id": "OTHERFOLDER001"}))[2] == "scope_denied"
    assert (await go("import_to_google_doc", DOC, 2))[2] == "scope_denied"  # another project's id
    assert (await go("import_to_google_doc", DOC, "1 OR 1=1"))[2] == "scope_denied"
    for fmt in ("docx", "txt", "html", ""):
        assert (await go("import_to_google_doc", {**DOC, "source_format": fmt}))[2] == "scope_denied"
    assert (await go("import_to_google_doc", {**DOC, "content": "x" * 400001}))[2] == "scope_denied"
    assert (await go("import_to_google_doc", {**DOC, "content": "é" * 200001}))[2] == "scope_denied"  # bytes, not characters
    assert (await go("import_to_google_doc", {**DOC, "content": "x" * 400000}))[2] is None
    assert (await go("create_drive_folder", {**FOLDER, "parent_folder_id": PF}))[2] == "scope_denied"
    await g.t_st.set("library.drive_founder", "NEWFOUNDERROOT3", "cli:test")  # stale folder of the old root
    assert (await go("import_to_google_doc", DOC))[2] == "scope_denied"
    await g.t_st.set("library.drive_founder", "none", "cli:test")
    assert (await go("create_drive_folder", {**FOLDER, "parent_folder_id": "none"}))[2] == "scope_denied"


async def test_gateway_gates_stay(g):
    g.t_host.running = False
    assert (await g.drive_project(PRAW, "import_to_google_doc", DOC, 1))[2] == "service_unavailable"
    g.t_host.running = True
    g.t_host.pols = {**g.t_pols, "import_to_google_doc": dataclasses.replace(g.t_pols["import_to_google_doc"])}
    assert (await g.drive_project(PRAW, "import_to_google_doc", DOC, 1))[2] == "tool_blocked"
    g.t_host.pols = g.t_pols
    g.t_host.reply = (False, "denied text with a secret")
    assert await g.drive_project(PRAW, "import_to_google_doc", DOC, 1) == (False, "", "service_error")
    g.t_host.reply = HostError("service_unavailable")
    assert await g.drive_project(PRAW, "import_to_google_doc", DOC, 1) == (False, "", "service_unavailable")
    g.t_host.pols = {**g.t_pols, "import_to_google_doc": dataclasses.replace(g.t_pols["import_to_google_doc"], cls="irreversible")}
    g.policies = {"google": g.t_host.pols}
    assert (await g.drive_project(PRAW, "import_to_google_doc", DOC, 1))[2] == "class_irreversible"


async def test_drive_host_refuses_the_doc_tool(g):
    assert await g.drive_host(PRAW, "import_to_google_doc", DOC, "private") == (False, "", "not_allowed")
    assert g.t_host.calls == []


def test_host_only_source_pin():
    src = (ROOT / "core/mcp/gateway.py").read_text()
    spec_part = src[src.index("def _spec("):src.index("async def offer_service")]
    assert "drive_project" not in spec_part and "import_to_google_doc" not in spec_part
    assert re.findall(r"drive_project\(", src) == ["drive_project("]  # defined only, no caller inside the gateway
    assert all("drive_project" not in p.read_text() for p in (ROOT / "core").rglob("*.py") if p.name != "gateway.py"
               and "projects" not in p.parts), "only core/projects may call it"


async def test_search_after_joins_urls_for_project_task_only(g):
    text = json.dumps({"results": [{"url": "https://example.com/a", "title": "t"}]})
    for trig, want in (("project_task", True), ("human_message", True), ("agent_task", False)):
        ctx = NS(trigger=trig, urls=set())
        g._search_after(ctx, text)
        assert bool(ctx.urls) is want, trig


def word(data=b"PK\x03\x04 word", **kw):
    return {"file_name": "P-1 plan.docx", "source_format": "docx", "folder_id": PF, "base64_content": base64.b64encode(data).decode(),
            "base64_sha256": hashlib.sha256(data).hexdigest(), **kw}


async def test_a_word_file_goes_through_with_the_same_limits(g):
    go = lambda a, pid=1: g.drive_project(PRAW, "import_to_google_doc", a, pid)  # noqa: E731
    assert await go(word()) == (True, DOC_TEXT, None)
    sent = g.t_host.calls[0][2]
    assert {k: sent[k] for k in word()} == word() and sent["user_google_email"] == "ai@x.test"
    big = b"PK\x03\x04" + b"x" * 399996
    assert (await go(word(big)))[2] is None
    n = len(g.t_host.calls)
    for bad in (word(big + b"x"), word(b"<html>"), word(base64_sha256="0" * 64), word(base64_content="@@@"), word(source_format="html"),
                word(source_format="md"), word(folder_id=FND), word(folder_id="OTHERFOLDER001")):
        assert (await go(bad))[2] == "scope_denied"
    assert (await go(word(), 2))[2] == "scope_denied"
    for bad in (word(content="x"), word(file_path="/etc/passwd"), {k: v for k, v in word().items() if k != "base64_sha256"}, word(base64_content=5)):
        assert (await go(bad))[2] == "not_allowed"
    assert len(g.t_host.calls) == n
    assert (await g.drive_host(PRAW, "import_to_google_doc", word(), "founder"))[2] == "not_allowed"
