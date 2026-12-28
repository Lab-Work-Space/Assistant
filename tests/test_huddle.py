"""TASK-068 department huddles: settings, roster, start paths, turns, pause/end, sweep, D5 gate branch, slash commands, log leaks."""
import asyncio
import dataclasses
import types

import discord
import pytest

from core.discord import commands as K
from core.interfaces import AgentResult, ToolCall, ToolContext, Usage
from core.settings.service import KEYS, SettingsError, SettingsService
from core.tasks import brainstorm as B
from core.tasks.brainstorm import ThreadError
from tests.discord_fakes import Channel, FakeLog
from tests.test_reply_gate import M, U, PRAW_BOT, make as gate_make
from tests.test_knowledge import call as kcall, env as kenv  # noqa: F401 (fixture)
from tests.test_tasks import Engine, Sink, call, make, persona

GUILD, MARK = 111111111111111111, "LEAKMARK-9f3"
HR_CH, DEV_CH, APPR, SETC, ADM, APR_HR, UNLISTED, TASKS_CH = (222222222222222300 + i for i in (1, 2, 3, 4, 5, 6, 99, 7))
OK = {HR_CH, DEV_CH, APPR, SETC, ADM, APR_HR, TASKS_CH}
DEPT = {**{"fahsai": "hr", "mali": "account", "praw": "praw", "ghost_off": "hr"}, **{n: "dev" for n in ("tek", "aa", "bb", "cc", "dd", "ee", "ff")}}


def hw(db, **kw):
    e = make(db, **kw)
    ps = {i: dataclasses.replace(persona(i), dept=d) for i, d in DEPT.items()}
    ctx = e.ctx
    ctx.personas = types.SimpleNamespace(get=ps.get, all=lambda: list(ps.values()))
    cfg = types.SimpleNamespace(approval_channel_id=APPR, settings_channel_id=SETC, admin_notify_channel_id=ADM, approval_ttl_h=24)
    ctx.settings = st = SettingsService(db, cfg, ctx.log, ctx.personas)
    st.channel_ok = lambda c: c in OK
    st.is_disabled = lambda p: p == "ghost_off"
    e.ps, e.st = ps, st
    return e


async def mapped(e, **chs):
    for code, ch in (chs or {"hr": HR_CH}).items():
        await e.st.set(f"dept.channel.{code}", str(ch), "cli:t")


def tc(e, agent, tainted=False, human=None, trigger="human_message", ch=HR_CH):
    return ToolContext(agent=e.ps[agent], run_id="r", guild_id=GUILD, channel_id=ch, thread_id=None, trigger=trigger,
                       human_user_id=human, sink=Sink(e.port, ch, e.ps[agent]), origin="discord", tainted=tainted)


def end_after(e, n):
    orig, seen = e.engine.run, [0]

    async def run(req):
        res = await orig(req)
        if req.trigger == "brainstorm_turn":
            seen[0] += 1
            if seen[0] >= n:
                await e.orch.end(req.thread_record_id)
        return res
    e.engine.run = run


async def row_of(e, r):
    return await e.ctx.db.fetchrow("SELECT * FROM brainstorm_threads WHERE thread_id=?1", r["thread_id"])


# ---- settings (G068-02) ---------------------------------------------------------------------------------------------
async def test_dept_channel_seed_none_and_not_from_channel_seeds(db):
    e = hw(db)
    dept_keys = [k for k in KEYS if k.startswith("dept.channel.")]
    assert dept_keys and {await e.st.get(k) for k in dept_keys} == {"none"}
    assert await e.st.get("approval.channel.fin") != "none"  # approval seeds are untouched, dept.channel is separate


async def test_dept_channel_validation_both_ways(db):
    e = hw(db)
    await e.st.set("approval.channel.hr", str(APR_HR), "cli:t")
    for bad in ("hq", "fahsai", str(APPR), str(SETC), str(ADM), str(UNLISTED), str(APR_HR), "abc"):
        with pytest.raises(SettingsError):
            await e.st.set("dept.channel.hr", bad, "cli:t")
    await e.st.set("dept.channel.hr", str(HR_CH), "cli:t")
    with pytest.raises(SettingsError):  # already mapped to another department
        await e.st.set("dept.channel.dev", str(HR_CH), "cli:t")
    with pytest.raises(SettingsError):  # an approval channel may not take a mapped chat channel
        await e.st.set("approval.channel.fin", str(HR_CH), "cli:t")
    await e.st.set("dept.channel.hr", "none", "cli:t")


async def test_dept_for_channel_exact_and_fail_closed(db):
    e = hw(db)
    await mapped(e, hr=HR_CH, dev=DEV_CH)
    assert await e.st.dept_for_channel(HR_CH) == "HR" and await e.st.dept_for_channel(HR_CH + 50) is None
    await db.execute("UPDATE settings SET value=?1 WHERE key='dept.channel.dev'", str(HR_CH))  # ambiguous
    assert await e.st.dept_for_channel(HR_CH) is None
    await db.execute("UPDATE settings SET value=?1 WHERE key='dept.channel.dev'", str(DEV_CH))
    await e.st.set("approval.channel.dev", str(APR_HR), "cli:t")
    await db.execute("UPDATE settings SET value=?1 WHERE key='approval.channel.dev'", str(DEV_CH))  # approval changed after mapping
    assert await e.st.dept_channel("dev") is None


# ---- roster (D3, section 11) ----------------------------------------------------------------------------------------
async def test_one_person_department_needs_extra_and_praw_only_if_named(db):
    e = hw(db)
    await mapped(e)
    with pytest.raises(ThreadError) as x:
        await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=[], kind="human", by_id="1")
    assert x.value.code == "invalid_participants"
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    assert (await row_of(e, r))["participants"] == ["fahsai", "mali"]
    await e.orch.cancel(r["brainstorm"])
    await e.orch.wait_idle()
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["praw"], kind="human", by_id="1")
    assert "praw" in (await row_of(e, r))["participants"]
    await e.orch.cancel(r["brainstorm"])
    await e.orch.wait_idle()
    for bad in (["ghost_off"], ["nobody"]):  # disabled or unknown extra
        with pytest.raises(ThreadError) as x:
            await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=bad, kind="human", by_id="1")
        assert x.value.code == "invalid_participants"


async def test_dev_roster_head_first_truncated_and_extras_refused_when_full(db):
    e = hw(db)
    await mapped(e, dev=DEV_CH)
    ids, owner = await e.orch._roster("DEV", [])
    assert ids == ["tek", "aa", "bb", "cc", "dd", "ee"] and owner == "tek" and "praw" not in ids
    assert any(n == "huddle.roster_truncated" for n, _ in e.ctx.log.recs)
    with pytest.raises(ThreadError) as x:
        await e.orch._roster("DEV", ["mali"])
    assert (x.value.code, x.value.data) == ("too_many_participants", {"fit": 0})


async def test_no_head_owner_is_first_id(db):
    e = hw(db)
    await e.st.set("approval.head.dev", "none", "cli:t")
    ids, owner = await e.orch._roster("DEV", [])
    assert owner == ids[0] == "aa"


# ---- turns (D4, G068-07) --------------------------------------------------------------------------------------------
async def test_turns_get_the_library_readers(db):
    async def readers(p):
        return ("docs_search", "docs_read")
    e = hw(db)
    e.ctx.docs = types.SimpleNamespace(readers=readers)
    await mapped(e)
    end_after(e, 2)
    await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await e.orch.wait_idle()
    turns = [q for q in e.engine.reqs if q.trigger == "brainstorm_turn"]
    assert turns and all({"docs_search", "docs_read"} <= set(q.tools_override) and "At most 2 library calls" in q.system_extra for q in turns)
    assert all(not q.tools_override for q in e.engine.reqs if q.trigger == "brainstorm_summary")


async def test_turns_are_tainted_human_less_fixed_tools_and_owner_hint(db):
    e = hw(db)
    await mapped(e)
    end_after(e, 3)
    await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await e.orch.wait_idle()
    turns = [q for q in e.engine.reqs if q.trigger == "brainstorm_turn"]
    assert len(turns) == 3 and all(q.start_tainted and q.human_user_id is None and q.human_actor is None for q in turns)
    assert [q.agent_id for q in turns] == ["fahsai", "mali", "fahsai"]
    assert set(turns[0].tools_override) == {"knowledge_read_index", "knowledge_read", "knowledge_search", "brainstorm_pass", "brainstorm_end"}
    assert set(turns[1].tools_override) == {"knowledge_read_index", "knowledge_read", "knowledge_search", "brainstorm_pass"}
    assert all(q.system_extra == "" for q in turns)  # TASK-101: no library, no hint
    assert "brainstorm_end" not in turns[0].text + turns[1].text  # nudge only every 2 rounds (TASK-071)
    assert e.engine.reqs[-1].trigger == "brainstorm_summary" and e.engine.reqs[-1].start_tainted is False


# ---- persona start (G068-05) ----------------------------------------------------------------------------------------
async def test_persona_start_rules(db):
    e = hw(db)
    await mapped(e, hr=HR_CH, dev=DEV_CH)
    end_after(e, 1)
    a = {"topic": "t", "dept": "hr", "participants": ["mali"]}
    assert (await call(e, tc(e, "fahsai", tainted=True), "brainstorm_start", a)).error == "tainted_run"
    assert (await call(e, tc(e, "mali"), "brainstorm_start", a)).error == "not_allowed_here"  # non-head
    assert (await call(e, tc(e, "fahsai"), "brainstorm_start", {**a, "dept": "dev"})).error == "not_allowed_here"  # head of A, dept B
    assert (await call(e, tc(e, "fahsai"), "brainstorm_start", {**a, "dept": "zzz"})).error == "not_allowed_here"
    assert (await call(e, tc(e, "fahsai"), "brainstorm_start", {"topic": "t"})).error == "invalid_participants"
    assert (await call(e, tc(e, "fahsai"), "brainstorm_start", {**a, "participants": ["ghost_off"]})).error == "invalid_participants"
    assert (await call(e, tc(e, "tek"), "brainstorm_start", {"topic": "t", "dept": "DEV", "participants": ["mali"]})).error == "too_many_participants"
    r = await call(e, tc(e, "fahsai"), "brainstorm_start", a)
    assert r.ok, r.error
    await e.orch.wait_idle()
    b = await row_of(e, r.data)
    assert (b["parent_channel_id"], b["owner_agent"], b["initiated_by_kind"]) == (HR_CH, "fahsai", "agent")
    # participants-only form: never tainted; a non-head may not start in a mapped department channel (G2T068-01),
    # but may still start in an unmapped channel (today's rule: the calling channel)
    p = {"topic": "t", "participants": ["mali", "tek"]}
    assert (await call(e, tc(e, "mali", tainted=True), "brainstorm_start", p)).error == "tainted_run"
    assert (await call(e, tc(e, "mali"), "brainstorm_start", p)).error == "not_allowed_here"
    r = await call(e, tc(e, "mali", ch=UNLISTED), "brainstorm_start", p)
    assert r.ok, r.error
    await e.orch.wait_idle()
    assert (await row_of(e, r.data))["parent_channel_id"] == UNLISTED
    await e.st.set("dept.channel.hr", "none", "cli:t")  # unmapped department: no fallback channel
    assert (await call(e, tc(e, "fahsai"), "brainstorm_start", a)).error == "not_dept_channel"


async def test_one_open_huddle_per_channel(db):
    e = hw(db)
    await mapped(e, hr=HR_CH, dev=DEV_CH)
    k = dict(guild_id=GUILD, topic="t", extras=["mali"], kind="human", by_id="1")
    first = await e.orch.start_huddle(code="HR", **k)
    with pytest.raises(ThreadError) as x:
        await e.orch.start_huddle(code="HR", **k)
    assert x.value.code == "huddle_open" and x.value.data["thread_id"] == first["thread_id"]
    other = await e.orch.start_huddle(code="DEV", guild_id=GUILD, topic="t", extras=[], kind="human", by_id="1")
    assert other["thread_id"] != first["thread_id"]
    res = await asyncio.gather(*(e.orch.start_huddle(code="HR", **k) for _ in range(2)), return_exceptions=True)
    assert all(isinstance(r, ThreadError) for r in res)  # the lock: no double start, also vs the open one
    for r in (first, other):
        await e.orch.cancel(r["brainstorm"])
    await e.orch.wait_idle()


async def test_closed_huddle_continues_for_its_head_only_and_one_open_per_channel(db):
    e = hw(db)
    await mapped(e)
    plain = e.engine.run
    end_after(e, 1)
    k = dict(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    first = await e.orch.start_huddle(**k)
    await e.orch.wait_idle()

    def at(agent):
        return dataclasses.replace(tc(e, agent, ch=first["thread_id"]), thread_id=first["thread_id"])
    assert (await call(e, at("mali"), "brainstorm_start", {"topic": "x"})).error == "not_allowed_here"
    e.engine.run = plain
    other = await e.orch.start_huddle(**k)  # another huddle is open in the channel
    r = await call(e, at("fahsai"), "brainstorm_start", {"topic": "x"})
    assert r.error == "huddle_open" and r.data["thread_id"] == other["thread_id"]
    await e.orch.cancel(other["brainstorm"])
    await e.orch.wait_idle()
    end_after(e, 1)
    r = await call(e, at("fahsai"), "brainstorm_start", {"topic": "x"})
    assert r.ok, r.error
    await e.orch.wait_idle()
    row = await row_of(e, r.data)
    assert (row["topic"], row["thread_id"], row["status"]) == ("x", first["thread_id"], "closed")


# ---- pause, end (G068-03) -------------------------------------------------------------------------------------------
class LG:
    def __init__(self): self.global_rule, self.scope = None, False
    def blocked(self, s): return self.global_rule is not None or self.scope
    async def wait(self, s):
        while self.blocked(s):
            await asyncio.sleep(0.01)


def summaries(e): return [q for q in e.engine.reqs if q.trigger == "brainstorm_summary"]


@pytest.mark.parametrize("glob", [False, True])
async def test_pause_timeout_scope_summarises_global_aborts(db, monkeypatch, glob):
    monkeypatch.setattr(B, "PAUSE_CLOSE_S", 0.05)
    e = hw(db)
    await mapped(e)
    e.ctx.loopguard = lg = LG()
    lg.global_rule, lg.scope = ("spend" if glob else None), not glob
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    b = await row_of(e, r)
    assert b["close_reason"] == "cancelled" and not [q for q in e.engine.reqs if q.trigger == "brainstorm_turn"]
    assert (b["status"], len(summaries(e))) == (("aborted", 0) if glob else ("closed", 1))
    assert any(n == "huddle.pause_closed" for n, _ in e.ctx.log.recs)


async def test_owner_end_and_scope_trip_on_same_turn_still_closes_with_summary(db, monkeypatch):
    monkeypatch.setattr(B, "PAUSE_CLOSE_S", 0.05)
    e = hw(db)
    await mapped(e)
    e.ctx.loopguard = lg = LG()
    orig = e.engine.run

    async def run(req):
        res = await orig(req)
        if req.trigger == "brainstorm_turn":
            await e.orch.end(req.thread_record_id)
            lg.scope = True
        return res
    e.engine.run = run
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    assert (await row_of(e, r))["status"] == "closed" and len(summaries(e)) == 1


@pytest.mark.parametrize("pause", [None, "scope", "global"])
async def test_huddle_end_by_human(db, pause):
    e = hw(db)
    await mapped(e)
    e.ctx.loopguard = lg = LG()
    gate = asyncio.Event()
    orig = e.engine.run

    async def run(req):
        if req.trigger == "brainstorm_turn":
            await gate.wait()  # hold the first turn: "while running"
        return await orig(req)
    e.engine.run = run
    if pause:
        lg.scope, lg.global_rule = pause == "scope", ("spend" if pause == "global" else None)
        e.engine.run = orig
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await asyncio.sleep(0.05)
    row = await row_of(e, r)
    await e.orch.end_by_human(row, "discord:1")
    gate.set()
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    b = await row_of(e, r)
    if pause:  # blocked loop: cancelled, no paid summary, the closed embed comes from end_by_human
        assert (b["status"], len(summaries(e))) == ("aborted", 0)
        assert any(c[2]["title"] == "Brainstorm closed" for c in e.port.embeds)
    else:  # running: summary after that turn
        assert (b["status"], b["close_reason"], len(summaries(e))) == ("closed", "cancelled", 1)
    with pytest.raises(ThreadError) as x:
        await e.orch.end_by_human(b, "discord:1")
    assert x.value.code == "not_open"


# ---- restart sweep (G068-01) ----------------------------------------------------------------------------------------
async def test_sweep_only_brainstorms_only_discord_and_post_failure_ok(db):
    e = hw(db)
    t = await e.svc.repo.insert_task(guild_id=GUILD, channel_id=HR_CH, title="T", description="d" * 25, kind="human", by_id="1",
                                     assignee="tek", dept="DEV", priority="low", due="2030-01-01", value_thb=0)
    task_row = await e.svc.repo.link_task_thread(t, thread_id=777, embed_message_id=1, kind="human", by_id="1")
    ids = []
    for st in ("open", "summarising", "closed"):
        b = await e.svc.repo.create_brainstorm(guild_id=GUILD, channel_id=HR_CH, topic="t", owner="tek", participants=["tek", "aa"],
                                               kind="human", by_id="1")
        await e.svc.repo.set_thread(b["id"], 9000 + len(ids))
        await db.execute("UPDATE brainstorm_threads SET status=?2 WHERE id=?1", b["id"], st)
        ids.append(b["id"])
    e.ctx.surface = "cli"
    await e.orch.sweep()
    assert {r["status"] for r in await db.fetch("SELECT status FROM brainstorm_threads WHERE kind='brainstorm'")} == {"open", "summarising", "closed"}
    e.ctx.surface = "discord"
    e.port.sink_for = lambda c, p: (_ for _ in ()).throw(RuntimeError("boom"))  # embed post fails
    await e.orch.sweep()
    await e.orch.wait_idle()
    got = {r["id"]: (r["status"], r["close_reason"]) for r in await db.fetch("SELECT * FROM brainstorm_threads WHERE kind='brainstorm'")}
    assert [got[i] for i in ids] == [("aborted", "restart"), ("aborted", "restart"), ("closed", None)]
    live = await db.fetchrow("SELECT * FROM brainstorm_threads WHERE id=?1", task_row["id"])
    assert live["status"] == "open" and (await e.svc.repo.by_thread(777))["kind"] == "task"
    assert sum(n == "brainstorm.restart_swept" for n, _ in e.ctx.log.recs) == 2
    await e.orch.sweep()  # once per process


# ---- D5 gate branch (G068-06) ---------------------------------------------------------------------------------------
async def test_huddle_thread_human_text_is_context_only(tmp_path, db):
    g, app, ctx, prov, eng = gate_make(tmp_path, db)
    calls = []
    ctx.loopguard = types.SimpleNamespace(human=lambda s: calls.append(s))
    parent = Channel(222222222222222201)
    await db.execute("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent,"
                     " participants, token_budget, initiated_by_kind, initiated_by_id) VALUES ('brainstorm',?1,?2,6001,'t','tek',"
                     "'[\"tek\",\"praw\"]',100,'human','1')", GUILD, parent.id)
    th = Channel(6001, parent=parent)
    await g.handle(app, M(f"praw please {MARK}", ch=th))  # a name without a mention: no reply, no tier-2
    assert eng.runs == [] and prov.calls == [] and calls == [6001]
    assert any(f.get("rule") == "huddle_context" for n, f in ctx.log.rows if n == "gate.decision")
    assert MARK not in repr(ctx.log.rows)  # G068-09
    await g.handle(app, M("hey", ch=th, mentions=[U(PRAW_BOT)]))  # Tier 0 still replies
    assert [r.agent_id for r in eng.runs] == ["praw"]
    await db.execute("UPDATE brainstorm_threads SET status='closed' WHERE thread_id=6001")
    await g.handle(app, M("tek", ch=th))  # closed: the normal path (tier 1 name call)
    assert [r.agent_id for r in eng.runs] == ["praw", "tek"]


# ---- slash commands (G068-08) ---------------------------------------------------------------------------------------
class Resp:
    def __init__(self):
        self.said, self.deferred = [], False
        self.followup = types.SimpleNamespace(send=self._follow)
    async def send_message(self, text, ephemeral=False): self.said.append(text)
    async def defer(self, ephemeral=False): self.deferred = True
    async def _follow(self, text, ephemeral=False): self.said.append(text)


def inter(ch, uid=444444444444444444, bot=False, guild=GUILD):
    r = Resp()
    return types.SimpleNamespace(type=discord.InteractionType.application_command, guild_id=guild, channel_id=ch,
                                 channel=Channel(ch), response=r, followup=r.followup, user=types.SimpleNamespace(id=uid, bot=bot, display_name="x"))


def capp(e):
    cfg = types.SimpleNamespace(discord_guild_id=GUILD)
    e.ctx.approver_policy = types.SimpleNamespace(surface="discord")
    e.ctx.task_service = e.svc
    return types.SimpleNamespace(ctx=e.ctx, cfg=cfg, log=FakeLog(), gate=types.SimpleNamespace(channel_ok=lambda c: True), intake=None)


async def test_slash_start_and_end(db):
    e = hw(db)
    await mapped(e)
    app = capp(e)
    i = inter(HR_CH)
    await K.huddle_start(app, i, "topic", "mali", None)
    assert i.response.said[0].startswith("huddle started")
    i = inter(HR_CH)
    await K.huddle_start(app, i, "again", "mali", None)
    assert "already open" in i.response.said[0] and "<#" in i.response.said[0]
    thread = (await db.fetchrow("SELECT thread_id FROM brainstorm_threads WHERE kind='brainstorm'"))["thread_id"]
    for bad in (inter(thread), inter(HR_CH + 1)):  # a thread, an unmapped channel
        await K.huddle_start(app, bad, "t", "mali", None)
        assert "department chat channel" in bad.response.said[0]
    for deny in (inter(HR_CH, bot=True), inter(HR_CH, guild=5)):
        await K.huddle_start(app, deny, "cli:t")
        await K.huddle_end(app, deny)
    assert len(app.log.events("command.denied")) >= 4
    t = await e.svc.repo.insert_task(guild_id=GUILD, channel_id=HR_CH, title="T", description="d" * 25, kind="human", by_id="1",
                                     assignee="tek", dept="DEV", priority="low", due="2030-01-01", value_thb=0)
    await e.svc.repo.link_task_thread(t, thread_id=778, embed_message_id=1, kind="human", by_id="1")
    i = inter(778)
    await K.huddle_end(app, i)
    assert "huddle thread" in i.response.said[0] and (await e.svc.repo.by_thread(778))["status"] == "open"  # a task is never closed
    i = inter(thread)
    await K.huddle_end(app, i)
    assert i.response.said[0].startswith("ending")
    await e.orch.wait_idle()
    assert (await e.svc.repo.by_thread(thread))["status"] in ("closed", "summarising")
    i = inter(thread)
    await K.huddle_end(app, i)
    assert "already ending" in i.response.said[0]


async def test_slash_too_many_reports_count_only(db):
    e = hw(db)
    await mapped(e, dev=DEV_CH)
    app = capp(e)
    i = inter(DEV_CH)
    await K.huddle_start(app, i, "t", "mali", None)
    assert "at most 0 extra" in i.response.said[0]


# ---- log leaks (G068-09) --------------------------------------------------------------------------------------------
async def test_no_log_line_carries_topic_or_persona_text(db):
    e = hw(db)
    await mapped(e)

    class Leaky(Engine):
        async def run(self, req):
            self.reqs.append(req)
            await req.sink.start()
            await req.sink.write(f"{MARK} persona text")
            ids = await req.sink.finish()
            return AgentResult(True, f"{MARK} persona text", ids, Usage(5, 0), [], "r")
    e.engine.__class__ = Leaky
    end_after(e, 2)
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic=f"topic {MARK}", extras=["mali"], kind="human", by_id="1")
    await e.orch.wait_idle()
    await e.orch.sweep()
    await e.orch.end_by_human(await row_of(e, r), "discord:1") if (await row_of(e, r))["status"] == "open" else None
    names = {n for n, _ in e.ctx.log.recs}
    assert {"huddle.started", "brainstorm.started", "brainstorm.closed"} <= names
    assert MARK not in repr(e.ctx.log.recs)


# ---- review additions ------------------------------------------------------------------------------------------------
async def test_turn_knowledge_reads_are_public_only(kenv):  # G068-07: a huddle turn has no human, so members-only is invisible
    f = await kenv.store.write_entry("meetings", title="SECRETTITLE", hook="SECRET-HOOK", tags=["meeting"], body="hello",
                                     author_agent="ada", run_id="r" * 8, trigger="voice_note", human_user_id=None,
                                     visibility="members:7,8")
    kw = dict(human=None, trigger="brainstorm_turn")
    assert (await kcall(kenv, "knowledge_read", {"area": "meetings", "file": f}, **kw)).error == "not_found"
    hit = await kcall(kenv, "knowledge_search", {"query": "SECRETTITLE"}, **kw)
    assert "SECRETTITLE" not in repr(hit) and "SECRET-HOOK" not in repr(hit)


async def test_slash_two_extras_and_no_third_option(db):
    e = hw(db)
    await mapped(e)
    app = capp(e)
    i = inter(HR_CH)
    await K.huddle_start(app, i, "t", "mali", "praw")
    assert i.response.said[0].startswith("huddle started")
    row = await db.fetchrow("SELECT participants FROM brainstorm_threads WHERE kind='brainstorm'")
    assert row["participants"] == ["fahsai", "mali", "praw"]
    import inspect
    assert list(inspect.signature(K.huddle_start).parameters)[2:] == ["topic", "extra", "extra2"]
    await e.orch.cancel(str((await db.fetchrow("SELECT id FROM brainstorm_threads"))["id"]))
    await e.orch.wait_idle()


async def test_participants_only_start_in_a_mapped_channel_respects_one_open_huddle(db):
    e = hw(db)
    await mapped(e)
    first = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    r = await call(e, tc(e, "fahsai"), "brainstorm_start", {"topic": "t", "participants": ["mali", "tek"]})  # the HR head, calling channel = HR_CH
    assert r.error == "huddle_open"
    await e.orch.cancel(first["brainstorm"])
    await e.orch.wait_idle()


async def test_every_huddle_log_line_is_marker_free(db, monkeypatch):
    monkeypatch.setattr(B, "PAUSE_CLOSE_S", 0.05)
    e = hw(db)
    await mapped(e, hr=HR_CH, dev=DEV_CH)
    k = dict(guild_id=GUILD, kind="human", by_id="1")
    await e.orch.start_huddle(code="DEV", topic=f"dev {MARK}", extras=[], **k)  # roster_truncated; loop runs until cancelled
    await e.orch.cancel(str((await db.fetchrow("SELECT id FROM brainstorm_threads"))["id"]))
    await e.orch.wait_idle()
    e.ctx.loopguard = lg = LG()
    lg.scope = True
    await e.orch.start_huddle(code="HR", topic=f"pause {MARK}", extras=["mali"], **k)  # pause_closed
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    lg.scope = False
    r = await e.orch.start_huddle(code="HR", topic=f"end {MARK}", extras=["mali"], **k)
    await e.orch.end_by_human(await row_of(e, r), "discord:1")  # huddle.ended
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    await db.execute("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, thread_id, topic, owner_agent, participants,"
                     " turn_limit, token_budget, initiated_by_kind, initiated_by_id) VALUES ('brainstorm',?1,?2,9100,?3,'tek','[\"tek\",\"aa\"]',"
                     "50,100,'human','1')", GUILD, HR_CH, f"swept {MARK}")
    e.orch._swept = False  # a new process
    await e.orch.sweep()  # brainstorm.restart_swept (+ the embed post)
    await e.orch.wait_idle()
    app = capp(e)
    for bad in (inter(HR_CH, bot=True), inter(HR_CH + 1)):
        await K.huddle_start(app, bad, f"x {MARK}")
    names = {n for n, _ in e.ctx.log.recs}
    assert {"huddle.roster_truncated", "huddle.pause_closed", "huddle.ended", "brainstorm.restart_swept"} <= names
    assert MARK not in repr(e.ctx.log.recs) and MARK not in repr(app.log.rows) and app.log.events("command.denied")


async def test_repeat_trip_closes_with_summary_instead_of_pausing(db, monkeypatch):  # owner report: a huddle paused on repeat with no summary
    monkeypatch.setattr(B, "PAUSE_CLOSE_S", 30)  # would hang the test if the loop still waited for the pause
    e = hw(db)
    await mapped(e)

    class RepeatLG(LG):
        rule, cleared = None, []
        def blocked(self, s): return self.global_rule is not None or self.rule is not None
        def scope_rule(self, s): return self.rule
        def clear(self, s, by): self.rule = None; self.cleared.append(by)
    e.ctx.loopguard = lg = RepeatLG()
    orig = e.engine.run

    async def run(req):
        res = await orig(req)
        if req.trigger == "brainstorm_turn":
            lg.rule = "repeat"
        return res
    e.engine.run = run
    r = await e.orch.start_huddle(guild_id=GUILD, code="HR", topic="t", extras=["mali"], kind="human", by_id="1")
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    b = await row_of(e, r)
    assert (b["status"], b["close_reason"], len(summaries(e))) == ("closed", "turn_limit", 1)
    assert lg.cleared == ["brainstorm_closed"] and any(n == "huddle.repeat_closed" for n, _ in e.ctx.log.recs)


async def test_slash_start_refused_over_spend_ceiling_unless_founder(db, monkeypatch):  # G2T090-09
    from core.agents.messages import SPEND_CEILING
    e = hw(db)
    await mapped(e)
    app = capp(e)

    async def over():
        return True
    e.ctx.budget = types.SimpleNamespace(over_ceiling=over)
    owner = {"v": False}

    async def fake_owner(cfg, pol, actor):
        return owner["v"]
    monkeypatch.setattr(K, "is_owner", fake_owner)
    i = inter(HR_CH)
    await K.huddle_start(app, i, "topic", "mali", None)
    assert i.response.said == [SPEND_CEILING]
    assert await db.fetchrow("SELECT 1 FROM brainstorm_threads") is None
    assert app.log.events("command.denied")
    owner["v"] = True
    i = inter(HR_CH)
    await K.huddle_start(app, i, "topic", "mali", None)
    assert i.response.said[0].startswith("huddle started")
