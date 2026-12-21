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
    gs = GrowStart("gap_build", 1, (1,), False, GOAL["goal"])
    r = await s.svc.start_grow(g, dict(GOAL), gs)
    await s.settle()
    assert r.ok or r.error.startswith("code_refused:")  # grow tx rules arrive in T89-13..15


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
