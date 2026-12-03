"""LibraryService (TASK-083, spec 2026-12-03-file-library-spec, Gate 1 G1T083-01..12): room scope, categories, the on-disk store,
generated `_index.md` files, the disk-floor reservation and the Google Drive copy loop. Never logs names, titles, URLs or user text.

Layout `<data_dir>/library/<scope>/<slug>/F00042.<ext>`; directories 0700, files 0600. Every path step is fd-based with O_NOFOLLOW."""
import asyncio
import base64
import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from core.db.sqlite import utc_text
from core.tools_builtin.service import ToolErr, clean_text

log = logging.getLogger(__name__)
FREE_FLOOR = 2 << 30
DRIVE_INLINE_MAX = 50 << 20
TEMPLATE_MAX = 20 << 20
TICK_S, MAX_PER_TICK, MAX_ATTEMPTS, BACKOFF_S, BACKOFF_CAP_S = 300, 5, 8, 300, 6 * 3600
PART_MAX_AGE_S = 3600
RESERVED = {"templates", "template", "เทมเพลต", "แม่แบบ"}
ID_RE = re.compile(r"^F([0-9]{5,9})$")
_ID = re.compile(r"\(ID: ([A-Za-z0-9_-]{10,128})\)")
_LINK = re.compile(r"Link: (https://(?:drive|docs)\.google\.com/\S{1,300})$", re.M)
_EXT = re.compile(r"^[a-z0-9]{1,8}$")
_MIME = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")
_TAG = re.compile("^[a-z0-9฀-๿-]{1,24}$")
_NAME_STRIP = re.compile(r"[\[\]()|\r\n]")
_CAT_STRIP = re.compile(r"[\[\]()|/\r\n]")
_SPACE = re.compile(r"\s+")


def fid(n: int) -> str:
    return f"F{n:05d}"


def parse_id(s) -> int:
    m = ID_RE.fullmatch(s) if isinstance(s, str) else None
    if m is None:
        raise ToolErr("invalid_arguments")
    return int(m.group(1))


def clean_name(s: str, fallback: str) -> str:
    """G1T083-11: no Cc/Cf (bidi), no []()|, one line, <= 120; empty -> fallback."""
    t = "".join(c for c in clean_text(str(s)) if unicodedata.category(c) not in ("Cc", "Cf"))
    t = _SPACE.sub(" ", _NAME_STRIP.sub(" ", t)).strip()[:120].strip()
    return t or fallback


def slugify(name: str, key: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return s or "c-" + hashlib.sha256(key.encode()).hexdigest()[:8]


def name_key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold()


def md(s: str) -> str:
    return _SPACE.sub(" ", _NAME_STRIP.sub(" ", s)).strip()


def human_size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB" if n < 1 << 20 else f"{n / (1 << 20):.1f} MB"


def _now() -> str:
    return utc_text(datetime.now(timezone.utc))


class LibraryService:
    def __init__(self, ctx):
        self.ctx, self.app = ctx, None
        self.root = os.path.join(os.path.realpath(os.path.dirname(str(ctx.config.database_path))), "library")
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self._tasks: set = set()
        self._sem = asyncio.Semaphore(1)
        self._locks: dict[str, asyncio.Lock] = {}
        self._rlock, self._reserved = asyncio.Lock(), 0
        self._loop, self._started = None, False

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        try:
            self.ctx.log.write_log("library" if event.startswith("library.") else "tools", event, level, **f)
        except Exception:  # logging never breaks a call
            pass

    # ---- lifecycle
    def start(self) -> None:
        if not self._started:
            self._started = True
            with contextlib.suppress(Exception):
                self.sweep()
            self._loop = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            await asyncio.gather(self._loop, return_exceptions=True)
            self._loop = None

    async def run(self) -> None:
        with contextlib.suppress(Exception):
            await self.app.ready.wait()
        while True:
            try:
                await self.tick()
            except Exception as e:
                self._log("library.tick_failed", "ERROR", error=type(e).__name__)
            await asyncio.sleep(TICK_S)

    # ---- scope (spec 3.0, G1T083-04)
    async def room_scope(self, tctx):
        """-> (scope, channel, kind). Computed fresh on every call; never cached, never taken from the model."""
        app = self.app
        if tctx.origin == "discord" and tctx.guild_id is None:
            raise ToolErr("dm_not_allowed")
        if app is None or tctx.guild_id is None or tctx.origin != "discord":
            raise ToolErr("no_room")
        if getattr(tctx.sink, "channel_id", None) != tctx.channel_id:  # G1T083-04b: a sink that posts elsewhere never sees this room's files
            raise ToolErr("room_not_allowed")
        try:
            ch = app.intake.get_channel(tctx.channel_id) or await app.intake.fetch_channel(tctx.channel_id)
        except Exception:
            raise ToolErr("room_not_allowed") from None
        guild = getattr(ch, "guild", None)
        if ch is None or guild is None or guild.id != self.ctx.config.discord_guild_id or guild.id != tctx.guild_id \
                or not app.gate.channel_ok(ch) or str(getattr(ch, "type", "")) == "private_thread":
            raise ToolErr("room_not_allowed")
        base = getattr(ch, "parent", None) or ch  # threads inherit the parent (report.py _check, G1T082-04)
        dr = getattr(guild, "default_role", None)
        if dr is None:
            raise ToolErr("room_not_allowed")  # fail closed when visibility is unknown
        if base.permissions_for(dr).view_channel:
            return "public", ch, "public"
        cat = getattr(base, "category", None)
        if cat is not None and not cat.permissions_for(dr).view_channel and getattr(base, "permissions_synced", False) is True:
            return f"cat-{cat.id}", ch, "private"  # G1T083-04a: only a synced channel shares its category's scope
        return f"ch-{base.id}", ch, "private"

    @staticmethod
    def visible(scope: str) -> tuple:
        return ("public", scope)

    # ---- disk (spec 3.7, G1T083-07)
    def free(self) -> int:
        st = os.statvfs(self.root)
        return st.f_bavail * st.f_frsize

    @contextlib.asynccontextmanager
    async def reserve(self, n: int | None):
        """Yields the byte budget granted. n=None (url): everything above the floor that no other save holds. Released in finally."""
        async with self._rlock:
            avail = self.free() - FREE_FLOOR - self._reserved
            if avail <= 0 or (n is not None and n > avail):
                raise ToolErr("disk_low")
            grant = avail if n is None else n
            self._reserved += grant
        try:
            yield grant
        finally:
            self._reserved -= grant

    # ---- fd-safe directory helpers (G1T083-08)
    def _dirfd(self, *parts: str) -> int:
        fds = [os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)]
        try:
            for p in parts:
                fds.append(os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
            return fds.pop()
        finally:
            for f in fds:
                os.close(f)

    def ensure_dir(self, scope: str, slug: str) -> None:
        """mkdir 0700 each level, then open with O_NOFOLLOW: a symlink in the way is refused (save_failed)."""
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for p in (scope, slug):
                with contextlib.suppress(FileExistsError):
                    os.mkdir(p, 0o700, dir_fd=fd)
                nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nfd
        except OSError:
            raise ToolErr("save_failed") from None
        finally:
            os.close(fd)

    def read_file(self, scope: str, slug: str, disk: str, cap: int) -> bytes | None:
        from core.code.checks import read_under
        return read_under(self.root, (scope, slug, disk), cap, binary=True)

    def sweep(self) -> int:
        """Startup: remove `.part` files older than 1 h under library/. lstat only; links are never followed."""
        n, now = 0, time.time()

        def walk(fd: int, depth: int) -> None:
            nonlocal n
            for name in os.listdir(fd):
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode) and depth < 2:
                        sub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        try:
                            walk(sub, depth + 1)
                        finally:
                            os.close(sub)
                    elif stat.S_ISREG(st.st_mode) and name.startswith(".") and name.endswith(".part") and now - st.st_mtime > PART_MAX_AGE_S:
                        os.unlink(name, dir_fd=fd)
                        n += 1
                except OSError:
                    continue
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            walk(fd, 0)
        finally:
            os.close(fd)
        return n

    # ---- categories (spec 3.2)
    async def category(self, scope: str, arg: str, create: bool, user_id: int | None, lazy_templates: bool = False):
        """-> row dict. Resolves inside `scope` only. Creates a category on `create`, and the reserved `templates` one on `lazy_templates`."""
        db, a = self.ctx.db, str(arg).strip()
        if name_key(a) in {name_key(x) for x in RESERVED}:
            row = await db.fetchrow("SELECT * FROM library_categories WHERE scope=?1 AND slug='templates'", scope)
            if row is None and not lazy_templates:
                raise ToolErr("category_not_found")
            return row or await self._make_cat(scope, "Templates", "templates", user_id)
        # DEFECT-2: the display-name key wins; a raw arg is a slug only when it is already one (lowercase [a-z0-9-]), never when creating
        row = await db.fetchrow("SELECT * FROM library_categories WHERE scope=?1 AND name_key=?2", scope, name_key(a))
        if row is None and not create and a == a.lower() and re.fullmatch(r"[a-z0-9-]+", a):
            row = await db.fetchrow("SELECT * FROM library_categories WHERE scope=?1 AND slug=?2", scope, a)
        if row is not None:
            return row
        if not create:
            raise ToolErr("category_not_found")
        name = _SPACE.sub(" ", _CAT_STRIP.sub(" ", "".join(c for c in clean_text(a) if unicodedata.category(c) not in ("Cc", "Cf")))).strip()
        if not 1 <= len(name) <= 60:
            raise ToolErr("category_bad_name")
        slug, k = slugify(name, name_key(name)), 1
        base = slug
        while slug == "templates" or await db.fetchval("SELECT 1 FROM library_categories WHERE scope=?1 AND slug=?2", scope, slug):
            k += 1
            slug = f"{base[:36]}-{k}"
        return await self._make_cat(scope, name, slug, user_id)

    async def category_ids(self, scope: str, arg: str) -> list:
        """Read actions: ids of the category `arg` in every scope the room can see (public + its own). DEFECT-1."""
        ids = []
        for sc in dict.fromkeys(self.visible(scope)):
            try:
                ids.append((await self.category(sc, arg, False, None))["id"])
            except ToolErr:
                pass
        if not ids:
            raise ToolErr("category_not_found")
        return ids

    async def _make_cat(self, scope: str, name: str, slug: str, user_id: int):
        self.ensure_dir(scope, slug)
        try:
            await self.ctx.db.execute("INSERT INTO library_categories (scope, slug, name, name_key, created_by_user) VALUES (?1,?2,?3,?4,?5)",
                                      scope, slug, name, name_key(name), user_id)
        except Exception:  # a concurrent create of the same name: use the winner
            pass
        row = await self.ctx.db.fetchrow("SELECT * FROM library_categories WHERE scope=?1 AND (slug=?2 OR name_key=?3)", scope, slug, name_key(name))
        if row is None:
            raise ToolErr("save_failed")
        return row

    # ---- rows
    async def row(self, n: int, scope: str):
        """G1T083-05: visibility is the first row-dependent check; an out-of-scope id is `not_found`."""
        r = await self.ctx.db.fetchrow(
            "SELECT f.*, c.slug AS cat_slug, c.name AS cat_name, c.drive_folder_id AS cat_folder, c.drive_root AS cat_root "
            "FROM library_files f JOIN library_categories c ON c.id=f.category_id WHERE f.id=?1 AND f.scope IN (?2, ?3)",
            n, *self.visible(scope))
        if r is None:
            raise ToolErr("not_found")
        return r

    def disk_name(self, r) -> str:
        return f"{fid(r['id'])}.{r['ext']}"

    # ---- adding a file (spec 3.1 steps 5-11)
    async def add(self, svc, tctx, src_dir: str, src_name: str, scope: str, cat: dict, *, title: str, description: str, tags: list,
                  orig_name: str, mime: str, source: str, fields: list | None = None) -> tuple[int, bool]:
        """-> (id, already_saved). The source file is checked through a no-follow fd, hashed, placed, indexed and audited."""
        db = self.ctx.db
        try:
            dfd = os.open(src_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(src_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            finally:
                os.close(dfd)
        except OSError:
            raise ToolErr("save_failed") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ToolErr("save_failed")
            h, size = hashlib.sha256(), 0
            while chunk := os.read(fd, 1 << 20):
                h.update(chunk)
                size += len(chunk)
            if self.free() < FREE_FLOOR:
                raise ToolErr("disk_low")
            sha = h.hexdigest()
            dup = await db.fetchval("SELECT id FROM library_files WHERE category_id=?1 AND sha256=?2", cat["id"], sha)
            if dup is not None:
                return dup, True
            ext = os.path.splitext(orig_name)[1][1:].lower()
            ext = ext if _EXT.fullmatch(ext) else "bin"
            mime = (mime or "").lower()
            mime = mime if _MIME.fullmatch(mime) and 3 <= len(mime) <= 100 else "application/octet-stream"
            root = await self.ctx.settings.get("library.drive_general" if scope == "public" else "library.drive_founder")
            try:
                n = await db.fetchval(
                    "INSERT INTO library_files (category_id, scope, ext, orig_name, mime, title, description, tags, fields, size, sha256, source,"
                    " saved_by_user, saved_by_agent, room_id, run_id, drive_status, drive_next_at) "
                    "VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18) RETURNING id",
                    cat["id"], scope, ext, orig_name, mime, title, description, json.dumps(tags), None if fields is None else json.dumps(fields),
                    size, sha, source, tctx.human_user_id, tctx.agent.id, tctx.channel_id, tctx.run_id,
                    "not_configured" if root == "none" else "pending", None if root == "none" else _now())
            except Exception:
                dup = await db.fetchval("SELECT id FROM library_files WHERE category_id=?1 AND sha256=?2", cat["id"], sha)
                if dup is not None:
                    return dup, True
                raise ToolErr("save_failed") from None
            try:
                self._place(os.path.join(src_dir, src_name), fd, scope, cat["slug"], f"{fid(n)}.{ext}")
            except Exception:
                await db.execute("DELETE FROM library_files WHERE id=?1", n)
                raise ToolErr("save_failed") from None
        finally:
            os.close(fd)
        await self.regen(scope, cat["id"])
        await svc.audit(tctx, "file_library", "add", "id", fid(n))  # audit_log.action has no "save": "add" is the allowed verb
        if root != "none":
            self.schedule(n)
        return n, False

    def _place(self, src_path: str, fd: int, scope: str, slug: str, disk: str) -> None:
        """Move the checked file into the category dir. Identity of the final name is compared with the checked fd (G1T083-08)."""
        dfd = self._dirfd(scope, slug)
        part, copied = f".{secrets.token_hex(8)}.part", None
        try:
            os.fchmod(fd, 0o600)
            try:
                os.rename(src_path, part, dst_dir_fd=dfd)
                want = os.fstat(fd)
            except OSError as e:
                if e.errno != errno.EXDEV:
                    raise
                out = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    while chunk := os.read(fd, 1 << 20):
                        os.write(out, chunk)
                    os.fsync(out)
                    want = copied = os.fstat(out)
                finally:
                    os.close(out)
            os.rename(part, disk, src_dir_fd=dfd, dst_dir_fd=dfd)
            got = os.stat(disk, dir_fd=dfd, follow_symlinks=False)
            if (got.st_dev, got.st_ino) != (want.st_dev, want.st_ino) or not stat.S_ISREG(got.st_mode):
                with contextlib.suppress(OSError):
                    os.unlink(disk, dir_fd=dfd)
                raise OSError("swapped")
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part, dir_fd=dfd)
            raise
        finally:
            os.close(dfd)
        if copied is not None:
            with contextlib.suppress(OSError):
                os.unlink(src_path)

    def remove(self, scope: str, slug: str, disk: str) -> None:
        """Unlink through dir fds (G1T083-08); a missing file is ignored, a symlinked directory is refused."""
        try:
            dfd = self._dirfd(scope, slug)
        except FileNotFoundError:
            return
        except OSError:
            raise ToolErr("save_failed") from None
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(disk, dir_fd=dfd)
        finally:
            os.close(dfd)

    # ---- _index.md (spec 3.3)
    def _write_index(self, parts: tuple, text: str) -> None:
        dfd = self._dirfd(*parts)
        tmp = f".{secrets.token_hex(6)}.idx"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
            try:
                os.write(fd, text.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, "_index.md", src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=dfd)
            raise
        finally:
            os.close(dfd)

    async def regen(self, scope: str, cat_id: int | None = None) -> None:
        """Regenerate the top index and one category index (or all) from the database. Failure is logged, never fatal."""
        lock = self._locks.setdefault(scope, asyncio.Lock())
        db = self.ctx.db
        try:
            async with lock:
                cats = await db.fetch("SELECT c.*, (SELECT count(*) FROM library_files f WHERE f.category_id=c.id) AS n, "
                                      "(SELECT max(created_at) FROM library_files f WHERE f.category_id=c.id) AS last "
                                      "FROM library_categories c WHERE c.scope=?1 ORDER BY c.name_key", scope)
                label = "public" if scope == "public" else f"private category {scope[4:]}" if scope.startswith("cat-") else f"private channel {scope[3:]}"
                top = [f"# Library: {label}", "Generated by the bot from the database. Do not edit; changes are overwritten.", ""]
                for c in cats:
                    top.append(f"- [{md(c['name'])}]({c['slug']}/_index.md) — {c['n']} files · updated {(c['last'] or c['created_at'])[:10]}")
                self._write_index((scope,), "\n".join(top) + "\n")
                for c in cats:
                    if cat_id is not None and c["id"] != cat_id:
                        continue
                    rows = await db.fetch("SELECT * FROM library_files WHERE category_id=?1 ORDER BY id DESC", c["id"])
                    out = [f"# {md(c['name'])} ({c['slug']})", "Generated by the bot from the database. Do not edit; changes are overwritten.", ""]
                    for r in rows:
                        tags = ", ".join(json.loads(r["tags"]))
                        out.append(f"- [{fid(r['id'])} · {md(r['title'])}]({self.disk_name(r)}) — {md(r['description'])} | tags: {tags} | "
                                   f"{md(r['orig_name'])} · {r['ext']} · {human_size(r['size'])} · {r['created_at'][:10]} · "
                                   f"by {r['saved_by_agent']} for user {r['saved_by_user']} · drive: {r['drive_status']}")
                    self._write_index((scope, c["slug"]), "\n".join(out) + "\n")
        except Exception as e:
            self._log("library.index_failed", "ERROR", scope_kind="public" if scope == "public" else "private", error=type(e).__name__)

    # ---- analysis source (spec 3.5, G1T083-05)
    async def stage(self, tctx, ref: str, rd, max_bytes: int) -> dict:
        tb = self.ctx.tools_builtin
        if tb is None or not tb.allowed(tctx.agent, "file_library"):
            raise ToolErr("not_allowed")
        if not await self.ctx.settings.tool_enabled("tools.library.enabled"):
            raise ToolErr("tool_disabled")
        scope, _, _ = await self.room_scope(tctx)
        r = await self.row(parse_id(ref), scope)  # visibility first: nothing below may reveal an out-of-scope row
        if r["size"] > max_bytes:
            raise ToolErr("too_large")
        parts = (r["scope"], r["cat_slug"], self.disk_name(r))
        try:
            dfds = [os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)]
        except OSError:
            raise ToolErr("file_missing") from None
        try:
            for p in parts[:-1]:
                dfds.append(os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfds[-1]))
            sfd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfds[-1])
        except OSError:
            raise ToolErr("file_missing") from None
        finally:
            for f in dfds:
                os.close(f)
        try:
            st = os.fstat(sfd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size != r["size"]:
                raise ToolErr("file_missing")
            ddir = os.open(rd.dl, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                out = os.open("body", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=ddir)
            finally:
                os.close(ddir)
            try:
                n = 0
                while chunk := os.read(sfd, 1 << 20):
                    n += len(chunk)
                    if n > r["size"]:
                        raise ToolErr("file_missing")
                    os.write(out, chunk)
            finally:
                os.close(out)
        finally:
            os.close(sfd)
        return {"ok": True, "content_type": r["mime"], "bytes": r["size"], "final_url": ""}

    # ---- Drive copy (spec 3.6, G1T083-06)
    def schedule(self, n: int) -> None:
        try:
            t = asyncio.get_running_loop().create_task(self.drive_one(n))
        except RuntimeError:
            return
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def tick(self) -> None:
        db, now = self.ctx.db, _now()
        gen, fnd = await self.ctx.settings.get("library.drive_general"), await self.ctx.settings.get("library.drive_founder")
        if gen != "none":
            await db.execute("UPDATE library_files SET drive_status='pending', drive_next_at=?1 WHERE drive_status='not_configured' AND scope='public'", now)
        if fnd != "none":
            await db.execute("UPDATE library_files SET drive_status='pending', drive_next_at=?1 WHERE drive_status='not_configured' AND scope<>'public'", now)
        for r in await db.fetch("SELECT id FROM library_files WHERE drive_status='pending' AND drive_next_at<=?1 ORDER BY drive_next_at LIMIT ?2",
                                now, MAX_PER_TICK):
            await self.drive_one(r["id"])

    async def _drive_fail(self, r, err: str) -> None:
        n = r["drive_attempts"] + 1
        if n >= MAX_ATTEMPTS:
            await self.ctx.db.execute("UPDATE library_files SET drive_status='failed', drive_attempts=?2, drive_error=?3, drive_next_at=NULL WHERE id=?1",
                                      r["id"], n, err)
        else:
            nxt = datetime.now(timezone.utc) + timedelta(seconds=min(BACKOFF_CAP_S, BACKOFF_S * 2 ** (n - 1)))
            await self.ctx.db.execute("UPDATE library_files SET drive_attempts=?2, drive_error=?3, drive_next_at=?4 WHERE id=?1",
                                      r["id"], n, err, utc_text(nxt))
        self._log("library.drive", "WARNING", id=fid(r["id"]), status="failed" if n >= MAX_ATTEMPTS else "retry", attempt=n, error=err)

    async def drive_one(self, n: int) -> None:
        async with self._sem:
            try:
                await self._drive(n)
            except Exception as e:  # a Drive failure never fails a save
                self._log("library.drive", "ERROR", id=fid(n), status="error", attempt=0, error=type(e).__name__)

    async def _drive(self, n: int) -> None:
        db, gw = self.ctx.db, self.ctx.mcp
        r = await db.fetchrow("SELECT f.*, c.slug AS cat_slug, c.name AS cat_name, c.drive_root AS cat_root, c.drive_folder_id AS cat_folder, "
                              "c.id AS cid FROM library_files f JOIN library_categories c ON c.id=f.category_id WHERE f.id=?1", n)
        if r is None or r["drive_status"] != "pending":
            return
        scope = r["scope"]
        root = await self.ctx.settings.get("library.drive_general" if scope == "public" else "library.drive_founder")
        if root == "none":
            await db.execute("UPDATE library_files SET drive_status='not_configured', drive_next_at=NULL WHERE id=?1", n)
            return
        if r["size"] > DRIVE_INLINE_MAX:  # shortcut: inline upload only, upgrade path is the resumable upload URL
            await db.execute("UPDATE library_files SET drive_status='too_large', drive_next_at=NULL WHERE id=?1", n)
            self._log("library.drive", "WARNING", id=fid(n), status="too_large", attempt=r["drive_attempts"], error="too_large")
            return
        persona = self.ctx.personas.get(r["saved_by_agent"]) or self.ctx.personas.get(self.ctx.config.intake_persona)
        if gw is None or persona is None:
            return await self._drive_fail(r, "mcp_disabled")
        folder = r["cat_folder"]
        if folder is None or r["cat_root"] != root:
            ok, text, err = await gw.drive_host(persona, "create_drive_folder", {"folder_name": r["cat_name"], "parent_folder_id": root}, scope)
            m = _ID.findall(text) if ok else []
            if not ok or not m:
                return await self._drive_fail(r, err or "parse_failed")
            folder = m[-1]
            await db.execute("UPDATE library_categories SET drive_root=?2, drive_folder_id=?3 WHERE id=?1", r["cid"], root, folder)
        data = self.read_file(scope, r["cat_slug"], self.disk_name(r), r["size"] + 1)
        if data is None or len(data) != r["size"]:
            return await self._drive_fail(r, "file_missing")
        mime = "application/octet-stream" if r["mime"].startswith("application/vnd.google-apps") else r["mime"]
        ok, text, err = await gw.drive_host(persona, "create_drive_file", {
            "file_name": f"{fid(n)} {r['orig_name']}"[:200], "folder_id": folder, "mime_type": mime, "content_mime_type": mime,
            "base64_content": base64.b64encode(data).decode("ascii"), "base64_sha256": r["sha256"]}, scope)
        del data
        m = _ID.findall(text) if ok else []
        if not ok or not m:
            return await self._drive_fail(r, err or "parse_failed")
        link = _LINK.findall(text)
        await db.execute("UPDATE library_files SET drive_status='done', drive_file_id=?2, drive_link=?3, drive_error=NULL, drive_next_at=NULL WHERE id=?1",
                         n, m[-1], link[-1] if link and 24 <= len(link[-1]) <= 400 else None)
        self._log("library.drive", id=fid(n), status="done", attempt=r["drive_attempts"] + 1, error=None)
