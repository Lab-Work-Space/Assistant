"""TASK-098 T98-03: migration 0019 (staff and QA) equals spec 2.1, keeps 0018 data, CHECKs refuse bad rows, rollback 2.2 works."""
import json
import re
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, open_database
from core.migration.runner import migrate
from core.projects.cost import Cost
from core.projects.repo import ProjectRepo
from core.projects.rounds import Rounds
from core.projects.runner import Runner
from core.projects.service import Projects

SPEC = (Path(__file__).resolve().parents[1] / "docs/specs/2026-12-26-head-staff-and-qa-spec.md").read_text()


def block(heading):
    return re.search(r"```sql\n(.*?)```", SPEC[SPEC.index(heading):], re.S).group(1)


ROLLBACK = block("### 2.2 Rollback")
TS = "2026-01-01T00:00:00.000Z"
H = "a" * 32
NEW_TABLES = {"project_lenses", "staff_steps", "staff_requests", "staff_members", "staff_notices"}


def ins(table, **kw):
    return f"INSERT INTO {table} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values())


def lensrow(**kw):
    return ins("project_lenses", **{"task_id": 1, "pass": 1, "lens": "facts", **kw})


def run(**kw):
    return ins("project_runs", **{"ref": "b" * 32, "project_id": 1, "task_id": 1, "kind": "lens", "lens": "facts", "pass": 1, **kw})


def card(**kw):
    return ins("project_cards", **{"project_id": 1, "task_id": 1, "kind": "unchecked", **kw})


def stepr(**kw):
    return ins("staff_steps", **{"project_id": 1, "version": 1, **kw})


JOB = {"skill": "tax law", "why": "w" * 10, "first_job": "f" * 10}


def req(**kw):
    return ins("staff_requests", **{"origin": "chat", "dept": "fin", "head": "mali", "asked_by": "discord:1", "channel_id": 1,
                                    "status": "asking", **kw})


def member(**kw):
    return ins("staff_members", **{"persona": "nok", "request_id": 1, "dept": "fin", "head": "mali", "source": "chat", **JOB,
                                   "outside_text": 1, "profile": "p" * 100, "day": "2026-01-01", **kw})


def notice(**kw):
    return ins("staff_notices", **{"kind": "hired", "persona": "seed", **kw})


def idle(**kw):
    return notice(**{"kind": "idle", "month": "2026-01", **kw})


def answer(**kw):
    return notice(**{"kind": "answer", "persona": None, "channel_id": 1, "text": "hi", **kw})


# rows that exist at 0018: an active project, a reviewing task with a running check run, an open card, an overridden persona
OLD_ROWS = [
    ins("projects", id=1, guild_id=1, channel_id=2, thread_id=3, owner_agent="praw", topic="t", lang="en", status="active",
        version=1, approved_at=TS, budget_micro=20_000_000),
    ins("project_versions", project_id=1, n=1, status="approved", budget_micro=20_000_000, plan='{"tasks": []}',
        plan_sha256="a" * 64, approved_by="discord:1", approved_at=TS),
    ins("project_tasks", id=1, project_id=1, version=1, num=1, kind="work", title="Task 1", what="x" * 10, done_when="x" * 5,
        maker="mali", checker="ton", status="reviewing", result_title="Draft", result_text="body", rounds=2),
    ins("project_tasks", id=2, project_id=1, version=1, num=2, kind="work", title="Task 2", what="x" * 10, done_when="x" * 5,
        maker="mali", checker="ton", status="waiting_owner", step_kind="owner", step_what="sign it"),
    ins("project_runs", ref=H, project_id=1, task_id=1, kind="check", step=json.dumps({"action": "return", "note": "fix it"})),
    ins("project_cards", id="c" * 36, project_id=1, version=1, task_id=2, kind="owner", message_id=55),
    ins("project_runs", ref="e" * 32, project_id=1, kind="report", status="ok", started_at=TS, finished_at="2026-01-02T00:00:00.000Z"),
    ins("project_cards", id="f" * 36, project_id=1, kind="report", status="done", outcome="approved", decided_by="discord:2",
        decided_at="2026-01-03T00:00:00.000Z", reminded_at="2026-01-04T00:00:00.000Z", created_at=TS),
    ins("usage_events", agent_id="ton", day="2026-01-01", provider="p", model="m", purpose="chat", cost_micro_usd=5, ref=H),
    ins("personas_runtime", id="mali", kind="override", updated_by="discord:1", ov_name="Mali B", ov_deny='["x"]'),
]


def versions(tmp_path, top):
    v = tmp_path / f"v{top}"
    v.mkdir(exist_ok=True)
    for f in sorted(VERSIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= top:
            shutil.copy(f, v)
    return v


def query(path, sql):
    c = connect(path)
    try:
        return [tuple(r) for r in c.execute(sql)]
    finally:
        c.close()


def schema(path):
    return query(path, "SELECT type, name, sql FROM sqlite_master ORDER BY type, name")


def snapshot(path, cols):
    return {t: query(path, f"SELECT {c} FROM {t} ORDER BY {c}") for t, c in cols.items()}


def columns(path):
    names = [r[0] for r in query(path, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
                                       " AND name <> 'schema_version'")]
    return {t: ",".join(f'"{r[1]}"' for r in query(path, f"PRAGMA table_info({t})")) for t in names}


def healthy(path):
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


def old_db(tmp_path):
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, versions(tmp_path, 18)) == 18
    c = connect(p)
    for s in OLD_ROWS:
        c.execute(*s)
    c.commit()
    c.close()
    cols = columns(p)
    return p, cols, snapshot(p, cols), schema(p)


@pytest.fixture
def up(tmp_path):
    """(path, 0018 columns, 0018 rows, 0018 schema) of a database upgraded to 0019."""
    p, cols, rows, sch = old_db(tmp_path)
    assert migrate(p, versions(tmp_path, 19)) == 19
    return p, cols, rows, sch


@pytest.fixture
def db(up):
    c = connect(up[0])
    c.execute(*req(status="hired", persona="seed", ended_at=TS, **JOB))  # request 1
    c.execute(*member(persona="seed"))
    yield c
    c.close()


def test_sql_equals_spec():
    assert (VERSIONS_DIR / "0019_staff_qa.sql").read_text() == block("### 2.1 Migration 0019")


def test_upgrade_from_0018_keeps_old_rows(up):
    p, cols, rows, _ = up
    healthy(p)
    assert snapshot(p, cols) == rows
    assert NEW_TABLES <= set(columns(p))
    assert query(p, "SELECT lens_returns, lens_pass, lens_open FROM project_tasks") == [(0, 0, 0)] * 2


def test_rerun_is_noop(up, tmp_path):
    p, cols, rows, _ = up
    before = schema(p)
    assert migrate(p, versions(tmp_path, 19)) == 19
    assert schema(p) == before and snapshot(p, cols) == rows
    assert query(p, "SELECT count(*) FROM schema_version WHERE version=19") == [(1,)]


async def test_live_rows_upgrade_and_recover_settles_the_run(up):
    p, cols, rows, _ = up
    assert snapshot(p, cols) == rows  # equal after the upgrade, before recover touches them
    assert migrate(p) >= 20  # the runtime opens only a database at head
    d = await open_database(p)
    try:
        async def nothing(*a, **kw):
            pass

        logged = []
        px = Projects(NS(db=d, log=NS(write_log=lambda *a, **kw: logged.append((a, kw)))))
        px.repo, px.surface = ProjectRepo(d, 30), NS(say=nothing, close_card=nothing, status=nothing)
        px.rounds, px.cost = Rounds(px), Cost(px)
        await Runner(px).recover()
        assert not [x for x in logged if x[0][1] == "project.tick_failed"], logged
    finally:
        await d.close()
    assert query(p, "SELECT status FROM project_runs WHERE kind='check'") == [("ok",)]
    assert query(p, "SELECT status, returns, lens_returns, feedback FROM project_tasks WHERE id=1") == [("ready", 1, 0, "fix it")]
    assert query(p, "SELECT status, kind FROM project_cards WHERE task_id=2") == [("open", "owner")]
    healthy(p)


def test_lens_returns_0_to_2_apart_from_returns(db):
    for n in (0, 1, 2):
        db.execute("UPDATE project_tasks SET lens_returns=? WHERE id=1", (n,))
        assert tuple(db.execute("SELECT lens_returns, returns FROM project_tasks WHERE id=1").fetchone()) == (n, 0)
    db.execute("UPDATE project_tasks SET returns=1 WHERE id=1")
    assert db.execute("SELECT lens_returns FROM project_tasks WHERE id=1").fetchone()[0] == 2
    for bad in (3, -1):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.execute("UPDATE project_tasks SET lens_returns=? WHERE id=1", (bad,))


@pytest.mark.parametrize("col,value", [("lens_pass", -1), ("lens_pass", 1001), ("lens_open", 2)])
def test_new_task_column_check(db, col, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        db.execute(f"UPDATE project_tasks SET {col}=? WHERE id=1", (value,))


ENDED = {"ended_at": TS}
# (good row builder, changes that each must break a CHECK)
BAD = [
    (lensrow, [{"pass": 0}, {"pass": 1001}, {"lens": "x"}, {"tries": 4}, {"next_at": "x"}, {"verdict": "x"}, {"findings": "nope"},
               {"findings": "{}"}, {"findings": json.dumps([1] * 9)}, {"findings": json.dumps(["x" * 40000])},
               {"verdict": "waived"}, {"decided_by": "discord:1"}, {"verdict": "waived", "decided_by": "x"}, {"updated_at": "x"}]),
    (run, [{"kind": "x"}, {"lens": "x"}, {"pass": 0}, {"pass": 1001}, {"lens": None}, {"pass": None}, {"lens": None, "pass": None},
           {"kind": "round"}, {"task_id": None}, {"kind": "staff", "lens": None, "pass": None}, {"ref": "bad"},
           {"ref": "CT-DEV-0001"}, {"status": "x"}, {"status": "ok"}, {"finished_at": TS}, {"step": "nope"},
           {"started_at": "2026-01-01"}, {"status": "ok", "finished_at": "2026-01-01"}]),
    (card, [{"kind": "x"}, {"task_id": None}, {"status": "x"}, {"status": "claimed", "decided_by": "discord:1"},
            {"status": "done"}, {"id": "short"}, {"payload": "[]"}, {"version": 0}, {"outcome": "x" * 81}, {"message_id": 0},
            {"decided_by": "x"}, {"decided_at": "2026-01-01"}, {"reminded_at": "2026-01-01"}, {"created_at": "2026-01-01"},
            {"kind": "approve", "task_id": None}]),
    (stepr, [{"started_at": "x"}, {"ended_at": "x", "end_reason": "complete"}, {"ended_at": TS}, {"end_reason": "complete"},
             {"ended_at": TS, "end_reason": "x"}]),
    (req, [{"origin": "x"}, {"origin": "project", "asked_by": None, "version": 0}, {"seat": 0}, {"seat": 4}, {"dept": "f"}, {"dept": "1fin"}, {"dept": "Fin"},
           {"head": "M"}, {"asked_by": "x"}, {"asked_by": None}, {"origin": "project"}, {"project_id": 1}, {"version": 1},
           {"channel_id": 0}, {"skill": "ab"}, {"why": "short"}, {"first_job": "short"}, {"outside_text": 2},
           {"status": "x", **ENDED}, {"run_ref": "bad"}, {"answer": "[]"}, {"answer": "nope"}, {"tries": 4}, {"fails": 4},
           {"next_at": "x"}, {"code": "Bad"}, {"persona": "a"}, {"created_at": "x"}, {"ended_at": TS}, {"status": "none"},
           {"status": "none", "ended_at": "x"}, {"status": "writing"}, {"status": "covered", **ENDED, **JOB},
           {"status": "refused", **ENDED, **JOB}, {"status": "dropped", **ENDED}]),
    (member, [{"persona": "n"}, {"persona": "Nok"}, {"dept": "1x"}, {"head": "M"}, {"asked_by": "x"}, {"source": "P-x"},
              {"skill": "ab"}, {"why": "short"}, {"first_job": "short"}, {"outside_text": 2}, {"profile": "p" * 99},
              {"profile": "p" * 3001}, {"day": "2026-13-01"}, {"created_at": "x"}]),
    (notice, [{"kind": "x"}, {"persona": None}, {"text": "hi", "channel_id": 1}, {"kind": "idle"}, {"month": "2026-01"}, {"channel_id": 0},
              {"status": "x"}, {"status": "sent"}, {"tries": -1}, {"next_at": "x"}, {"message_id": 0}, {"created_at": "x"},
              {"id": "short"}]),
    (idle, [{"month": "2026-13"}, {"month": "2026-1"}, {"month": None}]),
    (answer, [{"persona": "seed"}, {"text": None}, {"channel_id": None}, {"text": ""}, {"text": "x" * 1901}]),
]
CASES = [(make, change) for make, changes in BAD for change in changes]


@pytest.mark.parametrize("make,change", CASES, ids=[f"{m.__name__}-{i}-{'+'.join(c)}" for i, (m, c) in enumerate(CASES)])
def test_new_check_refuses_bad_row(db, make, change):
    if "request_id" not in change and make is member:
        db.execute(*req())  # request 2
        change, make = {"request_id": 2, **change}, member
    good = {k: v for k, v in change.items() if k == "request_id"}
    db.execute("SAVEPOINT s")
    db.execute(*make(**good))  # the unchanged twin goes in, so only the change is refused
    db.execute("ROLLBACK TO s")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        db.execute(*make(**change))


def test_unique_and_foreign_keys(db):
    db.execute(*notice())
    db.execute(*idle())
    db.execute(*card())
    for s in (notice(), idle(), card(), member(persona="seed"), member()):  # member(): request_id 1 is taken
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            db.execute(*s)
    for s in (notice(persona="ghost"), lensrow(task_id=99), stepr(version=9), run(task_id=99), card(task_id=99)):
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            db.execute(*s)


def test_every_row_kind_of_2_3(db):
    db.execute(*run())
    db.execute(*run(ref="d" * 32, kind="staff", task_id=None, lens=None, **{"pass": None}))
    db.execute(*card())
    for action, actor in (("request", "agent:fahsai"), ("hire", "agent:fahsai"), ("refuse", "agent:fahsai"), ("fire", "discord:1")):
        db.execute(*ins("audit_log", scope="persona", ref="nok", action=action, actor=actor))
    db.execute(*ins("usage_events", agent_id="fahsai", day="2026-01-01", provider="p", model="m", purpose="chat", cost_micro_usd=1))
    db.execute(*ins("personas_runtime", id="nok", kind="hired", name="Nok", aliases='["nok"]', role="r", model="x/y", dept="fin",
                    updated_by="cli:system"))


def test_part_a_rows_read_back(db):
    db.execute(*stepr(ended_at=TS, end_reason="complete"))
    db.execute(*req(origin="project", project_id=1, version=1, asked_by=None, status="hired", persona="nok", ended_at=TS,
                    answer='{"need": true}', **JOB))
    db.execute(*member(request_id=2, source="P-1"))
    db.execute(*notice(persona="nok"))
    one = lambda sql: tuple(db.execute(sql).fetchone())
    assert one("SELECT ended_at, end_reason FROM staff_steps WHERE project_id=1 AND version=1") == (TS, "complete")
    assert one("SELECT origin, persona, skill, answer FROM staff_requests WHERE id=2") == ("project", "nok", "tax law", '{"need": true}')
    assert one("SELECT request_id, source, profile FROM staff_members WHERE persona='nok'") == (2, "P-1", "p" * 100)
    nid, status = one("SELECT id, status FROM staff_notices WHERE persona='nok'")
    assert len(nid) == 36 and status == "unsent"


def test_rollback_on_copy(up, tmp_path):
    p, cols, rows, sch = up
    copy = str(Path(p).with_name("copy.db"))
    src, dst = connect(p), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.close()
    Path(copy).chmod(0o600)
    c = connect(copy)
    c.execute("UPDATE project_tasks SET status='waiting_owner' WHERE id=1")
    for s in (card(), run(), run(ref="d" * 32, kind="staff", task_id=None, lens=None, **{"pass": None}), lensrow(), stepr(),
              req(status="hired", persona="nok", ended_at=TS, **JOB), member(), notice(persona="nok"),
              ins("personas_runtime", id="nok", kind="hired", name="Nok", aliases='["nok"]', role="r", model="x/y", dept="fin",
                  updated_by="cli:system"),
              ins("settings", key="qa.lenses", value="on", updated_by="discord:1"),
              ins("settings", key="staff.auto_hire", value="on", updated_by="discord:1")):
        c.execute(*s)
    c.commit()
    c.executescript(ROLLBACK)
    c.close()
    healthy(copy)
    assert schema(copy) == sch
    assert query(copy, "SELECT max(version) FROM schema_version") == [(18,)]
    assert query(copy, "SELECT status FROM project_tasks WHERE id=1") == [("reviewing",)]
    assert query(copy, "SELECT status, updated_by FROM personas_runtime WHERE id='nok'") == [("fired", "cli:rollback")]
    after = snapshot(copy, cols)
    after["personas_runtime"] = [r for r in after["personas_runtime"] if r[0] != "nok"]
    assert after == rows
    assert migrate(copy, versions(tmp_path, 19)) == 19  # again, after the rollback
    healthy(copy)
