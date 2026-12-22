"""TASK-089 T89-19: growth-off strip and ship gate (spec 3.8; test #56, RF-13, N5, C-11)."""
import pytest

from tests.code.test_code_service import e, remote, sh, writer  # noqa: F401  (fixtures)
from tests.code.test_grow_request import grow_ask, growing, mkgroup, GG  # noqa: F401
from tests.code.test_self_request import ask, s  # noqa: F401  (fixtures)
from tests.code.test_self_ship import GH as ShipGH
from tests.code.test_self_watcher import CODE, GH, mkrow, tick, w  # noqa: F401  (fixtures)

MARKED = "intro\n<!-- employee-self v1 code=CT-HQ-0001 run=1 taint=clean head=" + "a" * 40 + " -->\nend"


async def grow_pr(w, origin="self_grow", on=True):
    await mkrow(w)
    gid = await w.db.fetchval("INSERT INTO gap_groups (slug, kind) VALUES ('pdf-to-csv','tool') RETURNING id")
    await w.db.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids) VALUES (?1, ?2, ?3, '2026-12-20', '[1]')", CODE, gid, origin)
    await w.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('growth.self_grow.enabled', ?1, 'cli:x')", "on" if on else "off")
    w.gh.body = MARKED


async def test_growth_off_strips_marker_no_merge(w):  # #56
    await grow_pr(w, on=False)
    await tick(w)
    (p,) = w.gh.posted("PATCH")
    assert p[3] == {"body": "intro\nend"} and w.gh.posted("PUT") == [] and w.gh.posted("POST") == []
    await tick(w)
    assert len(w.gh.posted("PATCH")) == 1  # once: the marker is gone


async def test_gap_build_pr_untouched_and_growth_on_untouched(w):  # #56
    await grow_pr(w, origin="gap_build", on=False)
    await tick(w)
    assert w.gh.posted("PATCH") == []
    await w.db.execute("DELETE FROM gap_tasks")
    await w.db.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids) VALUES (?1, 1, 'self_grow', '2026-12-20', '[1]')", CODE)
    await w.db.execute("UPDATE settings SET value='on' WHERE key='growth.self_grow.enabled'")
    await tick(w)
    assert w.gh.posted("PATCH") == []


async def test_strip_case_insensitive_and_skips_merged(w):  # RF-13
    await grow_pr(w, on=False)
    w.gh.body = "a\n<!-- EMPLOYEE-SELF v1 code=x -->\nb"
    await tick(w)
    assert w.gh.posted("PATCH")[0][3] == {"body": "a\nb"}
    w.gh.calls.clear()
    w.gh.body, w.gh.merged, w.gh.state = MARKED, True, "closed"
    await tick(w)
    assert w.gh.posted("PATCH") == []


async def test_strip_patch_failure_retried(w):  # RF-13
    await grow_pr(w, on=False)
    w.gh.status[("PATCH", "UP/pulls/7")] = 500
    await tick(w)
    assert len(w.gh.posted("PATCH")) == 1 and "employee-self" in w.gh.body.lower()
    del w.gh.status[("PATCH", "UP/pulls/7")]
    await tick(w)
    assert len(w.gh.posted("PATCH")) == 2 and "employee-self" not in w.gh.body.lower()


async def test_growth_off_while_running_grows_no_pr(s):  # N5
    plan = await mkgroup(s)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE settings SET value='off' WHERE key='growth.self_grow.enabled'")
    await s.job(writer("notes/a.txt"))
    row = await s.row(CODE)
    assert (row["status"], row["error"], row["pushed_sha"], row["pr_number"]) == ("failed", "grow_disabled", None, None)


async def test_followup_push_stopped_when_growth_off(s):  # N5
    plan = await mkgroup(s)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='cloning', runs=2")
    await s.db.execute("UPDATE code_tasks SET status='shipping', head_sha=?1, pushed_sha=NULL", "a" * 40)
    await s.db.execute("UPDATE settings SET value='off' WHERE key='growth.self_grow.enabled'")
    await s.svc._ship(CODE, {})
    assert (await s.row(CODE))["error"] == "grow_disabled"


async def test_gap_build_row_still_ships_with_growth_off(s, remote):
    from core.code.service import GrowCtx, GrowStart
    from tests.code.test_self_request import founder, GOAL
    plan = await mkgroup(s)
    await s.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('growth.self_grow.enabled','off','cli:x')")
    t = founder()
    gs = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, GOAL["goal"], plan.members, plan.updated_at)
    assert (await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), gs)).ok
    await s.settle()
    s.svc.sp_opener = ShipGH(remote)
    await s.job(writer("notes/a.txt", "hi\n", "Add a note"))
    row = await s.row(CODE)
    assert (row["status"], row["error"], row["pr_number"]) == ("open", None, 7)
