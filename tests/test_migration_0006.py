"""TASK-050 T0: migration 0006 (artifacts) on a v5 DB keeps rows and widens the CHECKs."""
import shutil
import sqlite3

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v5"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-5]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 5
    c = connect(p)
    c.execute("INSERT INTO code_counters (kind,dept,last) VALUES ('task','ENG',7)")
    c.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES ('task','TASK-1','edit','cli:a')")
    c.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('praw','2026-01-01','p','m','chat',5)")
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 6
    c = connect(p)
    yield c
    c.close()


def test_rows_kept_and_integrity(db):
    assert db.execute("SELECT kind,dept,last FROM code_counters WHERE kind='task'").fetchall() == [("task", "ENG", 7)]
    assert db.execute("SELECT scope,ref FROM audit_log").fetchall() == [("task", "TASK-1")]
    assert db.execute("SELECT purpose,cost_micro_usd FROM usage_events").fetchall() == [("chat", 5)]
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_widened_values_accepted(db):
    db.execute("INSERT INTO code_counters (kind,dept,last) VALUES ('artifact','ENG',0)")
    db.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES ('artifact','x','narrow','cli:system')")
    db.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','p','m','artifact_build',1)")


@pytest.mark.parametrize("sql", [
    "INSERT INTO audit_log (scope,ref,action,actor) VALUES ('artifact','x','enable','system')",  # bare actor refused
    "INSERT INTO audit_log (scope,ref,action,actor) VALUES ('bogus','x','enable','cli:a')",
    "INSERT INTO artifacts (name,type,dept,created_by) VALUES ('Bad','skill','ENG','praw')",
    "INSERT INTO artifacts (name,type,dept,created_by) VALUES ('okname','skill','ENG','praw'),('okname','tool','ENG','praw')",
    "INSERT INTO artifacts (name,type,dept,status,created_by) VALUES ('en','skill','ENG','enabled','praw')",  # enabled needs a version
    "INSERT INTO artifacts (name,type,plugin,dept,created_by) VALUES ('pl','plugin','abc','ENG','praw')",
])
def test_bad_refused(db, sql):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)


def test_version_unique_and_fk(db):
    db.execute("INSERT INTO artifacts (name,type,dept,created_by) VALUES ('okname','skill','ENG','praw')")
    row = ("a" * 36, "ART-ENG-0001", "okname", 1, "ENG", "praw", "p" * 10, "cli", 1)
    q = ("INSERT INTO artifact_versions (id,code,name,version,dept,requested_by,purpose,origin,origin_channel_id) "
         "VALUES (?,?,?,?,?,?,?,?,?)")
    db.execute(q, row)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(q, ("b" * 36, "ART-ENG-0002", "okname", 1, "ENG", "praw", "p" * 10, "cli", 1))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(q, ("c" * 36, "ART-ENG-0003", "nope", 1, "ENG", "praw", "p" * 10, "cli", 1))
