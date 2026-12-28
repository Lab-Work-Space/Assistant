"""Sources of the document library (TASK-100 spec 4, 5; G1T100-02, 06, 14): guarded download, sandboxed parse, the hashed text
package and the originals of uploads. Only the host fetches; only the child parses. Errors are `ToolErr(<token>)`."""
import asyncio
import contextlib
import gzip
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
import zlib
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from core.code.checks import read_under
from core.config import PROJECT_ROOT
from core.docs.split import one_line
from core.functions.logs.masking import mask_secrets
from core.library.service import clean_name
from core.tools_builtin import net
from core.tools_builtin.service import SLOT_WAIT_S, ToolErr

MB = 1 << 20
PARSE_DIR = str(PROJECT_ROOT / "core" / "docs" / "parse")
PYPDF_DIR = str(PROJECT_ROOT / "tools" / "analysis" / "PDF" / "vendor")
ORIGINALS_CAP = 40 * MB  # the off-host backup reads the knowledge archive into memory
CHILD_RSS_MB, FSIZE_MB = 512, 130


class Source(NamedTuple):
    limit: int          # download bytes
    timeout_s: float    # download wall time
    fetch_cpu_s: int
    parse_s: float
    parse_cpu_s: int
    text_cap: int       # text in one package
    file_cap: int       # unpacked package
    redirects: int
    url: str | None = None
    hosts: tuple[str, ...] | None = None
    title: str | None = None
    licence: str | None = None
    prefix: str | None = None  # every page address of a collection starts with this


SOURCES = {
    "page": Source(25 * MB, 60, 15, 60, 40, 25 * MB, 32 * MB, 5),
    "file": Source(20 * MB, 60, 15, 60, 40, 25 * MB, 32 * MB, 0),
    "owasp": Source(40 * MB, 180, 15, 180, 120, 25 * MB, 64 * MB, 2,
                    "https://codeload.github.com/OWASP/CheatSheetSeries/tar.gz/refs/heads/master", ("codeload.github.com",),
                    "OWASP Cheat Sheet Series", "CC-BY-SA-4.0", "https://cheatsheetseries.owasp.org/cheatsheets/"),
    "claude": Source(120 * MB, 180, 60, 180, 120, 40 * MB, 64 * MB, 2,
                     "https://platform.claude.com/llms-full.txt", ("platform.claude.com",),
                     "Claude documentation", None, "https://platform.claude.com/docs/en/"),
}
LINE_CAP, PAGE_CAP = 64 * MB, 3000
# G2T100-06: the only shape the child writes, checked before the parser builds any object. A length limit cannot do this:
# one honest page is a line of 25 MiB, and a much shorter line of empty lists takes 26 times its size.
_STR = rb'"(?:[^"\\]++|\\.)*+"'
_LINE = re.compile(rb'\{"k": S, "u": (?:null|S), "t": S, "b": S\}\n?'.replace(b"S", _STR))


class Page(NamedTuple):
    key: str
    url: str | None
    title: str
    text: str


@dataclass
class Fetched:
    kind: str
    address: str | None  # final address; None for an upload
    host: str | None
    title: str
    licence: str | None
    sha256: str          # of the uncompressed package lines
    pages: int
    text_bytes: int
    tmp: str             # package file name until `keep`
    orig_sha256: str | None = None
    orig_bytes: int | None = None
    orig_tmp: str | None = None


def check_address(url: str) -> str:
    """-> the final, printable form. https only, no address that holds a secret (G1T100-14)."""
    try:
        norm, _, _, scheme = net.check_url(url)
    except ValueError as e:
        raise ToolErr(str(e)) from None
    if scheme != "https":
        raise ToolErr("https_only")
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in norm) or mask_secrets(url) != url or mask_secrets(norm) != norm:
        raise ToolErr("invalid_source")
    norm = one_line(norm.replace("|", "%7C")).replace(" ", "%20")
    if not 10 <= len(norm) <= 500:
        raise ToolErr("invalid_source")
    return norm


@contextlib.contextmanager
def _dir(base: str, *parts: str):
    """fd of base/parts, made 0700 when missing, O_NOFOLLOW at every step under base."""
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for p in parts:
            with contextlib.suppress(FileExistsError):
                os.mkdir(p, 0o700, dir_fd=fd)
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nfd
        yield fd
    finally:
        os.close(fd)


def _write(dfd: int, name: str, data: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _parse_package(dfd: int, name: str, src: Source, address: str | None) -> tuple[list[Page], str, int]:
    """The package was written by the process that read hostile input: bounded, one line at a time, checked (G1T100-06)."""
    pages, keys, digest, total, text = [], set(), hashlib.sha256(), 0, 0
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ToolErr("parse_failed")
            with gzip.GzipFile(fileobj=f) as z:
                while line := z.readline(min(LINE_CAP, src.file_cap - total) + 1):
                    total += len(line)
                    if len(line) > LINE_CAP or total > src.file_cap or len(pages) >= PAGE_CAP:
                        raise ToolErr("parse_failed")
                    digest.update(line)
                    if not _LINE.fullmatch(line):
                        raise ToolErr("parse_failed")
                    o = json.loads(line)
                    if not isinstance(o, dict) or set(o) != {"k", "u", "t", "b"}:
                        raise ToolErr("parse_failed")
                    k, u, t, b = o["k"], o["u"], o["t"], o["b"]
                    if not (isinstance(k, str) and 0 < len(k) <= 300 and one_line(k) == k and k not in keys and isinstance(t, str) and len(t) <= 300 and isinstance(b, str)):
                        raise ToolErr("parse_failed")
                    if src.prefix is None:
                        ok = u == address
                    else:
                        ok = isinstance(u, str) and u.startswith(src.prefix) and len(u) <= 500 and "|" not in u and one_line(u) == u and " " not in u
                    if not ok:
                        raise ToolErr("parse_failed")
                    text += len(b.encode("utf-8", "replace"))
                    if text > src.text_cap:
                        raise ToolErr("too_large")
                    keys.add(k)  # a repeated key would give two parts the same id
                    pages.append(Page(k, u, one_line(t), b))
    except (OSError, EOFError, zlib.error, ValueError, RecursionError):
        raise ToolErr("parse_failed") from None
    if not pages:
        raise ToolErr("no_text")
    return pages, digest.hexdigest(), text


class DocsFiles:
    def __init__(self, data_dir, knowledge_dir, tools, library):
        """`data_dir`: folder of DATABASE_PATH. `tools`: ctx.tools_builtin. `library`: ctx.library."""
        self.data, self.knowledge = os.path.realpath(str(data_dir)), os.path.realpath(str(knowledge_dir))
        self.tools, self.library = tools, library
        self._one = asyncio.Lock()  # one fetch at a time

    async def fetch(self, kind: str, *, url: str | None = None, attachment=None, saved: tuple | None = None,
                    original: int | None = None, redirects: int | None = None) -> Fetched:
        """Download (or take an upload), parse, check and hold the package under a temporary name; `keep` or `discard` it.
        page: `url`. file: one of `attachment` (AttachmentRef), `saved` (tctx, "F00042"), `original` (source id, parsed again).
        owasp, claude: nothing. `redirects=0` for the refresh of a page: a redirect gives `address_moved` (G1T100-05)."""
        src = SOURCES[kind]
        url = src.url or url
        if (kind == "file") != (url is None) or (kind == "file") != (sum(x is not None for x in (attachment, saved, original)) == 1):
            raise ToolErr("invalid_source")
        if url is not None:
            url = check_address(url)
        try:
            await asyncio.wait_for(self._one.acquire(), SLOT_WAIT_S)
        except asyncio.TimeoutError:
            raise ToolErr("busy") from None
        try:
            async with self.library.reserve(3 * src.limit):
                with self.tools.rundir(work=True) as rd:
                    return await self._run(rd, kind, src, url, attachment, saved, original, redirects)
        finally:
            self._one.release()

    async def _run(self, rd, kind, src, url, attachment, saved, original, redirects) -> Fetched:
        address, info = None, {}
        if url is not None:
            hops = src.redirects if redirects is None else redirects
            # no `urls`: an address from a document never becomes openable (G1T100-13)
            info = await net.fetch(url, rd.root, max_bytes=src.limit, max_redirects=hops, allow_hosts=src.hosts,
                                   extra={"https_only": True}, timeout_s=src.timeout_s, cpu_s=src.fetch_cpu_s)
            if info.get("ok"):
                address = check_address(info.get("final_url", ""))
        elif attachment is not None:
            if attachment.size > src.limit:
                raise ToolErr("too_large")
            info = await net.fetch(attachment.url, rd.root, max_bytes=src.limit, max_redirects=0, allow_hosts=net.DISCORD_CDN,
                                   timeout_s=src.timeout_s, cpu_s=src.fetch_cpu_s)
        elif saved is not None:
            info = await self.library.stage(saved[0], saved[1], rd, src.limit)
        else:
            data = read_under(os.path.join(self.knowledge, ".docs"), (f"D{int(original)}.bin",), src.limit + 1, binary=True)
            if data is None:
                raise ToolErr("file_missing")
            with _dir(rd.dl) as dfd:
                _write(dfd, "body", data)
            info = {"ok": True}
        if not info.get("ok"):
            err = str(info.get("error") or "fetch_failed")
            raise ToolErr("address_moved" if redirects == 0 and err == "too_many_redirects" else err)
        name = attachment.filename if attachment is not None else unquote(urlsplit(address).path.rsplit("/", 1)[-1]) if address else ""
        await self._parse(rd, kind, src, {"url": address if kind == "page" else None, "content_type": info.get("content_type"),
                                          "charset": info.get("charset"), "name": name[-200:]})
        got = await self._take(rd, src, address if kind == "page" else None)
        pages, sha, text_bytes, tmp = got
        host = urlsplit(address).hostname if address else None
        title = src.title or clean_name(pages[0].title, clean_name(name, host or "document"))
        out = Fetched(kind, address, host, title, src.licence, sha, len(pages), text_bytes, tmp)
        if kind == "file" and original is None:
            try:
                await asyncio.to_thread(self._hold_original, rd, src, out)
            except BaseException:
                self.discard(out)
                raise
        return out

    async def _parse(self, rd, kind, src, extra) -> None:
        sem = self.tools._sem["read"]  # a parse is one of the built-in tools' read jobs (G1T100-06)
        try:
            await asyncio.wait_for(sem.acquire(), SLOT_WAIT_S)
        except asyncio.TimeoutError:
            raise ToolErr("busy") from None
        try:
            await self.tools.parse(rd, PARSE_DIR, kind, "", {**extra, "root": rd.dl, "work": rd.work, "vendor": PYPDF_DIR},
                                   read=(rd.dl, PYPDF_DIR), timeout=src.parse_s, cpu_s=src.parse_cpu_s, fsize_mb=FSIZE_MB,
                                   rss_mb=CHILD_RSS_MB)
        except ToolErr as e:
            raise ToolErr("parse_failed" if e.token.startswith("parse_failed") else e.token) from None
        finally:
            sem.release()

    async def _take(self, rd, src, address):
        """Copy the child's package out of the run folder, then check our own copy."""
        def work():
            data = read_under(rd.work, ("pkg.jsonl.gz",), src.file_cap + 1, binary=True)
            if data is None or len(data) > src.file_cap:
                raise ToolErr("parse_failed")
            tmp = ".tmp-" + secrets.token_hex(12)
            with _dir(self.data, "docs", "pkg") as dfd:
                try:
                    _write(dfd, tmp, data)
                    return (*_parse_package(dfd, tmp, src, address), tmp)
                except BaseException:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(tmp, dir_fd=dfd)
                    raise
        return await asyncio.to_thread(work)

    def _hold_original(self, rd, src, out: Fetched) -> None:
        data = read_under(rd.dl, ("body",), src.limit + 1, binary=True)
        if data is None or len(data) > src.limit:
            raise ToolErr("fetch_failed")
        with _dir(self.knowledge, ".docs") as dfd:
            used = sum(os.stat(n, dir_fd=dfd, follow_symlinks=False).st_size for n in os.listdir(dfd))
            if used + len(data) > ORIGINALS_CAP:
                raise ToolErr("originals_full")
            out.orig_tmp = ".tmp-" + secrets.token_hex(12)
            _write(dfd, out.orig_tmp, data)
        out.orig_sha256, out.orig_bytes = hashlib.sha256(data).hexdigest(), len(data)

    def _move(self, base: str, parts: tuple, old: str, new: str) -> None:
        with _dir(base, *parts) as dfd:
            os.rename(old, new, src_dir_fd=dfd, dst_dir_fd=dfd)
            os.fsync(dfd)

    def _remove(self, base: str, parts: tuple, name: str) -> None:
        with _dir(base, *parts) as dfd, contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=dfd)

    def keep(self, got: Fetched, version_id: int, source_id: int | None = None) -> None:
        """Give the held files their names, once the rows exist. `source_id` is needed for an upload."""
        self._move(self.data, ("docs", "pkg"), got.tmp, f"{int(version_id)}.jsonl.gz")
        if got.orig_tmp:
            self._move(self.knowledge, (".docs",), got.orig_tmp, f"D{int(source_id)}.bin")

    def discard(self, got: Fetched) -> None:
        self._remove(self.data, ("docs", "pkg"), got.tmp)
        if got.orig_tmp:
            self._remove(self.knowledge, (".docs",), got.orig_tmp)

    def delete_package(self, version_id: int) -> None:
        self._remove(self.data, ("docs", "pkg"), f"{int(version_id)}.jsonl.gz")

    def delete_original(self, source_id: int) -> None:
        self._remove(self.knowledge, (".docs",), f"D{int(source_id)}.bin")

    def read_package(self, version_id: int, sha256: str, kind: str, address: str | None = None) -> list[Page]:
        """Pages of a stored version, only when the text still has this hash; else `package_changed` (also when it is gone).
        `address` is the source address of a `page`. Blocking: call it with asyncio.to_thread."""
        try:
            with _dir(self.data, "docs", "pkg") as dfd:
                pages, sha, _ = _parse_package(dfd, f"{int(version_id)}.jsonl.gz", SOURCES[kind], address if kind == "page" else None)
        except ToolErr:
            raise ToolErr("package_changed") from None
        if sha != sha256:
            raise ToolErr("package_changed")
        return pages

    def read_held(self, got: Fetched, kind: str) -> list[Page]:
        """Pages of a package that `fetch` holds and `keep` has not named yet. Blocking."""
        with _dir(self.data, "docs", "pkg") as dfd:
            pages, sha, _ = _parse_package(dfd, got.tmp, SOURCES[kind], got.address if kind == "page" else None)
        if sha != got.sha256:
            raise ToolErr("package_changed")
        return pages

    def sweep(self, version_ids) -> None:
        """At start only (no fetch is running): drop temporary files and packages without a row."""
        keep = {f"{int(v)}.jsonl.gz" for v in version_ids}
        for base, parts, gone in ((self.data, ("docs", "pkg"), lambda n: n not in keep),
                                  (self.knowledge, (".docs",), lambda n: n.startswith(".tmp-"))):
            with _dir(base, *parts) as dfd:
                for n in os.listdir(dfd):
                    if gone(n):
                        os.unlink(n, dir_fd=dfd)
