"""TASK-081: Founder role = owner resolver, /restart (registered handler, real RESTART_SQL on a migrated DB), exit code 75.
Gate 1 G1T081-02/03/04/05/07. Fakes only; no Discord."""
import asyncio
import types

import discord
import pytest

from core.approvals.service import is_owner
from core.discord import commands as K
from core.discord.approver import DiscordRoleApproverPolicy
from core.discord.client import RESTART_EXIT
from core.interfaces import Actor
from tests.discord_fakes import FakeLog
from tests.test_discord_commands import HUMAN, STRANGER, inter, said, w  # noqa: F401  (w: real DB + registered commands)

pytestmark = pytest.mark.asyncio(loop_scope="function")
GID, RID = 5000, 7
U = 10 ** 17  # Actor ids must look like snowflakes


def role(rid=RID, name="Founder", managed=False, admin=True):
    return types.SimpleNamespace(id=rid, name=name, managed=managed, permissions=types.SimpleNamespace(administrator=admin))


class Mem:
    def __init__(self, roles=(), bot=False): self.roles, self.bot = [types.SimpleNamespace(id=r) for r in roles], bot


class Guild:
    def __init__(self, roles, members): self.id, self.roles, self.members = GID, roles, members

    async def fetch_member(self, i):
        if self.members.get(i) is None:
            raise discord.NotFound(types.SimpleNamespace(status=404, reason=""), "x")
        return self.members[i]


def pol(guild, name="Founder", log=None):
    return DiscordRoleApproverPolicy(lambda: guild, lambda: 1, log or FakeLog(), name)


# ---- T1 / T2 / T3
async def test_founder_role_id_validation():
    for roles, ok in (([role()], True), ([], False), ([role(), role(9)], False), ([role(managed=True)], False),
                      ([role(rid=GID)], False), ([role(admin=False)], False)):
        log = FakeLog()
        assert pol(Guild(roles, {}), log=log).founder_role_id() == (RID if ok else None)
        assert bool(log.events("owner.founder_role_unresolved")) is (not ok)
    log = FakeLog()
    assert pol(Guild([role()], {}), "  ", log).founder_role_id() is None and pol(Guild([role()], {}), "", log).founder_role_id() is None
    log = FakeLog()
    assert DiscordRoleApproverPolicy(lambda: None, lambda: 1, log, "Founder").founder_role_id() is None and not log.rows
    assert DiscordRoleApproverPolicy(lambda: Guild([role()], {}), lambda: 1, log).founder_role_id() is None  # 3-arg: founders off


async def test_is_founder():
    g = Guild([role()], {U + 1: Mem([RID]), U + 2: Mem([3]), U + 3: Mem([RID], bot=True)})
    log = FakeLog()
    p = pol(g, log=log)
    assert [await p.is_founder(Actor("discord", str(i))) for i in (U + 1, U + 2, U + 3, U + 4)] == [True, False, False, False]
    assert log.events("approval.policy_error") == [{"error": "NotFound"}]
    assert await p.is_founder(Actor("cli", "admin")) is False


async def test_is_owner():
    class P:
        calls = 0

        async def is_founder(self, a):
            self.calls += 1
            if a.user_id == str(U + 8):
                raise RuntimeError
            return a.user_id == str(U + 9)
    p, cfg = P(), types.SimpleNamespace(owner_discord_user_id=U + 5)
    assert await is_owner(cfg, p, Actor("discord", str(U + 5))) and p.calls == 0
    assert await is_owner(cfg, p, Actor("discord", str(U + 9)))
    assert not await is_owner(cfg, p, Actor("discord", str(U + 8))) and not await is_owner(cfg, None, Actor("discord", str(U + 9)))
    assert not await is_owner(cfg, p, Actor("cli", "admin")) and not await is_owner(cfg, p, None)


# ---- /restart through the registered handler
class FP:
    surface = "discord"

    def __init__(self): self.founders = {str(HUMAN)}
    async def is_approver(self, a): return True
    async def is_founder(self, a): return a.user_id in self.founders


@pytest.fixture
def r(w, monkeypatch):  # noqa: F811
    w.exits, w.admin, w.down = [], [], []
    monkeypatch.setattr(K, "_hard_exit", lambda c: w.exits.append(c))
    w.app.ctx.approver_policy = FP()

    async def admin(t): w.admin.append(t)

    async def down(): w.down.append(1)
    w.app._admin_line, w.app.shutdown = admin, down
    w.cmd = next(c for c in w.bot.commands if getattr(c, "name", None) == "restart")
    assert w.cmd.default_member_permissions.administrator
    return w


async def go(r, uid=HUMAN, confirm="restart", **kw):
    i = inter(r, uid, **kw)
    await r.cmd.callback(types.SimpleNamespace(interaction=i), confirm)
    await asyncio.sleep(0)
    return i


async def rows(r):
    return await r.db.fetch("SELECT actor FROM audit_log WHERE scope='tool' AND ref='bot_restart'")


async def test_founder_restart(r):
    assert said(await go(r)) == K.RESTART_OK
    assert [x["actor"] for x in await rows(r)] == [f"discord:{HUMAN}"]
    assert len(r.admin) == 1 and r.admin[0].startswith(f"restart: by discord:{HUMAN} on ")
    assert r.app.exit_code == RESTART_EXIT == 75 and r.app.refusal is None and r.down == [1] and r.log.events("bot.restart")


@pytest.mark.parametrize("uid,confirm,msg,reason", [(STRANGER, "restart", K.RESTART_DENIED, "not_owner"),
                                                    (HUMAN, "nope", K.RESTART_UNCONFIRMED, "unconfirmed")])
async def test_refused_no_side_effects(r, uid, confirm, msg, reason):
    i = await go(r, uid, confirm)
    assert said(i) == msg and not await rows(r) and r.app.exit_code == 0 and not r.down and not r.app.restarting
    assert r.log.events("command.denied")[-1]["reason"] == reason


async def test_role_unresolvable_denied(r):
    r.app.ctx.approver_policy.founders.clear()
    assert said(await go(r)) == K.RESTART_DENIED and not await rows(r) and not r.down


async def test_origin_refused_without_member_fetch(r):
    r.app.ctx.approver_policy.founders.add(str(U + 1))
    assert not await rows(r) and not r.down
    i = await go(r, guild=1)
    assert not await rows(r) and not r.down and r.log.events("command.denied")[-1]["reason"] == "origin" and i.response.said


async def test_cooldown_and_agent_row_does_not_arm(r):
    ins = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor, at) "
           "VALUES ('tool','bot_restart','call','restart',NULL,NULL,?1,strftime('%Y-%m-%dT%H:%M:%fZ','now',?2))")
    await r.db.execute(ins, "agent:x", "-10 seconds")  # G1T081-02: an agent row never blocks
    assert said(await go(r)) == K.RESTART_OK
    r.app.restarting, r.app._closing = False, False
    assert said(await go(r)) == K.RESTART_COOLDOWN and not r.app.restarting and len(await rows(r)) == 2
    await r.db.execute("UPDATE audit_log SET at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-301 seconds') WHERE actor GLOB 'discord:*'")
    assert said(await go(r)) == K.RESTART_OK


async def test_in_progress_closing_and_db_failure(r):
    r.app.restarting = True
    assert said(await go(r)) == K.RESTART_IN_PROGRESS and not await rows(r)
    r.app.restarting, r.app._closing = False, True  # G1T081-03: a closing app refuses and keeps its exit code
    assert said(await go(r)) == K.RESTART_IN_PROGRESS and not await rows(r) and r.app.exit_code == 0
    r.app._closing = False

    async def boom(*a): raise RuntimeError("db")
    r.app.ctx.db = types.SimpleNamespace(fetchrow=boom)
    assert said(await go(r)) == K.RESTART_UNAVAILABLE and not r.app.restarting and not r.down


async def test_admin_line_failure_still_shuts_down(r):
    async def bad(t): raise RuntimeError("x")
    r.app._admin_line = bad
    with pytest.raises(RuntimeError):
        await go(r)
    await asyncio.sleep(0)
    assert r.down == [1] and r.app.exit_code == 75 and len(await rows(r)) == 1


async def test_hung_shutdown_hard_exits(r, monkeypatch):
    monkeypatch.setattr(K, "RESTART_DEADLINE_S", 0.05)

    async def hang(): await asyncio.Event().wait()
    r.app.shutdown = hang
    await go(r)
    await asyncio.sleep(0.3)
    assert r.exits == [75]
    r.app._restart_task.cancel()


# ---- T12 / G1T081-05: exit code survives the shutdown
async def test_amain_returns_75_and_refusal_cannot_override(tmp_path, monkeypatch):
    from core.__main__ import amain
    from core.cli.fakes import fake_providers
    from tests.discord_fakes import ALLOWED, ADMIN, APPROVAL, TASKS, Bot, Channel, Guild as FG, Member
    from tests.conftest import make_db_path
    from tests.test_discord_layer import APPROVER_ROLE, CAT, fake_env
    import core.__main__ as M
    monkeypatch.delenv("EMP_CLI_DEV", raising=False)
    env = fake_env(tmp_path, DATABASE_PATH=make_db_path(tmp_path), LOG_DIR=str(tmp_path / "logs"), APPROVER_ROLE_ID=str(APPROVER_ROLE))
    g = FG(channels=[Channel(ALLOWED), Channel(TASKS, CAT), Channel(ADMIN, CAT), Channel(APPROVAL, CAT), Channel(CAT)], members=[Member(1)])
    holder = {}

    class FBot(Bot):
        async def start(self, token):
            app = holder["app"]
            app.restarting, app.exit_code, app._closing = True, RESTART_EXIT, True  # what /restart leaves behind
            await app._persona_failed("praw", "approver_role_invalid")  # intake refusal during the restart shutdown

    real = M.setup_discord
    monkeypatch.setattr(M, "setup_discord", lambda *a: holder.setdefault("app", real(*a)))
    rc = await amain(env, bot_factory=lambda c, intake: FBot(900, 11, g), install_signals=False, providers=fake_providers())
    assert rc == 75 and holder["app"].refusal is None


# ---- Gate 2 fixes (docs/security/2026-12-03-gate2-founder-owner-and-restart.md)
async def test_g2t081_02_restart_refused_while_loop_paused(r):
    r.app.ctx.loopguard = types.SimpleNamespace(global_rule="spend")
    i = await go(r)
    assert said(i) == K.RESTART_PAUSED and not await rows(r) and not r.down and not r.app.restarting
    assert r.log.events("command.denied")[-1]["reason"] == "loop_paused"


async def test_g2t081_03_deadline_kills_worker_groups_then_exits(r, monkeypatch):
    killed = []
    monkeypatch.setattr(K.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    r.app.ctx.jobs = types.SimpleNamespace(_procs={"j1": types.SimpleNamespace(pid=4242)})
    K._deadline(r.app)
    assert killed == [(4242, K.signal.SIGKILL)] and r.exits == [75]


async def test_g2t081_01_fail_logs_always_and_keeps_committed_75(r):
    r.app.restarting, r.app.exit_code = True, 0  # restart flag set, cooldown row not yet written
    r.app._fail("approver_role_invalid")
    assert r.app.exit_code == 2 and r.app.refusal == "approver_role_invalid"
    r.app.exit_code, r.app.refusal = RESTART_EXIT, None  # committed restart
    r.app._fail("approver_role_invalid")
    assert r.app.exit_code == 75 and r.app.refusal is None and len(r.log.events("startup.refused")) == 2
