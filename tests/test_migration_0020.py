"""TASK-099 T99-03: migration 0020 (fix pipeline) equals spec 2.1, keeps 0019 data, CHECKs refuse bad rows, rollback 2.2 works."""
import re
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect
from core.migration.runner import migrate
from test_migration_0019 import OLD_ROWS, TS, columns, healthy, ins, query, schema, snapshot, versions

SPEC = (Path(__file__).resolve().parents[1] / "docs/specs/2026-12-27-fix-from-logs-spec.md").read_text()


def block(heading):
    return re.search(r"```sql\n(.*?)```", SPEC[SPEC.index(heading):], re.S).group(1)


ROLLBACK = block("### 2.2 Rollback")
SHA = "a" * 40
NEW_TABLES = {"fix_groups", "fix_tasks", "fix_runs", "fix_state", "fix_posts"}


def group(**kw):
    return ins("fix_groups", **{"system": "core.x", "event": "Boom", "token": "t", "level": "ERROR",
                                "first_at": TS, "last_at": TS, **kw})


def task(**kw):
    row = {"code": "CT-DEV-0001", "group_id": 1, "kind": "fix", "attempt": 1, "seq": 1, "day": "2026-01-01", **kw}
    row.setdefault("test_path", f"tests/fixes/test_fg{row['group_id']}_{row['seq']}.py" if row["kind"] == "fix" else None)
    return ins("fix_tasks", **row)


def revert(**kw):
    return task(**{"code": "CT-DEV-0002", "kind": "revert", "seq": 2, "reverts": SHA, **kw})


def run(**kw):
    return ins("fix_runs", **{"run_id": "b" * 32, "group_id": 1, "role": "triage", **kw})


def state(**kw):
    return ins("fix_state", **{"id": 1, "stopped": 1, "reason": "founder", "actor": "discord:1", **kw})


def post(**kw):
    return ins("fix_posts", **{"key": "open:1", "group_id": 1, "place": "open", "text": "hi", "nonce": "c" * 24, **kw})


@pytest.fixture
def up(tmp_path):
    """(path, 0019 columns, 0019 rows, 0019 schema) of a database with rows upgraded to 0020."""
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, versions(tmp_path, 19)) == 19
    c = connect(p)
    for s in OLD_ROWS:
        c.execute(*s)
    c.commit()
    c.close()
    cols = columns(p)
    rows, sch = snapshot(p, cols), schema(p)
    assert migrate(p, versions(tmp_path, 20)) == 20
    return p, cols, rows, sch


@pytest.fixture
def db(up):
    c = connect(up[0])
    c.execute(*group())  # group 1
    c.execute(*group(token="u"))  # group 2
    yield c
    c.close()


def test_sql_equals_spec():
    assert (VERSIONS_DIR / "0020_fixes.sql").read_text() == block("### 2.1 Migration 0020")


def test_upgrade_from_0019_keeps_old_rows(up):
    p, cols, rows, sch = up
    healthy(p)
    assert snapshot(p, cols) == rows and any(rows.values())
    assert set(sch) <= set(schema(p))  # additive only
    assert NEW_TABLES == set(columns(p)) - set(cols)
    assert query(p, "SELECT id, stopped, reason, actor FROM fix_state") == [(1, 0, None, "cli:system")]


def test_every_row_kind_is_accepted(db):
    for s in (task(), revert(), run(), run(run_id="d" * 32, role="qa", code="CT-DEV-0001", head=SHA, status="ok"), post()):
        db.execute(*s)
    db.execute("UPDATE fix_state SET stopped=1, reason='recurred', group_id=1")
    db.execute("UPDATE fix_groups SET status='settled', verdict='outside', settled_by='rule' WHERE id=1")
    db.execute("UPDATE fix_groups SET status='parked', park_reason='attempts_used' WHERE id=2")
    db.execute(*group(token="v", status="building", code="CT-DEV-0001", next_at=TS))


GARBAGE = [(group, c) for c in ("next_at", "first_at", "last_at", "updated_at")] + [
    (task, "day"), (task, "deployed_at"), (task, "created_at"), (run, "started_at"), (state, "at"),
    (post, "next_at"), (post, "created_at")]


@pytest.mark.parametrize("make,col", GARBAGE, ids=[f"{m.__name__}-{c}" for m, c in GARBAGE])
def test_garbage_values_refused(db, make, col):
    db.execute("DELETE FROM fix_state")
    extra = {"token": "z"} if make is group else {}
    for bad in ("garbage", "2026-13-01", "2026-01-01 00:00:00", ""):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.execute(*make(**extra, **{col: bad}))


@pytest.mark.parametrize("path", ["tests/fixes/../test_fg1_1.py", "tests/fixes/test_fg2_1.py", "tests/fixes/test_fg1_2.py",
                                  "tests/fixes/test_fg1_01.py", "tests/test_fg1_1.py", "tests/fixes/test_fg1_1.py ", "garbage"])
def test_garbage_values_refused_test_path(db, path):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        db.execute(*task(test_path=path))


def test_seq_never_reused(db):
    for bad in (0, 100):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.execute(*task(seq=bad))
    db.execute(*task(state="failed"))
    for again in (task(code="CT-DEV-0003", attempt=2), revert(seq=1)):  # a failed row keeps its number
        with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: fix_tasks\.group_id, fix_tasks\.seq"):
            db.execute(*again)
    db.execute(*task(code="CT-DEV-0003", seq=2))
    db.execute(*task(code="CT-DEV-0004", group_id=2))  # numbers are per group


def test_one_open_revert_per_merge(db):
    db.execute(*revert())
    second = revert(code="CT-DEV-0003", group_id=2)
    with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: fix_tasks\.reverts"):
        db.execute(*second)
    db.execute("UPDATE fix_tasks SET state='done'")
    with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: fix_tasks\.reverts"):
        db.execute(*second)
    db.execute("UPDATE fix_tasks SET state='failed'")
    db.execute(*second)


# (good row builder, changes that each must break a CHECK)
BAD = [
    (group, [{"status": "x"}, {"status": "settled"}, {"status": "settled", "verdict": "fault", "settled_by": "triage"},
             {"status": "settled", "verdict": "outside"}, {"status": "settled", "settled_by": "rule"},
             {"status": "parked"}, {"park_reason": "stopped"}, {"status": "building"}, {"status": "review"}, {"status": "pr"},
             {"status": "merged"}, {"status": "live"}, {"system": "A b"}, {"event": "a-b"}, {"token": "a b"}, {"level": "INFO"},
             {"attempts": 3}, {"hits": 0}, {"site": "nope"}, {"lines": "nope"}]),
    (task, [{"kind": "x"}, {"attempt": 3}, {"state": "x"}, {"code": "CT-1"}, {"base_sha": "A" * 40}, {"review_head": "a"},
            {"qa": "x"}, {"sec": "x"}, {"qa_back": 2}, {"founder": 2}, {"reverts": SHA}, {"test_path": None}]),
    (revert, [{"reverts": None}, {"reverts": "x" * 40}, {"test_path": "tests/fixes/test_fg1_2.py"}]),
    (run, [{"run_id": "short"}, {"role": "x"}, {"status": "x"}, {"head": "x"}]),
    (state, [{"id": 2}, {"stopped": 0}, {"reason": None}, {"reason": "x"}, {"actor": "agent:x"}]),
    (post, [{"key": "a"}, {"place": "x"}, {"text": ""}, {"nonce": "x"}, {"status": "x"}, {"tries": -1}]),
]
CASES = [(make, change) for make, changes in BAD for change in changes]


@pytest.mark.parametrize("make,change", CASES, ids=[f"{m.__name__}-{i}-{'+'.join(c)}" for i, (m, c) in enumerate(CASES)])
def test_check_refuses_bad_row(db, make, change):
    db.execute("DELETE FROM fix_state")
    extra = {"token": "z"} if make is group else {}
    db.execute("SAVEPOINT s")
    db.execute(*make(**extra))  # the unchanged twin goes in, so only the change is refused
    db.execute("ROLLBACK TO s")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        db.execute(*make(**{**extra, **change}))


def test_foreign_keys_and_cascade(db):
    for s in (task(group_id=99), run(group_id=99), post(group_id=99)):
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            db.execute(*s)
    for s in (task(), run(), post(), post(key="hq:stop", group_id=None, place="hq")):
        db.execute(*s)
    db.execute("DELETE FROM fix_groups WHERE id=1")
    assert [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("fix_tasks", "fix_runs", "fix_posts")] == [0, 0, 1]


def test_rollback_on_copy(up, tmp_path):
    p, cols, rows, sch = up
    copy = str(Path(p).with_name("copy.db"))
    src, dst = connect(p), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.close()
    Path(copy).chmod(0o600)
    c = connect(copy)
    for s in (group(status="live", code="CT-DEV-0001"), task(), run(), post()):
        c.execute(*s)
    c.commit()
    c.executescript(ROLLBACK)
    c.close()
    healthy(copy)
    assert schema(copy) == sch and snapshot(copy, cols) == rows
    assert query(copy, "SELECT max(version) FROM schema_version") == [(19,)]
    assert migrate(copy, versions(tmp_path, 20)) == 20  # again, after the rollback
    healthy(copy)
