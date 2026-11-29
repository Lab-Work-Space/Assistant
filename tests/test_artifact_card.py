"""TASK-050 T6: artifact_enable approval card (G050-03 rev buttons, G050-08 full access lines and attachment gate)."""
import json
from pathlib import Path
import os
import types

import pytest

from core.discord.embeds import approval_embed, art_card_ok, rev_action, split_action
from core.interfaces import Actor
from tests.test_discord_commands import APPROVER, w  # noqa: F401

SHA = "ab" * 32


def payload(rev=0, review=None):
    return {"artifact": {"grant_rev": rev, "review_path": review, "content_sha256": SHA}}


def summary(extra=""):
    return f"Type: tool\nName: calc\nContent SHA-256: {SHA}\nHosts: api.example.com\nSecrets: ART_CALC_KEY\n{extra}"


def card(access, rev=0):
    return {"id": "11111111-1111-1111-1111-111111111111", "code": "APR-HQ-0001", "kind": "artifact_enable", "title": "Enable", "summary": summary(),
            "access": access, "requested_by": "praw", "payload": payload(rev)}


def wire(w, review_name="review.md", content="# review"):
    """Fake channel that accepts reference= and records edits; a review file under <db dir>/artifacts/build."""
    ch = w.ch["appr"]
    orig = ch.send

    async def send(content=None, embed=None, view=None, file=None, allowed_mentions=None, reference=None):
        if file is not None:
            file.close()  # discord.py closes the attachment after sending; the fake must too (no ResourceWarning)
        if getattr(ch, "fail_file", False) and file is not None:
            raise OSError("boom")
        m = await orig(content, embed, view, file, allowed_mentions)
        m.view = view

        async def edit(embed=None, view=None, **kw):
            m.embed = embed or m.embed
            m.view = view
        m.edit = edit
        return m
    ch.send = send
    ch.get_partial_message = lambda mid: next(m for m in ch.sent if m.id == mid)
    d = os.path.join(os.path.dirname(str(w.cfg.database_path)), "artifacts", "build")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, review_name)
    Path(p).write_text(content)
    return ch, p


async def request(w, review, access=("class:art_calc=read", "net:api.example.com", "secret:ART_CALC_KEY"), rev=0):
    got = []

    async def on(row): got.append(row)
    w.app.ctx.approvals.register_handler("artifact_enable", on)
    aid = await w.app.ctx.approvals.request(kind="artifact_enable", title="Enable tool calc v1", summary=summary(), access=list(access),
                                            requested_by="praw", origin="discord", human_user_id=None, origin_channel_id=5,
                                            origin_thread_id=None, payload=payload(rev, review), rate_exempt=True)
    w.got = got
    return aid


def test_rev_action_roundtrip_fits_custom_id():
    for b in ("approve", "reject"):
        for r in (0, 1, 25, 26, 17575):
            assert split_action(rev_action(b, r)) == (b, r) and len(rev_action(b, r)) <= 10
    assert split_action("approve") == ("approve", None) and split_action("approvexx") == ("approvexx", None)


def test_card_shows_every_access_line_uncut():
    access = [f"net:host{i}.example.com" for i in range(40)] + ["secret:ART_CALC_KEY", "class:art_calc=irreversible"]
    e = approval_embed(card(access))
    shown = "\n".join(f.value for f in e.fields if f.name.startswith("Access"))
    assert all(a in shown.replace("\\", "") for a in access) and SHA in e.description and art_card_ok(card(access))


def test_card_too_large_is_not_ok_and_markdown_is_escaped():
    assert not art_card_ok(card([f"net:{'a' * 60}{i}.example.com" for i in range(100)]))
    assert not art_card_ok(card(["x" * 1100]))
    e = approval_embed({**card(["allow:@everyone"]), "summary": "**bold** @everyone"})
    assert "@everyone" not in e.description.replace("@​everyone", "") and "\\*\\*bold" in e.description


async def test_approvable_only_after_attachment_with_rev_buttons(w):
    ch, p = wire(w)
    aid = await request(w, p, rev=3)
    card_msg = ch.sent[0]
    assert len(ch.sent) == 2 and ch.sent[1].file is not None and card_msg.view is not None
    ids = [c.custom_id for c in card_msg.view.children]
    assert [split_action(i.split(":")[2]) for i in ids] == [("approve", 3), ("reject", 3)] and all(i.endswith(aid) for i in ids)


async def test_attachment_failure_cancels_and_has_no_buttons(w):
    ch, p = wire(w)
    ch.fail_file = True
    aid = await request(w, p)
    assert ch.sent[0].view is None
    assert await w.db.fetchval("SELECT status FROM approvals WHERE id=?1", aid) == "cancelled"
    d = await w.app.ctx.approvals.decide(aid, "approve", Actor("discord", str(APPROVER)), 0)
    assert d.outcome != "approved" and w.got == []


@pytest.mark.parametrize("bad", ["/etc/passwd", "missing.md", None])
async def test_review_path_outside_or_missing_cancels(w, bad):
    ch, p = wire(w)
    aid = await request(w, os.path.join(os.path.dirname(p), bad) if bad == "missing.md" else bad)
    assert await w.db.fetchval("SELECT status FROM approvals WHERE id=?1", aid) == "cancelled" and ch.sent[0].view is None


async def test_oversize_card_cancelled_without_buttons(w):
    ch, p = wire(w)
    aid = await request(w, p, access=[f"net:{'a' * 60}{i}.example.com" for i in range(100)])
    assert await w.db.fetchval("SELECT status FROM approvals WHERE id=?1", aid) == "cancelled" and ch.sent[0].view is None and len(ch.sent) == 1


async def test_stale_rev_refused_then_current_rev_approves_and_refresh_rerenders(w):
    ch, p = wire(w)
    aid = await request(w, p, rev=0)
    ap = Actor("discord", str(APPROVER))
    await w.db.execute("UPDATE approvals SET payload=json_set(payload,'$.artifact.grant_rev',1) WHERE id=?1", aid)
    assert (await w.app.ctx.approvals.decide(aid, "approve", ap, 0)).outcome == "stale"
    assert (await w.app.ctx.approvals.decide(aid, "approve", ap, None)).outcome == "stale"
    assert await w.db.fetchval("SELECT status FROM approvals WHERE id=?1", aid) == "pending" and w.got == []
    row = dict(await w.db.fetchrow("SELECT * FROM approvals WHERE id=?1", aid))
    await w.app.ctx.approvals.presenter.refresh(row)
    assert [split_action(c.custom_id.split(":")[2])[1] for c in ch.sent[0].view.children] == [1, 1]
    assert (await w.app.ctx.approvals.decide(aid, "approve", ap, 1)).outcome == "approved"
