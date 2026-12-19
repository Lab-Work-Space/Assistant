"""TASK-033 T5 / AT-11: growth slash commands against fake services (spec §2 G)."""
import types

import pytest

from core.discord import commands as K, growth_commands as GC
from core.growth import GrowthError
from tests.discord_fakes import G, OTHER
from tests.test_discord_commands import APPROVER, HUMAN, STRANGER, Policy, inter, said, w  # noqa: F401


class Svc:
    """Records calls; `boom` makes every call raise GrowthError(boom)."""
    def __init__(self, boom=None):
        self.calls, self.boom = [], boom

    def __getattr__(self, name):
        async def f(*a, **k):
            self.calls.append((name, a, k))
            if self.boom:
                raise GrowthError(self.boom)
            return self.ret.get(name)
        return f

    ret = {"list": [{"code": "LSN-FIN-0001", "status": "pending", "card_status": "pending", "scope_kind": "dept", "scope_id": "FIN",
                     "category": "method", "body": "b" * 80}],
           "get": {"code": "LSN-FIN-0001", "status": "approved", "scope_kind": "dept", "scope_id": "FIN", "category": "method",
                   "proposed_by": "mali", "task_code": None, "created_at": "2026-01-01T00:00:00.000Z", "body": "Body text here."},
           "history": [{"version": 2, "created_at": "t", "reason": "lesson_approved", "lesson_ids": ["a"], "chars": 9, "active": True}],
           "rollback": (2, 1), "delete": {}, "hire": types.SimpleNamespace(name="Nok", dept="dev"), "fire": None,
           "move": ("dev", "hr"), "add_dept": "xx"}


def setup(w, svc=None):
    s = svc or Svc()
    w.app.ctx.growth = types.SimpleNamespace(lessons=s, overlays=s, staff=s)
    return s


def ok(w):
    return inter(w, APPROVER, ch=w.ch["other"]) if "other" in w.ch else inter(w, APPROVER, ch=w.app.intake.get_channel(OTHER))


CMDS = [("lesson_list", lambda a, i: GC.lesson_list(a, i)), ("lesson_show", lambda a, i: GC.lesson_show(a, i, "LSN-FIN-0001")),
        ("lesson_delete", lambda a, i: GC.lesson_delete(a, i, "LSN-FIN-0001")), ("overlay_history", lambda a, i: GC.overlay_history(a, i, "tek")),
        ("overlay_rollback", lambda a, i: GC.overlay_rollback(a, i, "FIN", 1)),
        ("hire", lambda a, i: GC.hire(a, i, "nok", "Nok", "nk", "r", "dev", "m")), ("fire", lambda a, i: GC.fire(a, i, "nok")),
        ("move", lambda a, i: GC.move(a, i, "nok", "hr")), ("dept_add", lambda a, i: GC.dept_add(a, i, "XX", "Xx"))]


async def test_at11_wrong_channel_and_non_approver_no_service_call(w):
    s = setup(w)
    for name, run in CMDS:
        i = inter(w, APPROVER)  # allowed channel, not the settings channel
        await run(w.app, i)
        assert said(i) == K._SETTING_ERR["wrong_channel"], name
        i = ok(w)
        i.user.id = STRANGER
        await run(w.app, i)
        assert said(i) == K._SETTING_ERR["not_approver"], name
    assert s.calls == []


async def test_success_replies_and_arguments(w):
    s = setup(w)
    exp = {"lesson_list": "LSN-FIN-0001 | pending (pending) | dept:FIN | method | " + "b" * 60, "lesson_show": "Body text here.",
           "lesson_delete": "LSN-FIN-0001 deleted. / ลบแล้ว", "overlay_history": "v2 | t | lesson_approved | 1 | 9 | *active",
           "overlay_rollback": "FIN: v2 -> v1. / ย้อนเวอร์ชันแล้ว",
           "hire": "Hired nok (Nok) in DEV. Speaks via Praw until DISCORD_BOT_TOKEN_NOK is set. / จ้างแล้ว",
           "fire": "nok disabled. / ปิดใช้งานแล้ว", "move": "nok: dev -> hr. / ย้ายแล้ว", "dept_add": "Department XX added. / เพิ่มแผนกแล้ว"}
    for name, run in CMDS:
        i = ok(w)
        await run(w.app, i)
        assert exp[name] in said(i) and i.response.said[0][1] is True, (name, said(i))
    assert s.calls[1][1] == ("LSN-FIN-0001",) and s.calls[3][1] == ("persona", "tek", 15)
    assert [c[0] for c in s.calls] == ["list", "get", "delete", "history", "rollback", "hire", "fire", "move", "add_dept"]
    assert s.calls[2][1][1] == f"discord:{APPROVER}"


@pytest.mark.parametrize("code,line", [(c, l) for c, l in GC._ERR.items()])
async def test_error_map(w, code, line):
    s = setup(w, Svc(boom=code))
    i = ok(w)
    await GC.fire(w.app, i, "nok")
    assert said(i) == line
    assert ("command.denied", {"kind": "fire", "by": f"discord:{APPROVER}", "reason": code}) in w.log.rows


async def test_error_lines_exact():
    assert GC._ERR["id_reserved"] == GC._ERR["suffix_taken"] == "Id already used or reserved. / รหัสนี้ถูกใช้หรือสงวนไว้"
    assert GC._ERR["template_invalid"] == GC._UNAVAILABLE == "Growth is not available. / ระบบเติบโตยังไม่พร้อม"


async def test_growth_or_staff_none(w):
    for g in (None, types.SimpleNamespace(lessons=Svc(), overlays=Svc(), staff=None)):
        w.app.ctx.growth = g
        i = ok(w)
        await GC.fire(w.app, i, "nok")
        assert said(i) == GC._UNAVAILABLE


async def test_target_and_code_parsing(w):
    s = setup(w)
    assert GC._target("FIN") == ("dept", "FIN") and GC._target("tek") == ("persona", "tek") and GC._target("fired_x-1") == ("persona", "fired_x-1")
    assert all(GC._target(t) is None for t in ("ZZZ", "T", "1ab", "a", "Tek", "x" * 33, "a b", ""))
    i = ok(w)
    await GC.overlay_history(w.app, i, "ZZZ")
    assert said(i) == GC._ERR["invalid_target"]
    i = ok(w)
    await GC.lesson_list(w.app, i, "Bad!")
    assert said(i) == GC._ERR["invalid_target"]
    for bad in ("nonsense", "LSN-FIN-1", "x" * 40):
        i = ok(w)
        await GC.lesson_show(w.app, i, bad)
        assert said(i) == GC._ERR["not_found"]
    i = ok(w)
    await GC.overlay_rollback(w.app, i, "tek", 1000001)
    assert said(i) == GC._ERR["version_not_found"] and s.calls == []


async def test_register_and_r24(w):
    names = {c.name for c in w.app.intake.commands}
    assert {"lesson", "overlay", "dept", "hire", "fire", "move"} <= names
    w.app.disabled, w.app.bots = {"a"}, {"a": 1, "b": 2}
    f = w.app.ctx.settings.is_disabled
    assert f("a") and f("zzz") and not f("b")


# ---- TASK-087 /persona and the actor fix (G1T087-07) ---------------------------------------------------------------
import asyncio  # noqa: E402

import discord  # noqa: E402

from core.growth.personas import RuntimePersonaRegistry, SetResult, StaffService  # noqa: E402
from tests.test_growth_registry import PROMPTS, depts_snapshot, files  # noqa: E402,F401


class PSvc:
    """Fake StaffService for /persona: records (name, args); `boom` raises GrowthError(boom)."""
    def __init__(self, boom=None, notes=()):
        self.calls, self.boom, self.notes = [], boom, notes

    def _go(self, name, a):
        self.calls.append((name, a))
        if self.boom:
            raise GrowthError(self.boom)

    async def persona_view(self, pid, actor):
        self._go("view", (pid, actor))
        return {"id": pid, "dept": "account", "source": "file", "base": {"name": "มะลิ", "aliases": [], "model": "m1", "effort": "medium",
                "tools": ["respond"]}, "override": {"model": "m2", "aliases": ["a", "b"]}, "deny": ["web_search", "approval_decide"],
                "effective": {"name": "มะลิ", "aliases": [], "model": "m2", "effort": "medium", "tools": ["respond"]}, "grantable": ["image_generate", "respond"]}

    async def persona_set(self, pid, field, value, actor):
        self._go("set", (pid, field, value, actor))
        r = SetResult(("old", value))
        r.notes = self.notes
        return r

    async def persona_reset(self, pid, field, actor):
        self._go("reset", (pid, field, actor))
        return ["name", "model"]


def psetup(w, svc):
    w.app.ctx.growth = types.SimpleNamespace(lessons=None, overlays=None, staff=svc)
    return svc


def anyone(w):  # /persona is not restricted to the settings channel (spec 3.1): the plain allowed channel works
    return inter(w, STRANGER)


async def test_persona_view_reply_and_denial_log(w):
    s = psetup(w, PSvc())
    i = anyone(w)
    await GC.persona_view(w.app, i, "mali")
    t = said(i)
    assert i.response.said[0][1] is True and s.calls[0][1][0] == "mali" and s.calls[0][1][1].ref == f"discord:{STRANGER}"
    assert "mali · file · dept account" in t and "model: m2  [override; file: m1]" in t and "effort: medium  [file]" in t
    assert "aliases kept: a, b" in t and "blocked: web_search, approval_decide" in t and "go to HQ" in t and "grantable: image_generate, respond" in t
    assert t.endswith("มีผลตั้งแต่งานถัดไป")
    for cmd, run in (("persona_view", lambda i: GC.persona_view(w.app, i, "mali")), ("persona_set", lambda i: GC.persona_set(w.app, i, "mali", "effort", "low")),
                     ("persona_reset", lambda i: GC.persona_reset(w.app, i, "mali", "all"))):
        psetup(w, PSvc(boom="not_owner"))
        i = anyone(w)
        await run(i)
        assert said(i) == GC._ERR["not_owner"]
        assert ("command.denied", "WARNING", {"kind": cmd, "by": f"discord:{STRANGER}", "reason": "not_owner"}) in w.log.rows or \
            ("command.denied", {"kind": cmd, "by": f"discord:{STRANGER}", "reason": "not_owner"}) in w.log.rows


async def test_persona_set_replies_en_th_and_notes(w):
    s = psetup(w, PSvc(notes=("alias_kept", "paid", "cards_to_hq", "price:0.1/0.5")))
    i = anyone(w)
    await GC.persona_set(w.app, i, "mali", "model", "  anthropic/claude-haiku-5-5  ")
    t = said(i)
    assert t.startswith("mali model: old -> anthropic/claude-haiku-5-5. Applies from the next run. / มีผลตั้งแต่งานถัดไป")
    assert "Old name kept as alias." in t and "paid" in t and "$0.1 in / $0.5 out per 1M tokens" in t and "HQ" in t
    assert s.calls[0][1][:3] == ("mali", "model", "anthropic/claude-haiku-5-5")
    i = anyone(w)
    await GC.persona_set(w.app, i, "mali", "tools", "x" * 900)
    assert len(s.calls[1][1][2]) == 400
    s2 = psetup(w, PSvc())
    i = anyone(w)
    await GC.persona_reset(w.app, i, "mali", "all")
    assert said(i) == "mali: name, model back to the file value. / กลับเป็นค่าเดิมแล้ว" and s2.calls[0][1][:2] == ("mali", "all")


async def test_persona_error_and_unavailable(w):
    w.app.ctx.growth = None
    i = anyone(w)
    await GC.persona_set(w.app, i, "mali", "effort", "low")
    assert said(i) == GC._UNAVAILABLE
    for code in ("name_taken", "tool_not_persona", "no_change", "model_unpriced"):
        psetup(w, PSvc(boom=code))
        i = anyone(w)
        await GC.persona_set(w.app, i, "mali", "effort", "low")
        assert said(i) == GC._ERR[code]
    psetup(w, types.SimpleNamespace(persona_set=None))
    i = anyone(w)
    await GC.persona_set(w.app, i, "mali", "effort", "low")  # an unexpected error: unavailable reply, type only in the log
    assert said(i) == GC._UNAVAILABLE and any(r[0] == "command.failed" for r in w.log.rows)
    i = anyone(w)
    i.guild_id = 1  # wrong guild: refused before any service call
    s = psetup(w, PSvc())
    await GC.persona_set(w.app, i, "mali", "effort", "low")
    assert s.calls == []


async def nick(w, name, guild_edit, pid="mali"):
    psetup(w, PSvc())
    g = w.bot.get_guild(G)
    g.me.edit = guild_edit
    i = anyone(w)
    n0 = len(w.log.rows)
    await GC.persona_set(w.app, i, pid, "name", name)
    assert said(i).endswith("ชื่อในเซิร์ฟเวอร์จะเปลี่ยนถ้าบอทมีสิทธิ์")  # the reply never waits for the nickname
    for _ in range(100):  # bounded poll: the nickname task runs after the reply
        if any(r[0] == "persona.nick" for r in w.log.rows[n0:]):
            break
        await asyncio.sleep(0.01)
    return [r for r in w.log.rows[n0:] if r[0] == "persona.nick"]


async def test_nickname_outcomes_never_change_the_reply(w):
    got = []

    async def ok_edit(nick):
        got.append(nick)
    rows = await nick(w, "Somsak", ok_edit)
    assert got == ["Somsak"] and rows[-1][-1] == {"id": "mali", "ok": True}

    async def forbidden(nick):
        raise discord.Forbidden(types.SimpleNamespace(status=403, reason=""), "x")
    assert (await nick(w, "Somsak", forbidden))[-1][-1] == {"id": "mali", "ok": False, "reason": "forbidden"}

    async def http(nick):
        raise discord.HTTPException(types.SimpleNamespace(status=500, reason=""), "x")
    assert (await nick(w, "Somsak", http))[-1][-1] == {"id": "mali", "ok": False, "reason": "http"}
    assert (await nick(w, "N" * 33, ok_edit))[-1][-1] == {"id": "mali", "ok": False, "reason": "too_long"}
    w.app.bots.pop("mali")
    assert (await nick(w, "Somsak", ok_edit))[-1][-1] == {"id": "mali", "ok": False, "reason": "no_bot"}


# real StaffService behind the real handlers: a fake service hid the AttributeError on actor.ref
async def real(w):
    reg = await RuntimePersonaRegistry.load(w.db, files(), PROMPTS, "google/cheap", w.app.log)
    w.app.ctx.personas = reg
    w.app.ctx.config.default_agent_id = "praw"
    w.app.ctx.growth = types.SimpleNamespace(lessons=None, overlays=None, staff=StaffService(w.app.ctx))
    return reg


async def test_real_staff_hire_fire_move_dept_use_the_actor(w, depts_snapshot):
    reg = await real(w)
    i = ok(w)
    await GC.hire(w.app, i, "ben", "Ben Tan", "benny", "Helps with onboarding questions", "dev", "google/cheap")
    assert said(i).startswith("Hired ben (Ben Tan) in DEV"), said(i)
    i = ok(w)
    await GC.move(w.app, i, "ben", "hr")
    assert said(i) == "ben: dev -> hr. / ย้ายแล้ว", said(i)
    i = ok(w)
    await GC.fire(w.app, i, "ben", "bye")
    assert said(i) == "ben disabled. / ปิดใช้งานแล้ว" and reg.is_fired("ben")
    i = ok(w)
    await GC.dept_add(w.app, i, "XQZ", "Quartz")
    assert said(i) == "Department XQZ added. / เพิ่มแผนกแล้ว", said(i)
    got = [(r["ref"], r["action"], r["actor"]) for r in await w.db.fetch("SELECT ref, action, actor FROM audit_log WHERE scope IN ('persona','dept') ORDER BY id")]
    assert got == [("ben", "hire", f"discord:{APPROVER}"), ("ben", "move", f"discord:{APPROVER}"), ("ben", "fire", f"discord:{APPROVER}"),
                   ("XQZ", "add", f"discord:{APPROVER}")]


async def test_real_persona_set_through_the_handler(w, depts_snapshot):
    reg = await real(w)
    w.app.ctx.config.owner_discord_user_id = APPROVER
    w.app.ctx.providers = {"anthropic": object(), "google": object()}
    w.app.ctx.tools = types.SimpleNamespace(listed=lambda: frozenset(), grantable=lambda: frozenset(), is_override_only=lambda n: None)
    i = ok(w)
    await GC.persona_set(w.app, i, "mali", "effort", "low")
    assert said(i).startswith("mali effort: medium -> low."), said(i)
    (a,) = await w.db.fetch("SELECT * FROM audit_log WHERE scope='persona'")
    assert (a["actor"], a["action"], a["field"], a["new_value"]) == (f"discord:{APPROVER}", "set", "effort", "low")
    i = anyone(w)  # not the owner
    await GC.persona_set(w.app, i, "mali", "effort", "high")
    assert said(i) == GC._ERR["not_owner"] and reg.get("mali").effort == "low"
    i = ok(w)
    await GC.persona_view(w.app, i, "mali")
    assert "effort: low  [override; file: medium]" in said(i)
    i = ok(w)
    await GC.persona_reset(w.app, i, "mali", "effort")
    assert said(i) == "mali: effort back to the file value. / กลับเป็นค่าเดิมแล้ว" and reg.get("mali").effort == "medium"


async def test_reset_without_name_does_not_touch_the_nickname(w):
    class OnlyModel(PSvc):
        async def persona_reset(self, pid, field, actor):
            return ["model"]
    psetup(w, OnlyModel())
    w.bot.get_guild(G).me.edit = lambda nick: (_ for _ in ()).throw(AssertionError("nickname edited"))
    i = anyone(w)
    await GC.persona_reset(w.app, i, "mali", "all")
    await asyncio.sleep(0.05)
    assert said(i).startswith("mali: model back to") and not [r for r in w.log.rows if r[0] == "persona.nick"]
    assert GC._NOTE["alias_common"] != GC._NOTE["alias_dropped"] and "common" in GC._NOTE["alias_common"]


async def test_persona_group_registered(w):
    prs = next(c for c in w.app.intake.commands if c.name == "persona")
    assert {c.name for c in prs.subcommands} == {"view", "set", "reset"}
