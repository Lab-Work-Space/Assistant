"""TASK-081/082 tester gap-fillers found by mutation checks (each failed against a mutant of the product code)."""
import asyncio
import types

import pytest

from core.discord import commands as K
from core.discord.approver import DiscordRoleApproverPolicy
from tests.discord_fakes import ADMIN, Channel, FakeLog
from tests.test_discord_commands import HUMAN, w  # noqa: F401
from tests.test_founder_owner import GID, Guild, Mem, RID, U, go, r, role, rows  # noqa: F401
from tests.test_spend_report import GUILD, PRIV, D, env, notices, run, use  # noqa: F401
from tests.reminders.conftest import set_setting

pytestmark = pytest.mark.asyncio(loop_scope="function")


# ---- 081
async def test_blank_name_never_matches_a_role_named_empty():
    log = FakeLog()
    p = DiscordRoleApproverPolicy(lambda: Guild([role(name="")], {}), lambda: 1, log, "")
    assert p.founder_role_id() is None and not log.rows


async def test_cooldown_window_is_300s(r):
    ins = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor, at) VALUES "
           "('tool','bot_restart','call','restart',NULL,NULL,'discord:9',strftime('%Y-%m-%dT%H:%M:%fZ','now','-250 seconds'))")
    await r.db.execute(ins)
    from tests.test_discord_commands import said
    assert said(await go(r)) == K.RESTART_COOLDOWN
    assert len(await rows(r)) == 1 and not r.down  # only the seeded row; no shutdown


# ---- 082
async def test_summary_failure_does_not_block_alert(env, monkeypatch):
    await use(env, "p", "google/x", 30_000_000, day=D.replace(day=3))
    await set_setting(env.db, "spend.alert_cents", "100")

    async def boom(d): raise RuntimeError("x")
    monkeypatch.setattr(env.svc, "summary", boom)
    await run(env)
    assert len(env.admin) == 1 and "Spend alert" in env.admin[0]
    assert {n["level"] for n in await notices(env)} == {"summary", "alert"}


async def test_deliver_timeout_is_logged_and_bounded(env, monkeypatch):
    import core.budget.report as R
    monkeypatch.setattr(R, "DELIVER_TIMEOUT_S", 0.05)

    async def slow(t): await asyncio.sleep(2)
    env.app._admin_line = slow
    await use(env, "p", "google/x", 1)  # a no-usage day posts nothing (TASK-086)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await run(env)
    assert loop.time() - t0 < 1 and env.log.events("spend.post_failed") == [{"error": "timeout"}]


async def test_invalid_stored_target_logged_before_claim(env):
    await env.db.execute("INSERT INTO settings (key, value, updated_by) VALUES ('spend.report_channel','999999999999999999','cli:x')")
    await use(env, "p", "google/x", 1)  # a no-usage day posts nothing (TASK-086)
    await run(env)
    assert env.log.events("spend.post_failed") == [{"error": "target_not_allowed"}]


async def test_send_timeout_bounded_falls_back(env, monkeypatch):
    import core.budget.report as R
    monkeypatch.setattr(R, "SEND_TIMEOUT_S", 0.05)
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    await use(env, "p", "google/x", 1)

    class Slow:
        async def send_notice(self, c, u=()): await asyncio.sleep(2)
    env.ctx.sinks = types.SimpleNamespace(for_channel=lambda c, p: Slow())
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await run(env)
    assert loop.time() - t0 < 1 and len(env.admin) == 1 and env.log.events("spend.post_failed") == [{"error": "timeout"}]


async def _thread_case(env, thread_denied, parent_denied, parent_id=12345):
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    await use(env, "p", "google/x", 1)
    parent = Channel(parent_id, guild_id=GUILD)
    parent.denied = {999} if parent_denied else set()
    th = Channel(PRIV, parent=parent, guild_id=GUILD)
    th.guild.default_role = env.role
    th.denied = {999} if thread_denied else set()
    env.chans[PRIV] = th
    await run(env)


async def test_thread_visibility_uses_parent(env):
    await _thread_case(env, thread_denied=False, parent_denied=True)   # parent private -> send
    assert len(env.out) == 1 and not env.admin
    env.out.clear()
    await env.db.execute("DELETE FROM budget_notices")
    await _thread_case(env, thread_denied=True, parent_denied=False)   # parent public -> admin
    assert not env.out and len(env.admin) == 1


async def test_thread_under_admin_channel_is_barred(env):
    await _thread_case(env, True, True, parent_id=ADMIN)
    assert not env.out and len(env.admin) == 1


async def test_no_default_role_fails_closed(env):
    await set_setting(env.db, "spend.report_channel", str(PRIV))
    await use(env, "p", "google/x", 1)
    env.chans[PRIV].guild = types.SimpleNamespace(id=GUILD)
    await run(env)
    assert not env.out and len(env.admin) == 1


async def test_control_chars_stripped_in_names():
    from core.budget.report import clean
    s = clean("a\x07b c\x85d\r\ne")
    assert all(ch not in s for ch in "\x07 \x85\r\n") and s.startswith("a b")
