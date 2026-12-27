"""One world for the service tests: real database, settings, index, package files and parse child; fake network, Google,
Discord surface, Founder lookup and room scope."""
import contextlib
import hashlib
import os
import types
from datetime import datetime, timedelta, timezone

from core.db.sqlite import open_database
from core.docs import fetch as F
from core.docs import search as S
from core.docs.service import DocsService
from core.interfaces import Actor
from core.settings.service import SettingsService
from core.tools_builtin.service import ToolErr
from tests.conftest import make_db_path
from tests.docs.test_embed import Budget
from tests.docs.test_fetch import Tools
from tests.reminders.conftest import set_setting

FOUNDER = Actor("discord", "900000000000000001")
MEMBER = Actor("discord", "900000000000000002")
ROOM, PRIVATE_ROOM, HQ = 111, 222, 333
URL = "https://docs.example.com/guide.md"
CLAUDE = "claude"


def doc(*sections, title="Guide"):
    return f"# {title}\n\n" + "".join(f"## {h}\n\n{b}\n\n" for h, b in sections)


GUIDE = doc(("Alpha", "apples grow on trees " * 8), ("Beta", "bananas grow on plants " * 8),
            ("Gamma", "cherries grow on trees " * 8), ("Delta", "dates grow on palms " * 8))


class Log:
    def __init__(self):
        self.rows = []

    def write_log(self, system, message, level="INFO", **f):
        self.rows.append((message, level, f))

    def events(self, name):
        return [(level, f) for m, level, f in self.rows if m == name]


class Provider:
    def __init__(self):
        self.texts, self.fail, self.hook = [], None, None

    async def embed(self, text, *, model, dims=768, timeout_s=10.0):
        self.texts.append(text)
        if self.hook:
            await self.hook()
        if self.fail:
            raise self.fail
        return [0.5] * 768


class Policy:
    async def is_founder(self, actor):
        return actor.user_id == FOUNDER.user_id


class Library:
    def __init__(self):
        self.rooms = {ROOM: "public", PRIVATE_ROOM: "ch-222"}
        self.space = 1 << 40

    @contextlib.asynccontextmanager
    async def reserve(self, n):
        yield n

    async def room_scope(self, tctx):
        if tctx.channel_id not in self.rooms:
            raise ToolErr("dm_not_allowed")
        return self.rooms[tctx.channel_id], None, "public"

    def visible(self, scope):
        return ("public", scope)

    def free(self):
        return self.space


class Surface:
    def __init__(self):
        self.sent, self.closed, self.error = [], [], None

    async def send(self, row):
        if self.error:
            raise self.error
        self.sent.append(row)
        return True

    async def close(self, version):
        self.closed.append(version)


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.web, self.calls, self.net_hook = tmp_path, {URL: GUIDE}, [], None
        self.now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)

        async def net_fetch(url, root, **kw):
            self.calls.append((url, kw))
            if self.net_hook:
                await self.net_hook()
            body = self.web.get(url)
            if not isinstance(body, str):
                return body or {"ok": False, "error": "http_error:404"}
            with open(os.path.join(root, "dl", "body"), "wb") as f:
                f.write(body.encode())
            return {"ok": True, "final_url": url, "content_type": "text/markdown", "charset": "utf-8"}
        monkeypatch.setattr(F.net, "fetch", net_fetch)

    async def open(self):
        (self.tmp / "knowledge").mkdir(exist_ok=True)
        from core.tools_builtin import run
        run.root(self.tmp)
        path = str(self.tmp / "data" / "emp.db")
        if not os.path.exists(path):
            path = make_db_path(self.tmp)
        config = types.SimpleNamespace(database_path=path, knowledge_dir=str(self.tmp / "knowledge"),
                                       discord_guild_id=1, approval_channel_id=HQ, admin_notify_channel_id=4,
                                       owner_discord_user_id=None, gemini_paid_tier_confirmed=True)
        self.provider, self.library, self.log = Provider(), Library(), Log()
        self.ctx = types.SimpleNamespace(config=config, db=await open_database(path), log=self.log, approver_policy=Policy(),
                                         providers={"google": self.provider}, budget=Budget(), library=self.library,
                                         loopguard=types.SimpleNamespace(global_rule=None), tools_builtin=Tools())
        self.ctx.settings = SettingsService(self.ctx.db, config, self.log)
        await self.on()
        self.svc = self.service()
        await self.svc.open_index()
        return self

    def service(self):
        svc = DocsService(self.ctx)
        svc.clock = lambda: self.now
        svc.surface = Surface()

        async def no_sleep(_):
            return None
        svc.sleep = no_sleep
        return svc

    async def restart(self):
        """A new process: new service and new index handle on the same files."""
        await self.svc.index.close()
        self.svc = self.service()
        await self.svc.open_index()

    async def close(self):
        if self.svc.index is not None:
            await self.svc.index.close()
        await self.ctx.db.close()

    async def on(self, value="on"):
        await set_setting(self.ctx.db, "docs.enabled", value)

    def later(self, **kw):
        self.now += timedelta(**kw)

    async def ticks(self, n=4):
        for _ in range(n):
            await self.svc.tick()

    def room(self, channel=ROOM):
        return types.SimpleNamespace(origin="discord", guild_id=1, channel_id=channel,
                                     sink=types.SimpleNamespace(channel_id=channel))

    async def propose(self, url=URL, *, actor=FOUNDER, channel=ROOM, kind="page", **kw):
        return await self.svc.propose(self.room(channel), kind, actor=actor, url=url, **kw)

    async def proposed(self, sid):
        return await self.ctx.db.fetchrow("SELECT * FROM docs_versions WHERE source_id = ?1 AND status = 'proposed'", sid)

    async def approve(self, sid, action="approve"):
        return await self.svc.decide((await self.proposed(sid))["card_id"], action, FOUNDER)

    async def live(self, sid):
        return await self.ctx.db.fetchrow("SELECT * FROM docs_versions WHERE source_id = ?1 AND status = 'live'", sid)

    async def source(self, sid):
        return await self.ctx.db.fetchrow("SELECT * FROM docs_sources WHERE id = ?1", sid)

    async def add(self, url=URL, **kw):
        """Proposed, approved, built."""
        sid = await self.propose(url, **kw)
        assert await self.approve(sid) == "approved"
        await self.ticks()
        return sid

    async def rows(self, table, where="1"):
        db = self.ctx.db if table.startswith("docs_") else self.svc.index.db
        return await db.fetchval(f"SELECT count(*) FROM {table} WHERE {where}")

    async def found(self, words, scopes=("public",)):
        return await S.search(self.svc, scopes, [words], "praw")

    def originals(self):
        return sorted(os.listdir(self.tmp / "knowledge" / ".docs"))

    def packages(self):
        return sorted(os.listdir(self.tmp / "data" / "docs" / "pkg"))


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()
