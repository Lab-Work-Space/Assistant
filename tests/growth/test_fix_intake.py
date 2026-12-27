"""TASK-099 T99-06 (spec 4): intake of the fix pipeline: group log signals, settle the known ones by rule, queue the rest."""
import asyncio
import json
import logging
import threading
import types

import pytest

from core.discord import commands as K
from core.functions.logs.logsystem import Frame, Log, MaskingHandler, Signal
from core.growth import fix_rules as R
from core.growth import gaps as G
from core.growth import gaps_ext
from core.growth.fixes import FixService
from core.growth.selfgrow import GrowRunner
from core.interfaces import ToolSpec
from core.settings.service import KEYS, SettingsError, SettingsService
from tests.discord.test_project_commands import ok, said, w  # noqa: F401  (w is a fixture)
from tests.growth.test_gaps_ext import SCHEMA, mk
from tests.growth.test_log_signal import DROPPED, KEPT, at

SW = "fixes.enabled"
F = Frame("core/tasks/repo.py", "open_in_channel", 12)


class Engine:
    async def run(self, req):
        raise AssertionError("intake must not call a model")


@pytest.fixture(autouse=True)
def _no_triage(monkeypatch):
    async def off(self):
        pass
    monkeypatch.setattr(FixService, "_triage", off)  # intake alone; triage is in test_fix_triage.py


@pytest.fixture
def env(db, tmp_path):
    from core.agent_tools.registry import Registry

    log = Log(str(tmp_path / "app.log"), stdout=False)
    cfg = types.SimpleNamespace(stt_provider="google-stt")
    tools = Registry(log)
    for n in ("note", "mcp_github_search"):
        tools.register(ToolSpec(n, "d", SCHEMA, None))
    host = types.SimpleNamespace(config=lambda s: object() if s == "github" else None)
    ctx = types.SimpleNamespace(db=db, log=log, config=cfg, tools=tools, providers={"google": object()}, engine=Engine(),
                                mcp=types.SimpleNamespace(_specs={"mcp_github_search": None}, host=host),
                                settings=SettingsService(db, cfg, log), fixes=None)
    ctx.fixes = FixService(ctx)
    log.fix = ctx.fixes.on_signal
    yield ctx
    log.close()


async def on(ctx, value="on"):
    await ctx.settings.set(SW, value, "discord:1")
    if ctx.fixes is not None:
        ctx.fixes._buf.clear()  # the change logs settings.changed, a signal of its own (R-2)


def sig(event="x.failed", system="tasks", level="ERROR", frames=(), at="2026-12-27T01:02:03.004Z", **fields):
    return Signal(at, system, event, level, fields, tuple(frames))


async def feed(ctx, *signals):
    for s in signals:
        ctx.fixes.on_signal(s)
    await ctx.fixes.tick()


def groups(ctx):
    return ctx.db.fetch("SELECT * FROM fix_groups ORDER BY id")


async def dump(ctx):
    return json.dumps(await groups(ctx))


# ---- the switch
async def test_switch_seeds_off_and_founder_only(env):
    assert SW in KEYS and SW in K.OWNER_ON and await env.settings.get(SW) == "off"
    assert env.settings.validate(SW, "ON") == "on"
    with pytest.raises(SettingsError, match="invalid_value"):
        env.settings.validate(SW, "maybe")


async def test_switch_on_refused_for_a_non_founder(w):
    async def nobody(actor):
        return False
    w.pol.is_founder = nobody
    i = ok(w)
    await K.setting_set(w.app, i, SW, "on")
    assert said(i) == K.GROW_ON_DENIED.replace("growth.self_grow.enabled", SW) and await w.app.ctx.settings.get(SW) == "off"


async def test_switch_off_stores_nothing_and_drains(env):
    await feed(env, sig(error="KeyError"))
    assert await groups(env) == [] and not env.fixes._buf
    await on(env)
    await env.fixes.tick()
    assert await groups(env) == []  # what arrived while off is gone


# ---- the key
def test_key_is_check_safe():
    s = sig("free text!", "Core.Tasks/Repo é", error="tool_error:KeyError", frames=[Frame("core/a b.py", "<lambda>", 1)])
    assert R.key_of(s) == ("core.tasks_repo__", "other", "tool_error.KeyError:a_b:_lambda_")
    assert R.key_of(sig(system="", event="e" * 65))[:2] == ("other", "other")
    assert R.key_of(sig(system="s" * 99))[0] == "s" * 60


@pytest.mark.parametrize("fields,base", [
    ({}, "-"), ({"error": "<text>", "exc_type": "KeyError"}, "KeyError"), ({"error": "429", "reason": "CT-DEV-0001", "code": "http_404"}, "http_404"),
    ({"code": "a_b:c"}, "a_b.c"), ({"status": "KeyError"}, "-")])
def test_key_base(fields, base):
    assert R.key_of(sig(**fields))[2] == base


def test_key_place_and_length():
    assert R.key_of(sig(error="OperationalError", frames=[Frame("core/x/y.py", "f", 1), F]))[2] == "OperationalError:repo:open_in_channel"
    assert R.key_of(sig(error="E" * 40, frames=[Frame("core/a.py", "f" * 200, 1)]))[2] == "E" * 40  # over 160: base alone


def test_line_of():
    line = R.line_of(sig(error="KeyError", id="<text>", run="a" * 32, **{"john smith": "<text>"}))
    assert line == "2026-12-27T01:02:03Z ERROR tasks x.failed error=KeyError id=<text>"
    assert len(R.line_of(sig(**{f"f{i}": "x" * 40 for i in range(20)}))) == 400


async def test_same_key_one_group_and_raised_count(env):
    await on(env)
    await feed(env, *[sig(error="KeyError", frames=[F], at=f"2026-12-27T01:00:0{i}.000Z", n=str(i)) for i in range(4)])
    await feed(env, *[sig(error="KeyError", frames=[F._replace(line=40)], at=f"2026-12-27T01:00:0{i}.000Z", n=str(i)) for i in range(4, 7)])
    (g,) = await groups(env)
    assert (g["system"], g["event"], g["token"], g["level"], g["status"], g["hits"]) == (
        "tasks", "x.failed", "KeyError:repo:open_in_channel", "ERROR", "new", 7)
    assert (g["first_at"], g["last_at"]) == ("2026-12-27T01:00:00.000Z", "2026-12-27T01:00:06.000Z")
    assert [x.split("n=")[1] for x in json.loads(g["lines"])] == ["2", "3", "4", "5", "6"]
    assert json.loads(g["site"]) == [{"file": "core/tasks/repo.py", "func": "open_in_channel", "line": 40}]


async def test_a_warning_groups_too(env):
    await on(env)
    await feed(env, sig(level="WARNING", reason="odd"))
    assert [(g["level"], g["status"]) for g in await groups(env)] == [("WARNING", "new")]


async def test_ten_tokens_then_other(env):
    await on(env)
    await feed(env, *[sig(error=f"Err{i}") for i in range(10)])
    await feed(env, sig(error="Err10"), sig(error="Err11"), sig(error="Err3"))
    rows = {g["token"]: g["hits"] for g in await groups(env)}
    assert len(rows) == 11 and rows["other"] == 2 and rows["Err3"] == 2


async def test_settled_tokens_never_hide_a_real_fault(env):
    """command.failed: ten network errors, more of them, then new real faults."""
    await on(env)
    nets = sorted(R._NETWORK)[:12]
    await feed(env, *[sig("command.failed", "discord", error=e) for e in nets])
    await feed(env, *[sig("command.failed", "discord", error=f"Err{i}") for i in range(11)])
    await feed(env, sig("command.failed", "discord", error="TimeoutError"))
    rows = {g["token"]: (g["status"], g["hits"]) for g in await groups(env)}
    assert rows["other.settled"] == ("settled", 3) and rows["other"] == ("new", 1)
    assert sum(st == "new" for st, _ in rows.values()) == 11


async def test_two_command_faults_two_groups(env):
    """The real client handler shape: the event is the same, the place of the raise tells them apart."""
    await on(env)
    for func in ("first", "second"):
        ns = at("core/discord/zz.py", f"def {func}():\n    raise KeyError('x')\n")
        try:
            ns[func]()
        except KeyError as e:
            env.log.write_log("discord", "command.failed", "ERROR", error="KeyError", _exc=e)
    await env.fixes.tick()
    assert [g["token"] for g in await groups(env)] == ["KeyError:zz:first", "KeyError:zz:second"]


# ---- fixed rules
RULES = [
    ("R-1", "notice", [sig("code.task_failed"), sig("selfpr.x"), sig("gap.x"), sig("growth.self_grow.x"), sig("self_tool.x"),
                       sig("init", "core.growth.fixes"), sig("job", "core.code.ext")]),
    ("R-2", "notice", [sig("settings.changed"), sig("settings.denied")]),
    ("R-3", "notice", [sig("mcp.tool_changed"), sig("mcp.tool_unpinned"), sig("mcp.tool_missing"), sig("mcp.tool_invalid"),
                       sig("mcp.tool_unclassified")]),
    ("R-3b", "outside", [sig("mcp.session_ended"), sig("mcp.server_down"), sig("mcp.auth_required")]),
    ("R-4", "outside", [sig("agent.retry", code="provider_timeout"), sig("agent.run_failed", error="rate_limited"),
                        sig("gcache.fallback", reason="unavailable"), sig("a.b", "voice", error="timeout"), sig("a.b", "tts", error="safety"),
                        sig("a.b", "stt", error="run_timeout")]),
    ("R-5", "outside", [sig(error="ConnectionError"), sig(exc_type="ClientConnectorDNSError"), sig(error="GatewayNotFound"),
                        sig("a.b", "discord", error="TimeoutError"), sig("a.b", "spend", error="TimeoutError"),
                        sig("lib.log", "httpx", exc_type="KeyError")]),
    ("R-6", "notice", [sig(e) for e in (
        "approval.ai_decided approval.ai_denied approval.denied approval.escalated approval.overridden command.denied "
        "budget.command_refused spend.ceiling_hit tokens.expiring bot.restart persona.hired persona.fired persona.moved "
        "persona.setting_changed persona.nick dept.added artifact.enabled artifact.disabled artifact.archived agent.tool_denied "
        "loop.paused").split()]),
]


@pytest.mark.parametrize("rule,verdict,signals", RULES, ids=[r[0] for r in RULES])
async def test_provider_timeout_no_model_call(env, rule, verdict, signals):
    """Every rule settles with no model call (the engine fake raises), and a settled group never waits for triage."""
    for s in signals:
        assert R.rule_of(s, R.key_of(s)[2].split(":")[0]) == (verdict, rule), s
    await on(env)
    await feed(env, *signals)
    rows = await groups(env)
    assert rows and {(g["status"], g["verdict"], g["settled_by"], g["reason"]) for g in rows} == {("settled", verdict, "rule", f"rule {rule}")}
    assert await env.db.fetchval("SELECT count(*) FROM fix_runs") == 0


@pytest.mark.parametrize("s", [
    sig("agent.run_failed", error="auth"), sig("agent.retry", code="bad_request"), sig("a.b", code="provider_timeout"),
    sig(error="TimeoutError"), sig(error="KeyError"), sig("lib.log", "httpx", exc_type="KeyError", frames=[F]),
    sig("mcp.other"), sig("loops.x"), sig("x.y", "core.projects.ext")])
def test_no_rule(s):
    assert R.rule_of(s, R.key_of(s)[2].split(":")[0]) is None


async def test_settled_token_has_no_place(env):
    await on(env)
    await feed(env, sig("agent.retry", error="provider_timeout", frames=[F]), sig("agent.retry", error="provider_timeout", frames=[F._replace(func="g")]))
    assert [(g["token"], g["hits"], g["status"]) for g in await groups(env)] == [("provider_timeout", 2, "settled")]


# ---- tool, provider, service (G1T099-10)
async def test_unknown_tool_name_is_text(env):
    await on(env)
    await feed(env, sig("a.kept", tool="note", provider="google", service="github"), sig("a.stt", provider="google-stt"),
               sig("a.bad", tool="john.smith", provider="081-234-5678", service="evil"), sig("a.mcp", tool="mcp_github_search"))
    lines = {g["event"]: json.loads(g["lines"])[0].split(" ", 4)[4] for g in await groups(env)}
    assert lines == {"a.kept": "tool=note provider=google service=github", "a.stt": "provider=google-stt",
                     "a.bad": "tool=<text> provider=<text> service=<text>", "a.mcp": "tool=<text>"}


async def test_triage_untainted_inputs(env):
    """G1T099-10: no private value reaches the database, through real write_log calls; the values of 4.1 are kept."""
    await on(env)
    run = "ab" * 16
    for i, v in enumerate(DROPPED):
        env.log.write_log("tasks", f"case.n{i}", "ERROR", error=v, reason=v, tool=v, provider=v, service=v, msg=v, run=run)
        env.log.write_log("tasks", f"failed for {v} today", "ERROR", exc_type=v)  # free text as the event
    h = MaskingHandler(env.log)
    lg = logging.getLogger("vendor.lib.t9906")
    lg.addHandler(h)
    try:
        lg.error("call 0812345678 for %s", "john.smith")
    finally:
        lg.removeHandler(h)
    for i, v in enumerate(KEPT):
        env.log.write_log("kept", f"case.k{i}", "ERROR", reason=v)
    await env.fixes.tick()
    text = await dump(env)
    assert all(f"reason={v}" in text for v in KEPT)
    assert len(await groups(env)) > 5
    for v in (*[v for v in DROPPED if isinstance(v, str) and v], run, "someone@", "0812345678", "john"):
        assert v not in text and json.dumps(v)[1:-1] not in text, v


# ---- cannot feed itself, never raises, any thread
async def test_own_events_and_own_runs_are_ignored(env):
    await on(env)
    env.fixes.own_runs.add("cd" * 16)
    env.log.write_log("fixes", "fix.tick_failed", "WARNING", error="KeyError")
    env.log.write_log("agent", "agent.run_failed", "ERROR", error="KeyError", run="cd" * 16)
    await env.fixes.tick()
    assert await groups(env) == []
    env.log.write_log("agent", "agent.run_failed", "ERROR", error="KeyError", run="ef" * 16)  # somebody else's run counts
    await env.fixes.tick()
    assert len(await groups(env)) == 1 and "ef" * 16 not in await dump(env)


async def test_a_failing_intake_does_not_feed_itself(env, monkeypatch):
    await on(env)

    async def boom(*a):
        raise RuntimeError("db")

    monkeypatch.setattr(env.fixes, "_store", boom)
    await feed(env, sig(error="KeyError"))
    assert not env.fixes._buf
    with open(env.log.log_file) as f:
        assert "fix.tick_failed" in f.read()


async def test_one_bad_key_does_not_drop_the_others(env):
    await on(env)
    await feed(env, sig("a.bad", level="INFO"), sig("a.good"))  # INFO fails the CHECK
    assert [g["event"] for g in await groups(env)] == ["a.good"]


def test_on_signal_never_raises_and_bounds(env):
    env.fixes.on_signal(None)
    env.fixes.on_signal(sig(tool="note")._replace(fields=None))
    for i in range(R.BUFFER_MAX + 50):
        env.fixes.on_signal(sig(error=f"E{i}"))
    assert len(env.fixes._buf) == R.BUFFER_MAX and len(env.fixes._seen) <= R.BUFFER_MAX
    loop = asyncio.new_event_loop()
    loop.close()
    env.fixes._loop = loop
    env.fixes.on_signal(sig(error="AfterClose"))


def test_a_signal_inside_the_lock_does_not_hang(env):
    """G2T099-05: a garbage collection inside the locked block can log an error on the same thread."""
    def nested():
        with env.fixes._lock, env.log._lock:
            env.log.write_log("tasks", "a.b", "ERROR", error="KeyError")
    t = threading.Thread(target=nested, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive() and len(env.fixes._buf) == 1


async def test_threads_wake_the_loop_at_once(env, monkeypatch):
    await on(env)
    monkeypatch.setattr("core.growth.fixes.TICK_S", 3600)
    await env.fixes.start()
    try:
        await asyncio.sleep(0.05)  # the first tick is over, the loop sleeps
        ts = [threading.Thread(target=lambda: [env.log.write_log("tasks", "a.b", "ERROR", error="KeyError") for _ in range(20)]) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        for _ in range(200):
            rows = await groups(env)
            if rows and rows[0]["hits"] == 80:
                break
            await asyncio.sleep(0.01)
        assert [g["hits"] for g in rows] == [80]
    finally:
        env.fixes._task.cancel()


# ---- restart and retention
async def test_restart_keeps_group_and_count(env):
    await on(env)
    await feed(env, sig(error="KeyError", frames=[F]), sig(error="KeyError", frames=[F]))
    again = FixService(env)
    assert await again.tick() is None
    assert [g["hits"] for g in await groups(env)] == [2]
    again.on_signal(sig(error="KeyError", frames=[F]))
    await again.tick()
    assert [(g["hits"], g["status"]) for g in await groups(env)] == [(3, "new")]


async def test_sweep(env):
    old, now = "2020-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z"

    async def group(i, status, at):
        settled = status == "settled"
        await env.db.execute(
            "INSERT INTO fix_groups (id, system, event, token, level, status, verdict, settled_by, park_reason, first_at, last_at) "
            "VALUES (?1,'s','e',?2,'ERROR',?3,?4,?5,?6,?7,?7)", i, f"t{i}", status, "notice" if settled else None,
            "rule" if settled else None, "triage_failed" if status == "parked" else None, at)

    for i, (status, at) in enumerate([("settled", old), ("dismissed", old), ("parked", old), ("new", old), ("settled", now), ("settled", old)], 1):
        await group(i, status, at)
    for key, status, at in (("old", "sent", old), ("new", "sent", now), ("wait", "unsent", old), ("gone", "gone", old)):
        await env.db.execute("INSERT INTO fix_posts (key, place, text, nonce, status, created_at) VALUES (?1,'hq','t',?2,?3,?4)",
                             f"k:{key}", "a" * 24, status, at)
    await env.fixes.sweep()
    assert [g["id"] for g in await groups(env)] == [3, 4, 5, 6]  # 6 is the newest: its id names test files
    assert sorted(r["key"] for r in await env.db.fetch("SELECT key FROM fix_posts")) == ["k:new", "k:wait"]


# ---- hand-over from self-grow (4.4)
@pytest.mark.parametrize("value,fixes,taken", [("off", True, False), ("on", True, True), ("on", False, False)])
async def test_log_signals_go_to_one_pipeline(env, value, fixes, taken):
    await on(env, value)
    if not fixes:
        env.fixes = None
    env.approver_policy = None
    svc = env.gaps = G.GapService(env)
    await svc.record_signal("log:tasks:task.failed")
    await svc.record_signal("tool:note:KeyError")
    assert await env.db.fetchval("SELECT count(*) FROM gaps WHERE source='log_error'") == (0 if taken else 1)
    assert await env.db.fetchval("SELECT count(*) FROM gaps WHERE source='tool_fail'") == 1


async def test_grow_run_skips_log_groups_while_on(env):
    env.approver_policy = None
    svc = env.gaps = G.GapService(env)
    await svc.record_signal("log:tasks:task.failed")  # recorded while off
    slug = await env.db.fetchval("SELECT slug FROM gap_groups")
    runner = GrowRunner(env)
    assert await runner._eligible() and not isinstance(await svc.plan(slug), str)
    await on(env)
    assert not await runner._eligible() and await svc.plan(slug) == "group_unqualified"


# ---- wiring (spec 17)
async def test_wiring(db):
    ctx, _, _ = mk(db, surface="discord")
    sweeps = []
    ctx.jobs.add_sweep = sweeps.append
    ctx.config = types.SimpleNamespace()
    gaps_ext.init(ctx)
    assert isinstance(ctx.fixes, FixService) and ctx.log.fix == ctx.fixes.on_signal and ctx.fixes.sweep in sweeps
    started = []

    async def start():
        started.append(1)

    ctx.fixes.start = start
    import core.growth.selfgrow as SG
    orig = SG.GrowRunner.start
    SG.GrowRunner.start = lambda self: asyncio.sleep(0)
    try:
        await ctx.approvals.recover()
        await ctx.approvals.recover()
    finally:
        SG.GrowRunner.start = orig
    assert started == [1]


@pytest.mark.parametrize("fail", ["build", "start"])
async def test_failed_fix_service_leaves_the_bot_as_today(db, monkeypatch, fail):
    ctx, _, _ = mk(db, surface="discord")

    def boom(*a, **k):
        raise RuntimeError("no")

    async def aboom(self):
        raise RuntimeError("no")

    async def nothing(self):
        pass

    monkeypatch.setattr(FixService, "__init__" if fail == "build" else "start", boom if fail == "build" else aboom)
    monkeypatch.setattr(GrowRunner, "start", nothing)
    gaps_ext.init(ctx)
    await ctx.approvals.recover()
    assert ctx.fixes is None and ctx.log.fix is None and ctx.gaps is not None and ctx.log.signal == ctx.gaps.on_log


async def test_the_runner_posts_beside_the_tick(env):
    """A send that hangs holds back no tick, and a second one does not start beside it."""
    began, hang = [], asyncio.Event()

    async def drain():
        began.append(1)
        await hang.wait()
    fx = FixService(env)
    fx.surface, ticks = types.SimpleNamespace(drain=drain), []

    async def tick(): ticks.append(1)
    fx.tick = tick
    run = asyncio.ensure_future(fx._run())
    for _ in range(3):
        fx._wake.set()
        await asyncio.sleep(0.01)
    assert len(ticks) >= 3 and len(began) == 1
    hang.set()
    run.cancel()
