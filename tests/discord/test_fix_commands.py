"""TASK-099 T99-12 (spec 15.3): /fix status|stop|resume|retry|dismiss against a real database and the fake Discord world."""
import types
from datetime import datetime, timezone

import pytest

from core.code.service import fix_stopped
from core.discord import fix_commands as FC
from core.growth.fixes import FixService
from core.discord.fix_notices import FixSurface
from tests.test_discord_commands import APPROVER, STRANGER, inter, said, w  # noqa: F401

FOUNDER = APPROVER  # the approver user is also the Founder in these tests
AT = "2026-12-27T00:00:00.000Z"


async def _t(v):
    return v


class Fix:
    """FixService as the command sees it; stop and resume are the SQL of spec 10.4."""
    def __init__(self, db):
        self.db, self.surface, self.calls, self.micro = db, None, [], 1_234_000
        self.now = lambda: datetime.now(timezone.utc)

    async def stop(self, reason, group_id, actor="cli:system"):  # the real ones, with their calls recorded
        self.calls.append(("stop", reason, group_id, actor))
        return await FixService.stop(self, reason, group_id, actor)

    async def resume(self, actor):
        self.calls.append(("resume", actor))
        return await FixService.resume(self, actor)

    def _log(self, *a, **k): pass

    @property
    def ctx(self): return types.SimpleNamespace(db=self.db)

    async def spent_micro(self):
        return self.micro


@pytest.fixture
def fx(w):
    w.app.ctx.fixes = Fix(w.db)
    w.pol.is_founder = lambda a: _t(a.user_id == str(FOUNDER))
    return w.app.ctx.fixes


async def group(db, status="parked", system="discord", event="command.failed", token="KeyError", hits=1, at=AT):
    park = "cancelled" if status == "parked" else None
    verdict = "notice" if status == "settled" else None
    code = "CT-DEV-0001" if status in ("building", "review", "pr", "merged", "live") else None
    return await db.fetchval(
        "INSERT INTO fix_groups (system, event, token, level, status, verdict, settled_by, reason, cause, park_reason, attempts, "
        "hits, code, first_at, last_at) VALUES (?1,?2,?3,'ERROR',?4,?5,?6,?7,'old cause',?8,2,?9,?10,?11,?11) RETURNING id",
        system, event, token, status, verdict, verdict and "triage", verdict and "why", park, hits, code, at)


async def task(db, gid, status, error=None, code="CT-DEV-0001", kind="fix"):
    await db.execute("INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, status, "
                     "error, origin, origin_channel_id) VALUES (?1,'IT','tek','tek','o','r','master',?2,'0123456789',?3,?4,'discord',1)",
                     code, "ai/" + code.lower(), status, error)
    await db.execute("INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, test_path, reverts) VALUES (?1,?2,?3,1,1,'2026-12-27',?4,?5)",
                     code, gid, kind, f"tests/fixes/test_fg{gid}_1.py" if kind == "fix" else None, "a" * 40 if kind == "revert" else None)


async def row(db, gid):
    return await db.fetchrow("SELECT status, attempts, cause, park_reason, verdict, settled_by, reason FROM fix_groups WHERE id=?1", gid)


async def audit(db):
    return [tuple(r.values()) for r in await db.fetch("SELECT ref, action, field, old_value, new_value, actor FROM audit_log WHERE scope='code' ORDER BY id")]


def deferred(w, uid=FOUNDER, **kw):
    i = inter(w, uid, **kw)
    i.order = []

    async def defer(ephemeral=False):
        i.order.append(("defer", ephemeral))
    i.response.defer = defer
    return i


async def run(w, fn, *a, uid=FOUNDER):
    i = deferred(w, uid)
    await fn(w.app, i, *a)
    assert i.order == [("defer", True)] and len(i.response.said) == 1 and i.response.said[0][1] is True  # deferred, one ephemeral reply
    return said(i)


ALL = [(FC.fix_status, ()), (FC.fix_stop, ()), (FC.fix_resume, ()), (FC.fix_retry, (1,)), (FC.fix_dismiss, (1,))]


async def test_non_founder_refused_on_every_subcommand(w, fx):
    await group(w.db)
    for fn, a in ALL:
        w.log.rows.clear()
        assert await run(w, fn, *a, uid=STRANGER) == FC.NOT_FOUNDER
        assert [(f["kind"], f["reason"]) for m, f in w.log.rows if m == "command.denied"] == [(fn.__name__, "not_owner")]
    w.pol.is_founder = lambda a: _t(False)  # an approver who is no Founder
    for fn, a in ALL:
        assert await run(w, fn, *a) == FC.NOT_FOUNDER
    assert fx.calls == [] and (await row(w.db, 1))["status"] == "parked" and await audit(w.db) == []


async def test_wrong_guild_is_refused(w, fx):
    for fn, a in ALL:
        i = deferred(w, guild=7)
        await fn(w.app, i, *a)
        assert said(i) not in (None, FC.NOT_FOUNDER)
    assert fx.calls == []


async def test_not_ready_without_the_service(w, fx):
    w.app.ctx.fixes = None
    for fn, a in ALL:
        assert await run(w, fn, *a) == FC.NOT_READY
    assert [f["reason"] for m, f in w.log.rows if m == "command.denied"] == ["fixes_unavailable"] * 5


async def test_stop_and_resume_act_once_while_the_switch_is_off(w, fx):
    assert await w.app.ctx.settings.get("fixes.enabled") == "off"
    assert await run(w, FC.fix_stop) == FC.STOPPED
    assert await run(w, FC.fix_stop) == FC.ALREADY_STOPPED
    assert fx.calls[0] == ("stop", "founder", None, f"discord:{FOUNDER}") and await fix_stopped(w.db)
    assert await run(w, FC.fix_resume) == FC.RESUMED
    assert await run(w, FC.fix_resume) == FC.NOT_STOPPED
    assert not await fix_stopped(w.db)
    who = f"discord:{FOUNDER}"
    assert await audit(w.db) == [("fix", "set", "fix.stopped", "0", "1", who), ("fix", "set", "fix.stopped", "1", "0", who)]


@pytest.mark.parametrize("status", ["parked", "settled"])
async def test_retry_acts_once_and_forgets_the_old_cause(w, fx, status):
    gid = await group(w.db, status)
    assert await run(w, FC.fix_retry, gid) == FC.RETRY.format(id=gid)
    assert await row(w.db, gid) == {"status": "new", "attempts": 0, "cause": None, "park_reason": None, "verdict": None,
                                    "settled_by": None, "reason": None}
    assert await run(w, FC.fix_retry, gid) == FC.STATE.format(id=gid, status="new")
    assert await audit(w.db) == [(f"FG-{gid}", "request", "fix", status, "new", f"discord:{FOUNDER}")]


@pytest.mark.parametrize("status", ["new", "fault", "cause", "building", "review", "pr", "merged", "live", "dismissed"])
async def test_retry_only_from_parked_or_settled(w, fx, status):
    gid = await group(w.db, status)
    before = await row(w.db, gid)
    busy = status in ("building", "review", "pr")
    assert await run(w, FC.fix_retry, gid) == (FC.BUSY.format(id=gid) if busy else FC.STATE.format(id=gid, status=status))
    assert await row(w.db, gid) == before and await audit(w.db) == []


@pytest.mark.parametrize("fn", [FC.fix_retry, FC.fix_dismiss])
@pytest.mark.parametrize("state,kind", [("cloning", "fix"), ("running", "fix"), ("shipping", "revert"), ("open", "revert")])
async def test_a_parked_group_with_a_running_task_is_left_alone(w, fx, fn, state, kind):
    gid = await group(w.db)
    await task(w.db, gid, state, kind=kind)
    assert await run(w, fn, gid) == (FC.BUSY if kind == "fix" else FC.REVERTING).format(id=gid)
    assert (await row(w.db, gid))["status"] == "parked" and await audit(w.db) == []


@pytest.mark.parametrize("fn", [FC.fix_retry, FC.fix_dismiss])
async def test_a_revert_that_is_still_owed_is_not_lost(w, fx, fn):
    """Parked for a bad fix, before the first tick made the revert row; after the "by hand" ping the group is free again."""
    gid = await group(w.db)
    await task(w.db, gid, "closed")
    await w.db.execute("UPDATE code_tasks SET target='self', fork_owner='f', merge_sha=?1, merged_at='2026-12-27T00:00:00.000Z', pr_number=7, pr_url='https://github.com/o/r/pull/7'", "b" * 40)
    await w.db.execute("UPDATE fix_groups SET park_reason='recurred', code='CT-DEV-0001' WHERE id=?1", gid)
    assert await run(w, fn, gid) == FC.REVERTING.format(id=gid)
    assert (await row(w.db, gid))["park_reason"] == "recurred" and await audit(w.db) == []
    await w.db.execute("INSERT INTO fix_posts (key, group_id, place, text, ping, nonce) VALUES (?1,?2,'hq','x',1,'" + 'a' * 24 + "')", f"{gid}:revert_hand:1", gid)
    assert await run(w, fn, gid) == (FC.RETRY if fn is FC.fix_retry else FC.DISMISSED).format(id=gid)


@pytest.mark.parametrize("status", ["building", "review", "pr"])
async def test_dismiss_refused_while_the_fix_runs_also_in_review_wait(w, fx, status):
    gid = await group(w.db, status)
    await task(w.db, gid, "failed", "review_wait")
    assert await run(w, FC.fix_dismiss, gid) == FC.BUSY.format(id=gid)
    assert (await row(w.db, gid))["status"] == status and await audit(w.db) == []
    assert [f["reason"] for m, f in w.log.rows if m == "command.denied"] == ["group_busy"]


@pytest.mark.parametrize("status", ["new", "settled", "fault", "cause", "merged", "live", "parked"])
async def test_dismiss_acts_once(w, fx, status):
    gid = await group(w.db, status)
    assert await run(w, FC.fix_dismiss, gid) == FC.DISMISSED.format(id=gid)
    assert await run(w, FC.fix_dismiss, gid) == FC.STATE.format(id=gid, status="dismissed")
    assert (await row(w.db, gid))["status"] == "dismissed" and (await row(w.db, gid))["park_reason"] is None
    assert await audit(w.db) == [(f"FG-{gid}", "cancel", "fix", status, "dismissed", f"discord:{FOUNDER}")]


@pytest.mark.parametrize("fn", [FC.fix_retry, FC.fix_dismiss])
async def test_a_change_between_read_and_write_is_not_overwritten(w, fx, fn):
    gid = await group(w.db)
    real = w.db.transaction

    class Tx:
        def __init__(self, tx):
            self.tx = tx

        def __getattr__(self, n):
            return getattr(self.tx, n)

        async def fetchval(self, sql, *a):
            if sql.startswith("UPDATE fix_groups"):  # someone else moves the group after the read
                await self.tx.execute("UPDATE fix_groups SET status='building', park_reason=NULL, code='CT-DEV-0001' WHERE id=?1", gid)
            return await self.tx.fetchval(sql, *a)

    class Ctx:
        async def __aenter__(self):
            self.cm = real()
            return Tx(await self.cm.__aenter__())

        async def __aexit__(self, *e):
            return await self.cm.__aexit__(*e)

    w.app.ctx.db = types.SimpleNamespace(transaction=Ctx, fetchval=w.db.fetchval, fetchrow=w.db.fetchrow, fetch=w.db.fetch, execute=w.db.execute)
    assert await run(w, fn, gid) == FC.BUSY.format(id=gid)
    assert (await row(w.db, gid))["status"] == "building" and await audit(w.db) == []


async def test_unknown_id(w, fx):
    for fn in (FC.fix_retry, FC.fix_dismiss):
        assert await run(w, fn, 999) == FC.UNKNOWN.format(id=999)
    assert [f["reason"] for m, f in w.log.rows if m == "command.denied"] == ["group_unknown"] * 2


async def test_status_header_and_stop_reason(w, fx):
    day = FC._today(w.app.ctx)
    gid = await group(w.db)
    await task(w.db, gid, "failed", "x")
    await w.db.execute("UPDATE fix_tasks SET day=?1", day)
    assert await run(w, FC.fix_status) == (f"สถานะ: off หยุดอยู่: ไม่ วันนี้แก้ 1/5 ใช้ไป $1.23\n"
                                           f"FG-{gid} parked/cancelled x1 discord command.failed (KeyError)")
    await fx.stop("recurred", gid)
    assert f"หยุดอยู่: {FC.STOP_TH['recurred']} (FG-{gid})" in await run(w, FC.fix_status)
    await w.db.execute("DELETE FROM fix_state")  # a missing row is a stop, not "running"
    assert f"หยุดอยู่: {FC.UNKNOWN_REASON} " in await run(w, FC.fix_status)


async def test_status_reads_the_flag_only_through_fix_stopped(w, fx, monkeypatch):
    monkeypatch.setattr(FC, "fix_stopped", lambda db: _t(True))
    assert f"หยุดอยู่: {FC.UNKNOWN_REASON} " in await run(w, FC.fix_status)


async def test_status_lists_15_long_groups_safely(w, fx):
    ids = [await group(w.db, system="_" * 60, event="__e__" + "_" * 59, token=f"{n:02d}" + "_" * 158, hits=10**9,
                       at=f"2026-12-27T00:00:{n:02d}.000Z") for n in range(17)]
    quiet = await group(w.db, "settled", token="quiet", at="2026-12-27T01:00:00.000Z")
    out = await run(w, FC.fix_status)
    assert len(out) <= 2000
    lines = out.split("\n")[1:]
    assert [x.split()[0] for x in lines] == [f"FG-{i}" for i in reversed(ids[2:])] and f"FG-{quiet} " not in out
    assert all("_" not in x.replace("\\_", "") for x in lines) and "@" not in out and "`" not in out


async def test_the_founder_lookup_runs_after_the_defer(w, fx):
    seen = []
    i = deferred(w)

    async def is_founder(a):
        seen.extend(i.order)
        return True
    w.pol.is_founder = is_founder
    await FC.fix_stop(w.app, i)
    assert seen == [("defer", True)] and said(i) == FC.STOPPED


async def test_status_shows_no_model_text(w, fx):
    gid = await group(w.db)
    await w.db.execute("UPDATE fix_groups SET cause='@everyone <@&1> `x`', reason='@here', lines=?2 WHERE id=?1", gid, '["@everyone"]')
    out = await run(w, FC.fix_status)
    assert f"FG-{gid} " in out and "@" not in out and "`" not in out


async def test_register_and_surface(w, fx):
    got = []
    w.app.intake.add_application_command = got.append
    FC.register_fix_commands(w.app)
    (grp,) = got
    assert grp.name == "fix" and isinstance(fx.surface, FixSurface)
    opts = {c.name: {o.name: o for o in c.options} for c in grp.subcommands}
    assert set(opts) == {"status", "stop", "resume", "retry", "dismiss"}
    assert opts["retry"]["id"].input_type.name == "integer" and opts["dismiss"]["id"].min_value == 1
    w.app.ctx.fixes = None
    FC.register_fix_commands(w.app)  # the group is there to say "not ready"
    assert len(got) == 2


def test_register_commands_adds_fix(w):
    assert "fix" in [c.name for c in w.app.intake.commands]
