import types
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
import pytest

from core.budget import loop as L
from core.budget.guard import Guard
from core.config import Config
from core.discord import notifier as N, strings
from core.interfaces import Usage
from tests.conftest import base_env
from tests.discord_fakes import ADMIN, ALLOWED, APPROVER_ROLE, Channel, FakeLog, G, HUMAN, persona

def today():
    return datetime.now(ZoneInfo("Asia/Bangkok")).date()


CMD = discord.InteractionType.application_command


class Policy:
    surface = "discord"

    async def is_approver(self, a):
        return a.kind == "discord" and a.user_id == str(HUMAN)


class Resp:
    def __init__(self):
        self.said = []

    async def send_message(self, text, ephemeral=False):
        self.said.append((text, ephemeral))

    def is_done(self):
        return bool(self.said)


def inter(uid=HUMAN, typ=CMD, guild=G):
    return types.SimpleNamespace(type=typ, user=types.SimpleNamespace(id=uid, display_name="x", bot=False),
                                 guild_id=guild, response=Resp())


def world(db, tmp_path, policy=None):
    cfg = Config.load({**base_env(tmp_path), "DISCORD_GUILD_ID": str(G), "ADMIN_NOTIFY_CHANNEL_ID": str(ADMIN)})
    admin, cmds = Channel(ADMIN), []
    scope = Channel(777)
    intake = types.SimpleNamespace(get_channel=lambda i: scope if i == 777 else None, add_application_command=cmds.append)
    log = FakeLog()
    ps = types.SimpleNamespace(get=lambda a: persona(a) if a == "praw" else None, all=lambda: [persona()])
    ctx = types.SimpleNamespace(config=cfg, log=log, db=db, personas=ps, approver_policy=policy or Policy(),
                                providers={})
    ctx.budget = Guard(ctx)
    ctx.loopguard = L.LoopGuard(ctx)
    ctx.settings = types.SimpleNamespace(_int=None)
    app = types.SimpleNamespace(ctx=ctx, cfg=cfg, log=log, intake=intake, system_channel=admin,
                                gate=types.SimpleNamespace(approver_role_id=APPROVER_ROLE))
    app.scope = scope
    N.register_budget(app)
    return app, admin, cmds


async def test_view_lists_spend_only(db, tmp_path):
    app, _, _ = world(db, tmp_path)
    await app.ctx.budget.record("praw", "google", "m", Usage(), "image", units=1)
    i = inter()  # approver-only since TASK-082 (G1T082-02)
    await N.budget_view(app, i)
    text, eph = i.response.said[0]
    assert eph and "praw: $0.07 today" in text and "_gate: $0.00 today" in text and "resets" in text
    assert "%" not in text and "/ $" not in text
    assert not hasattr(N, "budget_set")


async def test_budget_view_and_month_approver_only(db, tmp_path):
    app, _, cmds = world(db, tmp_path)
    await app.ctx.budget.record("praw", "google", "m", Usage(), "image", units=1)
    evil = "@everyone [x](https://e.x) " + "q" * 100
    await app.ctx.budget.record(evil, "google", "m", Usage(), "image", units=1)
    for fn in (N.budget_view, N.budget_month):
        bad = inter(uid=HUMAN + 1)
        await fn(app, bad)
        assert bad.response.said == [(N.NOT_APPROVER, True)]
        for i in (inter(typ=discord.InteractionType.component), inter(guild=7)):
            await fn(app, i)
            assert i.response.said[0][0] == strings.NOT_ALLOWED
    assert [r for r in app.log.rows if r[0] == "budget.command_refused"][0][1]["by"] == f"discord:{HUMAN + 1}"
    ok = inter()
    await N.budget_month(app, ok)
    text, eph = ok.response.said[0]
    assert eph and "Month to date" in text and "google $0.13" in text and "praw $0.07" in text
    assert "@everyone" not in text and "q" * 65 not in text and "\\[x](https://e.x)" in text
    assert sorted(c.name for c in next(c for c in cmds if c.name == "budget").subcommands) == ["month", "view"]


async def test_groups_registered_and_loop_notifier_attached(db, tmp_path):
    app, _, cmds = world(db, tmp_path)
    assert sorted(c.name for c in cmds) == ["budget", "loop"] and app.ctx.loopguard.notifier is not None
    assert [c.name for c in next(c for c in cmds if c.name == "budget").subcommands] == ["view", "month"]
    assert sorted(c.name for c in next(c for c in cmds if c.name == "loop").subcommands) == ["resume", "status"]


async def test_loop_status_and_resume_approver_only(db, tmp_path):
    app, admin, _ = world(db, tmp_path)
    lg = app.ctx.loopguard
    lg.global_rule = "spend"
    for fn in (N.loop_status, N.loop_resume):
        bad = inter(uid=HUMAN + 1)
        await fn(app, bad)
        assert bad.response.said[0][0] == N.NOT_APPROVER and "spend" not in bad.response.said[0][0]
    assert lg.global_rule == "spend"  # non-approver changed nothing
    ok = inter()
    await N.loop_status(app, ok)
    assert "Global pause: spend" in ok.response.said[0][0] and "Spend, last 10 min: $" in ok.response.said[0][0]
    ok = inter()
    await N.loop_resume(app, ok)
    assert ok.response.said[0][0].startswith("Resumed.") and lg.global_rule is None
    assert await db.fetchval("SELECT actor FROM audit_log WHERE scope='setting' AND ref='loop.resume'") == f"discord:{HUMAN}"


async def test_loop_commands_refused_on_bad_origin_or_cli_policy(db, tmp_path):
    app, _, _ = world(db, tmp_path)
    app.ctx.loopguard.global_rule = "spend"
    for i in (inter(typ=discord.InteractionType.component), inter(guild=7), inter(guild=None)):
        await N.loop_resume(app, i)
        assert i.response.said[0][0] == strings.NOT_ALLOWED
    cli = world(db, tmp_path, policy=types.SimpleNamespace(surface="cli", is_approver=Policy().is_approver))[0]
    cli.ctx.loopguard.global_rule = "spend"
    await N.loop_resume(cli, inter())
    assert cli.ctx.loopguard.global_rule == "spend" and app.ctx.loopguard.global_rule == "spend"


async def test_loop_policy_error_is_refusal(db, tmp_path):
    app, _, _ = world(db, tmp_path)

    async def boom(a):
        raise RuntimeError
    app.ctx.approver_policy.is_approver = boom
    app.ctx.loopguard.global_rule = "spend"
    i = inter()
    await N.loop_resume(app, i)
    assert i.response.said[0][0] == N.NOT_APPROVER and app.ctx.loopguard.global_rule == "spend"


async def test_notices_constant_text_and_mentions(db, tmp_path):
    app, admin, _ = world(db, tmp_path)
    notify = app.ctx.loopguard.notifier
    await notify(777, "repeat")
    sc, ad = app.scope.sent[0], admin.sent[0]
    assert sc.content == N.SCOPE_NOTICE.format(rule="repeat") and "Post a text message" in sc.content
    assert sc.mentions.roles is False and sc.mentions.users is False and sc.mentions.everyone is False  # AllowedMentions.none()
    assert ad.content == f"<@&{APPROVER_ROLE}> loop breaker: repeat in <#777>"
    am = ad.mentions
    assert [r.id for r in am.roles] == [APPROVER_ROLE] and am.users is False and am.everyone is False
    await notify(None, "spend")  # global: admin only
    assert len(app.scope.sent) == 1 and admin.sent[1].content.endswith("loop breaker: spend in process-wide")


async def test_unknown_rule_raises_and_posts_nothing(db, tmp_path):
    app, admin, _ = world(db, tmp_path)
    for rule in ("<@&1> evil", "nope", ""):
        with pytest.raises(RuntimeError, match="notify_unavailable"):
            await app.ctx.loopguard.notifier(777, rule)
    assert not admin.sent and not app.scope.sent


async def test_scope_notice_failure_still_notifies_admin(db, tmp_path):
    app, admin, _ = world(db, tmp_path)
    app.intake.get_channel = lambda i: None

    async def fetch(i):
        raise RuntimeError("gone")
    app.intake.fetch_channel = fetch
    with pytest.raises(RuntimeError, match="gone"):
        await app.ctx.loopguard.notifier(777, "human_gap")
    assert len(admin.sent) == 1


def test_scan_alert(tmp_path):
    cfg = Config.load({**base_env(tmp_path), "DISCORD_BOT_TOKEN_PRAW": "tok-praw-aaaaaaaaaaaaaaaa",
                      "DISCORD_APP_ID_PRAW": "555555555555555501", "DISCORD_BOT_TOKEN_SYSTEM": "tok-system-dddddddddddddddd",
                      "DISCORD_APP_ID_SYSTEM": "555555555555555502",
                      "CHANNEL_ALLOWLIST": str(ALLOWED)})
    got = []
    N.post_scan_alert(cfg, "employee-audit.service", "1", post=lambda *a: got.append(a))
    assert got == [("tok-system-dddddddddddddddd", 3, "weekly scan failed: employee-audit.service (exit 1)")]
    for u, s in (("a b", "1"), ("u\nx", "1"), ("u", "1; rm"), ("u" * 80, "1")):
        with pytest.raises(ValueError):
            N.scan_text(u, s)
    with pytest.raises(RuntimeError, match="missing_system_token"):  # A7: never the intake token
        N.post_scan_alert(Config.load({**base_env(tmp_path), "DISCORD_BOT_TOKEN_PRAW": "tok-praw-aaaaaaaaaaaaaaaa",
                                       "DISCORD_APP_ID_PRAW": "555555555555555501", "CHANNEL_ALLOWLIST": str(ALLOWED)}),
                          "u", "1", post=lambda *a: None)


async def test_a7_notifier_unavailable_without_system(db, tmp_path):
    app, admin, _ = world(db, tmp_path)
    app.system_channel = None                      # D4: never a Praw fallback
    with pytest.raises(RuntimeError, match="notify_unavailable"):
        await app.ctx.loopguard.notifier(None, "spend")
    assert not admin.sent
