"""The service that owns the document library (TASK-100 spec 10-12; G1T100-01, 04, 05, 07, 08, 11, 12): propose, approve,
refuse, remove, refresh, and the runner that builds the index.

The runner task is the only writer of the index file. Everything else changes the main database and files, then wakes it, so
no lock is held across a call to the embedding service. After each await a build asks again whether its version is still
wanted (`_wanted`)."""
import asyncio
import contextlib
import os
import secrets
import sqlite3
import types
import uuid
from datetime import datetime, timedelta, timezone
from itertools import batched

from core.approvals.service import is_owner
from core.db.sqlite import DbError, utc_text
from core.docs import embed, search, split
from core.docs.fetch import SOURCES, DocsFiles, check_address
from core.docs.index import ADD_BATCH, Index, is_damage
from core.docs.split import clean, split_page
from core.docs.work import READERS, WORK_SWITCH
from core.library.service import FREE_FLOOR, clean_name
from core.projects.render import esc_card
from core.tools_builtin.service import ToolErr

SWITCH = "docs.enabled"
TOOL_NAMES = ("docs_search", "docs_contents", "docs_read", "docs_propose")
COLLECTIONS = ("owasp", "claude")
PARTS_CAP = split.PARTS_CAP
OPEN_CARDS, DAILY_PROPOSALS, DAILY_REQUESTS = 20, 5, 10
TICK_S, OPEN_RETRY_S, EMBED_WAIT_S, AUTH_WAIT_S = 30, 600, 600, 6 * 3600
GROUPS_PER_TICK = 25  # about 100 parts, then posts and the weekly check get their turn
ORPHAN_AFTER = timedelta(seconds=30)  # a search that started before a swap still finds its text
WORD_WAITS_S = (60, 300, 1800, 3600, 3600)
POST_WAITS_S = (60, 300, 3600)
DAY, WEEK, POST_KEEP = timedelta(days=1), timedelta(days=7), timedelta(days=14)

ROOM_LIVE = "D{id} {title} พร้อมค้นหาแล้ว"
ROOM_REFUSED = "Founder ไม่อนุมัติเอกสาร {title}"
HQ_FAILS = ("D{id} {title}: could not be checked 3 times ({token}). The copy of {date} stays in use. / "
            "ตรวจเอกสารไม่สำเร็จ 3 ครั้ง ยังใช้สำเนาวันที่ {date}")
HQ_INDEX = "D{id} {title}: indexing failed ({token}). Use /docs refresh. / ทำดัชนีไม่สำเร็จ ใช้ /docs refresh"
HQ_EMBED = ("D{id} {title}: vectors stopped ({token}); words still work. Use /docs refresh. / "
            "หยุดทำเวกเตอร์ แต่ยังค้นด้วยคำได้ ใช้ /docs refresh")

_VERSION = ("SELECT v.*, s.kind, s.title, s.address, s.host, s.licence, s.scope, s.vectors, s.orig_bytes, s.proposed_by,"
            " s.agent_id, s.room_id, s.checked_at FROM docs_versions v JOIN docs_sources s ON s.id = v.source_id")


def _shown(title: str) -> str:
    """A title as a notice says it: it is stored as finished text, so mentions and links are escaped here (spec 18)."""
    return esc_card(title, 200)


def _hq_title(v: dict) -> str:
    """G2T100-04: everybody in the approval channel reads it, and a title can be the first line of a private document."""
    return _shown(v["title"]) if v["scope"] == "public" else "private document"


def _same_title(title: str) -> str:
    return "".join(title.split()).casefold()


RESERVED_TITLES = {_same_title(SOURCES[k].title) for k in COLLECTIONS}


def _change(old: list, new: list) -> int:
    """Percent of characters not kept, rounded up (spec 6). Items are (hash, characters); each old part counts once."""
    left: dict = {}
    for h, n in old:
        left.setdefault(h, []).append(n)
    common = sum(n for h, n in new if left.get(h) and left[h].pop() is not None)
    size = max(sum(n for _, n in old), sum(n for _, n in new), 1)
    return 100 - 100 * common // size


class DocsService:
    def __init__(self, ctx, files: DocsFiles | None = None):
        self.ctx = ctx
        data = os.path.dirname(os.path.realpath(str(ctx.config.database_path)))
        self.path = os.path.join(data, "docs", "index.db")
        self.files = files or DocsFiles(data, ctx.config.knowledge_dir, ctx.tools_builtin, ctx.library)
        self.index: Index | None = None  # search.py reads this, `cache` and `on_damage`
        self.cache = search.VectorCache()
        self.surface = None              # core.discord.docs_cards.DocsSurface
        self.event = asyncio.Event()
        self.clock = lambda: datetime.now(timezone.utc)
        self.sleep = asyncio.sleep
        self._stopped = False
        self._task = None
        self._damaged = False
        self._retry_at = None
        self._orphans: dict[int, datetime] = {}
        self._full: set[int] = set()     # versions that have all their vectors
        self._cpu = asyncio.Lock()       # G1T100-07: one split at a time
        self._checking = asyncio.Lock()  # a weekly check and /docs refresh never fetch one source twice at once

    # ---- small helpers ----------------------------------------------------------------------------------------
    def _log(self, event: str, level: str = "INFO", **f) -> None:
        with contextlib.suppress(Exception):
            self.ctx.log.write_log("docs", event, level, **f)

    def _now(self, later: timedelta = timedelta()) -> str:
        return utc_text(self.clock() + later)

    def wake(self) -> None:
        self.event.set()

    async def enabled(self) -> bool:
        return await self.ctx.settings.get(SWITCH) == "on"

    async def private_live(self, tctx) -> bool:
        """G2T100-14: can a card or file that a bot posted here come from a private document? A DM can get one from
        any room (`respond` to the asker), an approval channel from the room that asked (G2T100-17). Also while the
        switch is off, and while a copy is failed or being indexed: the old cards stay."""
        db = self.ctx.db
        # checked_at: set when a source first goes live. A mere proposal, which any member can make, limits nobody
        private = {r["scope"] for r in await db.fetch("SELECT scope FROM docs_sources WHERE scope != 'public'"
                                                      " AND checked_at IS NOT NULL")}
        if not private or tctx.guild_id is None:
            return bool(private)
        if await search.meeting_thread(db, tctx):  # a mark there would refuse project_step and brainstorm_end
            return False
        try:
            scope = (await self.ctx.library.room_scope(tctx))[0]
        except Exception:  # not scopes_for: there an unknown room reads less, here it must be marked (G2T100-18)
            return True
        return scope in private or bool(await db.fetchval("SELECT 1 FROM approvals WHERE channel_id = ?1", tctx.channel_id))

    async def initial(self, persona, text: str) -> list[str]:
        """Tool names the engine adds to a run (spec 9)."""
        try:
            return list(TOOL_NAMES) if await self.enabled() else []
        except Exception:
            return []

    async def work_enabled(self) -> bool:
        return await self.enabled() and await self.ctx.settings.get(WORK_SWITCH) == "on"

    async def readers(self, persona) -> tuple[str, ...]:
        """TASK-101: the names a project round, a review or a meeting turn adds to its fixed list. Never docs_propose."""
        try:
            return tuple(n for n in READERS if n not in getattr(persona, "deny", ())) if await self.work_enabled() else ()
        except Exception:
            return ()

    async def _founder(self, actor) -> bool:
        return await is_owner(self.ctx.config, self.ctx.approver_policy, actor)

    async def _need_founder(self, actor) -> None:
        if not await self._founder(actor):
            self._log("docs.refused", "WARNING", by=getattr(actor, "ref", "unknown"), error="not_allowed")
            raise ToolErr("not_allowed")

    async def _audit(self, db, action: str, ref: str, by: str, new: str | None = None) -> None:
        await db.execute("INSERT INTO audit_log (scope, ref, action, new_value, actor, at) VALUES ('tool', ?1, ?2, ?3, ?4, ?5)",
                         ref, action, new, by, self._now())

    async def _post(self, db, event: str, place: str, channel_id: int, text: str | None = None,
                    version_id: int | None = None, scope: str = "public") -> None:
        nonce = secrets.token_hex(12)
        await db.execute("INSERT INTO docs_posts (key, version_id, place, channel_id, text, nonce, created_at)"
                         " VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)", f"{event}.{nonce[:10]}:{scope}", version_id, place,
                         channel_id, text and text[:1800], nonce, self._now())

    async def _hq(self, db, event: str, text: str) -> None:
        await self._post(db, event, "hq", self.ctx.config.approval_channel_id, text)

    async def version(self, *, id: int | None = None, card_id: str | None = None) -> dict | None:
        """A version joined with its source, by version id or card id."""
        return await self.ctx.db.fetchrow(_VERSION + " WHERE v.id = ?1 OR v.card_id = ?2", id, card_id)

    # ---- disk and CPU work, off the event loop ----------------------------------------------------------------
    async def _parts(self, page, limit: int | None = None) -> list[dict]:
        def work():
            return [p._asdict() | {"url": page.url, "ord": i}
                    for i, p in enumerate(split_page(page.key, page.title, page.text, limit))]
        async with self._cpu:
            return await asyncio.to_thread(work)

    async def _measure(self, pages) -> tuple[list, int]:
        """-> ([(hash, characters) per part], estimated tokens). The parts themselves are not kept."""
        sizes, tokens, left = [], 0, split.BUILT_CAP
        for page in pages:
            got = await self._parts(page, left)
            left -= sum(len(p["title"]) + len(p["head"]) + len(p["body"]) for p in got)
            if len(sizes) + len(got) > PARTS_CAP:
                raise ToolErr("too_many_parts")
            sizes += [(p["hash"], len(p["body"])) for p in got]
            tokens += sum(embed.est_tokens(embed.doc_text(p["title"], p["head"], p["body"])) for p in got)
        if not sizes:
            raise ToolErr("no_text")
        return sizes, tokens

    async def pages(self, v: dict) -> list:
        """The stored pages of a version, only while they still have its hash (else ToolErr package_changed)."""
        return await asyncio.to_thread(self.files.read_package, v["id"], v["sha256"], v["kind"], v["address"])

    async def read_text(self, v: dict) -> str:
        """What the Founder's Read button shows (G1T100-02): the text as indexed; on a held copy only the new parts."""
        pages = await self.pages(v)
        live = await self.ctx.db.fetchval("SELECT id FROM docs_versions WHERE source_id = ?1 AND status = 'live' AND id != ?2",
                                          v["source_id"], v["id"])
        if live is None or self.index is None:
            return await asyncio.to_thread(lambda: "\n\n".join(f"# {p.title}\n{clean(p.text)}" for p in pages))
        old = {r["hash"] for r in await self.index.db.fetch("SELECT hash FROM parts WHERE ver = ?1", live)}
        out = []
        for page in pages:
            out += [f"## {p['head']}\n{p['body']}" for p in await self._parts(page) if p["hash"] not in old]
        return "\n\n".join(out)

    # ---- propose ----------------------------------------------------------------------------------------------
    async def propose(self, tctx, kind: str, *, actor, agent_id: str | None = None, url: str | None = None,
                      attachment=None, library_id: str | None = None, title: str | None = None) -> int:
        """Fetch, parse, count and store one document, and queue its card. -> source id. ToolErr(token) when refused.
        `actor` is the human who asked (limits and audit); `agent_id` only when a persona proposes."""
        try:
            return await self._propose(tctx, kind, actor, agent_id, url, attachment, library_id, title)
        except ToolErr as e:
            self._log("docs.fetch_failed", "WARNING", id=kind, error=e.token)
            raise

    async def _propose(self, tctx, kind, actor, agent_id, url, attachment, library_id, title) -> int:
        founder = await self._founder(actor)
        if not await self.enabled() and not (founder and agent_id is None):
            raise ToolErr("docs_disabled")
        if kind not in SOURCES:
            raise ToolErr("invalid_source")
        fixed = kind in COLLECTIONS
        # G1T100-04: no fallback here, and before anything is fetched
        scope = "public" if fixed else (await self.ctx.library.room_scope(tctx))[0]
        title = None if fixed or not title else clean_name(title, "") or None
        if title and _same_title(title) in RESERVED_TITLES:
            raise ToolErr("invalid_source")
        if url is not None and not fixed:
            url = check_address(url)
        async with self.ctx.db.transaction() as tx:
            await self._limits(tx, actor, founder)
            if not founder and await self._today(tx, actor, "request", "docs") >= DAILY_REQUESTS:
                raise ToolErr("daily_limit")
            if (fixed and await tx.fetchval("SELECT 1 FROM docs_sources WHERE kind = ?1", kind)) or \
                    (url and await tx.fetchval("SELECT 1 FROM docs_sources WHERE scope = ?1 AND address = ?2", scope, url)):
                raise ToolErr("already_in_library")
            await self._audit(tx, "request", "docs", actor.ref)  # G1T100-11: a failed fetch counts too
        got = await self.files.fetch(kind, url=None if fixed else url, attachment=attachment,
                                     saved=None if library_id is None else (tctx, library_id))
        try:
            sizes, tokens = await self._measure(await asyncio.to_thread(self.files.read_held, got, kind))
            title = got.title if fixed else title or got.title
            if not fixed and _same_title(title) in RESERVED_TITLES:
                raise ToolErr("invalid_source")
            sid, vid = await self._store(tctx, kind, actor, agent_id, founder, scope, title, got, len(sizes), tokens)
            try:
                self.files.keep(got, vid, sid)
            except BaseException:
                await self.ctx.db.execute("DELETE FROM docs_sources WHERE id = ?1", sid)
                raise
        except BaseException:
            self.files.discard(got)
            raise
        self._log("docs.proposed", "NOTICE", id=sid, version=vid, parts=len(sizes), status="proposed", by=actor.ref)
        self.wake()
        return sid

    async def _today(self, db, actor, action: str, ref: str) -> int:
        return await db.fetchval("SELECT count(*) FROM audit_log WHERE actor = ?1 AND action = ?2 AND at > ?3"
                                 " AND scope = 'tool' AND ref GLOB ?4", actor.ref, action, self._now(-DAY), ref)

    async def _limits(self, db, actor, founder: bool) -> None:
        if await db.fetchval("SELECT count(*) FROM docs_versions WHERE status = 'proposed'") >= OPEN_CARDS:
            raise ToolErr("too_many_open")
        if not founder and await self._today(db, actor, "propose", "D[0-9]*") >= DAILY_PROPOSALS:
            raise ToolErr("daily_limit")

    async def _room_for(self, db, parts: int, but: int | None = None, open_too: bool = True) -> None:
        """The part limit. A new proposal counts every version; an approval or a refresh does not count the cards nobody
        decided (G2T100-03). `but`: a version that is not counted, because `parts` stands for it."""
        have = await db.fetchval("SELECT coalesce(sum(parts), 0) FROM docs_versions WHERE status != 'refused'"
                                 " AND id IS NOT ?1 AND (?2 OR status != 'proposed')", but, int(open_too))
        if have + parts > PARTS_CAP:
            raise ToolErr("too_many_parts")

    async def _new_version(self, db, sid: int, got, parts: int, tokens: int, **more) -> int:
        cols = {"source_id": sid, "card_id": str(uuid.uuid4()), "sha256": got.sha256, "pages": got.pages, "parts": parts,
                "bytes": got.text_bytes, "est_tokens": tokens, "fetched_at": self._now(), **more}
        marks = ", ".join(f"?{i}" for i in range(1, len(cols) + 1))
        return await db.fetchval(f"INSERT INTO docs_versions ({', '.join(cols)}) VALUES ({marks}) RETURNING id", *cols.values())

    async def _card(self, db, vid: int) -> None:
        await self._post(db, "card", "card", self.ctx.config.approval_channel_id, version_id=vid)

    async def _store(self, tctx, kind, actor, agent_id, founder, scope, title, got, parts, tokens) -> tuple[int, int]:
        try:
            async with self.ctx.db.transaction() as tx:
                await self._limits(tx, actor, founder)  # again: another proposal may have run during the fetch
                await self._room_for(tx, parts)
                if kind in COLLECTIONS and await tx.fetchval("SELECT 1 FROM docs_sources WHERE kind = ?1", kind):
                    raise ToolErr("already_in_library")
                sid = await tx.fetchval(
                    "INSERT INTO docs_sources (kind, address, host, title, licence, scope, orig_sha256, orig_bytes,"
                    " proposed_by, agent_id, room_id, created_at) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12) RETURNING id",
                    kind, got.address, got.host, title, got.licence, scope, got.orig_sha256, got.orig_bytes, actor.ref,
                    agent_id, tctx.channel_id, self._now())
                vid = await self._new_version(tx, sid, got, parts, tokens)
                await self._card(tx, vid)
                await self._audit(tx, "propose", f"D{sid}", actor.ref)
        except sqlite3.IntegrityError as e:
            if "UNIQUE" not in str(e):
                raise
            raise ToolErr("already_in_library") from None
        return sid, vid

    # ---- decide, remove, refresh ------------------------------------------------------------------------------
    async def decide(self, card_id: str, action: str, actor) -> str:
        """A click on a card: action approve | vectors | refuse. -> approved | refused | old | changed.
        ToolErr: not_allowed (not a Founder), too_many_parts."""
        await self._need_founder(actor)
        v = await self.version(card_id=card_id)
        if v is None or v["status"] != "proposed" or action not in ("approve", "vectors", "refuse"):
            return "old"
        if action == "refuse":
            return await self._refuse(v, actor)
        try:
            await self.pages(v)  # the approval belongs to this hash
        except ToolErr as e:
            self._log("docs.refused", "WARNING", id=v["source_id"], version=v["id"], error=e.token)
            return "changed"
        off = int(not await self.enabled())
        async with self.ctx.db.transaction() as tx:
            await self._room_for(tx, v["parts"], v["id"], open_too=False)
            held = await tx.fetchval("SELECT 1 FROM docs_versions WHERE source_id = ?1 AND status = 'live'", v["source_id"])
            done = await tx.execute("UPDATE docs_versions SET status = 'indexing', decided_by = ?2, decided_at = ?3,"
                                    " run_off = ?4 WHERE card_id = ?1 AND status = 'proposed'", card_id, actor.ref,
                                    self._now(), off)
            if not done:
                return "old"
            if not held:  # a held copy keeps the source's choice
                await tx.execute("UPDATE docs_sources SET vectors = ?2 WHERE id = ?1", v["source_id"],
                                 int(action == "vectors" or v["scope"] == "public"))
            await self._audit(tx, "decide", f"D{v['source_id']}", actor.ref, "approve")
        self._log("docs.decided", "NOTICE", id=v["source_id"], version=v["id"], status="approved", by=actor.ref)
        self.wake()
        return "approved"

    async def _refuse(self, v: dict, actor) -> str:
        sid = v["source_id"]
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("SELECT 1 FROM docs_versions WHERE card_id = ?1 AND status = 'proposed'", v["card_id"]):
                return "old"
            held = await tx.fetchval("SELECT 1 FROM docs_versions WHERE source_id = ?1 AND status = 'live'", sid)
            if held:  # kept as `refused`, so that the same text is not asked about again
                await tx.execute("DELETE FROM docs_versions WHERE source_id = ?1 AND status = 'refused'", sid)
                await tx.execute("UPDATE docs_versions SET status = 'refused', decided_by = ?2, decided_at = ?3 WHERE id = ?1",
                                 v["id"], actor.ref, self._now())
            else:
                await tx.execute("DELETE FROM docs_sources WHERE id = ?1", sid)
            await self._post(tx, "refused", "room", v["room_id"], ROOM_REFUSED.format(title=_shown(v["title"])), scope=v["scope"])
            await self._audit(tx, "decide", f"D{sid}", actor.ref, "refuse")
        self.files.delete_package(v["id"])
        if not held and v["kind"] == "file":
            self.files.delete_original(sid)
        self._log("docs.decided", "NOTICE", id=sid, version=v["id"], status="refused", by=actor.ref)
        self.wake()
        return "refused"

    async def _close(self, v: dict) -> None:
        if self.surface is not None:
            try:
                await self.surface.close(v)
            except Exception as e:
                self._log("docs.post_failed", "WARNING", id=v["id"], error=type(e).__name__)

    async def remove(self, source_id: int, actor) -> bool:
        """Founder only. The source is not found by search at once; the runner clears the index. False: no such id."""
        await self._need_founder(actor)
        async with self.ctx.db.transaction() as tx:
            rows = await tx.fetch(_VERSION + " WHERE s.id = ?1", source_id)
            if not await tx.execute("DELETE FROM docs_sources WHERE id = ?1", source_id):
                return False
            await self._audit(tx, "delete", f"D{source_id}", actor.ref)
        for v in rows:  # no await here: a new version may take the same id right after
            self.cache.drop(v["id"])
            self.files.delete_package(v["id"])
        self.files.delete_original(source_id)
        for v in rows:
            if v["status"] == "proposed":
                await self._close(v)
        self._log("docs.removed", "NOTICE", id=source_id, by=actor.ref)
        self.wake()
        return True

    async def refresh(self, source_id: int, actor) -> str:
        """Founder only. Upload: index again. Web: check now.
        -> refreshing | same | indexing | held. ToolErr: not_allowed, not_found, or the fetch token."""
        await self._need_founder(actor)
        kind = await self.ctx.db.fetchval("SELECT kind FROM docs_sources WHERE id = ?1", source_id)
        if kind is None:
            raise ToolErr("not_found")
        off = int(not await self.enabled())
        async with self.ctx.db.transaction() as tx:
            await tx.execute("UPDATE docs_versions SET status = 'indexing', error = NULL WHERE source_id = ?1"
                             " AND status = 'failed'", source_id)
            await tx.execute("UPDATE docs_versions SET attempts = 0, spent_micro = 0, next_at = NULL,"
                             " run_off = max(run_off, ?2) WHERE source_id = ?1 AND status IN ('indexing', 'live')",
                             source_id, off)
            await tx.execute("UPDATE docs_sources SET fails = 0, error = NULL WHERE id = ?1", source_id)
            await tx.execute("DELETE FROM docs_posts WHERE key IN (SELECT p.key FROM docs_posts p JOIN docs_versions v"
                             " ON p.key GLOB 'emb' || v.id || '.*' WHERE v.source_id = ?1)", source_id)  # may say it again
            await self._audit(tx, "request", f"D{source_id}", actor.ref)
        rows = await self.ctx.db.fetch("SELECT id, status FROM docs_versions WHERE source_id = ?1", source_id)
        for v in rows:
            self._full.discard(v["id"])
            if self.index is not None:
                await self.index.db.execute("UPDATE parts SET skip = 0 WHERE ver = ?1", v["id"])
                if kind == "file":
                    await self.index.db.execute("UPDATE vers SET done = 0 WHERE id = ?1", v["id"])
        self.wake()
        return "refreshing" if kind == "file" else await self._check(source_id)

    # ---- the web check (weekly, and /docs refresh) ------------------------------------------------------------
    async def _check(self, sid: int) -> str:
        async with self._checking:
            s = await self.ctx.db.fetchrow("SELECT * FROM docs_sources WHERE id = ?1", sid)
            live = await self.ctx.db.fetchrow("SELECT * FROM docs_versions WHERE source_id = ?1 AND status = 'live'", sid)
            if s is None or live is None or await self.ctx.db.fetchval(
                    "SELECT 1 FROM docs_versions WHERE source_id = ?1 AND status = 'indexing'", sid) \
                    or self.index is None or not await self.index.ready({live["id"]: live["sha256"]}):
                return "refreshing"  # also while the live copy is not written: a change could not be measured
            # G2T100-01: before the fetch, so that a source which kills the process is not the first one tried again
            await self.ctx.db.execute("UPDATE docs_sources SET next_check = ?2 WHERE id = ?1", sid, self._now(DAY))
            try:
                page = s["kind"] == "page"  # G1T100-05: a page is fetched at its stored address, with no redirect
                got = await self.files.fetch(s["kind"], url=s["address"] if page else None, redirects=0 if page else None)
                try:
                    if got.host != s["host"]:
                        raise ToolErr("address_moved")
                    return await self._compare(s, live, got)
                finally:
                    self.files.discard(got)  # does nothing once `keep` has named the file
            except ToolErr as e:
                if e.token == "busy":
                    await self.ctx.db.execute("UPDATE docs_sources SET next_check = ?2 WHERE id = ?1", sid, s["next_check"])
                else:
                    await self._check_failed(s, live, e.token)
                raise
            except Exception as e:  # without this the next tick would download again, for ever
                if is_damage(e):
                    self.on_damage(e)
                await self._check_failed(s, live, type(e).__name__)
                raise ToolErr("fetch_failed") from e

    async def _checked(self, db, sid: int, same: bool = False) -> None:
        await db.execute("UPDATE docs_sources SET next_check = ?2, fails = 0, error = NULL,"
                         " checked_at = coalesce(?3, checked_at) WHERE id = ?1", sid, self._now(WEEK),
                         self._now() if same else None)

    async def _compare(self, s: dict, live: dict, got) -> str:
        sid = s["id"]
        known = {r["sha256"]: r["status"] for r in await self.ctx.db.fetch(
            "SELECT sha256, status FROM docs_versions WHERE source_id = ?1 AND status != 'failed'", sid)}
        status = "live" if got.sha256 == live["sha256"] else known.get(got.sha256)
        if status is not None:  # the live text, a refused copy, or the copy that already waits
            async with self.ctx.db.transaction() as tx:
                await self._checked(tx, sid, same=status == "live")
            out = "held" if status == "proposed" else "same"
            self._log("docs.refresh", id=sid, status=out, changed=0)
            return out
        sizes, tokens = await self._measure(await asyncio.to_thread(self.files.read_held, got, s["kind"]))
        old = await self.index.db.fetch("SELECT hash, length(body) AS n FROM parts WHERE ver = ?1", live["id"])
        step = _change([(r["hash"], r["n"]) for r in old], sizes)
        carry = (live["changed_pct"] or 0) if live["auto"] else 0  # G1T100-05: small changes add up
        pct = min(100, step + carry)
        held = pct > 50
        off = int(not await self.enabled())
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("SELECT 1 FROM docs_sources WHERE id = ?1", sid) or \
                    await tx.fetchval("SELECT 1 FROM docs_versions WHERE source_id = ?1 AND status = 'indexing'", sid):
                return "refreshing"  # removed or approved while we fetched: the result is dropped
            replaced = await tx.fetch(_VERSION + " WHERE s.id = ?1 AND v.status IN ('proposed', 'failed')", sid)
            await tx.execute("DELETE FROM docs_versions WHERE source_id = ?1 AND status IN ('proposed', 'failed')", sid)
            await self._room_for(tx, len(sizes), open_too=False)
            more = {} if held else {"status": "indexing", "auto": 1, "run_off": off, "decided_by": live["decided_by"],
                                    "decided_at": live["decided_at"]}
            vid = await self._new_version(tx, sid, got, len(sizes), tokens, changed_pct=pct, **more)
            if held:
                await self._card(tx, vid)
            await self._checked(tx, sid)
        self.files.keep(got, vid)
        for v in replaced:
            if v["id"] != vid:  # the new row may have taken the id of the one it replaced
                self.files.delete_package(v["id"])
        for v in replaced:
            await self._close(v)
        out = "held" if held else "indexing"
        self._log("docs.refresh", id=sid, status=out, changed=pct)
        self.wake()
        return out

    async def _check_failed(self, s: dict, live: dict, token: str) -> None:
        """The old copy stays with its date. Try again the next day; after 3 failures one notice, then weekly."""
        fails = s["fails"] + 1
        async with self.ctx.db.transaction() as tx:
            if not await tx.execute("UPDATE docs_sources SET fails = ?2, error = ?3, next_check = ?4 WHERE id = ?1",
                                    s["id"], fails, token[:60], self._now(DAY if fails < 3 else WEEK)):
                return
            if fails == 3:
                await self._hq(tx, "fails", HQ_FAILS.format(id=s["id"], title=_hq_title(s), token=token,
                                                            date=live["fetched_at"][:10]))
        self._log("docs.fetch_failed", "WARNING", id=s["id"], error=token)

    async def _weekly(self) -> None:
        if not await self.enabled() or getattr(self.ctx.loopguard, "global_rule", None) is not None:
            return
        sid = await self.ctx.db.fetchval(
            "SELECT s.id FROM docs_sources s WHERE s.kind != 'file' AND s.next_check <= ?1"
            " AND EXISTS (SELECT 1 FROM docs_versions v WHERE v.source_id = s.id AND v.status = 'live')"
            " AND NOT EXISTS (SELECT 1 FROM docs_versions v WHERE v.source_id = s.id AND v.status = 'indexing')"
            " ORDER BY s.next_check LIMIT 1", self._now())
        if sid is not None:
            with contextlib.suppress(ToolErr):  # recorded by _check_failed
                await self._check(sid)

    # ---- the index file ---------------------------------------------------------------------------------------
    def on_damage(self, error: BaseException) -> None:
        """Called by search.py and by the runner: the file is rebuilt at the next tick."""
        if not self._damaged:
            self._damaged = True
            self._log("docs.index_damaged", "ERROR", error=type(error).__name__)
        self.wake()

    async def open_index(self, rebuild: bool = False) -> None:
        try:
            index = await Index.open(self.path, rebuild=rebuild)
            if self._stopped:  # the bot stopped while this waited
                return await index.close()
            self.index = index
        except (sqlite3.Error, DbError, OSError) as e:
            self.index, self._retry_at = None, self.clock() + timedelta(seconds=OPEN_RETRY_S)
            self._log("docs.index_failed", "ERROR", id="index", error=type(e).__name__)
            return
        if self.index.damaged:
            self._log("docs.index_damaged", "ERROR", error=self.index.damaged)

    async def _heal(self) -> None:
        if self._damaged:
            old, self.index = self.index, None
            if old is not None:
                await old.close()
            await self.open_index(rebuild=True)
            self.cache.drop()
            self._full.clear()
            self._damaged = False
        elif self.index is None and (self._retry_at is None or self.clock() >= self._retry_at):
            await self.open_index()

    # ---- the runner -------------------------------------------------------------------------------------------
    async def start(self, surface=None) -> None:
        self.surface, self._stopped = surface, False
        try:  # no fetch is running yet: temporary files and packages without a row go
            ids = [r["id"] for r in await self.ctx.db.fetch("SELECT id FROM docs_versions")]
            await asyncio.to_thread(self.files.sweep, ids)
        except Exception as e:
            self._log("docs.tick_failed", "ERROR", step="sweep", error=type(e).__name__)
        await self.open_index()
        if self._stopped:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._loop())

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.index is not None:
            await self.index.close()
            self.index = None

    async def _loop(self) -> None:
        while True:
            self.event.clear()  # a wake during the tick keeps the event set
            try:
                await self.tick()
            except Exception as e:
                self._log("docs.tick_failed", "ERROR", step="tick", error=type(e).__name__)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.event.wait(), TICK_S)

    async def tick(self) -> None:
        steps = (("open", self._heal), ("posts", self._posts), ("orphans", self._drop_orphans), ("words", self._words),
                 ("vectors", self._vectors), ("weekly", self._weekly))
        for name, step in steps:
            if name not in ("open", "posts") and (self.index is None or self._damaged):
                continue
            try:
                await step()
            except Exception as e:
                if is_damage(e):
                    self.on_damage(e)
                else:
                    self._log("docs.tick_failed", "ERROR", step=name, error=type(e).__name__)

    async def _room_scope(self, channel_id: int) -> str | None:
        tctx = types.SimpleNamespace(origin="discord", guild_id=self.ctx.config.discord_guild_id, channel_id=channel_id,
                                     sink=types.SimpleNamespace(channel_id=channel_id))
        try:
            return (await self.ctx.library.room_scope(tctx))[0]
        except ToolErr:
            return None

    async def _posts(self) -> None:
        db = self.ctx.db
        await db.execute("DELETE FROM docs_posts WHERE status != 'unsent' AND created_at < ?1", self._now(-POST_KEEP))
        if self.surface is None:
            return
        for row in await db.fetch("SELECT * FROM docs_posts WHERE status = 'unsent' AND (next_at IS NULL OR next_at <= ?1)"
                                  " ORDER BY created_at LIMIT 20", self._now()):
            status, tries, next_at = "gone", row["tries"], None
            scope = row["key"].rsplit(":", 1)[1]
            try:
                if row["place"] == "card":
                    wanted = await db.fetchval("SELECT 1 FROM docs_versions WHERE id = ?1 AND status = 'proposed'",
                                               row["version_id"])
                else:  # G1T100-12: a private title is only named while the room is still that private
                    wanted = row["place"] == "hq" or scope == "public" or await self._room_scope(row["channel_id"]) == scope
                if wanted and await self.surface.send(row):
                    status = "sent"
            except Exception as e:
                if tries < len(POST_WAITS_S):
                    status, next_at = "unsent", self._now(timedelta(seconds=POST_WAITS_S[tries]))
                tries += 1
                self._log("docs.post_failed", "WARNING", id=row["version_id"], error=type(e).__name__)
            await db.execute("UPDATE docs_posts SET status = ?2, tries = ?3, next_at = ?4 WHERE key = ?1",
                             row["key"], status, tries, next_at)

    async def _drop_orphans(self) -> None:
        have = await self.index.versions()
        known = {r["id"] for r in await self.ctx.db.fetch("SELECT id FROM docs_versions")}
        now = self.clock()
        self._orphans = {v: self._orphans.get(v, now) for v in have - known}
        for ver, seen in list(self._orphans.items()):
            if now - seen >= ORPHAN_AFTER:
                await self.index.delete(ver)
                self.cache.drop(ver)
                self._full.discard(ver)
                del self._orphans[ver]

    async def _wanted(self, v: dict, *, or_off: bool = False) -> bool:
        """The version is still there, in the same state, and its job may run (spec 12). `or_off`: whatever the switch says."""
        row = await self.ctx.db.fetchrow("SELECT status, run_off FROM docs_versions WHERE card_id = ?1", v["card_id"])
        return row is not None and row["status"] == v["status"] and bool(or_off or row["run_off"] or await self.enabled())

    async def _jobs(self, where: str) -> tuple[list[dict], set[int]]:
        """Versions that may be worked on now, and those of them whose words are written."""
        rows = await self.ctx.db.fetch(
            f"{_VERSION} WHERE {where} AND (?1 OR v.run_off = 1) AND (v.next_at IS NULL OR v.next_at <= ?2)"
            " ORDER BY v.status = 'live', v.id", int(await self.enabled()), self._now())
        return rows, await self.index.ready({v["id"]: v["sha256"] for v in rows})

    def _disk_low(self) -> bool:
        return self.ctx.library.free() < FREE_FLOOR

    async def _words(self) -> None:
        rows, ready = await self._jobs("v.status IN ('indexing', 'live')")
        for v in rows:
            if v["id"] in ready:
                if v["status"] == "indexing":
                    await self._go_live(v)
                continue
            if self._disk_low():
                return
            try:
                await self._write(v)
            except Exception as e:
                if is_damage(e):
                    raise
                await self._word_failed(v, e)

    async def _write(self, v: dict) -> None:
        try:
            pages = await self.pages(v)
        except ToolErr:
            pages = await self._restore(v)
        if pages is None or not await self._wanted(v):
            return
        await self.index.begin(v["id"], v["sha256"])
        self.cache.drop(v["id"])
        self._full.discard(v["id"])
        for page in pages:
            for batch in batched(await self._parts(page), ADD_BATCH):
                if not await self._wanted(v):
                    return  # unfinished: it starts again from `begin`, or the orphan step clears it
                await self.index.add(v["id"], batch)
        if await self._wanted(v):
            await self.index.finish(v["id"])
            if v["status"] == "indexing":
                await self._go_live(v)

    async def _restore(self, v: dict) -> list | None:
        """The package is lost or changed: take the text again. Same hash: go on. Another: a Founder is asked."""
        sid, page = v["source_id"], v["kind"] == "page"
        got = await self.files.fetch(v["kind"], url=v["address"] if page else None,
                                     original=sid if v["kind"] == "file" else None, redirects=0 if page else None)
        try:
            if got.sha256 == v["sha256"]:
                self.files.keep(got, v["id"])
                return await self.pages(v)
            sizes, tokens = await self._measure(await asyncio.to_thread(self.files.read_held, got, v["kind"]))
            async with self.ctx.db.transaction() as tx:
                if not await tx.execute("DELETE FROM docs_versions WHERE card_id = ?1", v["card_id"]):
                    return None
                await tx.execute("DELETE FROM docs_versions WHERE source_id = ?1 AND status IN ('proposed', 'failed')", sid)
                await self._room_for(tx, len(sizes), open_too=False)
                vid = await self._new_version(tx, sid, got, len(sizes), tokens)
                await self._card(tx, vid)
            self.files.delete_package(v["id"])
            self.files.keep(got, vid)
            self._log("docs.refresh", id=sid, status="held", changed=None)
            self.wake()
            return None
        finally:
            self.files.discard(got)

    async def _word_failed(self, v: dict, error: Exception) -> None:
        """Wait 1, 5, 30, 60 minutes; the fifth failure gives `failed` and one notice."""
        token = error.token if isinstance(error, ToolErr) else type(error).__name__
        attempts = min(v["attempts"] + 1, len(WORD_WAITS_S))
        async with self.ctx.db.transaction() as tx:
            if not await tx.execute("UPDATE docs_versions SET attempts = ?2, next_at = ?3 WHERE card_id = ?1", v["card_id"],
                                    attempts, self._now(timedelta(seconds=WORD_WAITS_S[attempts - 1]))):
                return
            if attempts == len(WORD_WAITS_S) and v["attempts"] < attempts:
                # OR IGNORE: a live copy that cannot be written again stays `live` when another copy already waits
                await tx.execute("UPDATE OR IGNORE docs_versions SET status = 'failed', live_at = NULL, error = ?2"
                                 " WHERE card_id = ?1", v["card_id"], token[:60])
                await self._hq(tx, "index", HQ_INDEX.format(id=v["source_id"], title=_hq_title(v), token=token))
        if isinstance(error, ToolErr):  # the download or the disk, not our code (spec 14)
            self._log("docs.fetch_failed", "WARNING", id=v["source_id"], error=token)
        else:
            self._log("docs.index_failed", "ERROR", id=v["source_id"], error=token)

    async def _go_live(self, v: dict) -> None:
        """Spec 3.3: one transaction, so a search sees the old copy or the new one."""
        sid = v["source_id"]
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("SELECT 1 FROM docs_versions WHERE card_id = ?1 AND status = 'indexing'", v["card_id"]):
                return
            old = await tx.fetchval("SELECT id FROM docs_versions WHERE source_id = ?1 AND status = 'live'", sid)
            await tx.execute("DELETE FROM docs_versions WHERE id = ?1", old)
            await tx.execute("UPDATE docs_versions SET status = 'live', live_at = ?2, attempts = 0, error = NULL,"
                             " next_at = NULL WHERE card_id = ?1", v["card_id"], self._now())
            await tx.execute("UPDATE docs_sources SET checked_at = ?2, fails = 0, error = NULL,"
                             " next_check = CASE WHEN kind = 'file' THEN NULL ELSE ?3 END WHERE id = ?1",
                             sid, v["fetched_at"], self._now(WEEK))
            await self._audit(tx, "activate", f"D{sid}", "agent:_docs")
            if not v["auto"]:
                await self._post(tx, "live", "room", v["room_id"], ROOM_LIVE.format(id=sid, title=_shown(v["title"])),
                                 version_id=v["id"], scope=v["scope"])
        if old is not None:
            self.files.delete_package(old)
            self.cache.drop(old)
        self._log("docs.live", id=sid, version=v["id"], parts=v["parts"], status="live")
        self.wake()

    async def _vectors(self) -> None:
        rows, ready = await self._jobs("v.status = 'live' AND s.vectors = 1")
        groups = GROUPS_PER_TICK
        for v in rows:
            if v["id"] not in ready or v["id"] in self._full:
                continue
            spent = v["spent_micro"]
            while await self._wanted(v):
                missing = await self.index.missing_vectors(v["id"], embed.MODEL, embed.BATCH)
                if not missing:
                    await self.index.db.execute("DELETE FROM vectors WHERE model != ?1 AND hash IN"
                                                " (SELECT hash FROM parts WHERE ver = ?2)", embed.MODEL, v["id"])
                    self._full.add(v["id"])
                    break
                if spent >= embed.spend_cap_micro(v["est_tokens"]):
                    await self._embed_stopped(v, "spend_cap", None)  # until /docs refresh
                    break
                if self._disk_low():
                    return
                if not groups:
                    self.wake()
                    return
                groups -= 1
                try:
                    got = await embed.embed_parts(self.ctx, [(p["title"], p["head"], p["body"]) for p in missing],
                                                  f"D{v['source_id']}v{v['id']}", vectors=True, sleep=self.sleep)
                except Exception as e:  # not an answer of the service: wait, never call again at once
                    await self._embed_stopped(v, type(e).__name__, EMBED_WAIT_S)
                    break
                if got is None:  # a gate is closed: the same for every version
                    return
                if not await self._wanted(v, or_off=True):  # paid for: kept even when the switch just went off
                    break
                cost, failed = 0, []
                for part, item in zip(missing, got):
                    if not isinstance(item, BaseException):
                        await self.index.add_vector(part["hash"], embed.MODEL, item[0])
                        cost += item[1]
                    elif getattr(item, "code", "") in ("bad_request", "input_too_long"):
                        await self.index.skip(part["id"])
                    else:
                        failed.append(getattr(item, "code", type(item).__name__))
                    if isinstance(item, BaseException):
                        cost += getattr(item, "cost_micro", 0)  # G2T100-05: calls that timed out
                spent += cost
                self.cache.drop(v["id"])
                await self.ctx.db.execute("UPDATE docs_versions SET spent_micro = spent_micro + ?2 WHERE card_id = ?1",
                                          v["card_id"], cost)
                if failed:
                    refused = next((c for c in failed if c in ("auth", "model_not_found")), None)
                    await self._embed_stopped(v, refused or failed[0], AUTH_WAIT_S if refused else EMBED_WAIT_S)
                    break

    async def _embed_stopped(self, v: dict, token: str, wait_s: int | None) -> None:
        """`wait_s` None: stopped for this version (spend cap). A short wait is silent; the others get one notice."""
        notice = wait_s != EMBED_WAIT_S
        async with self.ctx.db.transaction() as tx:
            if wait_s is not None:
                await tx.execute("UPDATE docs_versions SET next_at = ?2 WHERE card_id = ?1", v["card_id"],
                                 self._now(timedelta(seconds=wait_s)))
            if notice:
                event = f"emb{v['id']}"
                if await tx.fetchval("SELECT 1 FROM docs_posts WHERE key GLOB ?1", event + ".*"):
                    return
                await self._hq(tx, event, HQ_EMBED.format(id=v["source_id"], title=_hq_title(v), token=token))
        self._log("docs.embed_stopped" if notice else "docs.embed_wait", "WARNING", id=v["source_id"], error=token)

    # ---- /docs list -------------------------------------------------------------------------------------------
    async def listing(self, scopes: tuple | None = None) -> list[dict]:
        """The documents of these scopes (None: all), by id: {id, title, state, held, parts, have, want, date}."""
        rows = await self.ctx.db.fetch(_VERSION + " WHERE v.status != 'refused' ORDER BY s.id, v.status = 'live' DESC")
        docs: dict[int, dict] = {}
        for v in rows:
            if scopes is not None and v["scope"] not in scopes:
                continue
            if v["source_id"] in docs:
                docs[v["source_id"]]["held"] |= v["status"] == "proposed"
            else:
                have = 0 if self.index is None else await self.index.db.fetchval(
                    "SELECT count(*) FROM parts p JOIN vectors x ON x.hash = p.hash AND x.model = ?1 WHERE p.ver = ?2",
                    embed.MODEL, v["id"])
                docs[v["source_id"]] = {"id": v["source_id"], "title": v["title"], "state": v["status"], "held": False,
                                        "parts": v["parts"], "have": have, "want": v["parts"] if v["vectors"] else 0,
                                        "date": v["fetched_at"][:10]}
        return list(docs.values())
