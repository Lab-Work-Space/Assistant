"""screen_capture (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md 5; Gate 1 G065-01/02/03/09/10/11).
Owner only. `run` files an HQ card; nothing is captured until the OWNER approves (decide gate in approvals/service.py). `on_decision`
then claims the card once, captures with the fixed /usr/sbin/screencapture (unsandboxed: Seatbelt blocks WindowServer and TCC),
posts the PNG to the origin channel and optionally describes it (Gemini only, no Anthropic fallback). Pixels are never logged."""
import asyncio
import os
import signal
import struct
import sys
import time
import unicodedata

from core.agents.untrusted import wrap_untrusted
from core.approvals.service import is_owner
from core.functions.logs.masking import mask_secrets
from core.interfaces import Actor, AgentRequest, ProviderError, TargetError, ToolResult
from core.provider.registry import parse_model
from core.tools_builtin import imgconv, run as trun, vision
from core.tools_builtin.service import ToolErr

BIN = "/usr/sbin/screencapture"
MAX_RAW, MAX_POST, CAPTURE_S = 64 << 20, 8 << 20, 15
GEMINI_MAX = 14 << 20  # inline cap (base64 grows 4/3)
BLANK_RATIO = 50  # assumed (P-SC2): len(png) * 50 < w * h is a blank frame
NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"

SPEC = {
    "name": "screen_capture",
    "description": "Owner only: request a screenshot of the bot's Mac screen. Files an HQ approval card; nothing is captured until the owner "
                   "approves, then the image is posted here. Optional display (1 = main), describe (vision text, is paid), reason.",
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {
        "display": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1}, "describe": {"type": "boolean"},
        "question": {"type": "string", "maxLength": 500}, "reason": {"type": "string", "maxLength": 200}}},
    "class": "write",
    "timeout_s": 15,
    "setting": "tools.screen.enabled",
    "needs_human_trigger": True,
    "sandbox": False,
}

CLAIM = ("UPDATE approvals SET payload=json_set(payload,'$.screen.state','claimed') WHERE id=?1 AND kind='screen_capture' AND status='approved' "
         "AND json_extract(payload,'$.screen.state') IS NULL AND decided_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-2 minutes') "
         "AND created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 minutes') RETURNING *")
SET_STATE = "UPDATE approvals SET payload=json_set(payload,'$.screen.state',?2) WHERE id=?1 AND json_extract(payload,'$.screen.state')=?3"
PENDING = ("SELECT 1 FROM approvals WHERE kind='screen_capture' AND status='pending' AND expires_at > " + NOW +
           " AND created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 minutes') LIMIT 1")
AUDIT = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
         "VALUES ('tool','screen_capture',?1,?2,NULL,?3,?4)")


def _log(app, level="INFO", **f):
    try:
        app.log.write_log("tools", "tools.screen", level, **f)
    except Exception:  # logging never breaks a call
        pass


# ---- request (tool run)
async def run(args: dict, env) -> ToolResult:
    t, app, svc = env.tctx, env.app, env.svc
    if sys.platform != "darwin":
        raise ToolErr("screen_unsupported_os")
    owner, pol, a = getattr(app.config, "owner_discord_user_id", None), getattr(app, "approver_policy", None), t.human_actor
    if owner is None and (not hasattr(pol, "founder_role_id") or pol.founder_role_id() is None):
        raise ToolErr("owner_not_configured")
    if not (t.trigger == "human_message" and t.origin == "discord" and a is not None and a.user_id == str(t.human_user_id)
            and await is_owner(app.config, pol, a)):
        raise ToolErr("owner_only")
    if t.tainted:  # G065-01: other people's text in context could talk the owner into approving
        raise ToolErr("screen_tainted")
    p, cid = t.agent, t.thread_id or t.channel_id
    try:
        if t.guild_id is None:
            raise TargetError("target_not_allowed")
        app.sinks.for_channel(cid, p)  # allowlist check only; opens nothing
    except Exception:
        raise ToolErr("screen_bad_origin") from None
    if await app.db.fetchval(PENDING):
        raise ToolErr("screen_pending")
    reason, q = str(args.get("reason") or ""), mask_secrets(str(args.get("question") or ""))
    if any(unicodedata.category(c) in ("Cf", "Cc") for c in reason) or mask_secrets(reason) != reason:
        raise ToolErr("reason_unreviewable")
    d, desc = args.get("display", 1), args.get("describe") is True
    summary = (f"Captures display {d} of the bot's Mac at the moment the OWNER approves, then posts it in <#{cid}>. "
               "Anything on screen is posted (no masking)."
               + (" The image is also sent to Google Gemini for a text description." if desc else "")
               + (f"\nReason: {reason}" if reason else ""))
    try:
        aid = await app.approvals.request(
            kind="screen_capture", title=f"{p.name}: screen capture"[:256], summary=summary, access=[], requested_by=p.id,
            origin=t.origin, human_user_id=t.human_user_id, origin_channel_id=t.channel_id, origin_thread_id=t.thread_id,
            thread_record_id=t.thread_record_id,
            payload={"screen": {"display": d, "describe": desc, "question": q, "persona": p.id}})
    except ValueError as e:
        raise ToolErr("approval_rate_limited" if str(e) == "rate_limited" else "approval_unavailable") from None
    except Exception:
        raise ToolErr("approval_unavailable") from None
    code = await app.db.fetchval("SELECT code FROM approvals WHERE id=?1", aid)
    await svc.audit(t, "screen_capture", "request", "approval", code)
    _log(app, action="request", display=d, describe=desc, code=code)
    return ToolResult(ok=True, content=f"Approval requested: {code}. Nothing is captured until the owner approves.", data={"code": code})


# ---- handler
def _exec(*a, **k):  # seam for tests: the real run never happens in the suite
    return asyncio.create_subprocess_exec(*a, **k)


async def _grab(display: int, out: str, rd) -> bool:
    p = await _exec(BIN, "-x", "-t", "png", "-D", str(display), out,
                    env={"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8"},
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=True)
    try:
        await asyncio.wait_for(p.wait(), CAPTURE_S)
    except asyncio.TimeoutError:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await p.wait()
        return False
    return p.returncode == 0


async def on_decision(svc, row) -> None:
    app, t0 = svc.ctx, time.monotonic()
    if row["status"] != "approved":
        _log(app, action="decision", state=row["status"], code=row["code"])
        return
    aid, code, f = str(row["id"]), row["code"], {"w": 0, "h": 0, "bytes": 0}
    claimed = await app.db.fetchrow(CLAIM, aid)
    persona = app.personas.get(row["requested_by"]) if getattr(app, "personas", None) else None
    cid = row["origin_thread_id"] or row["origin_channel_id"]
    sink = None
    try:
        sink = app.sinks.for_channel(cid, persona)
    except Exception:
        pass

    if claimed is None:  # not approved in time, or already handled: single-use
        if await _stale(app, aid):
            _log(app, "WARNING", action="capture", state="stale", code=code)
            if sink is not None:
                await _note(sink, code, "Screen capture request expired, ask again.")
        return
    dby = claimed["decided_by"] or ""  # fresh re-check at capture time: a role lost in the claim window refuses
    own = dby.startswith("discord:") and await is_owner(app.config, getattr(app, "approver_policy", None), Actor("discord", dby[8:]))
    scr = (claimed["payload"] or {}).get("screen") or {}
    bad = (None if await app.settings.tool_enabled("tools.screen.enabled") else "disabled") \
        or (None if sys.platform == "darwin" else "os") \
        or (None if own else "decider") \
        or (None if persona is not None and not app.settings.is_disabled(persona.id) else "persona") \
        or (None if scr.get("display") in (1, 2, 3, 4) and sink is not None else "target")
    if bad:
        return await _done(app, aid, code, f"refused:{bad}", t0, f, sink, "Screen capture refused.")
    with svc.rundir() as rd:
        out = os.path.join(rd.dl, "screen.png")
        try:
            ok = await _grab(scr["display"], out, rd)
        except Exception:
            ok = False
        png = trun.read_dl(rd, "screen.png", MAX_RAW) if ok else None
    if png is None:
        return await _done(app, aid, code, "failed:permission_denied", t0, f, sink, "Screen capture failed (permission or no display).")
    if imgconv.sniff(png) != "image/png" or len(png) < 24:
        return await _done(app, aid, code, "failed:capture", t0, f, sink, "Screen capture failed.")
    w, h = struct.unpack(">II", png[16:24])
    f.update(w=w, h=h, bytes=len(png), display=scr["display"])
    if len(png) > imgconv.MAX_IN:
        return await _done(app, aid, code, "failed:too_large", t0, f, sink, "Screen capture too large.")
    if len(png) * BLANK_RATIO < w * h:
        return await _done(app, aid, code, "failed:blank", t0, f, sink, "Screen capture was blank (check the Screen Recording permission).")
    mime = "image/png"
    if len(png) > MAX_POST:
        try:
            png, mime = await imgconv.normalise(png, getattr(app, "log", None))
        except ToolErr:
            return await _done(app, aid, code, "failed:capture", t0, f, sink, "Screen capture failed.")
    try:
        await sink.send_file(f"screen-{code}.{'png' if mime == 'image/png' else 'jpg'}", png,
                             content=f"Screen capture approved by the owner ({code}).")
    except Exception:
        return await _done(app, aid, code, "failed:target", t0, f, None, None)
    await app.db.execute(AUDIT, "call", "approval", code, dby)
    await _done(app, aid, code, "done", t0, f, None, None)
    if scr.get("describe") is True:
        await _describe(app, claimed, persona, png, mime, scr, sink)


async def _stale(app, aid) -> bool:
    return await app.db.fetchrow(
        "UPDATE approvals SET payload=json_set(payload,'$.screen.state','stale') WHERE id=?1 AND kind='screen_capture' AND status='approved' "
        "AND json_extract(payload,'$.screen.state') IS NULL RETURNING id", aid) is not None


async def _note(sink, code, text) -> None:
    try:
        await sink.fail(f"{text} ({code})")
    except Exception:
        pass


async def _done(app, aid, code, state, t0, f, sink, note) -> None:
    await app.db.execute(SET_STATE, aid, state, "claimed")
    _log(app, "INFO" if state == "done" else "WARNING", action="capture", state=state, code=code,
         ms=int((time.monotonic() - t0) * 1000), **f)
    if note and sink is not None:
        await _note(sink, code, note)


async def _describe(app, row, persona, img, mime, scr, sink) -> None:
    """Gemini only (G065-03): one egress, no Anthropic fallback. Any failure is logged; the image is already posted."""
    code = row["code"]
    try:
        if not app.config.gemini_paid_tier_confirmed:
            raise ProviderError("unavailable")
        prov, mid = parse_model(app.config.default_cheap_model)
        g = app.providers.get("google")
        if prov != "google" or g is None or not hasattr(g, "describe_image") or len(img) > GEMINI_MAX:
            raise ProviderError("unavailable")
        text, usage = await g.describe_image(model=mid, image=img, mime=mime, prompt=vision.PROMPT + str(scr.get("question") or "")[:500],
                                             timeout_s=40.0)
        await app.budget.record(persona.id, prov, mid, usage, "vision", ref=f"screen:{code}")
        if not text.strip():
            raise ProviderError("blocked")
    except Exception as e:
        _log(app, "WARNING", action="describe", state="describe_unavailable", code=code, error=type(e).__name__)
        return
    await _wake(app, row, persona, sink, f"The owner's screen capture {code} was described.\n" + wrap_untrusted(text[:8000], "screen_text"))


async def _wake(app, row, persona, sink, text) -> None:
    if app.engine is None:
        return
    await app.engine.run(AgentRequest(
        agent_id=persona.id, trigger="approval_decided", guild_id=app.config.discord_guild_id,
        channel_id=row["origin_channel_id"], thread_id=row["origin_thread_id"], human_user_id=None, text=text,
        origin=row["origin"], sink=sink, start_tainted=True))
