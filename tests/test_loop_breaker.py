"""Loop breaker (TASK-067): R1/R2/R3, pause and resume, engine gate, brainstorm wait, worker-job feed, privacy."""
import asyncio
import json
import random
import types

import discord
import pytest

from core.budget import loop as L
from core.budget.guard import Guard
from core.interfaces import AgentRequest, AppContext, NoopBudgetGuard, Usage
from core.settings.service import SettingsError, SettingsService
from tests.discord_fakes import ADMIN, APPROVER_ROLE, Channel, FakeLog, G, HUMAN
from tests.test_agent_engine import Sink, T, U, make, req

MARK = "PLANTED-MARKER-9f3a"
SAME = "The quarterly plan needs a decision on pricing before Friday, please confirm."


def varied(i: int) -> str:
    r = random.Random(i)
    return " ".join("".join(r.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(r.randint(3, 9))) for _ in range(14))


class Settings:
    def __init__(self, **kw):
        self.v = {"loop.repeat_max": 3, "loop.human_gap_turns": 0, "loop.spend_10min_cents": 1000, **kw}

    async def _int(self, key):
        return self.v[key]


class Db:
    def __init__(self, rows=()):
        self.rows, self.audit = list(rows), []

    async def execute(self, sql, *a):
        self.audit.append(a)

    async def fetch(self, sql, *a):
        return self.rows


def mk(settings=None, db=None, **kw):
    log = FakeLog()
    ctx = types.SimpleNamespace(log=log, settings=settings or Settings(), db=db or Db(),
                                config=types.SimpleNamespace(app_timezone="Asia/Bangkok"),
                                jobs=types.SimpleNamespace(cancelled=[]), **kw)

    async def cancel(jid):
        ctx.jobs.cancelled.append(jid)
        return True
    ctx.jobs.cancel = cancel
    ctx.budget = Guard(ctx)
    lg = L.LoopGuard(ctx)
    ctx.loopguard = lg
    lg.notices = []

    async def notify(scope, rule):
        lg.notices.append((scope, rule))
    lg.notifier = notify
    return lg, ctx


def rq(scope=10, agent="praw", trigger="brainstorm_turn"):
    return types.SimpleNamespace(thread_id=scope, channel_id=scope, agent_id=agent, trigger=trigger)


async def say(lg, text, scope=10):
    await lg.after_turn(rq(scope), text)


async def test_r1_trips_on_third_near_duplicate_not_on_varied_text():
    lg, ctx = mk()
    for i in range(6):
        await say(lg, varied(i))
    assert not lg.blocked(10)
    await say(lg, SAME)
    await say(lg, SAME.replace("Friday", "friday  "))  # near duplicate after casefold and whitespace collapse
    assert not lg.blocked(10)
    await say(lg, SAME + " ok")
    assert lg.blocked(10) and lg.notices == [(10, "repeat")] and not lg.blocked(11)


async def test_r1_off_at_zero_and_empty_text_ignored():
    lg, _ = mk(Settings(**{"loop.repeat_max": 0}))
    for _ in range(10):
        await say(lg, SAME)
    assert not lg.blocked(10)
    lg, _ = mk()
    for _ in range(10):
        await say(lg, "   ")
    assert not lg.blocked(10)


async def test_r2_off_at_zero_and_trips_at_n():
    lg, _ = mk()
    for i in range(40):
        await say(lg, varied(i))
    assert not lg.blocked(10)
    lg, _ = mk(Settings(**{"loop.human_gap_turns": 4, "loop.repeat_max": 0}))
    for i in range(3):
        await say(lg, varied(i))
    assert not lg.blocked(10)
    await say(lg, varied(3))
    assert lg.blocked(10) and lg.notices == [(10, "human_gap")]


async def test_r3_trips_at_threshold_globally_and_off_at_zero():
    lg, ctx = mk()
    await ctx.budget.record("praw", "g", "m", Usage(), "image", units=1)  # one image: well under $10
    await say(lg, "a")
    assert lg.global_rule is None
    ctx.budget.add_recent(10_000_000)
    await say(lg, "b")
    assert lg.global_rule == "spend" and lg.blocked(999) and lg.notices == [(None, "spend")]
    lg, ctx = mk(Settings(**{"loop.spend_10min_cents": 0}))
    ctx.budget.add_recent(10**12)
    await say(lg, "c")
    assert lg.global_rule is None


async def test_human_resumes_scope_not_global_and_resume_clears_both():
    lg, ctx = mk(Settings(**{"loop.repeat_max": 2}))
    await say(lg, SAME)
    await say(lg, SAME)
    await say(lg, "other", 11)
    ctx.budget.add_recent(10**9)
    await say(lg, "other 2", 11)
    assert lg.blocked(10) and lg.global_rule == "spend"
    lg.human(10)
    assert lg.blocked(10)  # global still set
    assert lg._scopes[10].rule is None
    await lg.resume("discord:1")
    assert not lg.blocked(10) and not lg.blocked(11) and lg.global_rule is None
    assert ctx.db.audit == [("discord:1",)]
    assert ("loop.resumed" in [m for m, _ in ctx.log.rows])


async def test_one_notice_per_trip():
    lg, _ = mk(Settings(**{"loop.repeat_max": 2}))
    for _ in range(6):
        await say(lg, SAME)
    assert lg.notices == [(10, "repeat")]
    lg.human(10)
    await say(lg, SAME)
    await say(lg, SAME)
    assert lg.notices == [(10, "repeat"), (10, "repeat")]  # a new trip after resume notifies again


async def test_notifier_error_logged_pause_stays():
    lg, ctx = mk(Settings(**{"loop.repeat_max": 2}))

    async def boom(scope, rule):
        raise RuntimeError("notify_unavailable")
    lg.notifier = boom
    await say(lg, SAME)
    await say(lg, SAME)
    assert lg.blocked(10) and ctx.log.events("loop.notice_failed") == [{"error": "RuntimeError"}]


async def test_wait_blocks_under_global_pause_until_resume_and_human_wakes_scope():
    lg, _ = mk()
    lg.global_rule = "spend"
    t = asyncio.create_task(lg.wait(10))
    await asyncio.sleep(0.01)
    lg.human(10)  # does not clear global
    await asyncio.sleep(0.01)
    assert not t.done()
    await lg.resume("cli")
    await asyncio.wait_for(t, 1)
    lg2, _ = mk(Settings(**{"loop.repeat_max": 2}))
    await say(lg2, SAME)
    await say(lg2, SAME)
    t = asyncio.create_task(lg2.wait(10))
    await asyncio.sleep(0.01)
    assert not t.done()
    lg2.human(10)
    await asyncio.wait_for(t, 1)


async def test_lru_never_evicts_a_paused_scope(monkeypatch):
    monkeypatch.setattr(L, "MAX_SCOPES", 8)
    lg, _ = mk(Settings(**{"loop.repeat_max": 2}))
    await say(lg, SAME, 1)
    await say(lg, SAME, 1)
    assert lg.blocked(1)
    for s in range(100, 130):
        await say(lg, f"scope {s}", s)
    assert lg.blocked(1) and len(lg._scopes) <= 8
    t = asyncio.create_task(lg.wait(1))
    await asyncio.sleep(0.01)
    lg.human(1)
    await asyncio.wait_for(t, 1)


async def test_all_scopes_paused_sets_global_pause(monkeypatch):
    monkeypatch.setattr(L, "MAX_SCOPES", 2)
    lg, _ = mk(Settings(**{"loop.repeat_max": 2}))
    for s in (1, 2):
        await say(lg, SAME, s)
        await say(lg, SAME, s)
    await say(lg, "new", 3)
    assert lg.global_rule == "spend"


async def test_settings_refuse_repeat_max_one(db):
    st = SettingsService(db, types.SimpleNamespace(), FakeLog())
    for v in ("1", "9", "-1"):
        with pytest.raises(SettingsError):
            st.validate("loop.repeat_max", v)
    assert [st.validate("loop.repeat_max", v) for v in ("0", "2", "8")] == ["0", "2", "8"]
    assert await st.get("loop.spend_10min_cents") == "1000" and await st.get("loop.human_gap_turns") == "0"
    for k in ("artifact.builds_per_day", "code.task_cap_cents", "mcp.calls_per_day"):
        with pytest.raises(SettingsError):
            await st.get(k)


async def test_settings_read_failure_uses_seed():
    class Bad:
        async def _int(self, k):
            raise RuntimeError("db")
    lg, _ = mk(Bad())
    assert await lg._int("loop.repeat_max") == 3


def test_recent_window_pruned_on_append_and_noop_has_recent(monkeypatch):
    lg, ctx = mk()
    now = [1000.0]
    monkeypatch.setattr("core.budget.guard.time.monotonic", lambda: now[0])
    for i in range(10_000):
        now[0] += 0.5  # 5000 s in total
        ctx.budget.add_recent(1)
    assert len(ctx.budget._recent) <= 1201 and ctx.budget.recent_micro(600) <= 1201
    assert NoopBudgetGuard().recent_micro(600) == 0


# ---- engine gate -----------------------------------------------------------------------------------------------
async def test_engine_refuses_agent_turns_while_paused_but_never_humans():
    eng, ctx, ad, log = make([[T("ok"), U()]] * 4)
    lg, _ = mk()
    ctx.loopguard = lg
    lg.global_rule = "spend"
    s = Sink()
    r = await eng.run(req(s, trigger="brainstorm_turn", human_user_id=None, human_actor=None, origin="cli",
                          channel_id=10, thread_id=10))
    assert (r.ok, r.error) == (False, "loop_paused") and not ad.calls and not s.started and not s.out
    assert [x["event"] for x in log.recs if x["event"] == "loop.blocked"] == ["loop.blocked"]
    for trig in ("brainstorm_summary", "approval_review"):
        r = await eng.run(req(Sink(), trigger=trig, human_user_id=None, human_actor=None, origin="cli"))
        assert r.error != "loop_paused"
    r = await eng.run(req(Sink()))  # human_message
    assert r.ok and ad.calls


async def test_engine_voice_turns_are_loop_checked_but_keep_human_trigger():  # G2T070-01
    eng, ctx, ad, log = make([[T(SAME), U()]] * 6)
    lg, lctx = mk()
    ctx.loopguard, ctx.budget = lg, lctx.budget
    for _ in range(3):
        r = await eng.run(req(Sink(), voice=True))
        assert r.ok
    assert lg.blocked(10) and lctx.log.events("loop.tripped")[0]["rule"] == "repeat"
    calls = len(ad.calls)
    r = await eng.run(req(Sink(), voice=True))
    assert (r.ok, r.error) == (False, "loop_paused") and len(ad.calls) == calls
    r = await eng.run(req(Sink()))  # a typed human turn is still never blocked
    assert r.ok


async def test_engine_without_loopguard_runs_and_warns_once():
    eng, ctx, ad, log = make([[T("a"), U()], [T("b"), U()]])
    assert ctx.loopguard is None
    for _ in range(2):
        r = await eng.run(req(Sink(), trigger="task_assigned", human_user_id=None, human_actor=None, origin="cli"))
        assert r.ok
    assert len([x for x in log.recs if x["event"] == "loop.unavailable"]) == 1


async def test_engine_feeds_after_turn_for_agent_triggers_only_and_marker_never_leaks():
    eng, ctx, ad, log = make([[T(f"{MARK} repeated reply"), U()]] * 5)
    lg, lctx = mk(Settings(**{"loop.repeat_max": 2}))
    ctx.loopguard = lg
    ctx.budget = lctx.budget
    for _ in range(3):
        await eng.run(req(Sink(), trigger="human_message"))
    assert not lg.blocked(10)  # human turns are not measured
    for _ in range(2):
        await eng.run(req(Sink(), trigger="brainstorm_turn", human_user_id=None, human_actor=None, origin="cli",
                          channel_id=10, thread_id=10))
    assert lg.blocked(10) and lg.notices == [(10, "repeat")]
    everything = json.dumps([lctx.log.rows, log.recs, lg.notices], default=str)
    assert MARK not in everything
    trip = lctx.log.events("loop.tripped")[0]
    assert isinstance(trip["value"], int) and set(trip) == {"scope", "rule", "agent", "value"}


async def test_removal_regression_overspent_persona_still_runs_on_its_model():
    eng, ctx, ad, log = make([[T("fine"), U(5, 5)]])
    lg, lctx = mk()
    ctx.loopguard = lg
    lctx.budget.add_recent(1)  # spend is tracked, never a gate
    r = await eng.run(req(Sink()))
    assert r.ok and ad.calls[0]["model"] == "gemini-x"


# ---- worker jobs: live meter feed and cancel on global trip -----------------------------------------------------
def _job(tmp_path, jid="j1", kind="artifact_build", code="ART-X-0001", cost=0):
    (tmp_path / f"{code}.usage.json").write_text(json.dumps({"cost_micro_usd": cost}))
    return {"id": jid, "kind": kind, "status": "running", "payload": json.dumps({"code": code, "build_root": str(tmp_path)})}


async def test_live_meter_moves_window_without_double_count_and_trips_cancels_jobs(tmp_path):
    row = _job(tmp_path, cost=2_000_000)
    lg, ctx = mk(db=Db([row]))
    await lg.poll_jobs()
    assert ctx.budget.recent_micro(600) == 2_000_000 and lg.global_rule is None
    await lg.poll_jobs()  # unchanged file: no growth
    assert ctx.budget.recent_micro(600) == 2_000_000
    _job(tmp_path, cost=11_000_000)  # worker keeps spending
    await lg.poll_jobs()
    assert ctx.budget.recent_micro(600) == 11_000_000
    assert lg.global_rule == "spend" and ctx.jobs.cancelled == ["j1"] and lg.notices == [(None, "spend")]
    # job end: usage recorded as usual, only the unseen rest enters the window
    await ctx.budget.record("praw", "anthropic", "claude-opus-5-5", Usage(1_000_000, 0), "artifact_build", ref="ART-X-0001")
    assert ctx.budget.recent_micro(600) == 11_000_000


async def test_global_trip_cancels_queued_worker_jobs_once_they_start():  # G2T067-01
    class StatusDb(Db):
        async def fetch(self, sql, *a):
            return [r for r in self.rows if f"'{r['status']}'" in sql and f"'{r['kind']}'" in sql]
    rows = [{"id": "run", "kind": "code_task", "status": "running", "payload": "{}"},
            {"id": "q", "kind": "artifact_build", "status": "queued", "payload": "{}"},
            {"id": "q2", "kind": "code_task", "status": "queued", "payload": "{}"},
            {"id": "other", "kind": "selftest", "status": "queued", "payload": "{}"}]
    lg, ctx = mk(db=StatusDb(rows))
    await lg._trip(None, "spend", "worker", 0)
    assert ctx.jobs.cancelled == ["run"]  # queued rows are not cancelled directly: that would skip their on_done hook
    rows[0]["status"], rows[1]["status"] = "cancelled", "running"  # the runner claims the queued job into the freed slot
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == ["run", "q"]
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == ["run", "q"]  # once only
    await lg.resume("discord:1")  # resume forgives jobs still queued
    rows[2]["status"] = "running"
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == ["run", "q"]


async def test_code_task_meter_is_read_from_the_job_root(tmp_path):
    (tmp_path / "CT-DEV-0001.usage.json").write_text(json.dumps({"cost_micro_usd": 3_000_000}))
    row = {"id": "j2", "kind": "code_task", "payload": json.dumps({"code": "CT-DEV-0001", "root": str(tmp_path)})}
    bad = [{"id": "j3", "kind": "code_task", "payload": json.dumps({"code": "../x", "root": str(tmp_path)})},
           {"id": "j4", "kind": "code_task", "payload": json.dumps({"code": "CT-DEV-0001", "root": "relative"})}]
    lg, ctx = mk(db=Db([row, *bad]))
    await lg.poll_jobs()
    assert ctx.budget.recent_micro(600) == 3_000_000


async def test_poll_ignores_bad_payload_and_missing_meter(tmp_path):
    rows = [{"id": "a", "kind": "artifact_build", "payload": "{bad"},
            {"id": "b", "kind": "artifact_build", "payload": json.dumps({"code": "ART-X-0002", "build_root": str(tmp_path)})}]
    lg, ctx = mk(db=Db(rows))
    await lg.poll_jobs()
    assert ctx.budget.recent_micro(600) == 0


# ---- engine <-> brainstorm -------------------------------------------------------------------------------------
async def test_brainstorm_waits_under_global_pause_then_resumes_without_spinning():
    from core.tasks.brainstorm import Orchestrator
    from tests.test_tasks import Engine as FakeEngine, Port, cfg, persona as tp
    runs, hist = [], [0]

    class Repo:
        def __init__(self):
            self.row = {"id": 1, "status": "open", "participants": ["praw", "dev"], "owner_agent": "praw", "topic": "t",
                        "guild_id": 1, "task_id": None, "kind": "brainstorm"}
            self.turns = 0

        async def get(self, i): return self.row
        async def add_turn(self, i, used): self.turns += 1; return self.row
        async def abort(self, i, r): self.row["status"] = "aborted"

    class Eng:
        async def run(self, rq_):
            runs.append(rq_.agent_id)
            if lg.blocked(rq_.thread_id):
                return types.SimpleNamespace(ok=False, error="loop_paused", usage=Usage(), text="")
            if len(runs) >= 3:
                repo.row["status"] = "aborted"
            return types.SimpleNamespace(ok=True, error=None, usage=Usage(1, 1), text="x")

    class P(Port):
        async def history(self, tid, limit):
            hist[0] += 1
            return []
    lg, lctx = mk()
    repo = Repo()
    ps = {i: tp(i) for i in ("praw", "dev")}
    ctx = types.SimpleNamespace(config=cfg(), log=lctx.log, surface="discord", threads=P(), engine=Eng(),
                                loopguard=lg, personas=types.SimpleNamespace(get=ps.get, all=lambda: list(ps.values())))
    orch = Orchestrator(ctx, repo=repo)
    lg.global_rule = "spend"
    t = asyncio.create_task(orch._loop(1, 777))
    for _ in range(50):
        await asyncio.sleep(0)
    assert runs == [] and hist[0] == 0 and not t.done()  # wait() holds it: zero engine calls, zero history reads
    await lg.resume("cli")
    await asyncio.wait_for(t, 2)
    assert repo.turns == 3 and runs == ["praw", "dev", "praw"] and hist[0] == 3


async def test_loop_paused_result_does_not_count_as_error_two_in_a_row_abort_only_real_errors():
    from core.tasks.brainstorm import Orchestrator
    from tests.test_tasks import Port, cfg, persona as tp
    lg, lctx = mk()
    state = {"n": 0}

    class Repo:
        row = {"id": 1, "status": "open", "participants": ["praw", "dev"], "owner_agent": "praw", "topic": "t",
               "guild_id": 1, "task_id": None, "kind": "brainstorm"}
        aborted = None

        async def get(self, i): return self.row
        async def add_turn(self, i, used): return self.row
        async def abort(self, i, r): self.aborted = r; self.row["status"] = "aborted"

    class Eng:
        async def run(self, rq_):
            state["n"] += 1
            if state["n"] <= 5:  # five paused results in a row: not errors
                lg.global_rule = "spend" if state["n"] == 1 else lg.global_rule
                return types.SimpleNamespace(ok=False, error="loop_paused", usage=Usage(), text="")
            return types.SimpleNamespace(ok=False, error="provider_unavailable", usage=Usage(), text="")
    ps = {i: tp(i) for i in ("praw", "dev")}
    ctx = types.SimpleNamespace(config=cfg(), log=lctx.log, surface="discord", threads=Port(), engine=Eng(), loopguard=None,
                                personas=types.SimpleNamespace(get=ps.get, all=lambda: list(ps.values())))
    repo = Repo()
    await Orchestrator(ctx, repo=repo)._loop(1, 777)
    assert state["n"] == 7 and repo.aborted == "error"  # 5 paused (ignored) + 2 real errors


async def test_resume_forgives_past_spend_but_new_spend_trips():  # G2T067-02
    lg, ctx = mk()
    ctx.budget.add_recent(10_000_000)
    await lg.check_spend()
    assert lg.global_rule == "spend"
    await lg.resume("discord:1")
    await lg.check_spend()
    assert lg.global_rule is None and ctx.budget.recent_micro(600) == 0
    ctx.budget.add_recent(10_000_000)
    await lg.check_spend()
    assert lg.global_rule == "spend"


async def test_worker_job_started_during_pause_is_cancelled_once_with_one_notice():  # G2T067-03
    rows = [{"id": "j1", "kind": "code_task", "status": "running", "payload": "{}"}]
    lg, ctx = mk(db=Db(rows))
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == []  # no pause: left alone
    await lg._trip(None, "spend", "worker", 0)
    assert ctx.jobs.cancelled == ["j1"] and lg.notices == [(None, "spend")]  # running at trip: cancelled by the trip
    ctx.db.rows.append({"id": "j2", "kind": "artifact_build", "status": "running", "payload": "{}"})
    ctx.db.rows.append({"id": "j3", "kind": "code_task", "status": "running", "payload": "{}"})
    await lg.poll_jobs()
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == ["j1", "j2", "j3"]
    assert lg.notices == [(None, "spend"), (None, "jobs_cancelled")]  # one notice per pause
    await lg.resume("discord:1")
    await lg.poll_jobs()
    assert ctx.jobs.cancelled == ["j1", "j2", "j3"]


async def test_voice_turn_uses_cheap_model_short_note_and_token_cap():  # owner 2026-12-01: voice replies were 8-14 s
    from core.agents import engine as E
    eng, ctx, ad, log = make([[T("ok"), U()], [T("ok"), U()]])
    await eng.run(req(Sink(), voice=True))
    await eng.run(req(Sink()))
    v, t = ad.calls[0], ad.calls[1]
    p = ctx.personas.get(req(Sink()).agent_id)
    assert v["model"].endswith(p.cheap_model.split("/", 1)[-1]) and v["max_output_tokens"] == E.VOICE_MAX_TOKENS
    assert "## Voice" in v["system"] and "## Voice" not in t["system"]
    assert t["model"].endswith(p.model.split("/", 1)[-1])
