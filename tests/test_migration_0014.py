"""TASK-083: migration 0014 (library_categories, library_files): equals the spec text, refuses garbage (spec 5.3)."""
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-12-03-file-library-spec.md"
SC = "cat-" + "9" * 17
CAT = {"scope": "public", "slug": "job-a", "name": "Job A", "name_key": "job a", "created_by_user": 1}
FILE = {"category_id": 1, "scope": "public", "ext": "pdf", "orig_name": "a.pdf", "mime": "application/pdf", "title": "t", "size": 1,
        "sha256": "a" * 64, "source": "attachment", "saved_by_user": 1, "saved_by_agent": "praw", "room_id": 5, "run_id": "b" * 32}


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v13"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 13:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 13
    c = connect(p)
    n13 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    c.close()
    assert migrate(p) == HEAD >= 14
    c = connect(p)
    yield c, n13
    c.close()


def ins(c, table, **over):
    base = CAT if table == "library_categories" else FILE
    r = {**base, **over}
    c.execute(f"INSERT INTO {table} ({','.join(r)}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))


def test_sql_equals_spec():
    s = SPEC.read_text()
    sec = s[s.index("### 5.3 Migration 0014"):]
    sql = re.search(r"```sql\n(.*?)```", sec, re.S).group(1)
    assert (VERSIONS_DIR / "0014_file_library.sql").read_text() == sql


def test_two_tables_integrity_and_defaults(db):
    c, n13 = db
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n13 + 17
    assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    ins(c, "library_categories")
    ins(c, "library_files")
    r = c.execute("SELECT drive_status, drive_attempts, tags FROM library_files").fetchone()
    assert tuple(r) == ("pending", 0, "[]")


@pytest.mark.parametrize("over", [
    {"scope": "private"}, {"scope": "cat-0123"}, {"scope": "cat-" + "9" * 16}, {"scope": "cat-" + "9" * 21}, {"scope": "ch-" + "9" * 21},
    {"scope": "cat-" + "9" * 16 + "x"}, {"slug": "Upper"}, {"slug": "-x"}, {"slug": "a/b"}, {"slug": ""}, {"slug": "x" * 41},
    {"name": ""}, {"name": "x" * 61}, {"name_key": ""}, {"created_by_user": 0},
    {"drive_root": "short", "drive_folder_id": "short"}, {"drive_root": "a b c d e f g h i", "drive_folder_id": "abcdefghij"},
    {"drive_root": "abcdefghij"},  # root without folder id
    {"created_at": "garbage"},
])
def test_category_garbage_refused(db, over):
    with pytest.raises(sqlite3.IntegrityError):
        ins(db[0], "library_categories", **over)


@pytest.mark.parametrize("over", [
    {"scope": "x"}, {"ext": "PDF"}, {"ext": "a.b"}, {"ext": ""}, {"ext": "x" * 9}, {"orig_name": ""}, {"orig_name": "x" * 121},
    {"mime": "application"}, {"mime": "Application/PDF"}, {"mime": "a b/c"}, {"title": ""}, {"title": "x" * 121}, {"description": "x" * 301},
    {"tags": "not json"}, {"tags": "{}"}, {"tags": '["a","b","c","d","e","f","g","h","i"]'}, {"fields": "[]"}, {"fields": "{}"},
    {"size": -1}, {"sha256": "A" * 64}, {"sha256": "a" * 63}, {"source": "other"}, {"saved_by_user": 0}, {"saved_by_agent": "A B"},
    {"saved_by_agent": "x"}, {"room_id": 0}, {"run_id": "b" * 31}, {"run_id": "G" * 32}, {"drive_status": "weird"},
    {"drive_status": "done"},  # done without a file id
    {"drive_file_id": "abcdefghij"},  # a file id without done
    {"drive_status": "done", "drive_file_id": "abcdefghij", "drive_link": "http://evil.example/xxxxxxxxxxxxxxxxx"},
    {"drive_status": "done", "drive_file_id": "abcdefghij", "drive_link": "https://drive.google.com"},
    {"drive_link": "https://drive.google.com/file/d/abcdefghij/view"},  # link without a file id
    {"drive_attempts": 9}, {"drive_attempts": -1}, {"drive_next_at": "soon"}, {"drive_error": "Has Caps"}, {"drive_error": ""},
    {"category_id": 99}, {"created_at": "2026-13-45T00:00:00.000Z"},
])
def test_file_garbage_refused(db, over):
    c = db[0]
    ins(c, "library_categories")
    c.execute("PRAGMA foreign_keys=ON")
    with pytest.raises(sqlite3.IntegrityError):
        ins(c, "library_files", **over)


def test_valid_done_row_and_dedupe_index(db):
    c = db[0]
    ins(c, "library_categories")
    ok = {"drive_status": "done", "drive_file_id": "abcdefghij", "drive_link": "https://docs.google.com/document/d/abcdefghij/edit"}
    ins(c, "library_files", **ok)
    with pytest.raises(sqlite3.IntegrityError):  # (category_id, sha256) is unique
        ins(c, "library_files", **ok)
    ins(c, "library_files", sha256="c" * 64, scope=SC)
    ins(c, "library_categories", scope=SC, slug="job-a", name_key="job a")  # same slug in another scope is fine
    with pytest.raises(sqlite3.IntegrityError):
        ins(c, "library_categories", scope=SC, slug="job-b", name_key="job a")  # (scope, name_key) is unique
