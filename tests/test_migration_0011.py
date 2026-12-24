"""TASK-066: migration 0011 (reminders, reminder_marks): equals the spec text, refuses garbage (G066-09)."""
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate

HEAD = head_version(VERSIONS_DIR)
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/2026-11-30-reminders-spec.md"
OK = {"owner_user_id": 1, "persona_id": "praw", "target_kind": "channel", "channel_id": 5, "text": "t", "mention_ids": "[]",
      "local_time": "09:00", "next_at": "2026-12-01T02:00:00.000Z", "try_at": "2026-12-01T02:00:00.000Z"}


@pytest.fixture
def db(tmp_path):
    v = tmp_path / "v10"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 10:
            shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 10
    c = connect(p)
    n10 = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    c.close()
    assert migrate(p) == HEAD >= 11
    c = connect(p)
    yield c, n10
    c.close()


def ins(c, **over):
    r = {**OK, **over}
    c.execute(f"INSERT INTO reminders ({','.join(r)}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))


def test_sql_equals_spec():
    s = SPEC.read_text()
    sec = s[s.index("### 5.1 Migration 0011"):]
    sql = re.search(r"```sql\n(.*?)```", sec, re.S).group(1)
    assert (VERSIONS_DIR / "0011_reminders.sql").read_text() == sql


def test_two_tables_integrity(db):
    c, n10 = db
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == n10 + 14  # 0014 (TASK-083) adds two more tables
    assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    ins(c)


@pytest.mark.parametrize("over", [
    {"next_at": "garbage"}, {"try_at": "2026-13-01T00:00:00.000Z"}, {"mention_ids": '["1"]'}, {"mention_ids": "[1.5]"},
    {"mention_ids": "[-1]"}, {"mention_ids": "[1,2,3,4,5,6]"}, {"target_kind": "dm", "channel_id": None, "mention_ids": "[1]"},
    {"text": ""}, {"text": "x" * 501}, {"local_time": "24:00"}, {"channel_id": None}, {"recurrence": "monthly:0"},
    {"claimed_at": "nope"}, {"status": "sending"}, {"status": "cancelled"}, {"persona_id": "Bad Id"},
])
def test_garbage_refused(db, over):
    with pytest.raises(sqlite3.IntegrityError):
        ins(db[0], **over)


def test_marks_day_checked(db):
    c = db[0]
    c.execute("INSERT INTO reminder_marks (kind, ref, day) VALUES ('digest','-','2026-12-01')")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO reminder_marks (kind, ref, day) VALUES ('digest','-','2026-13-01')")
