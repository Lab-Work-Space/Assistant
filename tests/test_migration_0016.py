"""TASK-088 T88-01: migration 0016 (code_tasks self-change columns) equals spec 5.2, keeps old rows, CHECKs refuse garbage."""
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-12-20-self-change-spec.md"
SEC = SPEC.read_text()
SEC = SEC[SEC.index("### 5.2 Migration 0016"):]
SHA = "a" * 40
OLD = ("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id) "
       "VALUES ('CT-DEV-0001','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','cli',1)")


def self_row(**kw):
    v = {"code": "CT-HQ-0001", "dept": "HQ", "requested_by": "praw", "last_requested_by": "praw", "owner": "Lab-Work-Space",
         "repo": "Assistant", "base": "master", "branch": "ai/ct-hq-0001-x", "goal": "a goal long enough", "origin": "discord",
         "origin_channel_id": 1, "target": "self", "fork_owner": "Labworkspace309"}
    v.update(kw)
    return f"INSERT INTO code_tasks ({','.join(v)}) VALUES ({','.join('?' * len(v))})", list(v.values())


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v15"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 15:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 15
    c = connect(p)
    c.execute(OLD)
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 16
    c = connect(p)
    yield c
    c.close()


def test_sql_equals_spec():
    block = re.search(r"```sql\n(.*?)```", SEC, re.S).group(1)
    assert (VERSIONS_DIR / "0016_self_change.sql").read_text().strip() == block.strip()


def test_old_row_survives(db):
    assert db.execute("SELECT code,target,fork_owner,tainted,tier,merge_sha,deploy FROM code_tasks").fetchall() == [
        ("CT-DEV-0001", "repo", None, 0, None, None, None)]
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_self_row_ok(db):
    db.execute(*self_row())
    db.execute(*self_row(code="CT-HQ-0002", branch="ai/ct-hq-0002-x", tier="founder", merge_sha=SHA, merged_at="2026-01-01T00:00:00.000Z", deploy="deployed"))


@pytest.mark.parametrize("kw", [
    {"fork_owner": None},                      # self without fork_owner
    {"target": "repo"},                        # repo with fork_owner
    {"target": "bogus"},
    {"fork_owner": "bad_owner"},
    {"tainted": 2},
    {"tier": "weird"},
    {"deploy": "waiting"},                     # deploy without merge_sha
    {"merge_sha": SHA},                        # merge_sha without merged_at
    {"merged_at": "2026-01-01T00:00:00.000Z"},
    {"merge_sha": "xyz", "merged_at": "2026-01-01T00:00:00.000Z"},
])
def test_self_bad_refused(db, kw):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*self_row(**kw))


def test_repo_row_refuses_self_only_fields(db):
    for col, val in (("tier", "auto"), ("merge_sha", SHA), ("deploy", "waiting")):
        sql = OLD.replace("CT-DEV-0001", "CT-DEV-0002").replace("ai/ct-dev-0001", "ai/ct-dev-0002")
        sql = sql.replace("origin_channel_id)", f"origin_channel_id,{col})").replace("cli',1)", f"cli',1,'{val}')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)


def test_indexes(db):
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='code_tasks'")}
    assert {"code_tasks_dept_idx", "code_tasks_status_idx", "code_tasks_target_idx"} <= names
