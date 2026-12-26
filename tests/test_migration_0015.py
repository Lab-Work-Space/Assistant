"""TASK-087: migration 0015 (personas_runtime ov_* columns): equals the spec text, refuses garbage, rollback SQL works."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-12-19-persona-settings-spec.md"
SEC = SPEC.read_text()
SEC = SEC[SEC.index("### 5.2 Migration 0015"):]
HIRED = {"id": "mali", "kind": "hired", "name": "Mali", "aliases": '["mali"]', "role": "r", "model": "anthropic/claude-x", "dept": "ops", "updated_by": "discord:1"}
OVR = {"id": "praw2", "kind": "override", "updated_by": "cli:x"}


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v14"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 14:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 14
    c = connect(p)
    n14 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    ins(c, **HIRED)
    ins(c, **OVR)
    before = c.execute("SELECT id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at FROM personas_runtime ORDER BY id").fetchall()
    c.close()
    assert migrate(p) == HEAD >= 15
    c = connect(p)
    yield c, n14, before
    c.close()


def ins(c, **r):
    c.execute(f"INSERT INTO personas_runtime ({','.join(r)}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))


def test_sql_equals_spec():
    sql = re.search(r"```sql\n(.*?)```", SEC, re.S).group(1)
    assert (VERSIONS_DIR / "0015_persona_settings.sql").read_text() == sql
    assert "ov_deny" in sql  # G1T087-06(a)


def test_rows_preserved_count_and_integrity(db):
    c, n14, before = db
    cols = "id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at"
    assert c.execute(f"SELECT {cols} FROM personas_runtime ORDER BY id").fetchall() == before
    assert len(before) == 2
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n14 + 15  # spec says 26; sqlite_master has 28 incl. internal tables, unchanged by 0015
    assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("col,val", [
    ("ov_effort", "max"),
    ("ov_tools", '["a","*"]'),
    ("ov_tools", '{"a":1}'),
    ("ov_tools", json.dumps([f"t{i}" for i in range(65)])),
    ("ov_deny", '["*"]'),
    ("ov_deny", '"x"'),
    ("ov_model", "nomodel"),
    ("ov_model", "a/b c"),
    ("ov_aliases", '["x"]'),  # without ov_name
    ("ov_name", " x"),
])
def test_check_refusals(db, col, val):
    c = db[0]
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(f"UPDATE personas_runtime SET {col}=? WHERE id='praw2'", (val,))


def test_praw_override_accepted_hired_refused(db):
    c = db[0]
    ins(c, id="praw", kind="override", ov_effort="low", updated_by="cli:x")
    with pytest.raises(sqlite3.IntegrityError):
        ins(c, **{**HIRED, "id": "praw"})
    with pytest.raises(sqlite3.IntegrityError):
        ins(c, id="hq", kind="hired", name="x", aliases='["x"]', role="r", model="google/x", dept="ops", updated_by="cli:x")


def test_updated_by_agent_refused(db):
    with pytest.raises(sqlite3.IntegrityError):
        db[0].execute("UPDATE personas_runtime SET updated_by='agent:x' WHERE id='praw2'")


def test_hired_accepts_ov_with_base_intact(db):
    c = db[0]
    c.execute("UPDATE personas_runtime SET ov_name='Mali2', ov_aliases='[\"m2\"]', ov_model='openai/gpt-x', ov_effort='high', ov_tools='[\"a\"]', ov_deny='[\"b\"]' WHERE id='mali'")
    r = c.execute("SELECT name, model, ov_name, ov_deny FROM personas_runtime WHERE id='mali'").fetchone()
    assert tuple(r) == ("Mali", "anthropic/claude-x", "Mali2", '["b"]')


def test_manual_rollback_restores_0004_schema(db):
    c, _, before = db
    c.execute("UPDATE personas_runtime SET ov_effort='low', ov_deny='[\"b\"]' WHERE id='mali'")
    ins(c, id="praw", kind="override", ov_effort="low", updated_by="cli:x")  # reserved id: the rollback must drop it, not fail
    sql = re.findall(r"```sql\n(.*?)```", SEC, re.S)[1]
    c.executescript("PRAGMA foreign_keys=OFF; BEGIN IMMEDIATE;\n" + sql + "COMMIT;")
    cols = [r[1] for r in c.execute("PRAGMA table_info(personas_runtime)")]
    assert not any(x.startswith("ov_") for x in cols)
    assert c.execute("SELECT id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at FROM personas_runtime ORDER BY id").fetchall() == before
    assert c.execute("SELECT count(*) FROM schema_version WHERE version=15").fetchone()[0] == 0
    assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
