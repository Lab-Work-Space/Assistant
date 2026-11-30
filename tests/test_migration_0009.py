"""TASK-063-S: migration 0009 widens usage_events.purpose with 'search' and keeps rows, indexes, FK setting."""
import shutil
import sqlite3

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v8"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-8]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 8
    c = connect(p)
    c.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('praw','2026-01-01','p','m','vision',5)")
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 9
    c = connect(p)
    yield c
    c.close()


def test_rows_indexes_integrity_fk(db):
    assert db.execute("SELECT purpose,cost_micro_usd FROM usage_events").fetchall() == [("vision", 5)]
    assert "usage_agent_day_idx" in {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)] and db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # restored after the rebuild


def test_search_accepted_unknown_refused(db):
    q = "INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','google','m',?,1)"
    db.execute(q, ("search",))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(q, ("bogus",))
