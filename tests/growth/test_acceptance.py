"""TASK-089 T89-33 acceptance A-1..A-4 (spec section 7). Linux fakes: real GapService, real CodeService, real DB."""
import types

from core.code import selfpr as SP
from core.growth.gaps import GapService
from core.growth.selfgrow import GrowRunner
from core.interfaces import Actor, ToolContext
from tests.code.test_grow_request import GG, grow_ask, runctx
from tests.code.test_self_request import OWNER, s  # noqa: F401  (fixture)
from tests.code.test_self_watcher import CODE, mkrow, tick, w  # noqa: F401  (fixtures)
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.growth.test_selfgrow import Gaps as FakeGaps, mk as mkrunner

NEED = "Convert PDF invoices to CSV rows"
EXAMPLE = "STAFF-EXAMPLE-ZQ91 please"
A, B = 12345678901234001, 12345678901234002


def human(uid, run, thread):
    ag = types.SimpleNamespace(id="praw", dept="engineering")
    return ToolContext(agent=ag, run_id=run, guild_id=1, channel_id=10, thread_id=thread, trigger="human_message", human_user_id=uid,
                       sink=None, origin="discord", human_actor=Actor("discord", str(uid)), tainted=False)


async def switch(s, on):
    await s.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES ('growth.self_grow.enabled', ?1, 'cli:x')", "on" if on else "off")


class Sink:
    def __init__(self, out, cid):
        self.out, self.cid = out, cid

    async def start(self):
        pass

    async def write(self, t):
        self.out.append((self.cid, t))

    async def finish(self):
        return []


async def report(gs, uid, run, thread, need=NEED, kind="tool"):
    r = await gs._report(human(uid, run, thread), {"kind": kind, "need": need, "example": EXAMPLE})
    assert r.ok, r.error


async def test_a1_two_people_group_clean_row_live_notice_once_per_thread(s):
    gs = s.ctx.gaps = GapService(s.ctx)
    await switch(s, True)
    await report(gs, A, "r1", 50)
    await report(gs, B, "r2", 60, need=NEED + " please")
    await report(gs, A, "r3", 50, need="Convert PDF invoices to CSV rows now")  # same thread twice: still one post
    ids = [r["id"] for r in await s.db.fetch("SELECT id FROM gaps ORDER BY id")]
    assert ids == [1, 2, 3]
    g = await gs._group(runctx(), {"slug": "pdf-to-csv", "ids": ids})
    assert g.ok, g.error
    r = await grow_ask(s)
    assert r.ok, r.error
    row = await s.row(r.data["code"])
    assert row["tainted"] == 0 and row["target"] == "self"
    assert EXAMPLE not in row["goal"] and "ZQ91" not in row["goal"]
    await s.db.execute("UPDATE code_tasks SET head_sha=?1", "a" * 40)
    _, body = s.svc._self_text(await s.row(r.data["code"]), {}, await s.svc._grow_info(r.data["code"]))
    assert body.endswith("taint=clean head=" + "a" * 40 + " -->")
    # merged and deployed
    await s.db.execute("UPDATE code_tasks SET status='closed', merge_sha=?1, merged_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), tier='auto', deploy='deployed', pr_number=7", "b" * 40)
    out = []

    async def merged(code):
        return ["self_pdfcsv"]
    s.ctx.code = types.SimpleNamespace(merged_tools=merged)
    s.ctx.bot = types.SimpleNamespace(get_channel=lambda c: c)
    s.ctx.sinks = types.SimpleNamespace(for_channel=lambda ch, p, **k: Sink(out, ch))
    await gs.reconcile()
    assert (await s.db.fetchrow("SELECT status FROM gap_groups"))["status"] == "live"
    assert sorted(c for c, _ in out) == [50, 60] and all("self_pdfcsv" in t and r.data["code"] in t for _, t in out)
    await gs.reconcile()
    assert len(out) == 2  # once per thread, never again


async def test_a2_one_non_founder_two_reports_tainted_marker(s):
    gs = s.ctx.gaps = GapService(s.ctx)
    await switch(s, True)
    await report(gs, A, "r1", 50)
    await report(gs, A, "r2", 50, need=NEED + " again")
    assert (await gs._group(runctx(), {"slug": "pdf-to-csv", "ids": [1, 2]})).ok
    r = await grow_ask(s)
    assert r.ok, r.error
    assert (await s.row(r.data["code"]))["tainted"] == 1
    await s.db.execute("UPDATE code_tasks SET head_sha=?1", "a" * 40)
    _, body = s.svc._self_text(await s.row(r.data["code"]), {}, await s.svc._grow_info(r.data["code"]))
    assert body.endswith("taint=tainted head=" + "a" * 40 + " -->") and "taint=clean" not in body


async def test_a3_pipeline_noise_records_zero_gaps(db):
    from tests.growth.test_gaps_signals import mk, fail, settle, gaps as allgaps
    s = mk(db)
    s._builtin = frozenset({"calc", "mcp_tool"})
    fail(s, 10, "calc", "tool_error:ConnectError")
    for _ in range(10):
        s.on_log("mcp", "mcp.server_down")
        s.on_log("code", "code.start_failed")
    await settle(s)
    assert await allgaps(db) == [] and await db.fetchval("SELECT count(*) FROM gap_groups") == 0
    for _ in range(3):  # positive control: the same harness does record a counted trio
        s.on_log("tasks", "task.run_failed")
    await settle(s)
    assert len(await allgaps(db)) == 1


async def test_a4_switch_off_no_claim_and_open_grow_pr_loses_marker_not_merged(w):
    from tests.code.test_grow_watcher import grow_pr
    await grow_pr(w, on=False)
    r, _ = mkrunner(w.db, gaps=GapService(w.ctx))
    await r.tick()
    assert r.calls == [] and await w.db.fetchval("SELECT count(*) FROM grow_runs") == 0
    await tick(w)
    (p,) = w.gh.posted("PATCH")
    assert "employee-self" not in p[3]["body"].lower() and w.gh.posted("PUT") == []
    await switch(w, True)  # positive control: switched on the same day, the runner claims it
    await r.tick()
    assert r.calls == ["2026-12-21"]


async def test_paused_loop_guard_tick_leaves_paused_row_and_no_engine_call(db, monkeypatch):  # #65 last pin
    import sys
    from tests.growth.test_selfgrow import Engine
    r, ctx = mkrunner(db)
    del r.run_once  # the real GrowRunner.run_once, not the test stub
    monkeypatch.setattr(sys, "platform", "linux")
    ctx.engine, ctx.sinks, ctx.loopguard = Engine(), object(), types.SimpleNamespace(global_rule="x")
    ctx.personas = types.SimpleNamespace(get=lambda i: types.SimpleNamespace(id=i))
    await r.tick()
    row = await db.fetchrow("SELECT day, status, reason FROM grow_runs")
    assert (row["day"], row["status"], row["reason"]) == ("2026-12-21", "skipped", "paused") and ctx.engine.reqs == []
    ctx.loopguard = None  # control: without the pause the same wiring reaches the next gate (hq_unavailable), so the pause was what stopped it
    await db.execute("DELETE FROM grow_runs")
    await r.tick()
    assert (await db.fetchrow("SELECT reason FROM grow_runs"))["reason"] != "paused"
