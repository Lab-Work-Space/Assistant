"""TASK-083 test harness: real SQLite, real SettingsService, real BuiltinTools + LibraryService, fake Discord, fake fetch.
The tool is called through the real Registry (schema validation, wrapper, taint), like the wave-4 tests."""
import asyncio
import os
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from core.agent_tools.registry import Registry
from core.interfaces import Actor, AttachmentRef, Persona, ToolCall, ToolContext
from core.library.service import LibraryService
from core.settings.service import SettingsService
from core.tools_builtin import loader, service
from core.tools_builtin.service import BuiltinTools
from tests.tools_builtin._toolkit import child

GID, HUMAN, OTHER = 5000000000000000001, 12345678901234567, 22222222222222222
PUBLIC_CH, FOUNDER_CH, FOUNDER2_CH, CAT_ID = 1100000000000000001, 1100000000000000002, 1100000000000000003, 900000000000000001
CDN = "https://cdn.discordapp.com/attachments/1/2/f.bin"


class Log:
    def __init__(self):
        self.recs = []

    def write_log(self, system, event, level="INFO", **f):
        self.recs.append((event, level, f))

    def ev(self, n):
        return [r for r in self.recs if r[0] == n]


class Appr:
    ok = True

    async def is_approver(self, a):
        return self.ok


def persona(pid="praw", dept="assistant"):
    return Persona(pid, pid, (), "r", dept, "g/x", "g/y", "low", (), (), 0, None, (), "b", "p")


class Sink:
    def __init__(self, channel_id):
        self.channel_id, self.files, self.err = channel_id, [], None

    async def send_file(self, name, data, content=""):
        if self.err:
            raise self.err
        self.files.append((name, data))
        return 777

    async def start(self): pass
    async def write(self, d): pass
    async def finish(self): return []


class Perm:
    def __init__(self, view): self.view_channel = view


class Role:
    pass


class Guild:
    def __init__(self, role=True):
        self.id, self.default_role, self.filesize_limit = GID, Role() if role else None, 10 << 20


class Chan:
    """kind: 'public' | 'private'. Private rooms hide from default_role; a category (hidden) is optional."""

    def __init__(self, cid, guild, public=True, category=None, synced=True, parent=None, ctype="text"):
        self.id, self.guild, self.public, self.category, self.permissions_synced = cid, guild, public, category, synced
        self.parent, self.type, self.msgs = parent, ctype, {}

    def permissions_for(self, role):
        return Perm(self.public)

    async def fetch_message(self, mid):
        return self.msgs[mid]

    async def history(self, limit=20):
        for m in sorted(self.msgs.values(), key=lambda m: -m.id)[:limit]:
            yield m


class Cat:
    def __init__(self, cid, public=False):
        self.id, self.public = cid, public

    def permissions_for(self, role):
        return Perm(self.public)


def msg(mid, atts, author=OTHER, when=None):
    return NS(id=mid, attachments=atts, author=NS(id=author), created_at=when or datetime(2026, 12, 3, 3, 0, tzinfo=timezone.utc))


def att(name="a.pdf", size=10, url=CDN, ct="application/pdf"):
    return NS(filename=name, size=size, url=url, content_type=ct)


class Env:
    pass


async def build(tmp_path, db, monkeypatch, *, approver=True, on=True):
    """-> Env with .b (BuiltinTools), .lib, .ctx, .app, .guild, .chans, .fetches, .tctx(**kw), .call(args, **kw)."""
    e = Env()
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = NS(database_path=str(tmp_path / "data" / "emp.db"), discord_guild_id=GID, intake_persona="praw", app_timezone="Asia/Bangkok",
             approval_channel_id=2, admin_notify_channel_id=3, settings_channel_id=4)
    log = Log()
    e.guild = Guild()
    cat = Cat(CAT_ID)
    e.chans = {PUBLIC_CH: Chan(PUBLIC_CH, e.guild, True), FOUNDER_CH: Chan(FOUNDER_CH, e.guild, False, cat),
               FOUNDER2_CH: Chan(FOUNDER2_CH, e.guild, False, cat)}
    e.ctx = NS(config=cfg, log=log, db=db, approver_policy=Appr(), personas=NS(get=lambda i: persona(i)), mcp=None, library=None,
               tools_builtin=None)
    e.ctx.approver_policy.ok = approver
    e.ctx.settings = SettingsService(db, cfg, log)
    if on:
        await e.ctx.settings.set("tools.library.enabled", "on", "cli:test")
    monkeypatch.setattr(service, "get_backend", lambda: object())
    e.b = BuiltinTools(e.ctx)
    e.ctx.tools_builtin = e.b
    e.app = NS(intake=NS(get_channel=lambda cid: e.chans.get(cid), fetch_channel=None), gate=NS(channel_ok=lambda ch: True), bots={},
               ready=asyncio.Event())
    e.lib = e.ctx.library = LibraryService(e.ctx)
    e.lib.app = e.app
    e.fetches, e.data, e.ctype = [], b"%PDF-1.4 hello", "application/pdf"
    real_fetch = e.b.fetch

    async def fake_fetch(tctx, rd, source, *, max_bytes, accept="*/*"):
        if source[0] == "library":
            return await real_fetch(tctx, rd, source, max_bytes=max_bytes, accept=accept)
        e.fetches.append((source, max_bytes))
        if source[0] == "attachment":
            ref = next(a for a in tctx.attachments if a.id == source[1])
            if ref.size > max_bytes:
                raise service.ToolErr("too_large")
        data = e.data
        with open(os.path.join(rd.dl, "body"), "wb") as fh:
            fh.write(data)
        return {"ok": True, "content_type": e.ctype, "bytes": len(data), "final_url": "https://x.example/files/Report%20Q1.pdf"}

    async def fake_parse(rd, tool_dir, kind, inp, extra=None, read=None, timeout=30, cpu_s=25, **kw):
        return child(tool_dir, kind, extra)
    e.b.fetch, e.b.parse = fake_fetch, fake_parse
    e.reg = Registry(log)
    e.spec = e.b._specs["file_library"]
    e.reg.register(e.spec)

    def tctx(chan=PUBLIC_CH, **kw):
        d = dict(agent=persona(), run_id="a" * 32, guild_id=GID, channel_id=chan, thread_id=None, trigger="human_message",
                 human_user_id=HUMAN, sink=Sink(chan), origin="discord", human_actor=Actor("discord", str(HUMAN)),
                 attachments=(AttachmentRef("a1", "Contract.pdf", "application/pdf", len(e.data), CDN),), urls=set())
        d.update(kw)
        t = ToolContext(**d)
        t.human_text = kw.get("human_text_", "please save this")
        return t
    e.tctx = tctx

    async def call(args, t=None, **kw):
        t = t or tctx(**kw)
        return await e.reg.invoke(t, ToolCall("1", "file_library", args), [e.spec]), t
    e.call = call
    return e


def make_docx(body_xml: str, extra: dict | None = None, headers: dict | None = None) -> bytes:
    """A minimal valid .docx with the given w:body xml. extra: {member name: bytes|str} added or overriding."""
    import io
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    parts = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                               '<Default Extension="xml" ContentType="application/xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<?xml version="1.0"?><w:document {ns}><w:body>{body_xml}</w:body></w:document>',
        **{k: f'<?xml version="1.0"?><w:hdr {ns}>{v}</w:hdr>' for k, v in (headers or {}).items()},
        **(extra or {}),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in parts.items():
            z.writestr(k, v)
    return buf.getvalue()


def para(*runs: str) -> str:
    return "<w:p>" + "".join(f"<w:r><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"
