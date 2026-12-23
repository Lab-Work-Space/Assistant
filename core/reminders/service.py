"""Reminders and appointments (TASK-066 spec + Gate 1 G066-01..11): the `reminder` tool, the 30 s scheduler tick, task-due
notes and the morning digest. No model runs here. Logs carry codes, ids and tokens only, never reminder text or task titles."""
import asyncio
import json
import re
import secrets
import types
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import discord

from core.db.sqlite import utc_text
from core.discord.split import split_message
from core.functions.logs.masking import mask_secrets
from core.interfaces import TargetError, ToolResult, ToolSpec
from core.reminders.rules import (BACKOFF_S, CLAIM_BATCH, DOW, DOW_TH, LATE_MARK_S, LATE_MAX, LEASE_S, MAX_AHEAD, MAX_ATTEMPTS,
                                  MIN_AHEAD_S, RETAIN_CLOSED_DAYS, RETAIN_MARKS_DAYS, SEND_TIMEOUT_S, TICK_S, TZ, RuleError,
                                  defuse, next_after, normalize, parse_local, render)
from core.tools_builtin.net import _URL_RE, check_url

CODE_RE = re.compile(r"^RM-([0-9]{1,9})$")
_URL_ANY = re.compile(_URL_RE.pattern, re.I)  # G2T066-01: Discord links HTTPS:// too; the shared _URL_RE is case-sensitive
DIGEST_MAX = 25
ACTIVE_MAX_PER_OWNER = 20  # RT-B-07
_WD_TH = DOW_TH

DESCRIPTION = (
    "Set, list or cancel reminders for the human talking to you. A reminder only posts a message at its time; it never runs an agent. "
    "create: `at` is local Asia/Bangkok wall time 'YYYY-MM-DDTHH:MM' (no seconds, no offset) that you compute from 'Now:' in the Runtime block; "
    "`text` is what to remind (max 500 chars; if the reminder is early, include the event time, e.g. 'ประชุมลูกค้า 14:00'). "
    "Thai: พรุ่งนี้ = Now date +1 day, มะรืน = +2 days, เที่ยง = 12:00, บ่ายโมง = 13:00, บ่ายสอง = 14:00, บ่ายสามโมง = 15:00, "
    "ห้าโมงเย็น = 17:00, หนึ่งทุ่ม = 19:00, สองทุ่ม = 20:00, เที่ยงคืน = 00:00 of the next day, แปดโมงเช้า = 08:00; "
    "'ก่อน 30 นาที' / '30 minutes before' = subtract 30 minutes from the event time; 'อีก 2 ชั่วโมง' = Now + 2 hours. "
    "If the day or the hour is ambiguous, ask the human instead of guessing. "
    "repeat: none (default), daily (ทุกวัน), weekdays (วันธรรมดา, จันทร์-ศุกร์), weekly:<days> using mon,tue,wed,thu,fri,sat,sun "
    "(ทุกวันจันทร์ = weekly:mon; ทุกจันทร์และพฤหัส = weekly:mon,thu), monthly:<1-31> (ทุกวันที่ 5 = monthly:5; 31 means the last day of "
    "shorter months). For a repeat, `at` is the first time and may be today. "
    "mentions: up to 5 user ids copied only from <@id> tokens in the human's own message; the requester is always mentioned. "
    "deliver: here (this channel or thread, default) or dm. "
    "After create, tell the human the returned code, local date, weekday and time so they can check it. "
    "list: the human's active reminders. cancel: `code` (RM-…) of the human's own reminder. "
    "edit: `code` plus `at` and/or `text` of the human's own active reminder, same rules as create; repeat, mentions and deliver "
    "cannot change (cancel and create again). "
    "Limits: a run whose context holds other people's messages, attachments or link previews may make only one reminder and "
    "cannot use `mentions` (ask the human to repeat in a plain message); a link in `text` must be one the human wrote in their own "
    "message (a link that is private or local is refused).")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["action"],
          "properties": {"action": {"enum": ["create", "list", "cancel", "edit"]},
                         "at": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$"},
                         "text": {"type": "string", "minLength": 1, "maxLength": 500},
                         "repeat": {"type": "string", "maxLength": 40,
                                    "pattern": "^(none|daily|weekdays|weekly:[a-z,]{3,27}|monthly:[0-9]{1,2})$"},
                         "mentions": {"type": "array", "maxItems": 5, "uniqueItems": True,
                                      "items": {"type": "string", "pattern": "^[0-9]{17,20}$"}},
                         "deliver": {"enum": ["here", "dm"]},
                         "code": {"type": "string", "pattern": "^RM-[0-9]{1,9}$"}}}

CLAIM_SQL = """UPDATE reminders
   SET status = 'sending', claim_token = ?1, claimed_at = ?2, attempts = attempts + 1, updated_at = ?2
 WHERE id IN (SELECT id FROM reminders WHERE status = 'active' AND try_at <= ?2 ORDER BY try_at, id LIMIT ?3)
RETURNING id, owner_user_id, persona_id, target_kind, channel_id, text, mention_ids, local_time, recurrence, next_at, attempts;"""
CANCEL_SQL = ("UPDATE reminders SET status='cancelled', cancelled_by=?2, claim_token=NULL, claimed_at=NULL, updated_at=?3 "
              "WHERE id=?1 AND status IN ('active','sending')")
_FIN = "claim_token=NULL, claimed_at=NULL, updated_at=?{n}"


class _Permanent(Exception):
    pass


def code_of(i: int) -> str:
    return f"RM-{i:04d}"


def local_of(utc: datetime) -> datetime:
    return utc.astimezone(ZoneInfo(TZ))


def fmt_local(utc: datetime) -> str:
    d = local_of(utc)
    return f"{d:%Y-%m-%d} {DOW[d.weekday()].capitalize()} {d:%H:%M}"


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s)  # 'YYYY-MM-DDTHH:MM:SS.fffZ' (py 3.11+)


def clean_text(t: str) -> str:
    return "".join(c if c == "\n" or c.isprintable() else " " for c in t)


def error_token(e: BaseException) -> tuple[str, bool]:
    """-> (last_error token, permanent)."""
    if isinstance(e, _Permanent):
        return str(e), True
    if isinstance(e, discord.Forbidden):
        return "forbidden", True
    if isinstance(e, discord.NotFound):
        return "not_found", True
    if isinstance(e, TargetError):
        return ("target_not_allowed" if str(e) == "target_not_allowed" else "discord_not_found"), False  # G066-02b: retried
    if isinstance(e, discord.HTTPException):
        return f"http_{int(e.status)}"[:12], False
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "timeout", False
    return "error", False


class ReminderService:
    def __init__(self, ctx, clock=None):
        self.ctx, self.app, self.clock = ctx, None, clock or (lambda: datetime.now(timezone.utc))
        self._task, self._started = None, False
        self.spec = ToolSpec("reminder", DESCRIPTION, SCHEMA, self.handle, 20.0, needs_human_trigger=True, override_only=True)

    # -- plumbing ----------------------------------------------------------------------------------------
    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("reminders", event, level, **f)

    async def _setting(self, key: str) -> str:
        return await self.ctx.settings.get(key)

    async def enabled(self) -> bool:
        return await self._setting("reminders.enabled") == "on"

    async def initial(self, persona, text: str) -> list:
        try:
            if await self.enabled() and not self.ctx.personas.is_fired(persona.id):
                return [self.spec]
        except Exception as e:
            self._log("reminder.initial_failed", "ERROR", error=type(e).__name__)
        return []

    def persona_for(self, pid: str):
        p = self.ctx.personas.get(pid)
        if p is None or self.ctx.personas.is_fired(pid):
            p = self.ctx.personas.get(self.ctx.config.intake_persona)
        return p

    # -- tool --------------------------------------------------------------------------------------------
    async def handle(self, tctx, args: dict) -> ToolResult:
        def err(tok):
            return ToolResult(ok=False, error=tok)

        if not (tctx.trigger == "human_message" and tctx.origin == "discord" and tctx.human_user_id):
            return err("not_allowed_here")
        if not await self.enabled():
            return err("reminders_disabled")
        act = args.get("action")
        if act == "list":
            return await self._tool_list(tctx)
        if act == "cancel":
            return await self._tool_cancel(tctx, args)
        if act == "edit":
            return await self._tool_edit(tctx, args)
        return await self._create(tctx, args)

    async def _channel(self, cid: int):
        intake = self.app.intake
        return intake.get_channel(cid) or await intake.fetch_channel(cid)

    @staticmethod
    def _when(at: str, rule: str, now: datetime):
        """-> (first_utc, None) or (None, token); shared by create and edit."""
        try:
            t = parse_local(at)
            first = t if rule == "none" else next_after(rule, at[11:16], t, inclusive=True)
        except RuleError as e:
            return None, str(e)
        if first - now < timedelta(seconds=MIN_AHEAD_S):
            return None, "at_too_soon"
        if first - now > MAX_AHEAD:
            return None, "at_too_far"
        return first, None

    @staticmethod
    def _text(raw: str, tctx):
        """-> (text, None) or (None, token); shared by create and edit."""
        text = clean_text(raw)
        for m in _URL_ANY.findall(text):  # G066-01c: only links the human wrote, checked on the raw matches
            try:
                ok = check_url(m.rstrip(".,;:!?)]}'\""))[0] in tctx.urls
            except ValueError:
                ok = False
            if not ok:
                return None, "url_not_in_message"
        text = mask_secrets(text)[:500].strip()  # G066-07: bound after masking
        return (text, None) if text else (None, "text_empty")

    async def _create(self, tctx, a: dict) -> ToolResult:
        def err(tok):
            return ToolResult(ok=False, error=tok)

        cfg, owner = self.ctx.config, int(tctx.human_user_id)
        if tctx.tainted and (a.get("mentions") or tctx.tainted_creates >= 1):  # OQ-2 + G066-01b
            return err("tainted_run")
        if not a.get("at"):
            return err("missing:at")
        if not a.get("text"):
            return err("missing:text")
        if self.app is None:
            return err("discord_not_ready")
        now = self.clock()
        try:
            rule = normalize(a.get("repeat"))
        except RuleError as e:
            return err(str(e))
        first, bad = self._when(a["at"], rule, now)
        if bad:
            return err(bad)
        text, bad = self._text(a["text"], tctx)
        if bad:
            return err(bad)
        mentions = [int(x) for x in dict.fromkeys(a.get("mentions") or ()) if int(x) != owner]
        gate = self.app.gate
        if a.get("deliver") == "dm" or tctx.guild_id is None:
            kind, cid = "dm", None
            if not await gate.dm_ok(owner):
                return err("dm_not_allowed")
            if mentions:
                return err("mentions_in_dm")
        else:
            kind, cid = "channel", tctx.thread_id or tctx.channel_id
            try:
                ch = await self._channel(cid)
            except Exception:
                return err("target_not_allowed")
            ids = {ch.id, getattr(ch, "parent_id", None)}
            if self._barred(ch):
                return err("target_not_allowed")
        keep = []
        for u in mentions:
            if u not in tctx.mention_ids:
                return err("mention_not_in_message")
            m = await gate.member(u)
            if m is None:
                return err("mention_not_member")
            if not getattr(m, "bot", False):  # the persona's own <@bot> is in the text: dropped silently
                keep.append(u)
        if len(keep) > 5:
            return err("mention_not_in_message")
        rid = await self.ctx.db.fetchval(
            "INSERT INTO reminders (owner_user_id, persona_id, target_kind, channel_id, text, mention_ids, local_time, recurrence, next_at, try_at) "
            "SELECT ?1,?2,?3,?4,?5,?6,?7,?8,?9,?9 WHERE (SELECT COUNT(*) FROM reminders WHERE owner_user_id=?1 "
            f"AND status IN ('active','sending')) < {ACTIVE_MAX_PER_OWNER} RETURNING id",
            owner, tctx.agent.id, kind, cid, text, json.dumps(keep), a["at"][11:16], rule, utc_text(first))
        if rid is None:
            return err("too_many_active")
        if tctx.tainted:
            tctx.tainted_creates += 1
        code, d = code_of(rid), local_of(first)
        self._log("reminder.created", code=code, by=f"discord:{owner}", persona=tctx.agent.id, repeat=rule,
                  target=cid if cid else "dm", mentions=len(keep))
        wd, wth = DOW[d.weekday()].capitalize(), _WD_TH[d.weekday()]
        return ToolResult(ok=True, content=f"{code} set: {d:%Y-%m-%d} ({wd} / {wth}) {d:%H:%M} {TZ}, repeat {rule}, "
                                           f"{'dm' if kind == 'dm' else 'here'}",
                          data={"code": code, "local": f"{d:%Y-%m-%d %H:%M}", "weekday": wd, "weekday_th": wth,
                                "repeat": rule, "deliver": "dm" if kind == "dm" else "here"})

    async def list_rows(self, owner: int) -> list[dict]:
        return await self.ctx.db.fetch(
            "SELECT id, next_at, recurrence, target_kind, channel_id, text FROM reminders WHERE owner_user_id=?1 "
            "AND status IN ('active','sending') ORDER BY next_at LIMIT 50", owner)

    @staticmethod
    def line(r: dict, hide_dm_text: bool = False) -> str:
        head = f"{code_of(r['id'])} · {fmt_local(parse_utc(r['next_at']))} · {r['recurrence']} · {'dm' if r['target_kind'] == 'dm' else 'here'}"
        return head if hide_dm_text and r["target_kind"] == "dm" else f"{head} · {r['text'][:80]}"

    async def _tool_list(self, tctx) -> ToolResult:
        rows = await self.list_rows(int(tctx.human_user_id))
        out = "\n".join(self.line(r, hide_dm_text=tctx.guild_id is not None) for r in rows)  # G066-10
        return ToolResult(ok=True, content=mask_secrets(out) if out else "No active reminders.", data={"count": len(rows)})

    async def cancel_row(self, rid: int, by: str, owner: int | None) -> int:
        """owner=None skips the owner filter (approver path). Returns the rowcount."""
        sql, args = CANCEL_SQL, [rid, by, utc_text(self.clock())]
        if owner is not None:
            sql, args = sql + " AND owner_user_id=?4", args + [owner]
        return await self.ctx.db.execute(sql, *args)

    async def _tool_cancel(self, tctx, a: dict) -> ToolResult:
        m = CODE_RE.match((a.get("code") or "").strip().upper())
        if not m:
            return ToolResult(ok=False, error="missing:code")
        rid, owner = int(m.group(1)), int(tctx.human_user_id)
        n = await self.cancel_row(rid, f"discord:{owner}", owner)
        if n == 0:
            mine = await self.ctx.db.fetchval("SELECT 1 FROM reminders WHERE id=?1 AND owner_user_id=?2", rid, owner)
            return ToolResult(ok=False, error="already_closed" if mine else "not_found")
        self._log("reminder.cancelled", code=code_of(rid), by=f"discord:{owner}", reason="owner")
        return ToolResult(ok=True, content=f"{code_of(rid)} cancelled", data={"code": code_of(rid)})

    async def _tool_edit(self, tctx, a: dict) -> ToolResult:
        def err(tok):
            return ToolResult(ok=False, error=tok)

        if tctx.tainted:  # D2: every reminder edit is refused in a tainted run
            return err("tainted_run")
        m = CODE_RE.match((a.get("code") or "").strip().upper())
        if not m:
            return err("missing:code")
        if not (a.get("at") or a.get("text")):
            return err("missing:at_or_text")
        for f in ("repeat", "mentions", "deliver"):
            if f in a:
                return err(f"not_editable:{f}")
        rid, owner = int(m.group(1)), int(tctx.human_user_id)
        row = await self.ctx.db.fetchrow(
            "SELECT recurrence FROM reminders WHERE id=?1 AND owner_user_id=?2 AND status='active'", rid, owner)
        cols: dict = {}
        first = rule = None
        if row is not None:
            if a.get("at"):
                rule = row["recurrence"]
                first, bad = self._when(a["at"], rule, self.clock())
                if bad:
                    return err(bad)
                cols.update(local_time=a["at"][11:16], next_at=utc_text(first), try_at=utc_text(first), attempts=0, last_error=None)
            if a.get("text"):
                text, bad = self._text(a["text"], tctx)
                if bad:
                    return err(bad)
                cols["text"] = text
        sets = ", ".join(f"{k}=?{i + 3}" for i, k in enumerate(cols))
        done = await self.ctx.db.execute(
            f"UPDATE reminders SET {sets}, updated_at=?{len(cols) + 3} WHERE id=?1 AND owner_user_id=?2 AND status='active'",
            rid, owner, *cols.values(), utc_text(self.clock())) if row is not None else 0
        if done == 0:
            st = await self.ctx.db.fetchval("SELECT status FROM reminders WHERE id=?1 AND owner_user_id=?2", rid, owner)
            return err("not_found" if st is None else "reminder_sending" if st == "sending" else "already_closed")
        code = code_of(rid)
        self._log("reminder.edited", code=code, by=f"discord:{owner}", persona=tctx.agent.id,
                  fields="both" if a.get("at") and a.get("text") else "at" if a.get("at") else "text")
        if first is None:
            return ToolResult(ok=True, content=f"{code} updated", data={"code": code})
        d, wd, wth = local_of(first), DOW[local_of(first).weekday()].capitalize(), _WD_TH[local_of(first).weekday()]
        return ToolResult(ok=True, content=f"{code} updated: {d:%Y-%m-%d} ({wd} / {wth}) {d:%H:%M} {TZ}, repeat {rule}",
                          data={"code": code, "local": f"{d:%Y-%m-%d %H:%M}", "repeat": rule})

    # -- scheduler ---------------------------------------------------------------------------------------
    async def run(self) -> None:
        await self.app.ready.wait()
        while True:
            try:
                await self.tick(self.clock())
            except Exception as e:
                self._log("reminder.tick_failed", "ERROR", error=type(e).__name__)
            await asyncio.sleep(TICK_S)

    def start(self) -> None:
        if not self._started:
            self._started = True
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def purge(self) -> None:
        now = self.clock()
        await self.ctx.db.execute("DELETE FROM reminders WHERE status IN ('done','cancelled','missed','failed') AND updated_at < ?1",
                                  utc_text(now - timedelta(days=RETAIN_CLOSED_DAYS)))
        await self.ctx.db.execute("DELETE FROM reminder_marks WHERE day < ?1",
                                  (local_of(now) - timedelta(days=RETAIN_MARKS_DAYS)).date().isoformat())

    async def _bounded(self, coro):
        return await asyncio.wait_for(coro, SEND_TIMEOUT_S)

    async def tick(self, now: datetime) -> None:
        if not await self.enabled():
            return
        intake = self.app.intake
        if intake.is_closed() or not intake.is_ready():  # G066-02a
            return
        db, nowt = self.ctx.db, utc_text(now)
        await db.execute("UPDATE reminders SET status='active', claim_token=NULL, claimed_at=NULL, try_at=?1, updated_at=?1 "
                         "WHERE status='sending' AND claimed_at < ?2", nowt, utc_text(now - timedelta(seconds=LEASE_S)))
        await self._digest(now)
        await self._task_due(now)
        tok = secrets.token_hex(16)
        rows = await db.fetch(CLAIM_SQL, tok, nowt, CLAIM_BATCH)
        notices: dict[int, list[tuple[str, str, str]]] = {}
        for r in sorted(rows, key=lambda r: (r["next_at"], r["id"])):
            try:
                await self._one(r, now, tok, notices)
            except Exception as e:  # one bad row must not stop the rest of the batch
                self._log("reminder.row_failed", "ERROR", code=code_of(r["id"]), error=type(e).__name__)
        for owner, items in notices.items():
            await self._missed_notice(owner, items)

    async def _fin(self, r: dict, tok: str, now: datetime, set_sql: str, *args) -> int:
        return await self.ctx.db.execute(
            f"UPDATE reminders SET {set_sql}, claim_token=NULL, claimed_at=NULL, updated_at=?1 WHERE id=?2 AND claim_token=?3",
            utc_text(now), r["id"], tok, *args)

    async def _advance(self, r: dict, tok: str, now: datetime, status_extra: str, *extra) -> None:
        """Recurring: next occurrence from the rule, never from the last next_at, and at most one late delivery."""
        nxt = utc_text(next_after(r["recurrence"], r["local_time"], max(parse_utc(r["next_at"]), now)))
        await self._fin(r, tok, now, f"status='active', next_at=?4, try_at=?4, attempts=0{status_extra}", nxt, *extra)

    async def _one(self, r: dict, now: datetime, tok: str, notices: dict) -> None:
        code, rec = code_of(r["id"]), r["recurrence"] != "none"
        due = parse_utc(r["next_at"])
        if r["attempts"] > MAX_ATTEMPTS:  # crash loop: give up without sending
            return await self._give_up(r, tok, now, "error")
        if now - due > LATE_MAX:
            if rec:
                await self._advance(r, tok, now, ", last_error='missed'")
            else:
                await self._fin(r, tok, now, "status='missed', last_error='missed'")
            notices.setdefault(int(r["owner_user_id"]), []).append((code, fmt_local(due), r["text"]))
            self._log("reminder.missed", "WARNING", code=code)
            return
        late = fmt_local(due) if now - due > timedelta(seconds=LATE_MARK_S) else None
        # G066-03a: renew the lease right before the send; a cancel (or a recovery by another process) means skip
        if not await self.ctx.db.execute("UPDATE reminders SET claimed_at=?1, updated_at=?1 WHERE id=?2 AND claim_token=?3 AND status='sending'",
                                         utc_text(self.clock()), r["id"], tok):
            return
        try:
            await self._bounded(self._send(r, code, due, late))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            t, perm = error_token(e)
            if perm or r["attempts"] >= MAX_ATTEMPTS:
                perm = perm or t == "target_not_allowed"  # G066-02b: after the last attempt this ends a series too
                self._log("reminder.failed", "WARNING", code=code, error=t, permanent=perm)
                return await self._give_up(r, tok, now, t, perm)
            await self._fin(r, tok, now, "status='active', try_at=?4, last_error=?5",
                            utc_text(now + timedelta(seconds=BACKOFF_S[r["attempts"] - 1])), t)
            self._log("reminder.retry", "WARNING", code=code, error=t)
            return
        self._log("reminder.sent", code=code, late=bool(late), attempt=r["attempts"])
        if rec:
            await self._advance(r, tok, now, ", sent_count=sent_count+1, last_sent_at=?5, last_error=NULL", utc_text(now))
        else:
            await self._fin(r, tok, now, "status='done', attempts=0, sent_count=sent_count+1, last_sent_at=?4, last_error=NULL", utc_text(now))

    async def _give_up(self, r, tok, now, t: str, permanent: bool = False) -> None:
        if r["recurrence"] != "none" and not permanent:
            await self._advance(r, tok, now, ", last_error=?5", t)
        else:
            await self._fin(r, tok, now, "status='failed', last_error=?4", t)

    async def _send(self, r: dict, code: str, due: datetime, late: str | None) -> None:
        app, owner, dm = self.app, int(r["owner_user_id"]), r["target_kind"] == "dm"
        persona = self.persona_for(r["persona_id"])
        cid = r["channel_id"]
        if not dm:  # G066-06: deterministic; the settings channel is never a target (id or parent)
            try:
                ch = await self._channel(cid)
            except Exception:  # G066-02: a lookup failure is transient, like for_target's own fetch
                raise TargetError("discord_not_found") from None
            if getattr(self.ctx.config, "settings_channel_id", None) in {ch.id, getattr(ch, "parent_id", None)} - {None}:
                raise _Permanent("target_not_allowed")
        ping = ()
        if not dm:
            ping = [owner]
            for u in json.loads(r["mention_ids"]):  # re-filtered to current non-bot members
                m = await app.gate.member(int(u))
                if m is not None and not getattr(m, "bot", False) and int(u) != owner:
                    ping.append(int(u))
            ping = tuple(ping)
        sink = await self.ctx.sinks.for_target("dm" if dm else "thread", owner if dm else cid, persona,
                                               types.SimpleNamespace(human_user_id=owner))
        await sink.send_notice(render(code, fmt_local(due), r["text"], ping, late), ping)

    async def _dm_owner(self, owner: int, text: str) -> None:
        """G066-05: through the full for_target re-check (membership, dm_ok), never for_dm; no pings."""
        persona = self.ctx.personas.get(self.ctx.config.intake_persona)

        async def go():
            sink = await self.ctx.sinks.for_target("dm", owner, persona, types.SimpleNamespace(human_user_id=owner))
            await sink.send_notice(text, ())
        await self._bounded(go())

    async def _missed_notice(self, owner: int, items: list) -> None:
        lines = [f"{c} · {t} · {defuse(x[:80])}" for c, t, x in items[:10]]
        if len(items) > 10:
            lines.append(f"+{len(items) - 10} more / อีก {len(items) - 10} รายการ")
        try:
            await self._dm_owner(owner, "**Missed reminders / พลาดการแจ้งเตือน**\n" + "\n".join(lines))
        except Exception as e:
            self._log("reminder.missed_notice_failed", "WARNING", by=f"discord:{owner}", error=error_token(e)[0])

    async def notify_cancelled(self, owner: int, rid: int) -> None:
        try:
            await self._dm_owner(owner, f"{code_of(rid)} was cancelled by an approver")
        except Exception as e:
            self._log("reminder.cancel_notice_failed", "WARNING", code=code_of(rid), error=error_token(e)[0])

    # -- task due notes (3.6) ----------------------------------------------------------------------------
    async def _task_due(self, now: datetime) -> None:
        loc = local_of(now)
        if not 9 <= loc.hour <= 20 or await self._setting("reminders.task_due") != "on":
            return
        today, tomorrow = loc.date(), loc.date() + timedelta(days=1)
        rows = await self.ctx.db.fetch(
            "SELECT short_id, code, title, due, thread_id, assignee_agent, created_by_kind, created_by_id FROM tasks "
            "WHERE status IN ('open','in_progress') AND due IS NOT NULL AND due <= ?1 ORDER BY due, short_id", tomorrow.isoformat())
        posted = 0
        for t in rows:
            if posted >= CLAIM_BATCH:  # G066-03c: the rest carries over; unmarked tasks are picked up next tick
                break
            ref = t["code"] or f"T{t['short_id']}"
            if await self.ctx.db.fetchval("INSERT INTO reminder_marks (kind, ref, day) VALUES ('task_due', ?1, ?2) "
                                          "ON CONFLICT DO NOTHING RETURNING kind", ref[:36], today.isoformat()) is None:
                continue
            posted += 1
            ok, tok = False, None
            try:
                ok = await self._bounded(self._post_task(t, ref, today))
            except Exception as e:
                tok = error_token(e)[0]
            self._log("reminder.task_due", task=ref, ok=ok, error=tok)

    def _barred(self, ch) -> bool:
        """Approval/admin/settings channels (id or parent) are never targets; the gate allowlist decides the rest (G2T066-02)."""
        cfg = self.ctx.config
        ids = {ch.id, getattr(ch, "parent_id", None)} - {None}
        return bool({cfg.approval_channel_id, cfg.admin_notify_channel_id, getattr(cfg, "settings_channel_id", None)} & ids) \
            or not self.app.gate.channel_ok(ch)

    async def _post_task(self, t: dict, ref: str, today) -> bool:
        due = datetime.strptime(t["due"], "%Y-%m-%d").date()
        n = (today - due).days
        en, th = (("tomorrow", "พรุ่งนี้") if due > today else ("today", "วันนี้") if n == 0
                  else (f"overdue by {n} days", f"เลยกำหนด {n} วัน"))
        ping = ()
        if t["created_by_kind"] == "human" and str(t["created_by_id"]).isdigit():
            m = await self.app.gate.member(int(t["created_by_id"]))
            if m is not None and not getattr(m, "bot", False):
                ping = (int(t["created_by_id"]),)
        head = f"**Task due / งานครบกำหนด {ref}** · {en} / {th}" + "".join(f" <@{u}>" for u in ping)
        text = head + "\n" + "\n".join("> " + ln for ln in defuse(t["title"]).split("\n"))
        persona = self.persona_for(t["assignee_agent"])
        targets = [x for x in (t["thread_id"], self.ctx.config.tasks_channel_id) if x]
        for i, cid in enumerate(targets):
            try:
                ch = await self._channel(cid)
                if getattr(getattr(ch, "guild", None), "id", None) != self.ctx.config.discord_guild_id or self._barred(ch):
                    raise _Permanent("target_not_allowed")
                await self.ctx.sinks.for_channel(ch, persona).send_notice(text, ping)
                return True
            except (discord.HTTPException, TargetError, _Permanent):
                if i == len(targets) - 1:
                    raise
        return False

    # -- morning digest (3.7) ----------------------------------------------------------------------------
    async def _digest(self, now: datetime) -> None:
        loc = local_of(now)
        if not 8 <= loc.hour <= 11:
            return
        dch = await self._setting("reminders.digest_channel")
        if dch == "none":
            return
        day = loc.date()
        if await self.ctx.db.fetchval("INSERT INTO reminder_marks (kind, ref, day) VALUES ('digest','-',?1) "
                                      "ON CONFLICT DO NOTHING RETURNING kind", day.isoformat()) is None:
            return
        z = ZoneInfo(TZ)
        lo = datetime.combine(day, time(0), tzinfo=z).astimezone(timezone.utc)
        rows = await self.ctx.db.fetch(
            "SELECT id, channel_id, text, next_at FROM reminders WHERE status='active' AND target_kind='channel' "
            "AND next_at >= ?1 AND next_at < ?2 ORDER BY next_at, id", utc_text(lo), utc_text(lo + timedelta(days=1)))
        # G066-04: text only for the digest channel itself; threads (even under it) and other channels are counted
        mine = [r for r in rows if r["channel_id"] == int(dch)]
        lines = [f"{local_of(parse_utc(r['next_at'])):%H:%M} · {code_of(r['id'])} · {defuse(r['text'][:80])}" for r in mine[:DIGEST_MAX]]
        if len(mine) > DIGEST_MAX:
            lines.append(f"+{len(mine) - DIGEST_MAX} more")
        if len(rows) > len(mine):
            lines.append(f"+{len(rows) - len(mine)} more in other channels / อีก {len(rows) - len(mine)} รายการในห้องอื่น")
        body = ("**Today's reminders / นัดหมายวันนี้**\n" + "\n".join(lines)) if lines else "No reminders today / วันนี้ไม่มีนัดหมาย"
        ok = False
        try:
            async def post():
                ch = await self._channel(int(dch))
                if self._barred(ch):
                    raise _Permanent("target_not_allowed")
                sink = self.ctx.sinks.for_channel(ch, self.ctx.personas.get(self.ctx.config.intake_persona))
                for part in split_message(body):
                    await sink.send_notice(part, ())
            await self._bounded(post())
            ok = True
        except Exception as e:
            self._log("reminder.digest_failed", "WARNING", error=error_token(e)[0])
        self._log("reminder.digest", count=len(rows), ok=ok)
