"""Embed builders (spec 5.5, 10.13.7) and the Discord ApprovalPresenter. Every string is masked and clamped."""
import json
import os
import time
import types

import discord

from core.discord.buttons import build_view, make_custom_id
from core.functions.logs.masking import mask_secrets

# Actor() rejects user_id "system" for cli; cancel() and show_decision only read .ref/.kind/.user_id, and 0006 allows "cli:*"
_SYSTEM = types.SimpleNamespace(kind="cli", user_id="system", ref="cli:system")
PENDING, APPROVED, REJECTED, EXPIRED = 0xFFB300, 0x43A047, 0xE53935, 0x9E9E9E


def rev_action(base: str, rev: int) -> str:
    """The button action for an artifact card: base + the grant rev as 3 letters (the custom_id regex allows a-z only)."""
    return base + "".join(chr(97 + rev // 26 ** i % 26) for i in (2, 1, 0))


def split_action(action: str) -> tuple[str, int | None]:
    """Inverse of rev_action. ('approve', None) for an ordinary card button."""
    for b in ("approve", "reject"):
        if action == b:
            return b, None
        if len(action) == len(b) + 3 and action.startswith(b) and action[len(b):].isalpha():
            return b, sum((ord(c) - 97) * 26 ** i for i, c in enumerate(reversed(action[len(b):])))
    return action, None


def _art(a: dict) -> dict:
    p = a.get("payload") or {}
    p = json.loads(p) if isinstance(p, str) else p
    return p.get("artifact") or {}


def _m(s, n: int) -> str:
    return mask_secrets(str(s))[:n]


def build_embed(title: str, description: str = "", fields: list[tuple[str, str]] = (), color: int = 0x808080):
    e = discord.Embed(title=_m(title, 256), description=_m(description, 4000), colour=color)
    for n, v in fields:
        e.add_field(name=_m(n, 256), value=_m(v, 1024) or "-", inline=True)
    return e


def mask_embed(e: discord.Embed) -> discord.Embed:
    """Defence in depth for embeds built elsewhere: mask text fields in place."""
    e.title, e.description = _m(e.title, 256) if e.title else e.title, _m(e.description, 4000) if e.description else e.description
    fields = [(f.name, f.value, f.inline) for f in e.fields]
    e.clear_fields()
    for n, v, i in fields:
        e.add_field(name=_m(n, 256), value=_m(v, 1024) or "-", inline=i)
    return e


def status_embed(persona, title: str, fields: list[tuple[str, str]] = ()):
    return build_embed(f"{persona.name}: {title}", "", fields, persona.color)


def pull_invite_embed(persona, reason: str, guild_id: int, channel_id: int):
    e = build_embed(f"{persona.name} invites you", "", [("Reason", reason)], persona.color)
    return e, build_view([("Join", None, f"https://discord.com/channels/{guild_id}/{channel_id}")])


_ROUTE = {"kind_dangerous": "Dangerous or irreversible kind", "access_requested": "Access requested",
          "value_over_threshold": "Value at or over the HQ threshold", "cross_dept": "Involves other departments",
          "no_dept": "No department head applies", "no_head": "Department has no AI head",
          "requester_is_head": "Requester is the department head", "ai_disabled": "AI review is off",
          "classifier_major": "Rated major by the classifier", "classifier_unavailable": "Classifier unavailable",
          "dept_routine": "Routine department work", "head_escalated": "Escalated by the department head",
          "head_no_decision": "Head made no decision", "head_guard_failed": "Head decision failed a server check",
          "legacy": "Existing request"}
_COLORS = {"pending": PENDING, "approved": APPROVED, "rejected": REJECTED, "expired": EXPIRED, "cancelled": EXPIRED,
           "escalated": EXPIRED}


def _esc(s) -> str:
    return discord.utils.escape_mentions(discord.utils.escape_markdown(mask_secrets(str(s))))


def _art_parts(a: dict, access=None):
    """(description, access field chunks, fits). Worker-supplied text is escaped; fits is False when anything would be cut."""
    if access is None:
        access = a.get("access") or []
        access = json.loads(access) if isinstance(access, str) else access
    lines = ["- " + _esc(x) for x in access] or ["-"]
    chunks, cur = [], ""
    for ln in lines:
        if len(ln) > 1000:
            return _esc(a.get("summary", "")), [], False
        if cur and len(cur) + 1 + len(ln) > 1000:
            chunks, cur = chunks + [cur], ln
        else:
            cur = f"{cur}\n{ln}" if cur else ln
    chunks.append(cur)
    desc = _esc(a.get("summary", ""))
    return desc, chunks, len(desc) <= 4000 and len(chunks) <= 8


def art_card_ok(a: dict) -> bool:
    """True when the whole card (hash, hosts, secrets, classes, dependencies) fits in one embed with nothing cut."""
    e = approval_embed(a)
    return _art_parts(a)[2] and len(e) <= 6000 and len(e.fields) <= 25


def approval_embed(a: dict, status: str = "pending", by: str = ""):
    access = a.get("access") or []
    if isinstance(access, str):
        access = json.loads(access)
    art = a["kind"] == "artifact_enable"
    origin = a.get("origin_thread_id") or a.get("origin_channel_id")
    v = a.get("value_thb")
    lvl = a.get("level") or "hq"
    dept = a.get("dept") or "HQ"
    f = [("Code", a.get("code") or "-"), ("Level", f"Department ({dept})" if lvl == "dept" else "HQ"), ("Department", dept),
         ("Requested by", a["requested_by"]),
         ("Triggered by", f"<@{a['human_user_id']}>" if a.get("human_user_id") else "agent-initiated"),
         ("Assignee", a.get("assignee") or "-"), ("Priority", a.get("priority") or "-"), ("Due", a.get("due") or "-"),
         ("Value (THB)", f"{v:,} THB" if v is not None else "-"), ("Kind", a["kind"]),
         ("Access", "\n".join(f"- {x}" for x in access) or "-"), ("Reason", a.get("reason") or "-"),
         ("Routing", _ROUTE.get(a.get("route_reason"), "-")),
         ("Origin", f"<#{origin}>" if origin else "-"),
         ("Status", status if not by else f"{status} by {by}")]
    dby, note = a.get("decided_by") or "", a.get("decision_reason")
    if dby.startswith("agent:") and note:
        f.append(("Decision note", f"AI decision by {dby[6:]}: {note} \u2014 approvers may override"))
    elif note:
        f.append(("Decision note", f"Head note: {note}"))
    if a["kind"] == "generic":
        f.append(("Note", "generic approval: informational, grants no permission"))
    if art:  # G050-08: access lines are shown whole, in as many fields as needed; nothing is cut
        desc, chunks, _ = _art_parts(a, access)
        f = [x for x in f if x[0] != "Access"] + [(f"Access {i + 1}/{len(chunks)}", c) for i, c in enumerate(chunks)]
        return build_embed(_esc(f"Approval needed: {a.get('code') or ''} {a['title']}"), desc, f,
                           _COLORS.get(status.split(" ")[0], PENDING))
    return build_embed(f"Approval needed: {a.get('code') or ''} {a['title']}".replace(":  ", ": "), a.get("summary", ""), f,
                       _COLORS.get(status.split(" ")[0], PENDING))


class DiscordApprovalPresenter:
    """Posts the approval embed with buttons: HQ items to APPROVAL_CHANNEL_ID, department items to the department's
    channel setting (fallback HQ). 013B registers the 'appr' click handler."""

    def __init__(self, app):
        self.app = app

    async def _channel(self, a):
        app = self.app
        hq = app.intake.get_channel(app.cfg.approval_channel_id)
        settings = getattr(app.ctx, "settings", None)
        if a.get("level") != "dept" or settings is None:
            return hq
        v = await settings.approval_channel(a.get("dept") or "")
        if v == "hq":
            return hq
        ch = app.intake.get_channel(int(v)) if v.isdigit() else None
        if ch is None or not app.gate.channel_ok(ch):
            app.log.write_log("approvals", "approval.channel_fallback", "WARNING", code=a.get("code"),
                              reason="unresolved" if ch is None else "not_allowed")
            return hq
        return ch

    @staticmethod
    def _view(a):
        aid, rev = str(a["id"]), (_art(a).get("grant_rev") if a["kind"] == "artifact_enable" else None)
        act = (lambda b: b) if rev is None else (lambda b: rev_action(b, int(rev)))
        return build_view([("Approve", make_custom_id("appr", act("approve"), aid), None, discord.ButtonStyle.success),
                           ("Reject", make_custom_id("appr", act("reject"), aid), None, discord.ButtonStyle.danger)])

    async def show_request(self, a):
        ch = await self._channel(a)
        if ch is None or not self.app.gate.channel_ok(ch):
            return None, None
        none = discord.AllowedMentions.none()
        if a["kind"] != "artifact_enable":
            m = await ch.send(embed=approval_embed(a), view=self._view(a), allowed_mentions=none)
            return ch.id, m.id
        # G050-08: no buttons until the review file is attached; a failure cancels the card
        m = await ch.send(embed=approval_embed(a), allowed_mentions=none)
        try:
            if not art_card_ok(a):
                raise ValueError("card_too_large")
            path = self._review_path(_art(a).get("review_path"))
            await ch.send(content=f"Review file for {a.get('code')} (SHA-256 {str(_art(a).get('content_sha256', ''))[:16]})",
                          file=discord.File(path, filename=f"{a.get('code')}-review.md"), reference=m, allowed_mentions=none)
        except Exception as e:  # noqa: BLE001 - any failure leaves the card not approvable
            self.app.log.write_log("approvals", "approval.attach_failed", "ERROR", code=a.get("code"), error=type(e).__name__)
            cancel = await self.app.ctx.approvals.cancel(a["code"], _SYSTEM, "attach_failed")
            if cancel is not None:
                await m.edit(embed=approval_embed({**a, "status": "cancelled"}, "cancelled"), view=None)
            sweep = getattr(getattr(self.app.ctx, "artifacts", None), "sweep", None)
            if sweep is not None:  # marks the version expired (attach_failed) now rather than at the daily sweep
                try:
                    await sweep()
                except Exception:  # noqa: BLE001
                    pass
            return ch.id, m.id
        await m.edit(view=self._view(a))
        return ch.id, m.id

    def _review_path(self, raw) -> str:
        root = os.path.realpath(os.path.join(os.path.dirname(str(self.app.cfg.database_path)), "artifacts", "build")) + os.sep
        p = os.path.realpath(raw or "")
        if not p.startswith(root) or not os.path.isfile(p) or os.path.getsize(p) > 8 << 20:
            raise ValueError("review_path_invalid")
        return p

    async def refresh(self, a):
        """Re-render the card after a narrowing: new embed and buttons carrying the new rev."""
        if not a.get("channel_id") or not a.get("message_id"):
            return
        ch = self.app.intake.get_channel(a["channel_id"])
        if ch is None:
            return
        ok = art_card_ok(a)
        try:
            await ch.get_partial_message(a["message_id"]).edit(embed=approval_embed(a), view=self._view(a) if ok else None)
        except discord.HTTPException:
            pass

    async def show_moved(self, old_channel_id, old_message_id, a):
        """The old department card after an escalation: no buttons (and `_bound` rejects its old clicks)."""
        ch = self.app.intake.get_channel(old_channel_id)
        if ch is None:
            return
        try:
            await ch.get_partial_message(old_message_id).edit(embed=approval_embed(a, "escalated to HQ"), view=None)
        except discord.HTTPException:
            pass

    async def show_decision(self, a, actor):
        if not a.get("channel_id") or not a.get("message_id"):
            return
        ch = self.app.intake.get_channel(a["channel_id"])
        if ch is None:
            return
        status = a["status"]
        by = f"<@{actor.user_id}> <t:{int(time.time())}:f>" if actor and actor.kind == "discord" else (
            actor.ref if actor else a.get("decided_by") or "")
        view = None
        if (a.get("decided_by") or "").startswith("agent:") and status in ("approved", "rejected"):
            aid = str(a["id"])  # OQ-6: approvers may override an AI decision until expiry, so the buttons stay
            view = build_view([("Approve", make_custom_id("appr", "approve", aid), None, discord.ButtonStyle.success),
                               ("Reject", make_custom_id("appr", "reject", aid), None, discord.ButtonStyle.danger)])
        try:
            m = ch.get_partial_message(a["message_id"])
            await m.edit(embed=approval_embed(a, status, by), view=view)
        except discord.HTTPException:
            pass
