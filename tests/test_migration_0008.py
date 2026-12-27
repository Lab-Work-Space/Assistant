"""TASK-061-03: migration 0008 (built-in tools) on a v7 DB keeps rows and widens the CHECKs."""
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-11-29-phase3b-tools-spec.md"


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v7"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-7]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 7
    c = connect(p)
    c.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES ('code','CT-DEV-0001','push','cli:a')")
    c.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('praw','2026-01-01','p','m','code_task',5)")
    c.commit()
    n7 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    c.close()
    assert migrate(p) == HEAD >= 8
    c = connect(p)
    yield c, n7
    c.close()


def test_sql_equals_spec():
    s = SPEC.read_text()
    sec = s[s.index("### 5.6"):]
    sql = re.search(r"```sql\n(.*?)```", sec, re.S).group(1)
    assert (VERSIONS_DIR / "0008_builtin_tools.sql").read_text() == sql


def test_rows_kept_indexes_integrity(db):
    db, n7 = db
    assert db.execute("SELECT scope,ref FROM audit_log").fetchall() == [("code", "CT-DEV-0001")]
    assert db.execute("SELECT purpose,cost_micro_usd FROM usage_events").fetchall() == [("code_task", 5)]
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"audit_ref_idx", "audit_actor_idx", "usage_agent_day_idx"} <= names
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n7 + 19  # 0011 (TASK-066) adds reminders and reminder_marks; 0014 (TASK-083) adds library_categories and library_files


def test_new_values_accepted(db):
    db = db[0]
    for sc in ("tool", "code", "artifact"):
        db.execute("INSERT INTO audit_log (scope,ref,action,actor) VALUES (?,'x','refuse','agent:tek')", (sc,))
    for p in ("vision", "code_task", "chat"):
        db.execute("INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','p','m',?,1)", (p,))


@pytest.mark.parametrize("sql", [
    "INSERT INTO audit_log (scope,ref,action,actor) VALUES ('bogus','x','push','cli:a')",
    "INSERT INTO usage_events (agent_id,day,provider,model,purpose,cost_micro_usd) VALUES ('a','2026-01-01','p','m','bogus',1)",
])
def test_bogus_refused(db, sql):
    db = db[0]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)
