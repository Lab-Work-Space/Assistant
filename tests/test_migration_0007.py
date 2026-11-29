"""TASK-060-03: migration 0007 (code tasks) on a v6 DB keeps rows and widens the CHECKs."""
import shutil
import sqlite3

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v6"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-6]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 6
    c = connect(p)
    c.execute("INSERT INTO code_counters (kind,dept,last) VALUES ('artifact','ENG',7)")
    c.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES ('artifact','ART-1','narrow','cli:a')")
    c.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('praw','2026-01-01','p','m','artifact_build',5)")
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 7
    c = connect(p)
    yield c
    c.close()


def test_rows_kept_and_integrity(db):
    assert db.execute("SELECT kind,dept,last FROM code_counters WHERE kind='artifact'").fetchall() == [("artifact", "ENG", 7)]
    assert db.execute("SELECT scope,ref FROM audit_log").fetchall() == [("artifact", "ART-1")]
    assert db.execute("SELECT purpose,cost_micro_usd FROM usage_events").fetchall() == [("artifact_build", 5)]
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_widened_values_accepted(db):
    db.execute("INSERT INTO code_counters (kind,dept,last) VALUES ('code','DEV',0)")
    for a in ("push", "build", "refuse", "request", "delete", "cancel"):
        db.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES ('code','CT-DEV-0001',?,'cli:system')", (a,))
    db.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','p','m','code_task',1)")


CT = ("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id{x}) "
      "VALUES ('{c}','DEV','tek','tek','o','r','main','{b}','a goal long enough','cli',1{v})")


def ct(c="CT-DEV-0001", b="ai/ct-dev-0001", x="", v=""):
    return CT.format(c=c, b=b, x=x, v=v)


@pytest.mark.parametrize("sql", [
    "INSERT INTO audit_log (scope,ref,action,actor) VALUES ('bogus','x','push','cli:a')",
    "INSERT INTO audit_log (scope,ref,action,actor) VALUES ('code','x','push','system')",
    "INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','p','m','nope',1)",
    ct(c="BAD-DEV-0001"),
    ct(b="feature/x"),
    ct(x=",status", v=",'weird'"),
    ct(x=",head_sha", v=",'abc'"),
    ct(x=",pr_url", v=",'http://x'"),
])
def test_bad_refused(db, sql):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)


def test_code_task_ok_and_branch_unique(db):
    db.execute(ct())
    assert db.execute("SELECT status,runs FROM code_tasks").fetchall() == [("cloning", 1)]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(ct(c="CT-DEV-0002"))
