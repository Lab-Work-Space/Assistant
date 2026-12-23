"""TASK-089 T89-30..32: /gap commands and the growth.self_grow.enabled switch against a real GapService and the fake Discord world."""
import pytest
import types
from unittest import mock

import discord

from core.interfaces import Actor

from core.discord import commands as K, gap_commands as GC
from core.growth.gaps import GapService
from tests.discord_fakes import ALLOWED, OTHER
from tests.test_discord_commands import APPROVER, HUMAN, STRANGER, inter, said, w  # noqa: F401
from tests.test_growth_commands import ok

FOUNDER = APPROVER  # the approver user is also the Founder in these tests
DEPT = {ALLOWED: "HR"}


async def setup(w, gaps=True):
    ctx = w.app.ctx
    ctx.gaps = GapService(ctx) if gaps else None
    w.pol.is_founder = lambda a: _t(a.user_id == str(FOUNDER))
    ctx.settings.dept_for_channel = lambda cid: _t(DEPT.get(cid))
    return ctx


async def _t(v):
    return v


async def mkgap(db, need="Convert PDF", ch=ALLOWED, group=None, founder=0, thread=None, source="agent", kind="tool", uid=HUMAN):
    sig = "x" if source != "agent" else None
    return await db.fetchval(
        "INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, thread_id, requester_id, is_founder, run_trigger, tainted, signal_key) "
        "VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,0,?11) RETURNING id", group, kind if source == "agent" else "bug", source, need,
        "praw" if source == "agent" else None, ch if source == "agent" else None, thread, uid if source == "agent" else None, founder,
        "human_message" if source == "agent" else "signal", sig and "sig:" + need.replace(" ", "_"))


async def mkgroup(db, slug="pdf-csv", status="open", kind="tool"):
    if status in ("building", "shipped", "live"):
        return await db.fetchval("INSERT INTO gap_groups (slug, kind, status, code) VALUES (?1,?2,?3,'CT-HQ-0001') RETURNING id", slug, kind, status)
    return await db.fetchval("INSERT INTO gap_groups (slug, kind, status) VALUES (?1,?2,?3) RETURNING id", slug, kind, status)


# ---- #04 settings switch (G1T089-07)
@pytest.mark.parametrize("key", ["growth.self_grow.enabled", "code.self_enabled", "tools.self.enabled"])
async def test_setting_on_founder_only(w, key):
    await setup(w)
    st = w.app.ctx.settings
    i = ok(w)  # approver in the settings channel
    w.pol.is_founder = lambda a: _t(False)
    await K.setting_set(w.app, i, key, "on")
    assert said(i) == K.GROW_ON_DENIED.replace("growth.self_grow.enabled", key) and await st.get(key) == "off"
    assert [f["reason"] for m, f in w.log.rows if m == "settings.denied"] == ["not_owner"]
    i = ok(w)
    await K.setting_set(w.app, i, key, "off")  # off stays open to approvers
    assert said(i) == f"{key}: off -> off"
    w.pol.is_founder = lambda a: _t(a.user_id == str(FOUNDER))
    i = ok(w)
    await K.setting_set(w.app, i, key, " ON ")
    assert said(i) == f"{key}: off -> on" and await st.get(key) == "on"


# ---- #43 /gap list
async def test_list_unavailable_and_authority(w):
    await setup(w, gaps=False)
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i)
    assert said(i) == GC.G15
    await setup(w)
    i = inter(w, STRANGER)
    await GC.gap_list(w.app, i)
    assert said(i) == GC.G9 and not any("ghp" in str(r) for r in w.log.rows)
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i)
    assert said(i) == GC.G16


async def test_list_founder_all_groups_filter_no_ids(w):
    await setup(w)
    db = w.app.ctx.db
    g1, g2 = await mkgroup(db), await mkgroup(db, "old-one", "live")
    await mkgap(db, "Convert PDF to CSV", group=g1)
    await mkgap(db, "Second PDF need", group=g1, uid=HUMAN + 5, founder=1)
    await mkgap(db, "Live need", group=g2)
    await mkgap(db, "Loose need")
    await mkgap(db, "Signal one", source="tool_fail")
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i)
    t = said(i)
    assert f"GG-{g1} tool open reports=2 people=2 attempts=0 PR=- need: Second PDF need" in t and "GAP-4 tool agent tainted=no need: Loose need" in t
    assert "GAP-5 bug tool_fail" in t and "Live need" not in t and str(HUMAN) not in t and i.response.said[0][1] is True
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i, "live")
    assert said(i).startswith(f"GG-{g2} tool live") and "Loose" not in said(i)
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i, "all")
    assert f"GG-{g2}" in said(i) and f"GG-{g1}" in said(i)


async def test_list_cap_20_lines_2000_chars(w):
    await setup(w)
    for n in range(30):
        await mkgap(w.app.ctx.db, "n" * 190 + str(n))
    i = inter(w, FOUNDER)
    await GC.gap_list(w.app, i)
    assert 10 < len(said(i).splitlines()) <= 20 and len(said(i)) <= 2000 and "GAP-30 " in said(i) and said(i).splitlines()[-1].count("n") > 70


# ---- #62 approver scope (C-17)
async def test_list_approver_scope(w):
    await setup(w)
    db = w.app.ctx.db
    w.g._ch[555] = mock.Mock(spec=discord.DMChannel)
    g = await mkgroup(db)
    await mkgap(db, "Visible hr need", group=g)
    await mkgap(db, "Founder need", group=g, founder=1)
    await mkgap(db, "Dm need", ch=555, group=g)
    await mkgap(db, "Deleted channel need", ch=999, group=g)
    await mkgap(db, "Other dept need", ch=OTHER, group=g)
    await mkgap(db, "Signal need", source="tool_fail", group=g)
    await mkgap(db, "Thread need", ch=w.ch["thread"].id, thread=w.ch["thread"].id)  # the DEV thread of the allowed HR channel
    DEPT[w.ch["kid"].id] = "FIN"
    w.pol.is_founder = lambda a: _t(False)
    i = inter(w, APPROVER, ch=w.ch["allowed"])
    await GC.gap_list(w.app, i)
    t = said(i)
    assert "Visible hr need" in t and "reports=1" in t
    assert "Thread need" in t  # a DEV thread of an allowed dept channel is shown (#62)
    for hidden in ("Founder", "Dm need", "Deleted", "Other dept", "Signal"):
        assert hidden not in t, hidden
    i = inter(w, APPROVER, ch=w.ch["thread"])  # a thread uses its parent's department
    await GC.gap_list(w.app, i)
    assert "Visible hr need" in said(i)
    DEPT.pop(w.ch["kid"].id)
    i = inter(w, APPROVER, ch=w.ch["kid"])  # no department mapped
    await GC.gap_list(w.app, i)
    assert said(i) == GC.G10


async def test_list_deleted_channel_hidden_and_thread_parent_unknown(w, monkeypatch):  # RF-23
    await setup(w)
    db = w.app.ctx.db
    await mkgap(db, "Gone", ch=999)
    await mkgap(db, "Via thread", ch=w.ch["outside"].id, thread=w.ch["thread"].id)
    w.pol.is_founder = lambda a: _t(False)
    i = inter(w, APPROVER, ch=w.ch["allowed"])
    await GC.gap_list(w.app, i)
    assert "Gone" not in said(i) and "Via thread" in said(i)  # the thread's parent is the HR channel
    i = inter(w, APPROVER, ch=w.ch["thread"])
    w.ch["thread"].parent_id = None  # the parent lookup fails; the fake allowlist would refuse such a thread first
    monkeypatch.setattr(GC, "_start", lambda *a: _t(Actor("discord", str(APPROVER))))
    await GC.gap_list(w.app, i)
    assert said(i) == GC.G10


# ---- T89-31 #44 #55 /gap build
import hashlib  # noqa: E402

from core.code.service import GrowStart  # noqa: E402
from core.interfaces import ToolResult  # noqa: E402


class Code:
    def __init__(self, r=None):
        self.calls, self.r = [], r or ToolResult(ok=True, content="x", data={"code": "CT-HQ-0007"})

    async def start_grow(self, gctx, args, gs):
        self.calls.append((gctx, args, gs))
        return self.r


def binter(w, uid=FOUNDER):
    i = inter(w, uid)
    i.files = []

    async def send(text, ephemeral=False, file=None):
        i.files.append(file)
        i.response.said.append((text, ephemeral))
    i.response.send_message = send

    async def defer(ephemeral=False):
        i.deferred = ephemeral
    i.response.defer, i.deferred = defer, None
    return i


async def bsetup(w, **kw):
    await setup(w)
    c = w.app.ctx.code = Code(**kw)
    w.app.ctx.personas = types.SimpleNamespace(get=lambda pid: types.SimpleNamespace(id=pid, dept="engineering"))
    return c


def read(i):
    f = i.files[-1]
    f.fp.seek(0)
    return f.fp.read()


async def test_build_two_steps_card_has_no_goal(w):
    c = await bsetup(w)
    db = w.app.ctx.db
    g = await mkgroup(db)
    await mkgap(db, "Convert PDF `to` CSV", group=g)
    i = binter(w)
    await GC.gap_build(w.app, i, f"gg-{g}")
    b = read(i)
    h = hashlib.sha256(b).hexdigest()[:6]
    assert i.files[-1].filename == "goal.txt" and f"confirm code {h}" in said(i) and "Convert PDF" not in said(i) and c.calls == []
    assert b"Convert PDF 'to' CSV" in b and b"`" not in b and "(tool: self_" in said(i)  # backticks replaced; tool group names its tool
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}", h)
    (gctx, args, gs), = c.calls
    assert i.deferred is True  # start_grow can take longer than Discord's 3 s reply window
    assert said(i) == GC.G5.format(code="CT-HQ-0007", gid=f"GG-{g}") and args == {"target": "self", "goal": gs.goal} and gs.goal.encode() == b
    assert (gctx.trigger, gctx.origin, gctx.human_user_id, gctx.channel_id, gctx.thread_id, gctx.human_actor.user_id) == \
        ("human_message", "discord", FOUNDER, ALLOWED, None, str(FOUNDER)) and gctx.agent.id == "praw"


async def test_build_confirm_mismatch_malformed_g7(w):  # RF-24
    c = await bsetup(w)
    db = w.app.ctx.db
    g = await mkgroup(db)
    await mkgap(db, "Need one", group=g)
    for bad in ("0000000", "ABCDEF", "", "zzzzzz", "abc"):
        i = binter(w)
        await GC.gap_build(w.app, i, f"GG-{g}", bad)
        assert said(i).startswith(GC.G7) and "confirm code" in said(i) and i.files[-1] is not None
    assert c.calls == []


async def test_build_gap_wrap_access_and_denials(w):
    c = await bsetup(w)
    db = w.app.ctx.db
    n = await mkgap(db, "Loose bug", kind="bug")
    i = binter(w)
    await GC.gap_build(w.app, i, f"GAP-{n}")
    assert await db.fetchval("SELECT count(*) FROM gap_groups WHERE slug=?1", f"gap-{n}") == 1 and "(tool:" not in said(i)
    a = await mkgap(db, "Needs a key", kind="access")
    for ref, want in ((f"GAP-{a}", GC.G14), ("GAP-999", GC.G11), ("nonsense", GC.G11)):
        i = binter(w)
        await GC.gap_build(w.app, i, ref)
        assert said(i) == want
    g = await mkgroup(db, "busy-one", "building")
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}")
    assert said(i) == GC.G6.format(token="group_busy")
    i = binter(w, STRANGER)  # not a Founder (and not an approver)
    await GC.gap_build(w.app, i, f"GG-{g}")
    assert said(i) == GC.G9 and c.calls == []
    w.app.ctx.gaps = None
    i = binter(w)
    await GC.gap_build(w.app, i, "GG-1")
    assert said(i) == GC.G15


async def test_build_start_refused_token(w):
    c = await bsetup(w, r=ToolResult(ok=False, error="code_refused:not_founder"))
    db = w.app.ctx.db
    g = await mkgroup(db)
    await mkgap(db, "Need one", group=g)
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}")
    h = hashlib.sha256(read(i)).hexdigest()[:6]
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}", h)
    assert said(i) == GC.G6.format(token="code_refused:not_founder") and len(c.calls) == 1


async def test_build_attachment_survives_masking_and_lists_every_shown_gap(w):  # #55
    c = await bsetup(w)
    db = w.app.ctx.db
    g = await mkgroup(db)
    ids = [await mkgap(db, f"Need number {k} sk-ant-api03-{'x' * 40}") for k in range(3)]
    await db.execute("UPDATE gaps SET group_id=?1", g)
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}")
    b = read(i)
    h = hashlib.sha256(b).hexdigest()[:6]
    i = binter(w)
    await GC.gap_build(w.app, i, f"GG-{g}", h)
    (_, args, gs), = c.calls
    assert args["goal"].encode() == b and hashlib.sha256(b).hexdigest()[:6] == h and set(gs.gap_ids) == set(ids)
    assert all(f"Need number {k}".encode() in b for k in range(3)) and b"xxxxxxxx" not in b


# ---- T89-32 #51 /gap ungroup, #45 /gap dismiss
async def two(db, status="open", slug="pdf-csv"):
    g = await mkgroup(db, slug, status)
    return g, await mkgap(db, "First need", group=g), await mkgap(db, "Second need", group=g)


async def test_ungroup_moves_gap_to_new_group_and_audits(w):
    await setup(w)
    db = w.app.ctx.db
    g, a, b = await two(db, "open")
    await db.execute("UPDATE gap_groups SET status='failed' WHERE id=?1", g)
    i = inter(w, FOUNDER)
    await GC.gap_ungroup(w.app, i, f" gap-{b} ")
    new = await db.fetchval("SELECT group_id FROM gaps WHERE id=?1", b)
    assert new != g and said(i) == GC.G19.format(n=b, gid=f"GG-{g}", new=f"GG-{new}")
    assert await db.fetchval("SELECT status FROM gap_groups WHERE id=?1", g) == "open" and await db.fetchval("SELECT slug FROM gap_groups WHERE id=?1", new) == f"gap-{b}"
    assert await db.fetchrow("SELECT action, ref, old_value, new_value, actor FROM audit_log WHERE action='move'") == \
        {"action": "move", "ref": f"GG-{g}", "old_value": f"GAP-{b}", "new_value": f"GG-{new}", "actor": f"discord:{FOUNDER}"}
    i = inter(w, FOUNDER)
    await GC.gap_ungroup(w.app, i, f"GAP-{b}")  # now the only gap in its group
    assert said(i) == GC.G18.format(n=b)


async def test_ungroup_refusals_and_parked_stays(w):
    await setup(w)
    db = w.app.ctx.db
    g, a, b = await two(db, "parked")
    i = inter(w, FOUNDER)
    await GC.gap_ungroup(w.app, i, f"GAP-{a}")
    assert await db.fetchval("SELECT status FROM gap_groups WHERE id=?1", g) == "parked" and said(i).startswith("GAP-") and "moved out" in said(i)
    loose = await mkgap(db, "Loose")
    sig = await mkgap(db, "Sig", source="tool_fail")
    g2, c, d = await two(db, "building", "second-one")
    g3, e, f = await two(db, "live", "third-one")
    for ref, want in ((f"GAP-{loose}", GC.G18.format(n=loose)), (f"GAP-{sig}", GC.G18.format(n=sig)), (f"GAP-{c}", GC.G12.format(gid=f"GG-{g2}")),
                      (f"GAP-{e}", GC.G13.format(gid=f"GG-{g3}", status="live")), ("GAP-999", GC.G11), ("GAP-0", GC.G11), ("GG-3", GC.G11),
                      ("GAP-" + "9" * 25, GC.G11), ("", GC.G11)):
        i = inter(w, FOUNDER)
        await GC.gap_ungroup(w.app, i, ref)
        assert said(i) == want, ref
    i = inter(w, STRANGER)
    await GC.gap_ungroup(w.app, i, f"GAP-{d}")
    assert said(i) == GC.G9 and await db.fetchval("SELECT group_id FROM gaps WHERE id=?1", d) == g2


async def test_ungroup_slug_conflict_g12(w):
    await setup(w)
    db = w.app.ctx.db
    g, a, b = await two(db)
    await mkgroup(db, f"gap-{b}")
    i = inter(w, FOUNDER)
    await GC.gap_ungroup(w.app, i, f"GAP-{b}")
    assert said(i) == GC.G12.format(gid=f"GG-{g}") and await db.fetchval("SELECT group_id FROM gaps WHERE id=?1", b) == g


async def test_dismiss_states_masking_audit_and_ids_cleared(w):
    await setup(w)
    db = w.app.ctx.db
    g, a, b = await two(db)
    i = inter(w, FOUNDER)
    await GC.gap_dismiss(w.app, i, f"gg-{g}", "dup of ghp_" + "a" * 36)
    assert said(i) == GC.G8.format(gid=f"GG-{g}")
    r = await db.fetchrow("SELECT status, note FROM gap_groups WHERE id=?1", g)
    assert r["status"] == "dismissed" and "ghp_" not in r["note"] and await db.fetchval("SELECT count(*) FROM gaps WHERE requester_id IS NOT NULL") == 0
    assert await db.fetchval("SELECT actor FROM audit_log WHERE action='cancel'") == f"discord:{FOUNDER}"
    i = inter(w, FOUNDER)
    await GC.gap_dismiss(w.app, i, f"GG-{g}")
    assert said(i) == GC.G13.format(gid=f"GG-{g}", status="dismissed")
    gb = await mkgroup(db, "busy-one", "shipped")
    gp = await mkgroup(db, "parked-one", "parked")
    for ref, want in ((f"GG-{gb}", GC.G12.format(gid=f"GG-{gb}")), (f"GG-{gp}", GC.G8.format(gid=f"GG-{gp}")), ("GG-999", GC.G11),
                      ("GG-0", GC.G11), ("gap-5", GC.G11), ("GG-", GC.G11), ("9" * 25, GC.G11)):
        i = inter(w, FOUNDER)
        await GC.gap_dismiss(w.app, i, ref, "x" * 500)
        assert said(i) == want, ref
    i = inter(w, STRANGER)
    await GC.gap_dismiss(w.app, i, f"GG-{gp}")
    assert said(i) == GC.G9


async def test_dismiss_wraps_loose_gap_and_reason_option_max_length(w):
    await setup(w)
    db = w.app.ctx.db
    n = await mkgap(db, "Loose")
    i = inter(w, FOUNDER)
    await GC.gap_dismiss(w.app, i, f"GAP-{n}")
    gid = await db.fetchval("SELECT group_id FROM gaps WHERE id=?1", n)
    assert said(i) == GC.G8.format(gid=f"GG-{gid}") and await db.fetchval("SELECT status FROM gap_groups WHERE id=?1", gid) == "dismissed"
    got = []
    w.app.intake.add_application_command = got.append
    GC.register_gap_commands(w.app)
    (grp,) = got
    opts = {c.name: {o.name: o for o in c.options} for c in grp.subcommands}
    assert set(opts) == {"list", "build", "ungroup", "dismiss"} and opts["dismiss"]["reason"].max_length == 200


async def test_dismiss_race_group_busy(w):  # RF-25
    await setup(w)
    db = w.app.ctx.db
    g, a, b = await two(db)
    real = w.app.ctx.gaps.dismiss

    async def racing(ref, reason, actor_id):
        await db.execute("UPDATE gap_groups SET status='building', code='CT-HQ-0001' WHERE id=?1", g)  # between the read and the write
        return await real(ref, reason, actor_id)
    w.app.ctx.gaps.dismiss = racing
    i = inter(w, FOUNDER)
    await GC.gap_dismiss(w.app, i, f"GG-{g}")
    assert said(i) == GC.G12.format(gid=f"GG-{g}") and await db.fetchval("SELECT status FROM gap_groups WHERE id=?1", g) == "building"


async def test_spend_ceiling_change_is_founder_only(w):  # G2T090-08: any value, set and reset
    await setup(w)
    st, key = w.app.ctx.settings, "spend.daily_ceiling_cents"
    w.pol.is_founder = lambda a: _t(False)
    for call in (lambda i: K.setting_set(w.app, i, key, "0"), lambda i: K.setting_set(w.app, i, key, "9000"), lambda i: K.setting_reset(w.app, i, key)):
        i = ok(w)
        await call(i)
        assert said(i) == K.OWNER_ONLY_DENIED.format(key=key)
    assert await st.get(key) == "3000"
    w.pol.is_founder = lambda a: _t(True)
    i = ok(w)
    await K.setting_set(w.app, i, key, "5000")
    assert await st.get(key) == "5000"
    i = ok(w)
    await K.setting_reset(w.app, i, key)
    assert await st.get(key) == "3000"
