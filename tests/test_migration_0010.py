"""TASK-065-S: migration 0010 adds 'screen_capture' to approvals.kind, keeps rows, indexes and the lessons FK."""
import shutil
import sqlite3

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
INS = ("INSERT INTO approvals (code,level,dept,kind,title,summary,route_reason,requested_by,origin,origin_channel_id,expires_at) "
       "VALUES (?,'hq','HQ',?,'t','s','kind_dangerous','praw','discord',1,'2099-01-01T00:00:00.000Z')")


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v9"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-9]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 9
    c = connect(p)
    c.execute(INS, ("APR-HQ-0001", "generic"))
    c.commit()
    before = c.execute("SELECT sql FROM sqlite_master WHERE name='lessons'").fetchone()[0]
    c.close()
    assert migrate(p) == HEAD >= 10
    c = connect(p)
    yield c, before
    c.close()


def test_data_indexes_fk_integrity(db):
    db, before = db
    assert db.execute("SELECT code,kind FROM approvals").fetchall() == [("APR-HQ-0001", "generic")]
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"approvals_pending_idx", "approvals_agent_decided_idx"} <= names
    assert db.execute("SELECT sql FROM sqlite_master WHERE name='lessons'").fetchone()[0] == before
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)] and db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_screen_capture_accepted_unknown_refused(db):
    db = db[0]
    db.execute(INS, ("APR-HQ-0002", "screen_capture"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(INS, ("APR-HQ-0003", "bogus"))
