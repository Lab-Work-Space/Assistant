"""TASK-089 T89-30..32: /gap commands and the growth.self_grow.enabled switch against a real GapService and the fake Discord world."""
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
async def test_setting_on_founder_only(w):
    await setup(w)
    st = w.app.ctx.settings
    i = ok(w)  # approver in the settings channel
    w.pol.is_founder = lambda a: _t(False)
    await K.setting_set(w.app, i, "growth.self_grow.enabled", "on")
    assert said(i) == K.GROW_ON_DENIED and await st.get("growth.self_grow.enabled") == "off"
    assert [f["reason"] for m, f in w.log.rows if m == "settings.denied"] == ["not_owner"]
    i = ok(w)
    await K.setting_set(w.app, i, "growth.self_grow.enabled", "off")  # off stays open to approvers
    assert said(i) == "growth.self_grow.enabled: off -> off"
    w.pol.is_founder = lambda a: _t(a.user_id == str(FOUNDER))
    i = ok(w)
    await K.setting_set(w.app, i, "growth.self_grow.enabled", " ON ")
    assert said(i) == "growth.self_grow.enabled: off -> on" and await st.get("growth.self_grow.enabled") == "on"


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
    await mkgap(db, "Thread need", ch=ALLOWED + 1, thread=w.ch["thread"].id)
    DEPT[w.ch["kid"].id] = "FIN"
    w.pol.is_founder = lambda a: _t(False)
    i = inter(w, APPROVER, ch=w.ch["allowed"])
    await GC.gap_list(w.app, i)
    t = said(i)
    assert "Visible hr need" in t and "reports=1" in t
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
