"""TASK-082 T-1..T-10, T-14: daily spend summary and alert (fake clock, real migrated SQLite, fake sinks)."""
import asyncio
import types
from datetime import date, datetime, timedelta, timezone

import discord
import pytest
import pytest_asyncio

from core.budget import repo
from core.budget.report import SpendReport, token_lines
from core.db.sqlite import open_database
from core.settings.service import SettingsService
from tests.conftest import make_db_path
from tests.discord_fakes import ADMIN, ALLOWED, APPROVAL, Channel, FakeLog
from tests.reminders.conftest import SETTINGS_CH, set_setting

GUILD = 111111111111111111
PRIV = ALLOWED  # private (default_role denied) allowlisted channel
D = date(2026, 12, 2)
NOW = datetime(2026, 12, 3, 2, 30, tzinfo=timezone.utc)  # 09:30 Asia/Bangkok


class Sink:
    def __init__(self, env, ch):
        self.env, self.ch = env, ch

    async def send_notice(self, content, user_ids=()):
        if self.env.fail:
            raise self.env.fail
        self.env.out.append((self.ch.id, content, tuple(user_ids)))


class Intake:
    def __init__(self, env):
        self.env, self.closed, self.ready = env, False, True
        self.ws = types.SimpleNamespace(open=True)

    def is_closed(self): return self.closed
    def is_ready(self): return self.ready
    def get_channel(self, i): return self.env.chans.get(i)

    async def fetch_channel(self, i):
        raise discord.NotFound(types.SimpleNamespace(status=404, reason=""), "x")


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    e = types.SimpleNamespace(db=db, out=[], admin=[], fail=None, log=FakeLog(), now=NOW)
    e.role = types.SimpleNamespace(id=999)
    ch = Channel(PRIV, guild_id=GUILD)
    ch.guild.default_role = e.role
    ch.denied = {999}  # @everyone cannot view: private
    e.chans = {PRIV: ch}
    cfg = types.SimpleNamespace(intake_persona="praw", approval_channel_id=APPROVAL, admin_notify_channel_id=ADMIN,
                                settings_channel_id=SETTINGS_CH, discord_guild_id=GUILD, app_timezone="Asia/Bangkok")
    ctx = types.SimpleNamespace(config=cfg, log=e.log, db=db, personas=types.SimpleNamespace(get=lambda p: p),
                                sinks=types.SimpleNamespace(for_channel=lambda c, p: Sink(e, c)))
    ctx.settings = SettingsService(db, cfg, e.log)
    ctx.settings.channel_ok = lambda cid: cid == PRIV
    e.ctx, e.cfg = ctx, cfg

    async def admin_line(t):
        e.admin.append(t)
    e.app = types.SimpleNamespace(intake=Intake(e), gate=types.SimpleNamespace(channel_ok=lambda c: c.id == PRIV),
                                  ready=asyncio.Event(), _admin_line=admin_line)
    e.svc = SpendReport(ctx, clock=lambda: e.now)
    e.svc.app = e.app
    await set_setting(db, "spend.alert_cents", "0")
    await set_setting(db, "spend.daily_ceiling_cents", "0")  # RT-B-06 off here; its own test turns it on
    yield e
    await db.close()


async def use(env, agent, model, cost, day=D, provider="google", purpose="chat", tin=0, tout=0, units=0, cr=0, cw=0):
    await repo.insert_usage(env.db, agent, day, provider, model, purpose, tin, tout, units, cost, None, cr, cw)


async def run(env, now=None):
    env.now = now or env.now
    await env.svc.tick(env.now)


async def notices(env):
    # the weekly marker has its own tests
    return await env.db.fetch("SELECT agent_id, day, level FROM budget_notices WHERE agent_id<>'_weekly' ORDER BY agent_id")


def at(h, d=3, m=12):
    return datetime(2026, m, d, h - 7, 0, tzinfo=timezone.utc) if h >= 7 else datetime(2026, m, d - 1, h + 17, 0, tzinfo=timezone.utc)


async def test_t1_totals_models_agents_images_unknown(env):
    await use(env, "praw", "anthropic/claude-sonnet-5-5", 2_100_000, provider="anthropic", tin=1_200_000, tout=85_000, cr=3_400_000, cw=120_000)
    await use(env, "praw", "claude-sonnet-5-5", 100_000, provider="anthropic")  # merged with the prefixed row
    await use(env, "tek", "google/x", 400_000)
    await use(env, "tek", "", 50_000)
    for i in range(5):
        await use(env, f"a{i}", "google/x", 10_000 * (i + 1))
    await use(env, "praw", "google/img", 1, purpose="image", units=4)
    await use(env, "praw", "google/tts", 1, purpose="tts", units=900)
    await run(env)
    text = env.admin[0]
    assert "**Spend 2026-12-02 / ค่าใช้จ่าย 2026-12-02** · $2.80" in text
    assert "anthropic $2.20" in text and "google $0.60" in text
    assert "- claude-sonnet-5-5 $2.20 · in 1.2M · out 85.0K · cache read 3.4M · write 120.0K" in text
    assert "(unknown) $0.05" in text and "Images / รูปภาพ: 4" in text
    assert "others $0.03" in text  # 7 agents: top 5 + others
    assert "not a bill" in text and "Month to date / ยอดเดือนนี้ 2026-12 (to 12-02)" in text
    assert env.admin and not env.out  # seed 'admin': System line only


async def test_t2_saving(env):
    await use(env, "p", "anthropic/claude-sonnet-5-5", 1, cr=1_000_000)
    assert "~$1.90 (excl" not in (await env.svc.summary(D))[0] and "~$1.90" in (await env.svc.summary(D))[0]
    await env.db.execute("DELETE FROM usage_events")
    await use(env, "p", "claude-sonnet-5-5", 1, cw=1_000_000)
    assert "~-$0.50" in (await env.svc.summary(D))[0]
    await env.db.execute("DELETE FROM usage_events")
    await use(env, "p", "gemini-3.1-flash-lite", 1, cr=1_000_000)
    assert "~$0.00" in (await env.svc.summary(D))[0]
    await use(env, "p", "mystery", 1, cr=5)
    assert "(excl. unknown models)" in (await env.svc.summary(D))[0]


async def test_t3_mtd_and_first_of_month(env):
    for d in (1, 2, 14, 15):
        await use(env, "p", "google/x", 1_000_000, day=date(2026, 12, d))
    t, _ = await env.svc.summary(date(2026, 12, 14))
    assert "2026-12 (to 12-14): $3.00" in t
    await use(env, "p", "google/x", 2_000_000, day=date(2026, 11, 30))
    await run(env, datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc))  # 10:00 on Dec 1 -> reports Nov 30
    assert "2026-11 (to 11-30): $2.00" in env.admin[0]


async def test_t4_once_per_day_and_after_restart(env):
    await use(env, "p", "google/x", 1)
    await run(env, at(8))
    assert not env.admin and not await notices(env)
    await run(env, at(9))
    await run(env, at(10))
    assert len(env.admin) == 1
    SpendReport(env.ctx, clock=lambda: env.now).app = env.app
    other = SpendReport(env.ctx, clock=lambda: env.now)
    other.app = env.app
    await other.tick(env.now)
    assert len(env.admin) == 1
    assert [tuple(r.values()) for r in await notices(env)] == [("_spend", "2026-12-02", "summary")]


async def test_t5_no_usage(env):
    t, total = await env.svc.summary(D)
    assert total == 0 and "$0.00 (no usage / ไม่มีการใช้งาน)" in t and "Month to date" in t


async def test_t6_alert_thresholds(env):
    today = date(2026, 12, 3)
    await run(env, at(8))
    await use(env, "p", "google/x", 20_000_000, day=today)
    await run(env, at(8))
    assert not env.admin  # alert_cents=0
    await set_setting(env.db, "spend.alert_cents", "3000")
    await run(env, at(8))
    assert not env.admin  # below $30
    await set_setting(env.db, "spend.alert_cents", "2000")
    await run(env, at(8))
    await run(env, at(8))
    assert len(env.admin) == 1 and "today $20.00 ≥ limit $20.00 (Asia/Bangkok)" in env.admin[0]
    await set_setting(env.db, "spend.alert_cents", "2500")
    await run(env, at(8))
    assert len(env.admin) == 1
    await use(env, "p", "google/x", 6_000_000, day=today)
    await run(env, at(8))
    assert len(env.admin) == 2
    await use(env, "p", "google/x", 30_000_000, day=date(2026, 12, 4))
    await run(env, at(8, d=4))  # next day resets
    assert len(env.admin) == 3


async def test_t7_fallbacks_claim_stays(env):
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    await use(env, "p", "google/x", 1)
    await run(env)
    assert [o[0] for o in env.out] == [PRIV] and env.out[0][2] == () and not env.admin
    assert env.log.events("spend.summary_sent")[0]["target"] == "channel"
    ch = env.chans[PRIV]
    cases = {
        "not_found": lambda: env.chans.pop(PRIV),
        "target_not_allowed": lambda: (env.chans.__setitem__(PRIV, ch), setattr(ch, "guild", types.SimpleNamespace(id=7, default_role=env.role))),
    }
    for i, (tok, setup) in enumerate(cases.items()):
        setup()
        await env.db.execute("DELETE FROM budget_notices")
        env.out.clear(), env.admin.clear()
        await run(env)
        assert not env.out and len(env.admin) == 1 and len(await notices(env)) == 1, tok
    ch.guild = types.SimpleNamespace(id=GUILD, default_role=env.role)
    ch.denied = set()  # public channel (G1T082-04)
    await env.db.execute("DELETE FROM budget_notices")
    env.admin.clear()
    await run(env)
    assert not env.out and len(env.admin) == 1
    ch.denied = {999}
    env.app.gate.channel_ok = lambda c: False  # channel_ok False
    await env.db.execute("DELETE FROM budget_notices")
    env.admin.clear()
    await run(env)
    assert not env.out and len(env.admin) == 1
    env.app.gate.channel_ok = lambda c: True
    env.fail = discord.Forbidden(types.SimpleNamespace(status=403, reason=""), "x")
    await env.db.execute("DELETE FROM budget_notices")
    env.admin.clear()
    await run(env)
    assert len(env.admin) == 1


async def test_g1t082_05_invalid_stored_value_falls_back_to_admin(env):
    await env.db.execute("INSERT INTO settings (key, value, updated_by) VALUES ('spend.report_channel','999999999999999999','cli:x')")
    await use(env, "p", "google/x", 1)  # a no-usage day posts nothing (TASK-086)
    await run(env)
    assert len(env.admin) == 1 and not env.out and len(await notices(env)) == 1


async def test_g1t082_06_deliver_bounded(env, monkeypatch):
    import core.budget.report as R
    monkeypatch.setattr(R, "DELIVER_TIMEOUT_S", 0.05)

    async def slow(t):
        await asyncio.sleep(1)
    env.app._admin_line = slow
    await run(env)
    assert len(await notices(env)) == 1  # claim stays, loop did not stall


async def test_t8_not_ready_or_none_makes_no_claim(env):
    env.app.intake.ready = False
    await run(env)
    env.app.intake.ready, env.app.intake.closed = True, True
    await run(env)
    env.app.intake.closed = False
    await set_setting(env.db, "spend.report_channel", "none")
    await set_setting(env.db, "spend.alert_cents", "1")
    await use(env, "p", "google/x", 1_000_000, day=date(2026, 12, 3))
    await run(env)
    assert not await notices(env) and not env.admin


async def test_t9_untrusted_names_and_no_ref(env):
    evil = "@everyone <@123> <@&456> [x](https://e.x) **b**\nline " + "z" * 200
    await use(env, evil, "goo/" + evil, 5)
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    await run(env)
    (_, text, users), = env.out
    assert users == () and "\\[x](https://e.x)" in text and "\n[x]" not in text
    assert "@everyone" not in text and "@​everyone" in text and "z" * 65 not in text
    import inspect
    sql = " ".join(inspect.getsource(f) for f in (repo.by_model, repo.by_agent, repo.image_units, repo.by_provider, repo.day_total))
    assert " ref" not in sql and "ref," not in sql


async def test_t10_long_text_splits(env):
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    for i in range(30):
        await use(env, f"agent{i}", f"m{i}" * 15, 1000 + i)
    for i in range(30):
        await use(env, f"agent{i}", f"google/{'q' * 60}{i}", 5)
    text = (await env.svc.summary(D))[0]
    await env.svc.deliver(text * 3)
    assert len(env.out) > 1 and all(len(o[1]) <= 2000 for o in env.out)


async def test_t14_tick_exception_logged_and_loop_continues(env, monkeypatch):
    import core.budget.report as R
    monkeypatch.setattr(R, "TICK_S", 0)
    calls = []

    async def boom(now):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("x")
        if len(calls) >= 3:
            raise asyncio.CancelledError
    env.svc.tick = boom
    env.app.ready.set()
    with pytest.raises(asyncio.CancelledError):
        await env.svc.run()
    assert len(calls) == 3
    assert env.log.events("spend.tick_failed") == [{"error": "RuntimeError"}]


async def test_start_idempotent_and_stop(env):
    env.svc.start()
    t = env.svc._task
    env.svc.start()
    assert env.svc._task is t
    await env.svc.stop()
    assert env.svc._task is None


def test_t11_settings_validation(env):
    s = env.ctx.settings
    from core.settings.service import KEYS, SettingsError
    assert "spend.report_channel" in KEYS and "spend.alert_cents" in KEYS
    assert (s.seed("spend.report_channel"), s.seed("spend.alert_cents")) == ("admin", "2000")
    for bad in ("-1", "10000001", "abc", ""):
        with pytest.raises(SettingsError):
            s.validate("spend.alert_cents", bad)
    assert s.validate("spend.alert_cents", "0") == "0" and s.validate("spend.alert_cents", "10000000") == "10000000"
    assert [s.validate("spend.report_channel", v) for v in ("admin", "none", str(PRIV))] == ["admin", "none", str(PRIV)]
    s.channel_ok = lambda cid: True
    for bad in ("hq", str(APPROVAL), str(ADMIN), str(SETTINGS_CH), "123"):
        with pytest.raises(SettingsError):
            s.validate("spend.report_channel", bad)


async def test_g1t082_08_set_is_audited(env):
    await env.ctx.settings.set("spend.alert_cents", "5", "discord:1")
    assert await env.db.fetchval("SELECT new_value FROM audit_log WHERE ref='spend.alert_cents'") == "5"


def test_g2t082_01_clean_drops_format_and_separator_chars():
    from core.budget.report import clean
    out = clean("pr‮aw​﻿x y z")
    assert all(ord(c) not in (0x202E, 0x200B, 0xFEFF, 0x2028, 0xA0) for c in out) and "pr" in out and "z" in out


async def test_run_waits_for_all_clients_settled_before_first_tick(env):
    """Live finding 2026-12-03: a tick before System settled sent the summary to the file log, not #bot-log."""
    calls = []

    async def tick(now):
        calls.append(1)
        raise asyncio.CancelledError
    env.svc.tick = tick
    env.app._all_settled = asyncio.Event()
    env.app.ready.set()
    t = asyncio.ensure_future(env.svc.run())
    await asyncio.sleep(0.05)
    assert calls == []            # ready, but not every client settled yet
    env.app._all_settled.set()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert calls == [1]


async def test_task086_no_usage_day_claimed_but_not_posted(env):
    await run(env, at(10))
    assert not env.admin
    assert [tuple(r.values()) for r in await notices(env)] == [("_spend", "2026-12-02", "summary")]
    assert env.log.events("spend.summary_skipped") == [{"day": "2026-12-02"}]
    await run(env, at(11))
    assert not env.admin and len(env.log.events("spend.summary_skipped")) == 1


async def test_task086_usage_day_still_posts_and_zero_day_alert_still_fires(env):
    await use(env, "p", "google/x", 1_000_000)
    await run(env, at(10))
    assert len(env.admin) == 1 and "Spend 2026-12-02" in env.admin[0] and not env.log.events("spend.summary_skipped")
    env.admin.clear()
    await set_setting(env.db, "spend.alert_cents", "100")
    await use(env, "p", "google/x", 2_000_000, day=date(2026, 12, 4))
    await run(env, at(10, d=5))  # day 12-04 has rows; fine. Now a zero-row day 12-05 -> skipped, alert (today=12-05) quiet
    assert env.admin and "Spend 2026-12-04" in env.admin[0]
    env.admin.clear()
    await use(env, "p", "google/x", 5_000_000, day=date(2026, 12, 6))  # today's spend over limit
    await run(env, at(10, d=6))  # yesterday 12-05 has no rows: skipped; alert for today fires
    assert env.log.events("spend.summary_skipped")[-1] == {"day": "2026-12-05"}
    assert len(env.admin) == 1 and "limit" in env.admin[0] and "Spend 2026" not in env.admin[0]


async def test_rtb06_ceiling_notice_once_per_day_and_no_migration(env):
    today = date(2026, 12, 3)
    await set_setting(env.db, "spend.daily_ceiling_cents", "3000")
    await use(env, "p", "google/x", 31_000_000, day=today)
    await run(env, at(8))  # alert_cents=0
    assert len(env.admin) == 1 and "Daily spend ceiling" in env.admin[0] and "$31.00" in env.admin[0]
    await run(env, at(8))
    assert len(env.admin) == 1
    await set_setting(env.db, "spend.daily_ceiling_cents", "2000")  # other limit, new claim key: one more
    await run(env, at(8))
    assert len(env.admin) == 2


MON = datetime(2026, 12, 7, 2, 30, tzinfo=timezone.utc)  # Monday 09:30 Bangkok; the week before is Nov 30 - Dec 6


async def test_weekly_once_with_counts_and_no_gap_text(env):
    await use(env, "praw", "google/x", 2_500_000, day=date(2026, 12, 1))
    await use(env, "pim", "google/x", 1_000_000, day=date(2026, 11, 25))
    await env.db.execute("INSERT INTO gap_groups (slug, kind, status) VALUES ('pdf-merge','tool','parked')")
    await env.db.execute("INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, run_trigger, tainted, created_at)"
                         " VALUES (1,'tool','agent','PRIVATE NEED','praw',1,'human_message',0,'2026-12-02T03:00:00.000Z')")
    for code, error in (("CT-DEV-0001", "worker_failed"), ("CT-DEV-0002", "review_wait")):  # TASK-099 8.4: a waiting fix is not failed
        await env.db.execute("INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin, "
                             "origin_channel_id, target, fork_owner, status, error, updated_at) VALUES (?1,'DEV','tek','tek','o','r','master',"
                             "?3,'Fix something long','discord',1,'self','f','failed',?2,'2026-12-02T03:00:00.000Z')",
                             code, error, "ai/" + code.lower())
    await run(env, MON)
    wk = [t for t in env.admin if "Weekly summary" in t]
    assert len(wk) == 1 and "$2.50" in wk[0] and "$1.00" in wk[0] and "11-30 – 12-06" in wk[0]
    assert "GG-1 pdf-merge (parked)" in wk[0] and "(ใหม่): 1" in wk[0] and "PRIVATE" not in wk[0]
    assert "CT-DEV-0001" in wk[0] and "CT-DEV-0002" not in wk[0]
    await run(env, MON)
    await run(env, at(12, d=9))  # later the same week: the claim is taken
    assert sum("Weekly summary" in t for t in env.admin) == 1


async def test_weekly_waits_for_nine_and_skips_empty_week(env):
    await run(env, at(8, d=7))
    assert await env.db.fetchval("SELECT COUNT(*) FROM budget_notices WHERE agent_id='_weekly'") == 0
    await run(env, MON)
    assert env.admin == [] and await env.db.fetchval("SELECT COUNT(*) FROM budget_notices WHERE agent_id='_weekly'") == 1


async def test_heartbeat_only_under_systemd_and_when_ready(env, tmp_path, monkeypatch):
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    env.svc._beat()
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path))
    env.app.intake.ready = False
    env.svc._beat()
    assert not (tmp_path / "heartbeat").exists()
    env.app.intake.ready = True
    for ws in (None, types.SimpleNamespace(open=False)):  # G2T091-09: dropped gateway
        env.app.intake.ws = ws
        env.svc._beat()
        assert not (tmp_path / "heartbeat").exists()
    env.app.intake.ws = types.SimpleNamespace(open=True)
    env.svc._beat()
    assert (tmp_path / "heartbeat").exists()
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path / "gone"))
    env.svc._beat()  # never raises


# ---- GitHub token expiry
def _gh(status, exp, seen=None):
    def op(method, url, headers, data, timeout):
        if seen is not None:
            seen.append((method, url))
        if status is None:
            raise OSError("down")
        return status, {"github-authentication-token-expiration": exp} if exp else {}, b"{}"
    return op


def _in(days):
    return (datetime.now(timezone.utc) + timedelta(days=days, hours=1)).strftime("%Y-%m-%d %H:%M:%S UTC")


def test_token_lines_warn_only_when_close_or_refused():
    e, seen = {"MCP_GITHUB_TOKEN": "ghp_CANARY"}, []
    assert token_lines(e, _gh(200, _in(15), seen)) == [] == token_lines(e, _gh(200, None)) == token_lines(e, _gh(None, None))
    assert seen == [("GET", "https://api.github.com/rate_limit")]
    assert "MCP_GITHUB_TOKEN: expires in 14 days" in token_lines(e, _gh(200, _in(14)))[0]
    assert "expires in 3 days" in token_lines(e, _gh(200, _in(3).replace("UTC", "+0000")))[0]  # G2T093-01
    assert "refused" in token_lines(e, _gh(401, None))[0]
    assert "CANARY" not in repr(token_lines(e, _gh(200, _in(1)))) and token_lines({}, _gh(401, None)) == []


async def test_token_warning_is_posted_once_a_day_after_nine(env, monkeypatch):
    monkeypatch.setenv("MCP_GITHUB_TOKEN", "ghp_CANARY")
    calls = []
    monkeypatch.setattr("core.budget.report.token_lines", lambda e: calls.append(1) or ["- MCP_GITHUB_TOKEN: expires in 3 days"])
    early = NOW - timedelta(hours=1)  # 08:30 Bangkok
    await env.svc.tick(early)
    assert not calls
    await env.svc.tick(NOW)
    await env.svc.tick(NOW)
    posted = [t for t in env.admin if "tokens to renew" in t] + [o[1] for o in env.out if "tokens to renew" in o[1]]
    assert len(calls) == 1 and len(posted) == 1 and "expires in 3 days" in posted[0]
