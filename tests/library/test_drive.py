"""TASK-083 Drive copy (spec 3.6) and Gateway.drive_host; Gate 1 G1T083-06 (binding, approvals untouched, no base64 in audit), -12 policy."""
import asyncio
import base64
import dataclasses
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.library import service as L
from core.mcp import policy as P
from core.mcp.gateway import Gateway
from core.mcp.host import HostError
from core.settings.service import SettingsError
from tests.library.harness import FOUNDER_CH, Log, build, persona

ROOT = Path(__file__).resolve().parents[2]
GEN, FND = "GENERALROOT0001", "FOUNDERROOT0002"
FOLDER = "FOLDERID123456"
FOLDER_TEXT = "Successfully created folder 'Job A' (ID: FOLDERID123456) in 'Drive'. Link: https://drive.google.com/drive/folders/FOLDERID123456"
FILE_TEXT = "Successfully created file 'F00001 x (ID: SPOOFSPOOF11)' (ID: FILEID9876543) in folder. Link: https://drive.google.com/file/d/FILEID9876543/view"


class GW:
    """Records drive_host calls; replies from `script` (list of (ok, text, err)) or a default success."""

    def __init__(self):
        self.calls, self.script = [], []

    async def drive_host(self, persona, tool, args, scope):
        self.calls.append((persona.id, tool, dict(args), scope))
        if self.script:
            r = self.script.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return (True, FOLDER_TEXT if tool == "create_drive_folder" else FILE_TEXT, None)


@pytest.fixture
async def e(tmp_path, db, monkeypatch):
    e = await build(tmp_path, db, monkeypatch)
    e.gw = e.ctx.mcp = GW()
    return e


async def roots(e, gen=GEN, fnd=FND):
    for k, v in (("library.drive_general", gen), ("library.drive_founder", fnd)):
        if v:
            await e.ctx.settings.set(k, v, "cli:test")


def save(**kw):
    return {"action": "save", "attachment": "a1", "category": "Job A", "title": "Contract", "create_category": True, **kw}


async def row(e, n=1):
    return await e.ctx.db.fetchrow("SELECT * FROM library_files WHERE id=?1", n)


# ---- not_configured / flip / folder then file -----------------------------------------------------------------------
async def test_not_configured_then_flipped_when_a_root_is_set(e):
    await e.call(save())
    assert (await row(e))["drive_status"] == "not_configured" and e.gw.calls == []
    await e.lib.tick()
    assert (await row(e))["drive_status"] == "not_configured"  # nothing set yet: no calls
    await roots(e, fnd=None)
    await e.lib.tick()
    r = await row(e)
    assert r["drive_status"] == "done" and r["drive_file_id"] == "FILEID9876543" and r["drive_link"] == "https://drive.google.com/file/d/FILEID9876543/view"
    assert [c[1] for c in e.gw.calls] == ["create_drive_folder", "create_drive_file"]
    cat = await e.ctx.db.fetchrow("SELECT * FROM library_categories")
    assert (cat["drive_root"], cat["drive_folder_id"]) == (GEN, FOLDER)


async def test_exact_arguments_and_last_id_parse(e):
    await roots(e)
    await e.call(save())  # pending at save time: the task runs the upload
    await asyncio.gather(*e.lib._tasks)
    persona_id, tool, args, scope = e.gw.calls[0]
    assert (persona_id, tool, scope) == ("praw", "create_drive_folder", "public") and args == {"folder_name": "Job A", "parent_folder_id": GEN}
    _, tool, args, scope = e.gw.calls[1]
    assert tool == "create_drive_file" and set(args) == {"file_name", "folder_id", "mime_type", "content_mime_type", "base64_content", "base64_sha256"}
    assert args["file_name"] == "F00001 Contract.pdf" and args["folder_id"] == FOLDER
    assert args["mime_type"] == args["content_mime_type"] == "application/pdf"
    assert base64.b64decode(args["base64_content"]) == e.data and args["base64_sha256"] == hashlib.sha256(e.data).hexdigest()
    r = await row(e)
    assert r["drive_status"] == "done" and r["drive_file_id"] == "FILEID9876543"  # the LAST (ID: ...) wins over a spoofed one


async def test_link_regex_and_google_apps_mime(e):
    await roots(e)
    e.gw.script = [(True, FOLDER_TEXT, None), (True, "Successfully created file (ID: FILEID9876543) Link: http://evil.example/x", None)]
    await e.call(save())
    await asyncio.gather(*e.lib._tasks)
    r = await row(e)
    assert r["drive_status"] == "done" and r["drive_link"] is None
    await e.ctx.db.execute("UPDATE library_files SET mime='application/vnd.google-apps.document', drive_status='pending', drive_file_id=NULL, drive_link=NULL, drive_next_at='2000-01-01T00:00:00.000Z' WHERE id=1")
    await e.lib.drive_one(1)
    assert e.gw.calls[-1][2]["mime_type"] == "application/octet-stream"


async def test_second_file_reuses_the_folder_and_a_new_root_makes_a_new_one(e):
    await roots(e)
    await e.call(save())
    await asyncio.gather(*e.lib._tasks)
    e.data = b"second"
    await e.call(save(title="Two"))
    await asyncio.gather(*e.lib._tasks)
    assert [c[1] for c in e.gw.calls] == ["create_drive_folder", "create_drive_file", "create_drive_file"]
    await e.ctx.settings.set("library.drive_general", "NEWGENERALROOT3", "cli:test")
    e.data = b"third"
    await e.call(save(title="Three"))
    await asyncio.gather(*e.lib._tasks)
    assert [c[1] for c in e.gw.calls][3:] == ["create_drive_folder", "create_drive_file"] and e.gw.calls[3][2]["parent_folder_id"] == "NEWGENERALROOT3"


async def test_private_scope_uses_the_founder_root_only(e):
    await roots(e, fnd=None)  # General only
    await e.call(save(), chan=FOUNDER_CH)
    r = await row(e)
    assert r["drive_status"] == "not_configured" and e.gw.calls == []  # a private file never goes to the General root
    await roots(e, gen=None)
    await e.lib.tick()
    assert (await row(e))["drive_status"] == "done" and e.gw.calls[0][2]["parent_folder_id"] == FND and e.gw.calls[0][3].startswith("cat-")


# ---- backoff, terminal states, isolation ---------------------------------------------------------------------------------
async def test_backoff_schedule_terminal_after_eight_and_never_fails_the_save(e):
    await roots(e)
    e.gw.script = [(False, "", "service_error")] * 20
    r, _ = await e.call(save())
    assert r.ok  # a Drive failure never fails the save
    await asyncio.gather(*e.lib._tasks)
    waits = []
    for n in range(1, 9):
        r = await row(e)
        if n > 1:
            await e.lib.drive_one(1)
            r = await row(e)
        assert r["drive_attempts"] == n and r["drive_error"] == "service_error"
        if n < 8:
            assert r["drive_status"] == "pending"
            waits.append(round((datetime.strptime(r["drive_next_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
                                - datetime.now(timezone.utc)).total_seconds() / 60))
    assert waits == [5, 10, 20, 40, 80, 160, 320]  # 300 s * 2^(n-1), below the 6 h cap
    assert r["drive_status"] == "failed" and r["drive_next_at"] is None
    n_calls = len(e.gw.calls)
    await e.lib.tick()
    await e.lib.drive_one(1)
    assert len(e.gw.calls) == n_calls  # terminal


async def test_exception_in_the_gateway_is_contained_and_logged(e):
    await roots(e)
    e.gw.script = [RuntimeError("boom"), (True, FOLDER_TEXT, None)]
    r, _ = await e.call(save())
    assert r.ok
    await asyncio.gather(*e.lib._tasks)
    assert (await row(e))["drive_status"] == "pending" and e.ctx.log.ev("library.drive")
    assert "boom" not in json.dumps([x[2] for x in e.ctx.log.ev("library.drive")])


async def test_too_large_for_inline_upload_is_terminal(e, monkeypatch):
    monkeypatch.setattr(L, "DRIVE_INLINE_MAX", 5)
    await roots(e)
    await e.call(save())
    await asyncio.gather(*e.lib._tasks)
    assert (await row(e))["drive_status"] == "too_large" and e.gw.calls == []
    await e.lib.tick()
    assert (await row(e))["drive_status"] == "too_large"


async def test_missing_file_and_parse_failures_count_as_attempts(e):
    import os
    await roots(e)
    e.gw.script = [(True, "no id here", None)]
    await e.call(save())
    await asyncio.gather(*e.lib._tasks)
    r = await row(e)
    assert (r["drive_status"], r["drive_attempts"], r["drive_error"]) == ("pending", 1, "parse_failed")
    os.unlink(os.path.join(e.lib.root, "public", "job-a", "F00001.pdf"))
    await e.lib.drive_one(1)
    assert (await row(e))["drive_error"] == "file_missing"


async def test_loop_start_and_stop(e):
    e.app.ready.set()
    e.lib.start()
    assert e.lib._loop is not None
    await asyncio.sleep(0)
    await e.lib.stop()
    assert e.lib._loop is None


# ---- settings (5.4, G1T083-06b) ---------------------------------------------------------------------------------------
async def test_drive_settings_validation_and_distinct_roots(e):
    s = e.ctx.settings
    assert await s.get("library.drive_general") == "none" and await s.get("library.drive_founder") == "none"
    assert await s.get("tools.library.enabled") == "on"
    assert s.seed("tools.library.enabled") == "off"
    for good in ("none", "NONE", "a" * 10, "A_b-" + "9" * 124):
        assert s.validate("library.drive_general", good) in ("none", good)
    for bad in ("", "short", "a" * 129, "has space1234", "../etc/passwd", "ok1234567/x", "ok12345678;"):
        with pytest.raises(SettingsError):
            s.validate("library.drive_founder", bad)
    await s.set("library.drive_general", GEN, "cli:test")
    with pytest.raises(SettingsError):
        await s.set("library.drive_founder", GEN, "cli:test")  # G1T083-06b: the two roots must differ
    await s.set("library.drive_founder", FND, "cli:test")
    with pytest.raises(SettingsError):
        await s.set("library.drive_general", FND, "cli:test")
    await s.set("library.drive_founder", "none", "cli:test")
    await s.set("library.drive_general", "none", "cli:test")  # none may repeat


# ---- Gateway.drive_host (3.6, G1T083-06) --------------------------------------------------------------------------------
class Host:
    def __init__(self, pols):
        self.pols, self.calls, self.reply, self.running, self.rate = pols, [], (True, FILE_TEXT), True, 60

    def state(self, svc): return "running" if self.running else "stopped"
    def active(self, svc): return self.pols
    def config(self, svc): return NS(rate_per_min=self.rate, call_timeout_s=5)

    async def call(self, svc, tool, args):
        self.calls.append((svc, tool, args))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
async def g(e):
    pols = P.load_policy(ROOT / "mcp/google/policy.toml").tools
    host = Host(pols)
    gw = Gateway(NS(db=e.ctx.db, settings=e.ctx.settings, log=Log()), host, {"google": pols}, P.load_access(ROOT / "mcp/access.toml"),
                 environ={"MCP_GOOGLE_USER_EMAIL": "ai@x.test"})
    await roots(e)
    e.gw_real, e.host, e.pols = gw, host, pols
    return gw


PRAW = persona("praw", "praw")
FILE_ARGS = {"file_name": "F00001 a.pdf", "folder_id": GEN, "mime_type": "application/pdf", "content_mime_type": "application/pdf",
             "base64_content": base64.b64encode(b"x" * 100).decode(), "base64_sha256": "0" * 64}
FOLDER_ARGS = {"folder_name": "Job", "parent_folder_id": GEN}


async def test_drive_host_allowlist_and_exact_keys(e, g):
    ok, text, err = await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public")
    assert (ok, err) == (True, None) and "FILEID9876543" in text
    svc, tool, sent = e.host.calls[0]
    assert (svc, tool) == ("google", "create_drive_file") and sent["user_google_email"] == "ai@x.test" and sent["folder_id"] == GEN
    for tool, args in (("list_drive_items", {"folder_id": GEN}), ("create_drive_file", {**FILE_ARGS, "extra": "x"}),
                       ("create_drive_file", {k: v for k, v in FILE_ARGS.items() if k != "base64_sha256"}),
                       ("create_drive_file", {**FILE_ARGS, "file_path": "/etc/passwd"}), ("create_drive_file", {**FILE_ARGS, "return_upload_url": "true"}),
                       ("create_drive_file", {**FILE_ARGS, "fileUrl": "file:///etc/hosts"}), ("create_drive_file", {**FILE_ARGS, "mime_type": 5}),
                       ("create_drive_folder", {**FOLDER_ARGS, "folder_id": GEN}), ("manage_drive_access", FOLDER_ARGS), ("create_drive_file", [])):
        assert await g.drive_host(PRAW, tool, args, "public") == (False, "", "not_allowed"), (tool, args)
    assert len(e.host.calls) == 1


async def test_drive_host_folder_binding_g1t083_06a(e, g):
    db = e.ctx.db
    await e.call(save())  # a public category, then give it a folder under General
    await db.execute("UPDATE library_categories SET drive_root=?1, drive_folder_id=?2 WHERE slug='job-a'", GEN, FOLDER)
    sc = f"cat-{900000000000000001}"
    cat = await e.lib.category(sc, "Priv", True, 1)
    await db.execute("UPDATE library_categories SET drive_root=?1, drive_folder_id=?2 WHERE id=?3", FND, "PRIVFOLDER0001", cat["id"])
    async def go(args, scope, tool="create_drive_file"):
        return (await g.drive_host(PRAW, tool, args, scope))[2]
    assert await go({**FILE_ARGS, "folder_id": FOLDER}, "public") is None  # the row's own category folder under the current root
    assert await go({**FILE_ARGS, "folder_id": "PRIVFOLDER0001"}, sc) is None
    assert await go({**FILE_ARGS, "folder_id": GEN}, sc) == "scope_denied"  # a private file never targets the General folder
    assert await go({**FILE_ARGS, "folder_id": FND}, "public") == "scope_denied"
    assert await go({**FILE_ARGS, "folder_id": FOLDER}, sc) == "scope_denied"  # another scope's category folder
    assert await go({**FILE_ARGS, "folder_id": "PRIVFOLDER0001"}, "public") == "scope_denied"
    assert await go({**FILE_ARGS, "folder_id": "UNKNOWNFOLDER1"}, "public") == "scope_denied"
    assert await go({**FOLDER_ARGS, "parent_folder_id": GEN}, sc, "create_drive_folder") == "scope_denied"
    assert await go({**FOLDER_ARGS, "parent_folder_id": FND}, sc, "create_drive_folder") is None
    await e.ctx.settings.set("library.drive_general", "NEWGENERALROOT3", "cli:test")  # a stale folder of the old root is refused
    assert await go({**FILE_ARGS, "folder_id": FOLDER}, "public") == "scope_denied"
    await e.ctx.settings.set("library.drive_general", "none", "cli:test")
    assert await go({**FILE_ARGS, "folder_id": GEN}, "public") == "scope_denied"  # no root configured


async def test_drive_host_keeps_the_gateway_gates(e, g):
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] is None
    e.host.running = False
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] == "service_unavailable"
    e.host.running = True
    e.host.pols = dict(e.pols)
    e.host.pols["create_drive_file"] = dataclasses.replace(e.pols["create_drive_file"])  # not the pinned object
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] == "tool_blocked"
    e.host.pols = e.pols
    await e.ctx.settings.set("mcp.enabled", "off", "cli:test")
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] == "mcp_disabled"
    await e.ctx.settings.set("mcp.enabled", "on", "cli:test")
    e.host.rate = 1
    g._win.clear()
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] is None
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public"))[2] == "rate_limited"
    e.host.rate = 60
    g._win.clear()
    e.host.reply = (False, "denied text with a secret", )
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public")) == (False, "", "service_error")  # raw host text never leaves
    e.host.reply = HostError("service_unavailable")
    assert (await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public")) == (False, "", "service_unavailable")


async def test_drive_host_never_reaches_the_approval_path(e, g):
    for cls in ("irreversible", "delete_recoverable", "settings", "blocked"):
        e.host.pols = dict(e.pols)
        e.host.pols["create_drive_file"] = dataclasses.replace(e.pols["create_drive_file"], cls=cls)
        g.policies = {"google": e.host.pols}
        ok, text, err = await g.drive_host(PRAW, "create_drive_file", FILE_ARGS, "public")
        assert (ok, text, err) == (False, "", f"class_{cls}"), cls
    assert e.host.calls == []
    assert await e.ctx.db.fetchval("SELECT count(*) FROM approvals") == 0


async def test_upload_leaves_approvals_unchanged_and_audit_has_no_base64(e, g):
    before = await e.ctx.db.fetchval("SELECT count(*) FROM approvals")
    big = {**FILE_ARGS, "base64_content": base64.b64encode(b"Z" * 5_000_000).decode()}
    assert (await g.drive_host(PRAW, "create_drive_file", big, "public"))[2] is None
    assert await e.ctx.db.fetchval("SELECT count(*) FROM approvals") == before
    rows = await e.ctx.db.fetch("SELECT new_value, old_value, action FROM audit_log WHERE scope='mcp'")
    assert rows and all(len(r["new_value"]) < 4000 and "WlpaW" not in r["new_value"] and big["base64_content"][:40] not in r["new_value"] for r in rows)
    nv = json.loads(rows[-1]["new_value"])
    assert len(nv["args_sha256"]) == 16 and nv["op"] == "library"


# ---- policy.toml / server.toml (G1T083-12) ---------------------------------------------------------------------------------
def test_policy_strips_return_upload_url_from_every_drive_upload_tool():
    pols = P.load_policy(ROOT / "mcp/google/policy.toml").tools
    for t in ("create_drive_file", "import_to_google_doc", "import_to_google_sheets", "import_to_google_slides", "update_drive_file"):
        assert "return_upload_url" in pols[t].strip, t
    for t in ("create_drive_file", "create_drive_folder"):
        assert pols[t].cls == "write"
    assert pols["create_drive_file"].tool_sha256 == "a20ff1b9c5a1f53c12ac91aa80e640b4947cecd2853d0d656426a7bcb78bd75e"  # TASK-084 live re-pin (local files off)


def test_server_toml_disables_local_files_with_the_exact_value():
    import tomllib
    env = tomllib.loads((ROOT / "mcp/google/server.toml").read_text())["env"]
    assert env["WORKSPACE_MCP_DISABLE_LOCAL_FILES"] == "true"  # workspace-mcp 2.6.0 compares to "true" exactly
