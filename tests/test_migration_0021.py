"""TASK-100 T100-03: migration 0021 (document library) equals spec 2.1, keeps 0020 data, CHECKs refuse bad rows, rollback 2.2 works."""
import re
import sqlite3
import tarfile
from pathlib import Path

import pytest

from core.db.backup import backup_knowledge
from core.db.sqlite import VERSIONS_DIR, connect
from core.docs.index import SCHEMA
from core.migration.runner import migrate
from test_migration_0019 import OLD_ROWS, TS, columns, healthy, ins, query, schema, snapshot, versions

SPEC = (Path(__file__).resolve().parents[1] / "docs/specs/2026-12-27-docs-rag-spec.md").read_text()


def block(heading):
    return re.search(r"```sql\n(.*?)```", SPEC[SPEC.index(heading):], re.S).group(1)


ROLLBACK = block("### 2.2 Rollback")
SHA = "a" * 64
NEW_TABLES = {"docs_sources", "docs_versions", "docs_posts"}


def source(**kw):
    return ins("docs_sources", **{"kind": "page", "address": "https://example.org/a", "host": "example.org", "title": "A",
                                  "scope": "public", "proposed_by": "discord:1", "room_id": 1, **kw})


def upload(**kw):
    return source(**{"kind": "file", "address": None, "host": None, "orig_sha256": SHA, "orig_bytes": 10, **kw})


def version(**kw):
    return ins("docs_versions", **{"source_id": 1, "card_id": "0" * 36, "sha256": SHA, "pages": 1, "parts": 1, "bytes": 1,
                                   "est_tokens": 1, "fetched_at": TS, **kw})


DECIDED = {"decided_by": "discord:1", "decided_at": TS}


def post(**kw):
    return ins("docs_posts", **{"key": "card:1", "version_id": 1, "place": "card", "channel_id": 1, "nonce": "c" * 24, **kw})


@pytest.fixture
def up(tmp_path):
    """(path, 0020 columns, 0020 rows, 0020 schema) of a database with rows upgraded to 0021."""
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, versions(tmp_path, 20)) == 20
    c = connect(p)
    for s in (*OLD_ROWS, ins("fix_groups", system="core.x", event="Boom", token="t", level="ERROR", first_at=TS, last_at=TS)):
        c.execute(*s)
    c.commit()
    c.close()
    cols = columns(p)
    rows, sch = snapshot(p, cols), schema(p)
    assert migrate(p, versions(tmp_path, 21)) == 21
    return p, cols, rows, sch


@pytest.fixture
def db(up):
    c = connect(up[0])
    c.execute(*source())  # source 1
    yield c
    c.close()


def test_sql_equals_spec():
    assert (VERSIONS_DIR / "0021_docs.sql").read_text() == block("### 2.1 Migration 0021")
    assert SCHEMA == block("### 3.1 SQL")


def test_upgrade_from_0020_keeps_old_rows(up):
    p, cols, rows, sch = up
    healthy(p)
    assert snapshot(p, cols) == rows and any(rows.values())
    assert set(sch) <= set(schema(p))  # additive only
    assert NEW_TABLES == set(columns(p)) - set(cols)


def test_good_rows_are_accepted(db):
    for s in (upload(scope="cat-12"), source(kind="owasp", address="https://example.org/b", scope="ch-5"), version(), post(),
              version(card_id="1" * 36, status="live", live_at=TS, **DECIDED), post(key="hq:x", version_id=None, place="hq", text="hi")):
        db.execute(*s)


BAD = [
    (source, [{"kind": "x"}, {"address": "http://example.org/a"}, {"address": None}, {"host": None}, {"host": "A.org"},
              {"title": ""}, {"title": "x" * 121}, {"licence": ""}, {"scope": "private"}, {"vectors": 2},
              {"orig_sha256": SHA, "orig_bytes": 1}, {"proposed_by": "cli:x"}, {"agent_id": ""}, {"checked_at": "garbage"},
              {"next_check": "2026-01-01"}, {"fails": -1}, {"error": "x" * 61}, {"created_at": "garbage"}]),
    (upload, [{"orig_sha256": None, "orig_bytes": None}, {"orig_bytes": None}, {"orig_bytes": 0}, {"orig_sha256": "A" * 64},
              {"next_check": TS}]),
    (version, [{"card_id": "x"}, {"sha256": "a"}, {"status": "x"}, {"status": "live"}, {"status": "indexing"}, DECIDED,
               {"decided_by": "discord:1"}, {"live_at": TS}, {"pages": 0}, {"parts": 0}, {"parts": 100_001}, {"bytes": 0},
               {"est_tokens": -1}, {"changed_pct": 101}, {"auto": 2}, {"run_off": 2}, {"spent_micro": -1}, {"attempts": 6},
               {"next_at": "garbage"}, {"fetched_at": "garbage"}, {"error": "x" * 61}]),
    (post, [{"key": "a"}, {"key": "a b"}, {"place": "x"}, {"text": "hi"}, {"place": "room"}, {"version_id": None},
            {"nonce": "x"}, {"status": "x"}, {"tries": -1}, {"next_at": "garbage"}]),
]
CASES = [(make, change) for make, changes in BAD for change in changes]


@pytest.mark.parametrize("make,change", CASES, ids=[f"{m.__name__}-{i}-{'+'.join(c)}" for i, (m, c) in enumerate(CASES)])
def test_checks_refuse_bad_rows(db, make, change):
    db.execute("DELETE FROM docs_sources")
    if make in (version, post):
        db.execute(*source())
    if make is post:
        db.execute(*version())
    db.execute("SAVEPOINT s")
    db.execute(*make())  # the unchanged twin goes in, so only the change is refused
    db.execute("ROLLBACK TO s")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        db.execute(*make(**change))


def test_checks_refuse_bad_rows_across_rows(db):
    def refused(s, match="UNIQUE constraint failed"):
        with pytest.raises(sqlite3.IntegrityError, match=match):
            db.execute(*s)

    refused(source())  # same address in the same scope; another scope is another source
    db.execute(*source(scope="ch-1"))
    db.execute(*upload())
    refused(upload(title="B"))
    refused(version(source_id=99), "FOREIGN KEY constraint failed")
    n = iter(range(10))

    def v(status, **kw):
        return version(card_id=f"{next(n)}" * 36, status=status, **({} if status == "proposed" else DECIDED), **kw)

    db.execute(*v("live", live_at=TS))
    db.execute(*v("refused"))
    db.execute(*v("proposed"))
    for again in (v("live", live_at=TS), v("refused"), v("indexing"), v("failed", error="x")):
        refused(again)
    db.execute("DELETE FROM docs_versions WHERE status='proposed'")
    refused(v("failed"), "CHECK constraint failed")


def test_delete_of_a_source_cascades(db):
    for s in (version(), post(), post(key="hq:x", version_id=None, place="hq", text="hi")):
        db.execute(*s)
    db.execute("DELETE FROM docs_sources")
    assert [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("docs_versions", "docs_posts")] == [0, 1]


def test_rollback_then_upgrade_again(up, tmp_path):
    p, cols, rows, sch = up
    c = connect(p)
    for s in (source(), version(), post(), ins("settings", key="docs.enabled", value="on", updated_by="cli:test")):
        c.execute(*s)
    c.commit()
    c.executescript(ROLLBACK)
    c.close()
    healthy(p)
    assert schema(p) == sch and snapshot(p, cols) == rows
    assert query(p, "SELECT max(version) FROM schema_version") == [(20,)]
    assert migrate(p, versions(tmp_path, 21)) == 21
    healthy(p)


def test_originals_are_in_daily_backup_and_index_is_not(tmp_path):
    knowledge, data = tmp_path / "knowledge", tmp_path / "data"
    (knowledge / ".docs").mkdir(parents=True)
    (knowledge / ".docs" / "D1.bin").write_bytes(b"original")
    (data / "docs").mkdir(parents=True, mode=0o700)
    data.chmod(0o700)
    (data / "docs" / "index.db").write_bytes(b"derived")
    with tarfile.open(backup_knowledge(str(knowledge), str(data / "backups"))) as t:
        assert sorted(t.getnames()) == [".docs", ".docs/D1.bin"]
