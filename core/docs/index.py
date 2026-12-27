"""The index file of the document library (TASK-100 spec 3): a derived, rebuildable SQLite file beside the main database.
No logging here: the service (core.docs.service) logs from `Index.damaged` and from what `open` raises."""
import asyncio
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from itertools import batched

from core.db.sqlite import Database, DbError, connect, validate_db_path

SCHEMA = """\
CREATE TABLE meta (k TEXT NOT NULL PRIMARY KEY, v TEXT NOT NULL) STRICT;
INSERT INTO meta (k, v) VALUES ('schema', '1');
CREATE TABLE vers (
  id     INTEGER PRIMARY KEY,
  sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
  done   INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0,1))
) STRICT;
CREATE TABLE parts (
  id    INTEGER PRIMARY KEY,
  ver   INTEGER NOT NULL REFERENCES vers (id),
  page  TEXT NOT NULL CHECK (length(page) = 12),
  sec   TEXT NOT NULL CHECK (length(sec) = 12),
  n     INTEGER NOT NULL CHECK (n >= 0),
  ord   INTEGER NOT NULL CHECK (ord >= 0),
  url   TEXT,
  title TEXT NOT NULL,
  head  TEXT NOT NULL,
  body  TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 2500),
  th    INTEGER NOT NULL CHECK (th IN (0,1)),
  hash  BLOB NOT NULL CHECK (length(hash) = 32),
  skip  INTEGER NOT NULL DEFAULT 0 CHECK (skip IN (0,1)),
  UNIQUE (ver, sec, n)
) STRICT;
CREATE INDEX parts_page_idx ON parts (ver, page, ord);
CREATE INDEX parts_hash_idx ON parts (hash);
CREATE VIRTUAL TABLE parts_en USING fts5(title, head, body, content='parts', content_rowid='id', tokenize='porter unicode61');
CREATE VIRTUAL TABLE parts_th USING fts5(title, head, body, content='parts', content_rowid='id', tokenize='trigram');
CREATE TABLE vectors (
  hash  BLOB NOT NULL CHECK (length(hash) = 32),
  model TEXT NOT NULL CHECK (length(model) BETWEEN 1 AND 64),
  bits  BLOB NOT NULL CHECK (length(bits) = 96),
  v8    BLOB NOT NULL CHECK (length(v8) = 768),
  PRIMARY KEY (hash, model)
) STRICT, WITHOUT ROWID;
"""
ADD_BATCH, DELETE_BATCH = 200, 500
THAI = re.compile("[\u0e00-\u0e7f]{3}")
DAMAGE = (11, 26)  # SQLITE_CORRUPT, SQLITE_NOTADB
# at open also SQLITE_ERROR (other schema). Full disk, I/O and lock errors keep the file: its vectors cost money.
REBUILD_AT_OPEN = (1, *DAMAGE)


def _code(e: BaseException) -> int:
    return getattr(e, "sqlite_errorcode", 0) & 255


def is_damage(e: BaseException) -> bool:
    """A damaged index seen during use: decided by SQLite's code, not by its text (G1T100-09)."""
    return isinstance(e, sqlite3.DatabaseError) and _code(e) in DAMAGE


def quantize(values) -> tuple[bytes, bytes]:
    """(bits, v8): bit i set when value i > 0, first value highest; v8 = signed bytes scaled to the largest value."""
    bits = int("".join("1" if v > 0 else "0" for v in values), 2).to_bytes(len(values) // 8, "big")
    top = max(map(abs, values)) or 1.0
    return bits, bytes(round(v * 127 / top) & 255 for v in values)


def _connect(path: str) -> sqlite3.Connection:
    try:
        return connect(path, create=True)
    except DbError as e:
        if e.code != "db_pragma_failed":
            raise
        raw = sqlite3.connect(path)  # connect() hides SQLite's code; this raises it for a file that is not a database
        try:
            raw.execute("SELECT count(*) FROM sqlite_master")
        finally:
            raw.close()
        raise


def _load(path: str) -> sqlite3.Connection:
    """Connect, create the schema in an empty file, check it. Closes the connection on any failure."""
    conn = _connect(path)
    try:
        if not conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            conn.executescript(f"BEGIN IMMEDIATE;\n{SCHEMA}COMMIT;")
        ok = conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        if not ok or conn.execute("SELECT v FROM meta WHERE k='schema'").fetchone() != ("1",):
            raise sqlite3.DatabaseError("index_check")
        # rank 1 compares the words with `parts`; parts_th holds only the Thai rows, so it cannot be compared
        conn.execute("INSERT INTO parts_en(parts_en, rank) VALUES ('integrity-check', 1)")
        conn.execute("INSERT INTO parts_th(parts_th) VALUES ('integrity-check')")
        conn.execute("""SELECT rowid FROM parts_en WHERE parts_en MATCH '"x"' LIMIT 1""").fetchall()
    except BaseException:
        conn.close()
        raise
    return conn


def _remove(path: str) -> None:
    validate_db_path(path)
    for ext in ("", "-wal", "-shm"):
        if os.path.lexists(path + ext):
            os.unlink(path + ext)


def _open(path: str, rebuild: bool):  # index thread only -> (connection, name of the error that made it rebuild)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if rebuild:
        _remove(path)
    try:
        return _load(path), None
    except sqlite3.DatabaseError as e:
        if e.args != ("index_check",) and _code(e) not in REBUILD_AT_OPEN:
            raise
        _remove(path)
        return _load(path), type(e).__name__


def _close_late(opening) -> None:
    if not opening.cancelled() and opening.exception() is None:
        opening.result()[0].close()


class Index:
    """Its own thread and lock, so a build does not block the main database. Reads go through `db`."""

    def __init__(self, db: Database, damaged: str | None):
        self.db, self.damaged = db, damaged

    @classmethod
    async def open(cls, path: str, rebuild: bool = False) -> "Index":
        """Create, check or rebuild. Raises sqlite3.Error, DbError or OSError when no index can be made.
        `rebuild=True` deletes the file first: for damage seen during use (close the old Index before)."""
        ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docs-index")
        opening = ex.submit(_open, path, rebuild)
        try:
            conn, damaged = await asyncio.wrap_future(opening)
        except BaseException:
            ex.submit(_close_late, opening)  # a cancelled wait does not stop the thread; SQLite closes only there
            ex.shutdown(wait=False)
            raise
        return cls(Database(conn, ex), damaged)

    async def close(self) -> None:
        await self.db.close()

    async def versions(self) -> set[int]:
        return {r["id"] for r in await self.db.fetch("SELECT id FROM vers")}

    async def ready(self, live: dict[int, str]) -> set[int]:
        """Of {version id: sha256} from the main database, the ids whose words are all written for that hash."""
        rows = await self.db.fetch("SELECT id, sha256 FROM vers WHERE done = 1")
        return {r["id"] for r in rows if live.get(r["id"]) == r["sha256"]}

    async def begin(self, ver: int, sha256: str) -> None:
        """Start (or start again) the words of a version: then `add` as often as needed, then `finish`."""
        await self._drop(ver)  # vectors stay: a part with the same hash is not paid for twice
        await self.db.execute("INSERT INTO vers (id, sha256) VALUES (?1, ?2)", ver, sha256)

    async def add(self, ver: int, parts) -> None:
        """`parts`: mappings with page, sec, n, ord, url, title, head, body, hash (32 bytes). Build them off the event
        loop before the call (G1T100-07): a lazy generator would do its work here, on the loop."""
        for batch in batched(parts, ADD_BATCH):
            async with self.db.transaction() as tx:
                ids = [await tx.fetchval(
                    "INSERT INTO parts (ver, page, sec, n, ord, url, title, head, body, th, hash)"
                    " VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11) RETURNING id",
                    ver, p["page"], p["sec"], p["n"], p["ord"], p["url"], p["title"], p["head"], p["body"],
                    int(any(THAI.search(p[k]) for k in ("title", "head", "body"))), p["hash"]) for p in batch]
                for table, only in (("parts_en", ""), ("parts_th", " AND th = 1")):
                    await tx.execute(f"INSERT INTO {table} (rowid, title, head, body) SELECT id, title, head, body"
                                     f" FROM parts WHERE id BETWEEN ?1 AND ?2{only}", ids[0], ids[-1])
            await asyncio.sleep(0)

    async def finish(self, ver: int) -> None:
        """All parts are in: the version can be `ready`."""
        await self.db.execute("UPDATE vers SET done = 1 WHERE id = ?1", ver)

    async def delete(self, ver: int) -> None:
        """Remove a version, its words, and the vectors no other part uses."""
        await self._drop(ver)
        await self.db.execute("DELETE FROM vectors WHERE hash NOT IN (SELECT hash FROM parts)")

    async def _drop(self, ver: int) -> None:
        await self.db.execute("UPDATE vers SET done = 0 WHERE id = ?1", ver)  # not ready while it is being emptied
        while ids := [r["id"] for r in await self.db.fetch(
                "SELECT id FROM parts WHERE ver = ?1 ORDER BY id LIMIT ?2", ver, DELETE_BATCH)]:
            async with self.db.transaction() as tx:
                # FTS rows first; deleting a row that parts_th never had would damage it
                for table, only in (("parts_en", ""), ("parts_th", " AND th = 1")):
                    await tx.execute(f"INSERT INTO {table} ({table}, rowid, title, head, body) SELECT 'delete', id, title,"
                                     f" head, body FROM parts WHERE id BETWEEN ?1 AND ?2 AND ver = ?3{only}",
                                     ids[0], ids[-1], ver)
                await tx.execute("DELETE FROM parts WHERE id BETWEEN ?1 AND ?2 AND ver = ?3", ids[0], ids[-1], ver)
            await asyncio.sleep(0)
        await self.db.execute("DELETE FROM vers WHERE id = ?1", ver)

    async def missing_vectors(self, ver: int, model: str, limit: int) -> list[dict]:
        """Parts of a version that need a call: one per hash, {id, title, head, body, hash}."""
        return await self.db.fetch(
            "SELECT min(id) AS id, title, head, body, hash FROM parts p WHERE ver = ?1 AND skip = 0 AND NOT EXISTS"
            " (SELECT 1 FROM vectors v WHERE v.hash = p.hash AND v.model = ?2) GROUP BY hash ORDER BY id LIMIT ?3",
            ver, model, limit)

    async def add_vector(self, hash: bytes, model: str, values: list[float]) -> None:
        await self.db.execute("INSERT OR REPLACE INTO vectors (hash, model, bits, v8) VALUES (?1, ?2, ?3, ?4)",
                              hash, model, *quantize(values))

    async def skip(self, part_id: int) -> None:
        """A part the embedding service refused: never sent again."""
        await self.db.execute("UPDATE parts SET skip = 1 WHERE hash = (SELECT hash FROM parts WHERE id = ?1)", part_id)
