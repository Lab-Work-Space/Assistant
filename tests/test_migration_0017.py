"""TASK-089 T89-01: migration 0017 (self-grow tables) equals spec 5.2, keeps 0016 data, CHECKs refuse garbage."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-12-21-self-grow-spec.md"
SEC = SPEC.read_text()
SEC = SEC[SEC.index("### 5.2 Migration 0017"):]
CODE = "CT-DEV-0001"
TS = "2026-01-01T00:00:00.000Z"
OLD = ("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id) "
       f"VALUES ('{CODE}','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','cli',1)")
TABLES = {"gap_groups", "gaps", "gap_tasks", "grow_runs", "self_tool_trust"}


def ins(table, **kw):
    return f"INSERT INTO {table} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values())


def group(**kw):
    return ins("gap_groups", **{"slug": "need-x", "kind": "tool", **kw})


def gap(**kw):
    v = {"kind": "tool", "source": "agent", "need": "n", "persona": "tek", "channel_id": 1, "run_trigger": "human_message", "tainted": 0}
    v.update(kw)
    return ins("gaps", **v)


def sig(**kw):
    v = {"kind": "bug", "source": "tool_fail", "need": "n", "run_trigger": "signal", "tainted": 0, "signal_key": "tool_error:ValueError"}
    v.update(kw)
    return ins("gaps", **v)


def task(**kw):
    return ins("gap_tasks", **{"code": CODE, "group_id": 1, "origin": "self_grow", "day": "2026-01-01", "gap_ids": "[1]", **kw})


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v16"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 16:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 16
    c = connect(p)
    n0 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    c.execute(OLD)
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 17
    c = connect(p)
    yield c, n0, p
    c.close()


def test_sql_equals_spec():
    block = re.search(r"```sql\n(.*?)```", SEC, re.S).group(1)
    assert (VERSIONS_DIR / "0017_self_grow.sql").read_text().strip() == block.strip()


def test_0017_on_0016_with_rows(db):
    db, n0, _ = db
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n0 + 10
    assert db.execute("SELECT code,target,tainted FROM code_tasks").fetchall() == [(CODE, "repo", 0)]
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_0017_not_rerun(db):
    db, _, path = db
    assert migrate(path) == HEAD
    assert db.execute("SELECT count(*) FROM schema_version WHERE version = 17").fetchone()[0] == 1


def test_good_rows(db):
    db = db[0]
    db.execute(*group())
    db.execute(*group(slug="sig-a1", signal_key="tool_error:ValueError", kind="bug"))
    db.execute(*group(slug="live-one", status="live", code=CODE))
    db.execute(*gap(group_id=1))
    db.execute(*gap(run_trigger="voice_note", tainted=1))
    db.execute(*sig())
    db.execute(*task(notify_ids=json.dumps(list(range(50)))))
    db.execute(*task(code="CT-DEV-0002", origin="gap_build"))
    db.execute(*ins("grow_runs", day="2026-01-01"))
    db.execute(*ins("grow_runs", day="2026-01-02", status="done", reason="no_gaps", run_id="a" * 32, finished_at=TS))
    db.execute(*ins("self_tool_trust", name="ab", code=CODE, origin="founder_task"))


# Not listed: unparseable text ('yesterday', '2026-13-40') makes strftime()/date() NULL, and a NULL CHECK passes (spec 5.2 gap, reported).
BAD = [
    group(slug="ab"), group(slug="a" * 41), group(slug="1abc"), group(slug="Abc"), group(slug="a_b"), group(kind="x"),
    group(status="x"), group(attempts=1001), group(attempts=-1), group(code="bad"), group(code="CT-" + "A" * 30 + "-0001"),
    group(status="building"), group(status="shipped"), group(status="live"), group(signal_key="abcd"),
    group(slug="sig-a1", signal_key="tool_error:X"),            # sig needs kind bug
    group(slug="sig-a1", kind="bug"),                           # sig- slug needs signal_key
    group(kind="bug", signal_key="tool_error:X"),               # signal_key needs sig- slug
    group(signal_key="bad key"), group(note="x" * 201),
    gap(need=""), gap(need="x" * 201), gap(example=""), gap(example="x" * 1001), gap(persona="X"), gap(persona="a"),
    gap(dept="a"), gap(dept="ABCDE"), gap(channel_id=0), gap(thread_id=0), gap(requester_id=0), gap(is_founder=2),
    gap(run_trigger="ab"), gap(run_trigger="Bad"), gap(tainted=2), gap(notified=2), gap(source="x"), gap(kind="x"),
    gap(signal_key="tool_error:X"),                             # agent row with signal_key
    gap(persona=None), gap(channel_id=None), gap(run_trigger="signal", tainted=1),
    gap(run_trigger="voice_note"),                              # C-19: untainted agent row, not human_message
    gap(run_trigger="task_assigned", tainted=0),
    sig(signal_key=None), sig(kind="tool"), sig(tainted=1), sig(is_founder=1), sig(requester_id=1), sig(persona="tek"),
    sig(example="x"), sig(channel_id=1), sig(run_trigger="human_message"), sig(source="agent"),
    task(code="bad"), task(origin="x"), task(day="x"), task(gap_ids="[]"), task(gap_ids="{}"),
    task(gap_ids="nope"), task(gap_ids=json.dumps(list(range(51)))), task(notify_ids=json.dumps(list(range(51)))),
    task(notify_ids="{}"), task(followups=2), task(origin="gap_build", followups=1),
    ins("grow_runs", day="2026-02-30"), ins("grow_runs", day="2026-01-01", status="x"),
    ins("grow_runs", day="2026-01-01", reason=""), ins("grow_runs", day="2026-01-01", reason="Bad"),
    ins("grow_runs", day="2026-01-01", reason="x" * 41), ins("grow_runs", day="2026-01-01", run_id="a" * 31),
    ins("grow_runs", day="2026-01-01", run_id="G" * 32), ins("grow_runs", day="2026-01-01", finished_at=TS),
    ins("grow_runs", day="2026-01-01", status="done"),
    ins("self_tool_trust", name="a", code=CODE, origin="gap_build"), ins("self_tool_trust", name="a" * 17, code=CODE, origin="gap_build"),
    ins("self_tool_trust", name="Ab", code=CODE, origin="gap_build"), ins("self_tool_trust", name="a_b", code=CODE, origin="gap_build"),
    ins("self_tool_trust", name="1b", code=CODE, origin="gap_build"), ins("self_tool_trust", name="ab", code="bad", origin="gap_build"),
    ins("self_tool_trust", name="ab", code=CODE, origin="x"),
]


@pytest.mark.parametrize("stmt", BAD, ids=range(len(BAD)))
def test_bad_row_refused(db, stmt):
    db = db[0]
    db.execute(*group(slug="seed-grp"))  # id 1 for gap_tasks FK
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*stmt)


def test_fk_enforced(db):
    db = db[0]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*task(group_id=99))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*gap(group_id=99))


def test_uniques(db):
    db = db[0]
    db.execute(*group())
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*group())
    db.execute(*task())
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(*task())
