"""TASK-089 request path (T89-12..19): CodeService._request / start_grow with GrowStart. Fakes only."""
import inspect
import re
from pathlib import Path

from core.code import tools as T
from core.code.service import CodeService, GrowCtx, GrowStart
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_self_request import s, founder, ask, n, GOAL, OWNER  # noqa: F401  (fixtures)


async def test_request_has_no_grow_param_and_specs_pass_two_args(s):  # #31
    assert list(inspect.signature(CodeService.request).parameters) == ["self", "ctx", "args"]
    assert list(inspect.signature(CodeService.start_grow).parameters) == ["self", "gctx", "args", "grow"]
    seen = []

    async def fake(ctx, a):
        seen.append((ctx, a))

    s.svc.request = fake
    (spec,) = T.specs(s.svc)
    await spec.handler("c", {"x": 1})
    assert seen == [("c", {"x": 1})]
    src = Path(T.__file__).read_text()
    assert "start_grow" not in src and "_request" not in src


async def test_grow_ctx_works_where_toolctx_did(s):
    t = founder()
    g = GrowCtx(t.agent, t.trigger, t.human_actor, t.origin, t.human_user_id, t.channel_id, t.thread_id, False)
    p = await mkgroup(s)
    r = await s.svc.start_grow(g, dict(GOAL), GrowStart("gap_build", p.group_id, p.gap_ids, False, GOAL["goal"], p.members, p.updated_at))
    await s.settle()
    assert r.ok, r.error


# ---------------------------------------------------------------- shared helpers (T89-13..19)
import sys  # noqa: E402

import pytest  # noqa: E402

from core.interfaces import Actor  # noqa: E402

GG = {"target": "self", "gap_group": "pdf-to-csv"}
TASK_GOAL = "Build a self tool that converts pdf to csv"


async def mkgroup(s, slug="pdf-to-csv", n_gaps=2, status="open", signal_key=None, kind="tool", tainted=0):
    """A real group with `n_gaps` agent gaps; returns the GrowStart a GapService.plan would give."""
    gid = await s.db.fetchval("INSERT INTO gap_groups (slug, kind, status, signal_key) VALUES (?1, ?2, ?3, ?4) RETURNING id", slug, kind, status, signal_key)
    ids = []
    for i in range(n_gaps):
        ids.append(await s.db.fetchval(
            "INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, run_trigger, tainted) "
            "VALUES (?1, ?2, 'agent', ?3, 'praw', 5, ?4, ?5) RETURNING id", gid, kind, f"convert pdf {i}", "human_message", tainted))
    ua = await s.db.fetchval("SELECT updated_at FROM gap_groups WHERE id=?1", gid)
    return GrowStart("self_grow", gid, tuple(ids), bool(tainted), TASK_GOAL, tuple(ids), ua, tuple(ids))


class FakeGaps:
    def __init__(self, plan):
        self.p = plan
        self.calls = []

    async def plan(self, slug):
        self.calls.append(slug)
        return self.p


def growing(s, plan, on=True):
    s.ctx.gaps = FakeGaps(plan)
    return s.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('growth.self_grow.enabled', ?1, 'cli:x')", "on" if on else "off")


def runctx(tainted=False, trigger="self_grow", actor=None):
    return founder(tainted=tainted, trigger=trigger, actor=None) if actor is None else founder(tainted=tainted, trigger=trigger, actor=actor)


async def grow_ask(s, ctx=None, args=GG):
    r = await s.svc.request(ctx or runctx(), dict(args))
    await s.settle()
    return r


async def counts(s):
    return [await s.db.fetchval(f"SELECT count(*) FROM {t}") for t in ("code_tasks", "gap_tasks")]


# ---------------------------------------------------------------- T89-13 check 6
async def test_tainted_run_with_gap_group_refused(s):  # #20
    plan = await mkgroup(s)
    await growing(s, plan)
    r = await grow_ask(s, runctx(tainted=True))
    assert r.error == "code_refused:tainted_run" and await counts(s) == [0, 0]
    assert (await s.db.fetchrow("SELECT status, attempts, code FROM gap_groups"))["status"] == "open"
    assert s.ctx.gaps.calls == []
    assert [a["new_value"] for a in await s.audit("refuse")] == ["tainted_run"]


@pytest.mark.parametrize("ctx", [lambda: founder(), lambda: founder(trigger="scheduled", actor=None), lambda: runctx(actor=OWNER),
                                 lambda: founder(trigger="self_grow", actor=OWNER)])
async def test_gap_group_not_founder_in_wrong_contexts(s, ctx):  # #21
    await growing(s, await mkgroup(s))
    r = await grow_ask(s, ctx())
    assert r.error == "code_refused:not_founder" and await counts(s) == [0, 0]
    assert [a["new_value"] for a in await s.audit("refuse")] == ["not_founder"]


async def test_repo_task_from_self_grow_not_allowed(e):  # #21
    t = runctx_repo(e)
    r = await e.svc.request(t, {"repo": "app", "goal": "Fix the login bug please"})
    assert r.error == "code_refused:not_allowed" and await e.db.fetchval("SELECT count(*) FROM code_tasks") == 0
    assert [a["new_value"] for a in await e.audit("refuse")] == ["not_allowed"]


def runctx_repo(e):
    from tests.artifacts.envhelp import PS, tctx
    t = tctx(PS["praw"])
    t.trigger, t.human_actor = "self_grow", None
    return t


async def test_request_switch_off_tokens(s, monkeypatch):
    await growing(s, await mkgroup(s), on=False)
    r = await grow_ask(s)
    assert r.error == "code_refused:grow_disabled" and await counts(s) == [0, 0]
    assert [a["new_value"] for a in await s.audit("refuse")] == ["grow_disabled"]
    await s.db.execute("UPDATE settings SET value='off' WHERE key='code.self_enabled'")
    assert (await grow_ask(s)).error == "code_refused:self_disabled"
    await s.db.execute("UPDATE settings SET value='on' WHERE key='code.self_enabled'")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert (await grow_ask(s)).error == "code_refused:not_configured"
    assert await counts(s) == [0, 0]


async def test_gap_group_without_gaps_service_not_configured(s):
    await growing(s, None)
    s.ctx.gaps = None
    assert (await grow_ask(s)).error == "code_refused:not_configured"


async def test_plan_refusal_token_is_surfaced_and_audited(s):
    await growing(s, "group_unqualified")
    r = await grow_ask(s)
    assert r.error == "code_refused:group_unqualified" and s.ctx.gaps.calls == ["pdf-to-csv"]
    assert [a["new_value"] for a in await s.audit("refuse")] == ["group_unqualified"]


async def test_start_grow_not_founder_and_disabled(s):
    plan = await mkgroup(s)
    await growing(s, plan, on=False)
    t = runctx()
    gc = lambda trig, act: GrowCtx(t.agent, trig, act, "discord", None, 5, None)  # noqa: E731
    assert (await s.svc.start_grow(gc("human_message", None), dict(GOAL), plan)).error == "code_refused:not_founder"
    assert (await s.svc.start_grow(gc("self_grow", Actor("discord", OWNER)), dict(GOAL), plan)).error == "code_refused:not_founder"
    assert (await s.svc.start_grow(gc("self_grow", None), dict(GOAL), plan)).error == "code_refused:grow_disabled"
    # gap_build needs a fresh Founder, and works with growth off
    bad = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, TASK_GOAL)
    assert (await s.svc.start_grow(gc("human_message", Actor("discord", "222222222222222222")), dict(GOAL), bad)).error == "code_refused:not_founder"
    assert await counts(s) == [0, 0]


async def test_row_taint_makes_task_tainted(s):
    plan = await mkgroup(s, tainted=1)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    assert (await s.row("CT-HQ-0001"))["tainted"] == 1


# ---------------------------------------------------------------- T89-14 caps and tx re-read
import datetime as dt  # noqa: E402


async def fake_task(s, n_, status="open", origin="self_grow", day="2026-12-21", pr=None, gid=None):
    code = f"CT-HQ-9{n_:03d}"
    await s.db.execute(
        "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin, origin_channel_id, target, "
        "fork_owner, status, pr_number) VALUES (?1,'HQ','praw','praw','o','r','master','ai/ct-hq-'||substr(?1,7),'goal goal goal','discord',5,'self','f',?2,?3)", code, status, pr)
    if gid is None:
        gid = await s.db.fetchval("INSERT INTO gap_groups (slug, kind) VALUES (?1, 'tool') RETURNING id", f"fk-{n_}")
        await s.db.execute("INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, run_trigger, tainted) "
                           "VALUES (?1,'tool','agent','x','praw',5,'human_message',0)", gid)
    await s.db.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids) VALUES (?1,?2,?3,?4,'[1]')", code, gid, origin, day)
    return code


def at(s, iso):
    s.svc.clock = lambda: dt.datetime.fromisoformat(iso)


async def test_day_cap_3_counts_self_grow_only_local_midnight(s):  # #23
    at(s, "2026-12-21T17:30:00+00:00")  # 00:30 on the 22nd in Asia/Bangkok
    await growing(s, await mkgroup(s))
    for i in range(3):
        await fake_task(s, i, status="closed", day="2026-12-22")
    await fake_task(s, 5, status="closed", origin="gap_build", day="2026-12-22")  # gap_build rows are not counted
    r = await grow_ask(s)
    assert r.error == "code_refused:grow_limit_day" and (await s.audit("refuse"))[-1]["new_value"] == "grow_limit_day"
    await s.db.execute("UPDATE gap_tasks SET day='2026-12-21'")  # UTC date of the same instant: not today locally
    assert (await grow_ask(s)).ok
    assert (await s.db.fetchrow("SELECT day FROM gap_tasks ORDER BY created_at DESC, rowid DESC LIMIT 1"))["day"] is not None


async def test_open_slot_cap_and_founder_slot_3(s):  # #24
    at(s, "2026-12-21T05:00:00+00:00")
    await growing(s, await mkgroup(s))
    a, b = await fake_task(s, 1, "open", day="2026-12-20"), await fake_task(s, 2, "running", day="2026-12-20")
    r = await grow_ask(s)
    assert r.error == "code_refused:grow_limit_open" and await counts(s) == [2, 2]
    assert (await ask(s)).ok  # a Founder human task still starts in slot 3
    r = await ask(s)
    assert r.error == "code_refused:self_limit_open"
    await s.db.execute("UPDATE code_tasks SET status='closed' WHERE code=?1", a)  # a closed row frees a slot
    await s.db.execute("UPDATE code_tasks SET status='closed' WHERE code='CT-HQ-0001'")
    assert (await grow_ask(s)).ok


async def test_open_slot_rules_failed_and_swept(s):  # RF-08
    at(s, "2026-12-21T05:00:00+00:00")
    await growing(s, await mkgroup(s))
    await fake_task(s, 1, "failed", pr=7, day="2026-12-20")      # holds a slot
    await fake_task(s, 2, "failed", pr=None, day="2026-12-20")   # frees it
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='closed' WHERE code='CT-HQ-0001'")
    await s.db.execute("UPDATE code_tasks SET status='swept', pr_number=8 WHERE code='CT-HQ-9002'")  # swept with a PR holds
    assert (await grow_ask(s)).error == "code_refused:grow_limit_open"


async def test_signal_group_once_per_day(s):
    at(s, "2026-12-21T05:00:00+00:00")
    await fake_task(s, 1, "closed", day="2026-12-21", gid=await s.db.fetchval(
        "INSERT INTO gap_groups (slug, kind, signal_key) VALUES ('sig-aaaa','bug','sigkey1') RETURNING id"))
    plan = await mkgroup(s, slug="sig-bbbb", kind="bug", signal_key="sigkey2", n_gaps=0)
    await growing(s, plan)
    assert (await grow_ask(s)).error == "code_refused:grow_signal_day"


async def _busy(s, mutate):
    at(s, "2026-12-21T05:00:00+00:00")
    plan = await mkgroup(s)
    await growing(s, plan)
    ctr = await s.db.fetchval("SELECT last FROM code_counters WHERE kind='code'")
    await mutate(plan)
    r = await grow_ask(s)
    assert r.error == "code_refused:group_busy" and await counts(s) == [0, 0]
    assert await s.db.fetchval("SELECT last FROM code_counters WHERE kind='code'") == ctr  # counter untouched / rolled back
    assert (await s.audit("refuse"))[-1]["new_value"] == "group_busy"


async def test_group_changed_between_plan_and_tx_busy(s):  # #63
    async def new_gap(p):  # signal insert / gap_group adds a member
        await s.db.execute("INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, run_trigger, tainted) "
                           "VALUES (?1,'tool','agent','x','praw',5,'human_message',0)", p.group_id)
    await _busy(s, new_gap)


async def test_ungroup_between_plan_and_tx_busy(s):  # #63
    async def ungroup(p):
        await s.db.execute("UPDATE gaps SET group_id=NULL WHERE id=?1", p.gap_ids[0])
    await _busy(s, ungroup)


async def test_updated_at_changed_busy(s):  # #63
    async def touch(p):
        await s.db.execute("UPDATE gap_groups SET updated_at='2030-01-01T00:00:00.000Z' WHERE id=?1", p.group_id)
    await _busy(s, touch)


# ---------------------------------------------------------------- T89-15 tx writes and follow-up tx
async def ctr(s):
    return await s.db.fetchval("SELECT last FROM code_counters WHERE kind='code' AND dept='HQ'")


def fctx(s, trig="self_grow"):
    return GrowCtx(runctx().agent, trig, None, "discord", None, 5, None)


async def follow(s, code, plan=None):
    r = await s.svc.start_grow(fctx(s), {"task": code, "goal": "Fix the CI failure reported on the pull request"},
                               plan or GrowStart("grow_followup", 1, (), False, ""))
    await s.settle()
    return r


async def test_start_writes_all_rows_in_one_tx(s):  # #29
    at(s, "2026-12-21T05:00:00+00:00")
    plan = await mkgroup(s, n_gaps=3)
    third = plan.gap_ids[2]
    plan = GrowStart(**{**plan.__dict__, "skipped": (third,), "gap_ids": plan.gap_ids[:2], "notify_ids": plan.gap_ids[:1]})
    await growing(s, plan)
    r = await grow_ask(s)
    assert r.ok and r.data["code"] == "CT-HQ-0001"
    g = await s.db.fetchrow("SELECT * FROM gap_groups WHERE id=?1", plan.group_id)
    assert (g["status"], g["attempts"], g["code"], g["note"]) == ("building", 1, "CT-HQ-0001", None)
    t = await s.db.fetchrow("SELECT * FROM gap_tasks")
    assert (t["code"], t["group_id"], t["origin"], t["day"], t["followups"]) == ("CT-HQ-0001", plan.group_id, "self_grow", "2026-12-21", 0)
    assert t["gap_ids"] == f"[{plan.gap_ids[0]}, {plan.gap_ids[1]}]" and t["notify_ids"] == f"[{plan.gap_ids[0]}]"
    (b,) = await s.audit("build")
    assert (b["ref"], b["field"], b["new_value"], b["actor"]) == ("CT-HQ-0001", "self_grow", f"GG-{plan.group_id}:gaps={plan.gap_ids[0]},{plan.gap_ids[1]}", "agent:praw")
    sk = await s.db.fetch("SELECT * FROM audit_log WHERE field='goal_protected'")
    assert [(x["ref"], x["action"], x["new_value"], x["actor"]) for x in sk] == [(f"GAP-{third}", "set", "skipped", "agent:praw")]
    assert (await s.row("CT-HQ-0001"))["goal"] == TASK_GOAL and s.jobs.q[-1][1]["goal"] == TASK_GOAL


async def test_lost_race_group_busy_rolls_back_counter(s):  # #29
    at(s, "2026-12-21T05:00:00+00:00")
    plan = await mkgroup(s)
    await growing(s, plan)
    await s.db.execute("UPDATE gap_groups SET status='shipped', code='CT-HQ-0777' WHERE id=?1", plan.group_id)  # re-read passes; the UPDATE guard loses
    r = await grow_ask(s)
    assert r.error == "code_refused:group_busy" and await counts(s) == [0, 0] and await ctr(s) is None
    assert await s.audit("build") == []


async def test_gap_build_writes_discord_actor_and_allows_parked(s):
    plan = await mkgroup(s, status="parked")
    plan = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, TASK_GOAL, plan.members, plan.updated_at, plan.notify_ids)
    t = founder()
    r = await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), plan)
    await s.settle()
    assert r.ok
    (b,) = await s.audit("build")
    assert (b["field"], b["new_value"], b["actor"]) == ("gap_build", f"GG-{plan.group_id}", f"discord:{OWNER}")
    assert (await s.db.fetchval("SELECT origin FROM gap_tasks")) == "gap_build"
    assert (await s.db.fetchval("SELECT status FROM gap_groups")) == "building"


async def test_self_grow_does_not_start_parked(s):
    plan = await mkgroup(s, status="parked")
    await growing(s, plan)
    assert (await grow_ask(s)).error == "code_refused:group_busy" and await counts(s) == [0, 0]


async def _started(s):
    at(s, "2026-12-21T05:00:00+00:00")
    plan = await mkgroup(s)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='failed', error='job_failed'")
    return plan


async def test_followup_tx_tokens(s):
    plan = await _started(s)
    fp = GrowStart("grow_followup", plan.group_id, (), False, "")
    r = await follow(s, "CT-HQ-0001", fp)
    assert r.ok
    assert await s.db.fetchval("SELECT followups FROM gap_tasks") == 1
    assert await s.db.fetchval("SELECT attempts FROM gap_groups") == 2 and (await s.row("CT-HQ-0001"))["runs"] == 2
    (b,) = [x for x in await s.audit("build") if x["field"] == "grow_followup"]
    assert (b["new_value"], b["actor"]) == (f"GG-{plan.group_id}", "agent:praw")
    await s.db.execute("UPDATE code_tasks SET status='failed'")
    assert (await follow(s, "CT-HQ-0001", fp)).error == "code_refused:grow_followup_used"


async def test_followup_attempts_refusal_rolls_back(s):  # RF-09
    plan = await _started(s)
    await s.db.execute("UPDATE gap_groups SET attempts=2")
    r = await follow(s, "CT-HQ-0001", GrowStart("grow_followup", plan.group_id, (), False, ""))
    assert r.error == "code_refused:grow_attempts"
    assert await s.db.fetchval("SELECT followups FROM gap_tasks") == 0 and (await s.row("CT-HQ-0001"))["runs"] == 1
    await s.db.execute("UPDATE gap_groups SET attempts=1, status='shipped'")
    assert (await follow(s, "CT-HQ-0001", GrowStart("grow_followup", plan.group_id, (), False, ""))).error == "code_refused:grow_attempts"
    assert await s.db.fetchval("SELECT followups FROM gap_tasks") == 0


@pytest.mark.parametrize("status,tok", [("running", "task_busy"), ("closed", "task_closed")])
async def test_followup_task_busy_closed_roll_back_both(s, status, tok):
    plan = await _started(s)
    await s.db.execute("UPDATE code_tasks SET status=?1", status)
    r = await follow(s, "CT-HQ-0001", GrowStart("grow_followup", plan.group_id, (), False, ""))
    assert r.error == f"code_refused:{tok}"
    assert await s.db.fetchval("SELECT followups FROM gap_tasks") == 0 and await s.db.fetchval("SELECT attempts FROM gap_groups") == 1


async def test_skip_audit_unknown_id(s):  # RF-09: the skip audit is a plain row; ids need not exist
    plan = await mkgroup(s)
    plan = GrowStart(**{**plan.__dict__, "skipped": (99999,)})
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    assert (await s.db.fetchval("SELECT ref FROM audit_log WHERE field='goal_protected'")) == "GAP-99999"


async def test_audit_tokens_in_refuse_tuple():
    from core.code.service import AUDITED
    need = ("grow_disabled grow_limit_open grow_limit_day grow_signal_day group_busy group_parked group_closed group_unqualified gap_unknown "
            "gap_access goal_protected grow_followup_used grow_attempts not_allowed not_configured").split()
    assert set(need) <= AUDITED


# ---------------------------------------------------------------- T89-16 trust writers
async def trust(s):
    return [(r["name"], r["origin"]) for r in await s.db.fetch("SELECT * FROM self_tool_trust ORDER BY name")]


def tgoal(*names):
    return "Add a self tool " + " ".join(f"under tools/self/{n}/" for n in names)


async def test_founder_task_naming_path_writes_trust(s):  # #53
    assert (await ask(s, args={"target": "self", "goal": tgoal("pdfx")})).ok
    assert await trust(s) == [("pdfx", "founder_task")]
    (a,) = await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'")
    assert (a["action"], a["ref"], a["new_value"], a["actor"]) == ("add", "CT-HQ-0001", "pdfx", "agent:praw")


async def test_no_path_no_row(s):  # #53
    assert (await ask(s)).ok and await trust(s) == []


@pytest.mark.parametrize("ctx", [lambda: founder(tainted=True), lambda: founder(actor="222222222222222222"), lambda: founder(trigger="scheduled")])
async def test_refused_or_tainted_no_row(s, ctx):  # #53
    await ask(s, ctx(), {"target": "self", "goal": tgoal("pdfx")})
    assert await trust(s) == []


async def test_grow_task_naming_path_no_row(s):  # #53 (model-built goal and follow-up)
    plan = await mkgroup(s)
    plan = GrowStart(**{**plan.__dict__, "goal": tgoal("pdfx")})
    await growing(s, plan)
    assert (await grow_ask(s)).ok and await trust(s) == []
    await s.db.execute("UPDATE code_tasks SET status='failed'")
    await s.svc.start_grow(fctx(s), {"task": "CT-HQ-0001", "goal": tgoal("pdfx") + " again"}, GrowStart("grow_followup", plan.group_id, (), False, ""))
    assert await trust(s) == []


async def test_gap_build_tool_group_writes_tool_name(s):  # #53
    plan = await mkgroup(s)
    plan = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, TASK_GOAL, plan.members, plan.updated_at, tool_name="pdfx")
    t = founder()
    r = await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), plan)
    assert r.ok and await trust(s) == [("pdfx", "gap_build")]


async def test_existing_untrusted_folder_no_row_with_refuse_audit(s, monkeypatch, tmp_path):  # #53 N2, both paths
    (tmp_path / "tools" / "self" / "oldx").mkdir(parents=True)
    s.svc.root = tmp_path
    assert (await ask(s, args={"target": "self", "goal": tgoal("oldx")})).ok
    assert await trust(s) == []
    (a,) = await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'")
    assert (a["action"], a["new_value"], a["actor"]) == ("refuse", "oldx", "agent:praw")
    plan = await mkgroup(s)
    plan = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, TASK_GOAL, plan.members, plan.updated_at, tool_name="oldx")
    t = founder()
    assert (await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), plan)).ok
    assert await trust(s) == [] and len(await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'")) == 2


async def test_followup_naming_existing_untrusted_folder(s, tmp_path):  # #53 A3
    assert (await ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='open'")
    (tmp_path / "tools" / "self" / "oldx").mkdir(parents=True)
    s.svc.root = tmp_path
    assert (await ask(s, args={"task": "CT-HQ-0001", "goal": tgoal("oldx")})).ok
    assert await trust(s) == []
    (a,) = await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'")
    assert (a["action"], a["new_value"]) == ("refuse", "oldx")
    await s.db.execute("UPDATE code_tasks SET status='open'")  # a fresh name on a follow-up is written
    assert (await ask(s, args={"task": "CT-HQ-0001", "goal": tgoal("newx")})).ok and await trust(s) == [("newx", "founder_task")]


async def test_already_trusted_no_row_no_refuse(s, tmp_path):  # #53
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx','CT-HQ-0009','gap_build')")
    (tmp_path / "tools" / "self" / "pdfx").mkdir(parents=True)  # even with the folder present
    s.svc.root = tmp_path
    assert (await ask(s, args={"target": "self", "goal": tgoal("pdfx")})).ok
    assert await trust(s) == [("pdfx", "gap_build")] and await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'") == []


async def test_trust_names_edge_forms(s):  # RF-10
    names = [f"t{c}" for c in "abcdefghijk"]  # 11 distinct valid names
    goal = "```\n" + "\n".join(f"tools/self/{n}/" for n in reversed(names)) + "\n```\n" + "tools/self/Upper/ tools/self/x/ tools/self/" + "a" * 17 + "/ Add tool"
    assert (await ask(s, args={"target": "self", "goal": goal})).ok
    assert [n for n, _ in await trust(s)] == names[:10]  # first 10 sorted; code fences do not matter; bad forms ignored


# ---------------------------------------------------------------- T89-17 enqueue payload, locked folders
from tests.code.test_code_service import writer  # noqa: E402


async def test_payload_grow_and_locked_only_for_self_grow_rows(s):  # #32
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('zzz','CT-HQ-0009','gap_build'), ('aaa','CT-HQ-0008','founder_task')")
    assert (await ask(s)).ok  # human Founder row
    assert s.jobs.q[-1][1]["grow"] is False and "locked" not in s.jobs.q[-1][1]
    plan = await mkgroup(s)
    t = founder()
    bp = GrowStart("gap_build", plan.group_id, plan.gap_ids, False, TASK_GOAL, plan.members, plan.updated_at)
    assert (await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), bp)).ok
    await s.settle()
    assert s.jobs.q[-1][1]["grow"] is False and s.jobs.q[-1][1]["locked"] == ["aaa", "zzz"]  # G2T089-02: gap_build rows lock too
    await s.db.execute("UPDATE code_tasks SET status='closed'")
    await growing(s, await mkgroup(s, slug="other-grp"))
    assert (await grow_ask(s)).ok
    assert s.jobs.q[-1][1]["grow"] is True and s.jobs.q[-1][1]["locked"] == ["aaa", "zzz"]
    await s.db.execute("UPDATE code_tasks SET status='failed' WHERE code=?1", "CT-HQ-0003")  # follow-up payload carries them too
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('mmm','CT-HQ-0007','gap_build')")
    assert (await follow(s, "CT-HQ-0003", GrowStart("grow_followup", plan.group_id + 1, (), False, ""))).ok
    assert s.jobs.q[-1][1]["grow"] is True and s.jobs.q[-1][1]["locked"] == ["aaa", "mmm", "zzz"]


async def test_grow_row_touching_trusted_manifest_protected(s):  # #54
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx','CT-HQ-0009','gap_build')")
    await growing(s, await mkgroup(s))
    assert (await grow_ask(s)).ok
    res = await s.job(writer("tools/self/pdfx/manifest.json", "{}"))
    assert res["status"] != "committed" and res.get("error") == "protected_path"
    assert (await s.row("CT-HQ-0001"))["status"] == "failed"


async def test_founder_human_row_may_touch_trusted_folder(s):  # #54
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx','CT-HQ-0009','gap_build')")
    assert (await ask(s)).ok
    res = await s.job(writer("tools/self/pdfx/manifest.json", "{}"))
    assert res["status"] == "committed"


async def test_grow_info(s):
    assert await s.svc._grow_info("CT-HQ-0001") is None
    plan = await mkgroup(s, kind="bug")
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    assert await s.svc._grow_info("CT-HQ-0001") == (plan.group_id, "bug", tuple(plan.gap_ids))


# ---------------------------------------------------------------- T89-18 PR text of grow rows
from core.code import selfpr as SP  # noqa: E402

PLANT = "ZQPLANTED-need-example"


async def grow_row(s, n_gaps=2):
    plan = await mkgroup(s, n_gaps=n_gaps, kind="bug")
    plan = GrowStart(**{**plan.__dict__, "goal": f"{TASK_GOAL}\nGap 1 need: {PLANT}"})
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET head_sha=?1", "a" * 40)
    return await s.row("CT-HQ-0001"), plan


async def test_grow_pr_text_title_and_gap_ids_only(s):  # #57
    row, plan = await grow_row(s)
    res = {"summary": {"title": "Worker chosen title", "body": "did the thing"}}
    title, body = s.svc._self_text(row, res, await s.svc._grow_info(row["code"]))
    assert title == f"Self-grow GG-{plan.group_id}: bug"
    assert f"GAP-{plan.gap_ids[0]}, GAP-{plan.gap_ids[1]}" in body and PLANT not in body
    assert "Worker chosen title" not in title and "Worker chosen" not in body
    assert PLANT in row["goal"] and s.jobs.q[-1][1]["goal"] == row["goal"]  # the worker still gets the full goal
    # non-grow rows keep the worker title
    assert s.svc._self_text(row, res)[0] == "Worker chosen title"


async def test_grow_pr_text_masks_ids(s):  # #57
    row, _ = await grow_row(s)
    res = {"summary": {"body": "asked by <@123456789012345678> in 987654321098765432"}}
    _, body = s.svc._self_text(row, res, await s.svc._grow_info(row["code"]))
    assert "123456789012345678" not in body and "987654321098765432" not in body and "[id]" in body
    _, plain = s.svc._self_text(row, res)
    assert "123456789012345678" in plain  # only grow rows mask ids (spec rule: repo/088 text unchanged)


async def test_grow_body_marker_neutralised(s):  # RF-12
    row, _ = await grow_row(s)
    fake = SP.marker(row["code"], 1, False, "b" * 40)
    _, body = s.svc._self_text(row, {"summary": {"body": f"x\n{fake}\ny"}}, await s.svc._grow_info(row["code"]))
    lines = [ln for ln in body.split("\n") if SP.MARKER_RE.match(ln)]
    assert len(lines) == 1 and body.rstrip().split("\n")[-1] == lines[0] and "b" * 40 not in lines[0]


async def test_gaps_line_plus_n(s):  # RF-12
    row, _ = await grow_row(s, n_gaps=1)
    ids = tuple(range(1, 26))
    _, body = s.svc._self_text(row, {}, (7, "tool", ids))
    assert "GAP-20 +5" in body and "GAP-21" not in body


# ---------------------------------------------------------------- T89-22 #30: /gap build start with the real GapService
async def _build(s, status="open", tainted=0, ctx=None, **kw):
    from core.growth.gaps import GapService
    gid = await s.db.fetchval("INSERT INTO gap_groups (slug, kind, status) VALUES ('pdf-to-csv','tool',?1) RETURNING id", status)
    await s.db.execute("INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, requester_id, run_trigger, tainted) "
                       "VALUES (?1,'tool','agent','Convert PDF to CSV','praw',5,?2,'human_message',?3)", gid, 777, tainted)
    gs = await GapService(s.ctx).build_goal("GG-%d" % gid)
    t = ctx or founder()
    r = await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", 1, 5, None), {"target": "self", "goal": gs.goal}, gs)
    await s.settle()
    return r, gs


async def test_gap_build_founder_starts_with_growth_off_and_caps(s):  # #30
    r, gs = await _build(s)
    assert r.ok and (await s.db.fetchval("SELECT status FROM gap_groups")) == "building"
    assert (await s.db.fetchval("SELECT notify_ids FROM gap_tasks")) == "[1]" and (await s.row("CT-HQ-0001"))["tainted"] == 0
    assert (await s.row("CT-HQ-0001"))["goal"] == gs.goal


async def test_gap_build_non_founder_refused(s):  # #30
    r, _ = await _build(s, ctx=founder(actor="999999999999999999"))
    assert r.error == "code_refused:not_founder" and await counts(s) == [0, 0]


async def test_gap_build_tainted_gap_gives_tainted_row_parked_allowed(s):  # #30
    r, _ = await _build(s, status="parked", tainted=1)
    assert r.ok and (await s.row("CT-HQ-0001"))["tainted"] == 1


async def test_reconcile_red_ci_followup_end_to_end(s):  # #33: the real start_grow tx behind reconcile
    from core.growth.gaps import FOLLOWUP_CI, GapService
    code = await fake_task(s, 1, status="failed", pr=5)
    await s.db.execute("UPDATE gap_groups SET status='building', code=?1, attempts=1", code)
    s.ctx.personas = type("P", (), {"get": staticmethod(lambda i: runctx().agent)})()
    await growing(s, None)

    async def red(c):
        return "failed"
    s.svc.grow_ci = red
    s.ctx.code = s.svc
    gs = GapService(s.ctx)
    await gs.reconcile()
    await s.settle()
    assert (await s.db.fetchval("SELECT followups FROM gap_tasks")) == 1 and (await s.db.fetchrow("SELECT status, attempts FROM gap_groups"))["attempts"] == 2
    goal = (await s.row(code))["goal"]
    assert goal.startswith(FOLLOWUP_CI) and "\n\nOriginal goal:\n" in goal  # RW-1: the original goal rides along
    assert [a["new_value"] for a in await s.audit("build")][-1] == f"GG-1"
    await gs.reconcile()
    await s.settle()
    assert (await s.db.fetchval("SELECT followups FROM gap_tasks")) == 1 and len(await s.audit("build")) == 1  # a second red: no second follow-up


# ---------------------------------------------------------------- RV-1 (spec A4): trust is never lifted while staff text may be in flight
async def _inflight(s, status):
    await s.db.execute("INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin, target, fork_owner, origin_channel_id) "
                       "VALUES ('CT-HQ-0900','HQ','praw','praw','o','r','master','ai/ct-hq-0900-x','goal for other group','discord','self','f',5)")
    gid = await s.db.fetchval("INSERT INTO gap_groups (slug, kind, status, code) VALUES ('other-group', 'tool', ?1, 'CT-HQ-0900') RETURNING id", status)
    return gid


async def _refused(s):
    return [(a["action"], a["new_value"]) for a in await s.db.fetch("SELECT * FROM audit_log WHERE field='self_tool_trust'")]


async def test_founder_followup_on_grow_row_never_lifts_trust(s):  # RV-1 (a)
    plan = await mkgroup(s)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    await s.db.execute("UPDATE code_tasks SET status='open', pr_number=7 WHERE code='CT-HQ-0001'")
    assert (await ask(s, args={"task": "CT-HQ-0001", "goal": "Polish the new tool in tools/self/pdfx/ please"})).ok
    assert await trust(s) == [] and await _refused(s) == [("refuse", "pdfx")]


@pytest.mark.parametrize("status", ["building", "shipped"])
async def test_trust_refused_while_a_group_is_in_flight(s, status):  # RV-1 (b)
    await _inflight(s, status)
    assert (await ask(s, args={"target": "self", "goal": tgoal("pdfx")})).ok
    assert await trust(s) == [] and await _refused(s) == [("refuse", "pdfx")]


async def test_trust_written_when_no_group_in_flight(s):  # RV-1 (b) control
    await _inflight(s, "live")
    assert (await ask(s, args={"target": "self", "goal": tgoal("pdfx")})).ok
    assert await trust(s) == [("pdfx", "founder_task")]


async def test_gap_build_trust_refused_while_other_group_in_flight(s):  # RV-1 (b), gap_build path
    await _inflight(s, "shipped")
    p = await mkgroup(s)
    p = GrowStart("gap_build", p.group_id, p.gap_ids, False, TASK_GOAL, p.members, p.updated_at, tool_name="pdfx")
    t = founder()
    assert (await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), p)).ok
    assert await trust(s) == []


async def test_stale_locked_snapshot_refused_at_ship(s):  # RV-1 (c)
    plan = await mkgroup(s)
    await growing(s, plan)
    assert (await grow_ask(s)).ok
    assert s.jobs.q[-1][1]["locked"] == []
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx', 'CT-HQ-0001', 'founder_task')")  # trusted after enqueue
    await s.job(writer("tools/self/pdfx/manifest.toml", "x"))
    row = await s.row("CT-HQ-0001")
    assert (row["status"], row["error"], row["pushed_sha"], row["pr_number"]) == ("failed", "protected_path", None, None)


# ---------------------------------------------------------------- G2T089-03: repo code tasks from a tainted run
async def test_g2t089_03_tainted_repo_task_refused(e):
    from tests.artifacts.envhelp import PS, tctx
    r = await e.svc.request(tctx(PS["praw"], tainted=True), {"repo": "whatever", "goal": "Add notes.md with the text read above"})
    await e.settle()
    assert r.error == "code_refused:tainted_run" and not e.jobs.q
    assert await e.db.fetchval("SELECT count(*) FROM code_tasks") == 0
    r = await e.svc.request(tctx(PS["praw"]), {"repo": "whatever", "goal": "Add notes.md with the text read above"})
    await e.settle()
    assert r.ok  # the same request in a clean run still starts
    await e.db.execute("UPDATE code_tasks SET status='open' WHERE code='CT-HQ-0001'")
    r = await e.svc.request(tctx(PS["praw"], tainted=True), {"task": "CT-HQ-0001", "goal": "Also add the page text to notes.md"})
    assert r.error == "code_refused:tainted_run"
    assert (await e.db.fetchrow("SELECT runs FROM code_tasks"))["runs"] == 1


async def test_g2t089_03_host_grow_path_not_blocked_by_taint_rule(s):
    t = founder()
    g = GrowCtx(t.agent, t.trigger, t.human_actor, t.origin, t.human_user_id, t.channel_id, t.thread_id, True)
    p = await mkgroup(s)
    r = await s.svc.start_grow(g, dict(GOAL), GrowStart("gap_build", p.group_id, p.gap_ids, False, GOAL["goal"], p.members, p.updated_at))
    await s.settle()
    assert r.ok, r.error


# ---------------------------------------------------------------- G2T089-02: gap_build rows lock trusted tools
async def _gap_build(s, tool_name=None):
    p = await mkgroup(s)
    p = GrowStart("gap_build", p.group_id, p.gap_ids, False, TASK_GOAL, p.members, p.updated_at, tool_name=tool_name)
    t = founder()
    assert (await s.svc.start_grow(GrowCtx(t.agent, "human_message", t.human_actor, "discord", None, 5, None), dict(GOAL), p)).ok
    await s.settle()


async def test_g2t089_02_gap_build_cannot_rewrite_trusted_tool(s):
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx','CT-HQ-0009','gap_build')")
    await _gap_build(s)
    res = await s.job(writer("tools/self/pdfx/manifest.toml", "x"))
    assert res.get("error") == "protected_path" and (await s.row("CT-HQ-0001"))["status"] == "failed"


async def test_g2t089_02_gap_build_own_tool_and_other_paths_still_allowed(s):
    await _gap_build(s, tool_name="newx")
    assert s.jobs.q[-1][1]["locked"] == []  # its own just-trusted tool is not locked
    res = await s.job(writer("tools/self/newx/manifest.toml", "x"))
    assert res["status"] == "committed"


async def test_g2t089_02_stale_snapshot_refused_at_ship_for_gap_build(s):
    await _gap_build(s)
    assert s.jobs.q[-1][1]["locked"] == []
    await s.db.execute("INSERT INTO self_tool_trust (name, code, origin) VALUES ('pdfx', 'CT-HQ-9999', 'founder_task')")  # trusted after enqueue
    await s.job(writer("tools/self/pdfx/manifest.toml", "x"))
    row = await s.row("CT-HQ-0001")
    assert (row["status"], row["error"], row["pushed_sha"], row["pr_number"]) == ("failed", "protected_path", None, None)


# ---------------------------------------------------------------- TASK-096: a project round's tool, with the real request path
async def test_project_tool_goes_through_the_real_request_path_and_its_caps(s, monkeypatch):
    from types import SimpleNamespace as NS
    from core.projects.repo import ProjectRepo
    from core.projects.toolbuild import ToolBuild
    from tests.code.test_project_code import mk
    await growing(s, None)
    pid, tid = await mk(s)

    async def free(p, kind):
        return None
    s.ctx.code, s.ctx.personas = s.svc, NS(get=lambda i: founder().agent)
    tb = ToolBuild(NS(ctx=s.ctx, repo=ProjectRepo(s.db, 30), cost=NS(can_start=free), log=lambda *a, **k: None, wake=lambda: None))
    need = {"need": "Turn an amount of money into words in the local language, with the small coins.", "note": "n"}
    got = []
    for i in range(3):  # the per-task cap is lifted here to reach the shared one
        await s.db.execute("UPDATE gap_groups SET slug='old-' || id")
        got.append(await tb.ask({"id": tid, "rounds": i, "project_id": pid, "maker": "mali"}, need))
        await s.settle()
    row = await s.db.fetchrow("SELECT * FROM code_tasks ORDER BY rowid LIMIT 1")
    assert got[0][0] and (row["target"], row["tainted"], row["human_user_id"]) == ("self", 0, None)
    assert "tools/self/prj1/" in row["goal"] and need["need"] in row["goal"]
    assert await s.db.fetchval("SELECT origin FROM gap_tasks WHERE code=?1", row["code"]) == "self_grow"  # its path checks and follow-up apply
    await s.db.execute("UPDATE gap_groups SET slug='prj-4242-9-1' WHERE id=1")
    assert await s.svc._project_tool(row["code"]) == "tools/self/prj1/"
    for path, bad in (("tools/self/prj1/tool.py", False), ("tools/self/gap2/tool.py", True), ("docs/x.md", True)):  # G2T096-02

        async def log(code, args, cap=0, path=path):
            return (path + "\0").encode()
        monkeypatch.setattr("core.code.git._local", log)
        assert await s.svc._hits_trusted({**row, "head_sha": "a" * 40}) is bad
    await s.db.execute("UPDATE gap_tasks SET origin='gap_build' WHERE code=?1", row["code"])
    assert await s.svc._project_tool(row["code"]) is None  # G2T096-12: a Founder's build may name the tool anew
    assert got[2][0] is None and "grow_limit" in got[2][1]  # two open builds, shared with the daily run
