"""TASK-100 T100-03: the index file (spec 3) and G1T100-09 (damage by SQLite's code)."""
import hashlib
import os
import sqlite3

import pytest
import pytest_asyncio

from core.db.sqlite import DbError
from core.docs import index as I

SHA, SHA2 = "a" * 64, "b" * 64
MODEL = "gemini-embedding-2"


def part(i, body=None, **kw):
    body = body or f"password storage number{i}"
    return {"page": "p" * 12, "sec": f"{i:012d}", "n": 0, "ord": i, "url": None, "title": "T", "head": "H", "body": body,
            "hash": hashlib.sha256(body.encode()).digest(), **kw}


THAI_BODY = "การเก็บรหัสผ่าน"


@pytest.fixture
def path(tmp_path):
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    return str(d / "docs" / "index.db")


@pytest_asyncio.fixture
async def idx(path):
    x = await I.Index.open(path)
    yield x
    await x.close()


def sql(path, *statements):
    c = sqlite3.connect(path, autocommit=True)
    try:
        for s in statements:
            c.execute(s)
    finally:
        c.close()


async def match(x, table, word):
    """rowids straight from the FTS table: a join to `parts` would hide words left behind."""
    return [r["rowid"] for r in await x.db.fetch(f"SELECT rowid FROM {table} WHERE {table} MATCH ?1", f'"{word}"')]


async def write(x, ver, sha, parts):
    await x.begin(ver, sha)
    await x.add(ver, parts)
    await x.finish(ver)


async def reopen(path):
    x = await I.Index.open(path)
    damaged, left = x.damaged, await x.versions()
    await x.close()
    return damaged, left


async def made(path, *parts):
    x = await I.Index.open(path)
    await write(x, 1, SHA, parts or [part(1), part(2, THAI_BODY)])
    await x.close()


async def test_index_missing_is_created(path, idx):
    assert idx.damaged is None and await idx.versions() == set()
    assert os.stat(path).st_mode & 0o777 == 0o600 and os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
    assert await idx.db.fetchval("SELECT v FROM meta WHERE k='schema'") == "1"


async def test_index_kept_when_healthy(path):
    await made(path)
    assert await reopen(path) == (None, {1})


async def test_empty_file_is_filled_without_a_damage_report(path):
    await (await I.Index.open(path)).close()
    os.unlink(path)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    assert await reopen(path) == (None, set())


async def test_index_damaged_is_rebuilt(path):
    await made(path)
    with open(path, "r+b") as f:
        f.write(b"not a database " * 300)
    for ext in ("-wal", "-shm"):
        if os.path.exists(path + ext):
            os.unlink(path + ext)
    damaged, left = await reopen(path)
    assert damaged and left == set()


@pytest.mark.parametrize("statement", ["UPDATE meta SET v='2' WHERE k='schema'", "DROP TABLE meta", "DROP TABLE parts_th"])
async def test_index_of_another_schema_is_rebuilt(path, statement):
    await made(path)
    sql(path, statement)
    damaged, left = await reopen(path)
    assert damaged and left == set()


async def test_missing_content_row_is_damage(path):
    await made(path)
    sql(path, "DELETE FROM parts WHERE id=1")  # its words stay: quick_check says ok
    c = sqlite3.connect(path)
    with pytest.raises(sqlite3.DatabaseError) as e:
        c.execute("SELECT * FROM parts_en WHERE parts_en MATCH 'password'").fetchall()
    c.close()
    assert I.is_damage(e.value)
    damaged, left = await reopen(path)
    assert damaged and left == set()


def test_only_damage_codes_are_damage():
    def err(code):
        e = sqlite3.DatabaseError("database disk image is malformed")
        e.sqlite_errorcode = code
        return e

    assert [I.is_damage(err(c)) for c in (11, 26, 267, 1, 5, 13, 19)] == [True, True, True, False, False, False, False]
    assert not I.is_damage(ValueError("malformed"))


async def test_full_disk_at_open_keeps_the_file(path, monkeypatch):
    await made(path)

    def full(_path):
        e = sqlite3.OperationalError("database or disk is full")
        e.sqlite_errorcode = 13
        raise e

    real = I._load
    monkeypatch.setattr(I, "_load", full)
    with pytest.raises(sqlite3.OperationalError):
        await I.Index.open(path)
    monkeypatch.setattr(I, "_load", real)
    assert await reopen(path) == (None, {1})


async def test_unsafe_file_is_refused_not_deleted(path):
    await made(path)
    os.chmod(path, 0o644)
    for rebuild in (False, True):
        with pytest.raises(DbError, match="db_path_invalid"):
            await I.Index.open(path, rebuild=rebuild)
    assert os.path.getsize(path)


async def test_forced_rebuild(path):
    await made(path)
    x = await I.Index.open(path, rebuild=True)
    assert await x.versions() == set()
    await x.close()


async def test_index_reused_version_id_is_not_ready(idx):
    await write(idx, 1, SHA, [part(1)])
    assert await idx.ready({1: SHA, 2: SHA}) == {1}
    assert await idx.ready({1: SHA2}) == set()


async def test_unfinished_version_is_not_ready_and_is_written_again(idx):
    await idx.begin(1, SHA)
    await idx.add(1, [part(i) for i in range(I.ADD_BATCH + 1)])
    assert await idx.ready({1: SHA}) == set() and await idx.versions() == {1}
    await write(idx, 1, SHA, [part(1)])
    assert await idx.ready({1: SHA}) == {1} and await idx.db.fetchval("SELECT count(*) FROM parts") == 1


async def test_delete_leaves_no_words(path):
    x = await I.Index.open(path)
    n = I.DELETE_BATCH + I.ADD_BATCH + 1  # more than one batch of each
    await write(x, 1, SHA, (part(i, THAI_BODY + str(i) if i % 2 else None) for i in range(n)))
    await write(x, 2, SHA2, [part(1), part(2, "keepme " + THAI_BODY)])
    assert len(await match(x, "parts_en", "password")) == n // 2 + 1 + 1
    assert len(await match(x, "parts_th", "รหัส")) == n // 2 + 1 and await match(x, "parts_th", "password") == []
    assert await x.db.fetchval("SELECT count(*) FROM parts WHERE th=1") == n // 2 + 1
    for r in await x.db.fetch("SELECT hash FROM parts"):
        await x.add_vector(r["hash"], MODEL, [0.5] * 768)
    await x.delete(1)
    kept = [r["id"] for r in await x.db.fetch("SELECT id FROM parts ORDER BY id")]
    assert await match(x, "parts_en", "password") == kept[:1] and await match(x, "parts_th", "รหัส") == kept[1:]
    assert await x.versions() == {2} and await x.db.fetchval("SELECT count(*) FROM vectors") == 2
    await x.close()
    assert (await reopen(path))[0] is None  # both integrity checks pass


async def test_missing_vectors_one_call_per_hash(idx):
    await write(idx, 1, SHA, [part(1, "same"), part(2, "same"), part(3, "other"), part(4, "refused"), part(5, "refused")])
    got = await idx.missing_vectors(1, MODEL, 10)
    assert [r["body"] for r in got] == ["same", "other", "refused"]
    await idx.add_vector(got[0]["hash"], MODEL, [1.0] * 768)
    await idx.skip(got[2]["id"])
    assert [r["body"] for r in await idx.missing_vectors(1, MODEL, 10)] == ["other"]
    assert len(await idx.missing_vectors(1, "another-model", 1)) == 1
    await write(idx, 1, SHA, [part(1, "same")])  # written again: the paid vector is still there
    assert await idx.missing_vectors(1, MODEL, 10) == []


def test_quantize():
    bits, v8 = I.quantize([2.0, -1.0, 0.0, 1.0] + [-2.0] * 764)
    assert len(bits) == 96 and bits[0] == 0b10010000 and not any(bits[1:])
    assert memoryview(v8).cast("b").tolist()[:5] == [127, -64, 0, 64, -127]
