"""TASK-094 T94-04: migration 0018 (projects) equals spec 2.1, keeps 0017 data, CHECKs refuse garbage, rollback 2.2 works."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-12-24-autonomous-projects-spec.md"
SEC = SPEC.read_text()
SEC = SEC[SEC.index("### 2.1 Migration 0018"):]
ROLLBACK = re.search(r"```sql\n(.*?)```", SEC[SEC.index("### 2.2 Rollback"):], re.S).group(1)
TS = "2026-01-01T00:00:00.000Z"
H64 = "a" * 64
CT = "CT-DEV-0001"
OLD = ("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id) "
       f"VALUES ('{CT}','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','cli',1)")
TABLES = {"projects", "project_versions", "project_tasks", "project_runs", "project_cards"}


def ins(table, **kw):
    return f"INSERT INTO {table} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values())


def proj(**kw):
    return ins("projects", **{"guild_id": 1, "channel_id": 1, "thread_id": 1, "owner_agent": "tek", "topic": "t", "lang": "en", "status": "reporting", **kw})


def ver(**kw):
    return ins("project_versions", **{"project_id": 1, "n": 1, "budget_micro": 1000000, **kw})


def tsk(**kw):
    return ins("project_tasks", **{"project_id": 1, "version": 1, "num": 1, "kind": "work", "title": "abc", "what": "x" * 10,
                                   "done_when": "x" * 5, "maker": "tek", "checker": "lin", **kw})


def run(**kw):
    return ins("project_runs", **{"ref": "a" * 32, "project_id": 1, "kind": "report", **kw})


def card(**kw):
    return ins("project_cards", **{"project_id": 1, "kind": "report", **kw})


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v17"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 17:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 17
    c = connect(p)
    n0 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    c.execute(OLD)
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 18
    c = connect(p)
    yield c, n0, p
    c.close()


def test_sql_equals_spec():
    block = re.search(r"```sql\n(.*?)```", SEC, re.S).group(1)
    assert (VERSIONS_DIR / "0018_projects.sql").read_text().strip() == block.strip()


def test_0018_on_0017_with_rows(db):
    db, n0, _ = db
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n0 + 10
    assert db.execute("SELECT code,target,tainted FROM code_tasks").fetchall() == [(CT, "repo", 0)]
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='usage_ref_idx'").fetchone()
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_not_rerun(db):
    db, _, path = db
    assert migrate(path) == HEAD
    assert db.execute("SELECT count(*) FROM schema_version WHERE version = 18").fetchone()[0] == 1


def test_good_rows(db):
    db = db[0]
    db.execute(*proj(status="active", version=1, approved_at=TS, drive_root="r" * 10, drive_folder_id="f" * 10, next_at=TS))
    db.execute(*proj(thread_id=2, status="paused", pause_reason="revise_held", version=1, approved_at=TS))
    db.execute(*proj(thread_id=3, status="finished", version=1, approved_at=TS))
    db.execute(*proj(thread_id=3, status="cancelled"))  # finished/cancelled free the thread
    db.execute(*ver(status="approved", plan=json.dumps({"tasks": []}), plan_sha256=H64, approved_by="discord:1", approved_at=TS))
    db.execute(*ver(n=2, plan=json.dumps({"tasks": [{}] * 20}), plan_sha256=H64))
    db.execute(*tsk())
    db.execute(*tsk(num=2, kind="code", checker=None, repo="r", code=CT, goal="g" * 10))
    db.execute(*run(task_id=1, kind="round"))
    db.execute(*run(ref=CT, task_id=2, kind="code", step="{}"))
    db.execute(*run(ref="b" * 32, kind="closing", status="ok", finished_at=TS))
    db.execute(*card())
    db.execute(*card(kind="call", task_id=1, status="claimed", decided_by="discord:1"))
    assert len(db.execute("SELECT id FROM project_cards").fetchone()[0]) == 36


BAD = [
    proj(guild_id=0), proj(channel_id=0), proj(thread_id=0), proj(owner_agent="a"), proj(owner_agent="A" * 3), proj(owner_agent="a" * 33),
    proj(topic=""), proj(topic="x" * 201), proj(lang="fr"), proj(status="x"), proj(pause_reason="x"), proj(status="paused"),
    proj(pause_reason="command"), proj(status="active"), proj(status="active", version=1), proj(version=0), proj(budget_micro=-1),
    proj(budget_micro=100000000001), proj(notice=50), proj(fails=9), proj(next_at="yesterday"), proj(drive_root="r" * 10),
    proj(drive_folder_id="f" * 10), proj(drive_root="r" * 9, drive_folder_id="f" * 10), proj(status_message_id=0),
    proj(result_link="x" * 401), proj(created_at="x"), proj(thread_id=7, status="reporting"),  # dup of live seed below
    ver(n=0), ver(n=1001), ver(status="x"), ver(change_request=""), ver(change_request="x" * 2001), ver(budget_micro=999999),
    ver(budget_micro=1000000001), ver(plan="nope", plan_sha256=H64), ver(plan="{}", plan_sha256=H64),
    ver(plan=json.dumps({"tasks": [{}] * 21}), plan_sha256=H64), ver(plan="{}"), ver(plan_sha256=H64),
    ver(plan=json.dumps({"tasks": []}), plan_sha256="A" * 64), ver(plan=json.dumps({"tasks": []}), plan_sha256="a" * 63),
    ver(status="waiting"), ver(status="approved", plan=json.dumps({"tasks": []}), plan_sha256=H64),
    ver(status="approved", plan=json.dumps({"tasks": []}), plan_sha256=H64, approved_by="x", approved_at=TS),
    ver(tries=4), ver(error="x" * 501), ver(doc_link="x" * 401), ver(project_id=99),
    ver(n=2, status="waiting", plan=json.dumps({"tasks": []}), plan_sha256=H64),  # second open version (seed 1 is drafting)
    tsk(num=0), tsk(num=21), tsk(kind="x"), tsk(title="ab"), tsk(what="x"), tsk(done_when="x"), tsk(maker="A"), tsk(checker="a"),
    tsk(checker="tek"), tsk(checker=None), tsk(kind="code", checker=None), tsk(kind="code", repo="r"), tsk(repo="r"),
    tsk(deps="{}"), tsk(deps="nope"), tsk(deps=json.dumps(list(range(20)))), tsk(use_results=1), tsk(code=CT), tsk(goal="g" * 10),
    tsk(step_kind="call"), tsk(step_what="abcde"), tsk(step_kind="x", step_what="abcde"), tsk(status="x"), tsk(status="stuck"),
    tsk(reason="Bad"), tsk(status="done"), tsk(status="done", result_title="t", done_at=None), tsk(done_at=TS),
    tsk(rounds=13), tsk(stale=4), tsk(returns=3), tsk(rejects=3), tsk(ci_followups=3), tsk(fails=9), tsk(code="bad"), tsk(thread_id=0),
    tsk(version=9), tsk(num=5, kind="code", checker=None, repo="r", step_kind="call", step_what="abcde"), tsk(result_text="x" * 20001),
    run(ref="bad"), run(ref="A" * 32), run(project_id=99), run(task_id=99, kind="round"), run(kind="x"), run(status="x"), run(step="nope"),
    run(kind="code"), run(ref=CT), run(kind="round"), run(task_id=1), run(status="ok"), run(finished_at=TS),
    card(kind="x"), card(status="x"), card(id="short"), card(payload="[]"), card(payload="nope"), card(kind="approve"),
    card(kind="stuck"), card(kind="report", task_id=1), card(status="claimed"), card(status="done"), card(decided_by="x", status="done"),
    card(outcome="x" * 81), card(message_id=0), card(project_id=99), card(task_id=99, kind="call"), card(version=0),
]


@pytest.mark.parametrize("stmt", BAD, ids=range(len(BAD)))
def test_bad_row_refused(db, stmt):
    db = db[0]
    db.execute(*proj())  # id 1, thread 1
    db.execute(*proj(thread_id=7))
    db.execute(*ver())
    db.execute(*tsk())  # id 1
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*stmt)


def test_uniques_and_cascade(db):
    db = db[0]
    db.execute(*proj())
    db.execute(*ver(status="approved", plan=json.dumps({"tasks": []}), plan_sha256=H64, approved_by="discord:1", approved_at=TS))
    db.execute(*tsk())
    db.execute(*run(task_id=1, kind="round"))
    db.execute(*card(task_id=1, kind="call"))
    db.execute(*card(kind="report"))
    for s in (proj(), ver(n=2, status="approved", plan=json.dumps({"tasks": []}), plan_sha256=H64, approved_by="discord:1", approved_at=TS),
              tsk(num=1), card(task_id=1, kind="call"), card(kind="report")):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(*s)
    db.execute("DELETE FROM projects")
    for t in ("project_versions", "project_tasks", "project_runs", "project_cards"):
        assert db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0


def test_rollback_on_copy(tmp_path):  # the 0018 rollback is for a 0018 database; 0019 has its own rollback first
    v = tmp_path / "v18"
    v.mkdir()
    for f in VERSIONS_DIR.glob("*.sql"):
        if int(f.name[:4]) <= 18:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    path = str(d / "emp.db")
    assert migrate(path, v) == 18
    db = connect(path)
    db.execute(OLD)
    db.execute(*proj())
    db.execute("INSERT INTO settings (key, value, updated_by) VALUES ('projects.enabled', 'true', 'discord:1')")
    db.commit()
    db.executescript(ROLLBACK)
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    assert not (TABLES | {"usage_ref_idx"}) & names
    assert db.execute("SELECT count(*) FROM settings WHERE key GLOB 'projects.*'").fetchone()[0] == 0
    assert db.execute("SELECT max(version) FROM schema_version").fetchone()[0] == 17
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("SELECT code FROM code_tasks").fetchall() == [(CT,)]
    db.close()
