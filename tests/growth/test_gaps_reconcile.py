"""TASK-089 T89-26: GapService.reconcile, follow-ups, red close (#33-#36, #38, RF-19). Fake CodeService; real DB."""
import types

import pytest

from core.growth import gaps as GG
from tests.growth.test_gaps import Log, gap

CODE = "CT-HQ-0001"


class FakeCode:
    def __init__(self, ci="failed", live=False, refuse=None):
        self.ci, self.live, self.follow, self.closed, self.refuse = ci, live, [], [], refuse

    async def grow_ci(self, code):
        return self.ci

    async def close_grow_pr(self, code):
        self.closed.append(code)
        return True

    async def is_live(self, code):
        return self.live

    async def start_grow(self, gctx, args, grow):
        self.follow.append((gctx, args, grow))
        return types.SimpleNamespace(ok=self.refuse is None, error=self.refuse)

    async def merged_tools(self, code):
        return []


class Settings:
    def __init__(self, **on):
        self.on = {"growth.self_grow.enabled": True, "code.self_enabled": True, **on}

    async def self_enabled(self, k):
        return self.on[k]

    async def code_enabled(self):
        return self.on.get("code.enabled", True)


def mksvc(db, code=None, settings=None):
    ctx = types.SimpleNamespace(db=db, log=Log(), code=code or FakeCode(), settings=settings or Settings(),
                                personas=types.SimpleNamespace(get=lambda i: types.SimpleNamespace(id=i)), config=None, approver_policy=None)
    return GG.GapService(ctx)


async def mkrow(db, status="open", pr=1, error=None, merge=None, deploy=None, age="-60 minutes", origin="self_grow", attempts=1, followups=0, gstatus="building"):
    gid = await db.fetchval("INSERT INTO gap_groups (slug,kind,status,attempts,code) VALUES ('pdf-csv','tool',?1,?2,?3) RETURNING id", gstatus, attempts, CODE)
    await gap(db, gid)
    await db.execute(
        "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin, origin_channel_id, origin_thread_id, target, "
        "fork_owner, status, pr_number, error, tier, merge_sha, merged_at, deploy, activity_at) VALUES (?1,'HQ','praw','praw','o','r','master','ai/ct-hq-0001','goal goal goal',"
        "'discord',5,6,'self','f',?2,?3,?4,CASE WHEN ?5 IS NULL THEN NULL ELSE 'auto' END,?5,CASE WHEN ?5 IS NULL THEN NULL ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END,?6,"
        f"strftime('%Y-%m-%dT%H:%M:%fZ','now',?7))", CODE, status, pr, error, merge, deploy, age)
    await db.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids, notify_ids, followups) VALUES (?1,?2,?3,'2026-12-21','[1]','[1]',?4)",
                     CODE, gid, origin, followups)
    return gid


async def grp(db):
    return await db.fetchrow("SELECT status, attempts, note FROM gap_groups")


async def test_red_ci_followup_once_then_close_after_24h_then_parked(db):  # #33
    await mkrow(db, followups=0, attempts=1)
    c = FakeCode()
    s = mksvc(db, c)
    await s.reconcile()
    (gctx, args, gs), = c.follow
    assert args == {"task": CODE, "goal": GG.FOLLOWUP_CI + "\n\nOriginal goal:\ngoal goal goal"} and (gs.origin, gs.group_id, gs.gap_ids, gs.goal, gs.row_taint) == ("grow_followup", 1, (), "", False)
    assert (gctx.trigger, gctx.human_actor, gctx.origin, gctx.channel_id, gctx.thread_id, gctx.human_user_id) == ("self_grow", None, "discord", 5, 6, None)
    assert c.closed == []
    await db.execute("UPDATE gap_tasks SET followups=1")  # what the follow-up tx does; attempts become 2
    await db.execute("UPDATE gap_groups SET attempts=2")
    await s.reconcile()
    assert len(c.follow) == 1 and c.closed == []  # second red, under 24 h: nothing
    await db.execute("UPDATE code_tasks SET activity_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-1500 minutes')")
    await s.reconcile()
    assert c.closed == [CODE] and len(c.follow) == 1
    await db.execute("UPDATE code_tasks SET status='closed', error='closed_unmerged'")  # the watcher closed the PR
    await s.reconcile()
    g = await grp(db)
    assert (g["status"], g["note"]) == ("parked", "closed_unmerged")


async def test_followup_goal_fits_the_request_length():
    for t in (GG.FOLLOWUP_CI, GG.FOLLOWUP_WORKER):
        assert 10 <= len(t) <= 4000


async def test_followup_goal_keeps_original_and_cap(db):  # RW-1
    await mkrow(db)
    await db.execute("UPDATE code_tasks SET goal=?1", "G" * 4000)
    c = FakeCode()
    await mksvc(db, c).reconcile()
    goal = c.follow[0][1]["goal"]
    assert goal.startswith(GG.FOLLOWUP_CI) and "Original goal:\nGGG" in goal and len(goal) == 4000


@pytest.mark.parametrize("age,closes", [("-1439 minutes", False), ("-1441 minutes", True)])
async def test_red_close_boundary(db, age, closes):  # RF-19
    await mkrow(db, followups=1, attempts=2, age=age)
    c = FakeCode()
    await mksvc(db, c).reconcile()
    assert (c.closed == [CODE]) is closes and c.follow == []


@pytest.mark.parametrize("ci", ["ok", "pending", "unknown"])
async def test_non_red_ci_does_nothing(db, ci):
    await mkrow(db, age="-1800 minutes")
    c = FakeCode(ci)
    await mksvc(db, c).reconcile()
    assert c.follow == [] and c.closed == [] and (await grp(db))["status"] == "building"


async def test_worker_failed_no_pr_follows_up_worker(db):  # #34
    await mkrow(db, status="failed", pr=None, error="worker_failed")
    c = FakeCode()
    await mksvc(db, c).reconcile()
    assert c.follow[0][1] == {"task": CODE, "goal": GG.FOLLOWUP_WORKER + "\n\nOriginal goal:\ngoal goal goal"} and (await grp(db))["status"] == "building"


@pytest.mark.parametrize("err", ["no_changes", "protected_path", "grow_disabled", "pr_failed"])
async def test_no_retry_errors_fail_without_followup(db, err):  # #34
    await mkrow(db, status="failed", pr=None, error=err)
    c = FakeCode()
    await mksvc(db, c).reconcile()
    g = await grp(db)
    assert c.follow == [] and (g["status"], g["note"]) == ("failed", err)
    assert (await db.fetchrow("SELECT old_value, new_value, actor FROM audit_log WHERE field='status'"))["actor"] == "cli:system"


async def test_second_worker_failure_no_followup_parks(db):  # #34
    await mkrow(db, status="failed", pr=None, error="worker_failed", followups=1, attempts=2)
    c = FakeCode()
    await mksvc(db, c).reconcile()
    assert c.follow == [] and (await grp(db))["status"] == "parked"


async def test_retry_on_covers_fail_call_sites():
    import re
    from pathlib import Path
    from core.jobs import repo
    base = Path(GG.__file__).parent.parent
    svc = base.joinpath("code", "service.py").read_text()
    job = base.joinpath("jobs", "kinds", "code_task.py").read_text()
    sites = set(re.findall(r'_fail\(code, "([a-z_]+)"', svc))  # literal tokens
    assert 'f"job_{status}"' in svc  # job_<terminal status>
    sites |= {"job_" + s for s in repo.TERMINAL if s != "succeeded"}
    sites |= set(re.findall(r'"error": "(worker_[a-z_]+)"', job)) | set(re.findall(r'else "(worker_[a-z_]+)"\)', svc))
    assert GG.RETRY_ON <= sites, GG.RETRY_ON - sites
    assert not (GG.RETRY_ON & {"no_changes", "protected_path", "grow_disabled", "self_disabled", "secret_found", "job_cancelled"})
    assert {"worker_failed", "worker_timeout", "job_failed", "job_timed_out"} <= GG.RETRY_ON


async def test_gap_build_rows_get_no_followup_no_close(db):  # #35
    await mkrow(db, origin="gap_build", followups=0, attempts=1, age="-1800 minutes")
    await db.execute("UPDATE gap_tasks SET followups=0")
    c = FakeCode()
    await mksvc(db, c).reconcile()
    assert c.follow == [] and c.closed == [] and (await grp(db))["status"] == "building"
    await db.execute("UPDATE code_tasks SET status='failed', pr_number=NULL, error='worker_failed'")
    await mksvc(db, c).reconcile()
    assert c.follow == [] and (await grp(db))["status"] == "failed"


@pytest.mark.parametrize("off", ["growth.self_grow.enabled", "code.self_enabled", "code.enabled"])
async def test_switches_off_no_followup_fail_and_close(db, off):  # #36, RW-2
    await mkrow(db, age="-1800 minutes")  # red CI past 24 h
    c = FakeCode()
    s = mksvc(db, c, Settings(**{off: False}))
    await s.reconcile()
    assert c.follow == [] and (await grp(db))["status"] == "building"
    # code.self_enabled / growth off: _on() is false, so the watcher side is not ours to close; code.enabled off still closes
    assert c.closed == ([CODE] if off == "code.enabled" else [])
    await db.execute("UPDATE code_tasks SET status='failed', pr_number=NULL, error='worker_failed'")
    await s.reconcile()
    assert c.follow == [] and (await grp(db))["status"] == "failed"


async def test_refused_ci_followup_not_retried_then_closes(db):  # RW-2
    await mkrow(db, age="-60 minutes")
    c = FakeCode(refuse="code_refused:x")
    s = mksvc(db, c)
    await s.reconcile()
    assert len(c.follow) == 1 and c.closed == [] and (await grp(db))["status"] == "building"
    await s.reconcile()
    assert len(c.follow) == 1  # no second attempt
    await db.execute("UPDATE code_tasks SET activity_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-1500 minutes')")
    await s.reconcile()
    assert len(c.follow) == 1 and c.closed == [CODE]


async def test_refused_worker_followup_fails_group(db):  # RW-2
    await mkrow(db, status="failed", pr=None, error="worker_failed")
    c = FakeCode(refuse="code_refused:x")
    s = mksvc(db, c)
    await s.reconcile()
    g = await grp(db)
    assert len(c.follow) == 1 and (g["status"], g["note"]) == ("failed", "worker_failed")
    await s.reconcile()
    assert len(c.follow) == 1


async def test_bump_resets_attempts_only_from_live(db):  # RW-3
    for st, att in (("live", 0), ("shipped", 2)):
        await db.execute("DELETE FROM gap_groups")
        gid = await db.fetchval("INSERT INTO gap_groups (slug,kind,status,attempts,code) VALUES ('pdf-csv','tool',?1,2,?2) RETURNING id", st, CODE)
        await db.execute(GG._BUMP, gid)
        assert tuple((await db.fetchrow("SELECT status, attempts FROM gap_groups")).values()) == ("open" if st == "live" else st, att)


# ---- #38 state table
@pytest.mark.parametrize("kw", [dict(status="cancelled", pr=None, error="cancelled"), dict(status="closed", pr=1, error=None)])
async def test_dead_rows_fail_the_group(db, kw):
    await mkrow(db, **kw)
    await mksvc(db).reconcile()
    assert (await grp(db))["status"] in ("failed", "parked") and (await grp(db))["note"] == (kw["error"] or "cancelled")


async def test_no_code_task_row_fails_with_cancelled(db):
    gid = await db.fetchval("INSERT INTO gap_groups (slug,kind,status,code,attempts) VALUES ('x-grp','tool','building','CT-HQ-0009',2) RETURNING id")
    await mksvc(db).reconcile()
    assert (await grp(db))["status"] == "parked" and (await grp(db))["note"] == "cancelled"


async def test_merged_then_deployed_goes_shipped_then_live(db):
    await mkrow(db, status="closed", merge="a" * 40, deploy="deployed")
    await db.execute("UPDATE gaps SET thread_id=NULL")
    c = FakeCode()
    s = mksvc(db, c)
    s.ctx.bot = types.SimpleNamespace(get_channel=lambda i: None)
    s.ctx.sinks = None
    await s.reconcile()
    assert (await grp(db))["status"] == "live"
    assert [r["new_value"] for r in await db.fetch("SELECT new_value FROM audit_log WHERE field='status' ORDER BY id")] == ["shipped", "live"]


@pytest.mark.parametrize("daily,is_live,exp", [(False, True, "shipped"), (True, False, "shipped"), (True, True, "live")])
@pytest.mark.parametrize("deploy", ["manual_required", "not_live", "ci_failed"])
async def test_manual_required_goes_live_only_on_daily_is_live(db, deploy, daily, is_live, exp):
    await mkrow(db, status="closed", merge="a" * 40, deploy=deploy, gstatus="shipped")
    s = mksvc(db, FakeCode(live=is_live))
    s.ctx.bot = types.SimpleNamespace(get_channel=lambda i: None)
    await s.reconcile(daily)
    assert (await grp(db))["status"] == exp


async def test_deploy_waiting_stays_shipped(db):
    await mkrow(db, status="closed", merge="a" * 40, deploy="waiting", gstatus="shipped")
    await mksvc(db, FakeCode(live=True)).reconcile(True)
    assert (await grp(db))["status"] == "shipped"


async def test_reconcile_isolates_group_errors(db):  # RF-19
    await mkrow(db, status="failed", pr=None, error="no_changes")
    g2 = await db.fetchval("INSERT INTO gap_groups (slug,kind,status,code,attempts) VALUES ('second-g','tool','building','CT-HQ-0002',2) RETURNING id")
    c = FakeCode()
    s = mksvc(db, c)
    real = s._reconcile_one

    async def boom(g, daily):
        if g["slug"] == "pdf-csv":
            raise RuntimeError("x")
        return await real(g, daily)
    s._reconcile_one = boom
    await s.reconcile()
    assert (await db.fetchrow("SELECT status FROM gap_groups WHERE id=?1", g2))["status"] == "parked"
    assert s.ctx.log.recs[-1]["event"] == "gap.reconcile_failed" and s.ctx.log.recs[-1]["level"] == "WARNING"
