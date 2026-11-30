---
title: "Reminders and appointments (spec, TASK-066)"
date: 2026-11-30
status: "built (Gate 1 and Gate 2 passed with conditions; owner sign-off 2026-11-30)"
design: docs/specs/2026-11-30-reminders-design.md
---

# Reminders and appointments (spec)

Plan ref: docs/specs/2026-11-30-reminders-design.md (§5 defaults, as amended by the owner decision of 2026-11-30: no per-person or per-day caps).
Target template: docs/specs/2026-11-30-phase3c-roundC-spec.md (same section style; Contents first).
Status: ready for Gate 1. REQUIRES SECURITY GATE 1: the feature adds a write tool, a migration, scheduled posting with user pings, DMs, and stored user text. The main-thread answers to the open questions are in §10; where they change a drafted rule, the rule text in §3 to §7 already carries the answer and §10 names the change.

## Contents
0 Code facts · 1 Layout · 2 Actors and boundaries · 3 Detailed logic · 4 Mermaid diagrams · 5 Data, API and error contracts · 6 Security and privacy · 7 Tests and invalidated assertions · 8 Open questions and enable order · 9 Book chapters affected · 10 Main-thread answers (2026-11-30)

## 0. Code facts that bind this spec (cite by anchor; line numbers are hints only)
- F-R1. Only Praw (`tools: ["*"]`) would see a tool registered the usual way. Every other persona lists its tools by name. Built-in tools and code tools reach other personas through `initial()` hooks in `core/agents/engine.py` (the block `if req.tools_override is None and self.ctx.code:` …), with the spec registered as `override_only=True` (`core/code/ext.py`, `core/tools_builtin/ext.py`). `Registry._invoke` requires `self._tools.get(spec.name) is spec`, so the spec must also be registered.
- F-R2. `engine.py` `UNTAINTED = frozenset({"respond","task_update","calc"})`. Any other tool taints the run. `task_create` refuses with `tainted_run` (G061-06d). `tctx.urls` is taken only from human text (`urls_in(req.text …) if req.trigger == "human_message"`).
- F-R3. Every send uses `AllowedMentions.none()`: in `sinks.py` (`NONE`, `_Bot.send`, `send_embed`, `send_file`) and in the client default (`client.py make_bot`). **No path can ping a user today**, so a new sink method is required.
- F-R4. `DiscordSinkFactory.for_target(kind, target_id, persona, ctx)` already does the full re-check for a target:
  - the human is a guild member;
  - `get_channel`, falling back to `fetch_channel` (this works for uncached or archived threads);
  - the guild id;
  - `gate.channel_ok`;
  - the approval and admin channels are refused;
  - the owner has `view_channel` plus `send_messages` (or `send_messages_in_threads` in a thread);
  - for DMs: a non-bot member and `gate.dm_ok`.
  It reads only `ctx.human_user_id`. `for_channel(int)` uses only the cache, so it is not used for thread targets. `channel_ids()` admits a thread through its parent or category.
- F-R5. `JobRunner` sweeps run every 24 h (`SWEEP_INTERVAL_S = 86400`), so they are too slow to drive a 30 s scheduler. The precedent for a periodic loop is `PgApprovalService._sweep_loop` / `start()`. `client.py setup_discord` has no generic hook (voice is wired in by hand). `app.ready` is an `asyncio.Event`, and `on_ready` fires again after a reconnect (`approvals.recover` uses the `_recovered` guard).
- F-R6. `SettingsService.seed()` falls through to dept-code parsing, so an unknown key raises StopIteration: every new key needs an explicit seed. `validate_channel` accepts `hq`, which is wrong for the digest channel. Tests assert `len(_TOOL_SEEDS) == 18` (`tests/acceptance_tools/test_stage6_task065.py:31`, `tests/tools_builtin/test_tb_framework.py:119`), so the reminder keys go in a separate dict.
- F-R7. `core/db/sqlite.py`: `MIN_SQLITE = (3,37,0)` (RETURNING and STRICT are available). `_q` drains RETURNING. `JSON_COLS` does not include `mention_ids`, so the service calls `json.loads` itself. `utc_text(dt)` produces the NOW format. `Database.transaction()` must await nothing except the handle.
- F-R8. `core/migration/tests/test_migration.py` `test_no_forbidden_words_in_sql` strips only string literals. BEGIN, COMMIT, ROLLBACK, PRAGMA, ATTACH and VACUUM are therefore banned **even in comments**. New tables do not need the `-- migrate: foreign_keys=off` header.
- F-R9. `core/agents/prompt_builder.py` writes `Now: %Y-%m-%d %H:%M <tz>` with no weekday. No test asserts this line.
- F-R10. `client.py default_message_handler` passes `text=message.content`, so the model sees raw `<@id>` tokens. `actor_from_interaction` refuses DMs, which makes slash commands guild-only.
- F-R11. `commands.py` provides `_start`, `_say` (ephemeral, `mask_secrets`, 2000 chars), `_deny_log`, `DENIED` and the creator-or-fresh-approver pattern in `_lookup`. `_lookup` needs a `code` column and is not reused.
- F-R12. `artifacts/service.py clean()` is the defuse precedent: control characters are removed and `@` becomes `@​`.

## 1. Layout
New files:
- core/reminders/__init__.py
- core/reminders/rules.py (pure functions)
- core/reminders/service.py (database, tool handler, scheduler tick)
- core/reminders/ext.py (`init`, `setup_discord`)
- core/discord/reminder_commands.py
- core/migration/versions/0011_reminders.sql
- tests/reminders/*

Edits:
- core/extensions.py: append `"core.reminders.ext"` after `"core.tasks.ext"` (not between artifacts and code, `tests/code/test_code_ext.py:14`). Add it to DISCORD_ONLY.
- core/interfaces.py:
  - AppContext gets `reminders: Any | None = None`.
  - ToolContext gets `mention_ids: frozenset = frozenset()` as the last field.
- core/agents/engine.py:
  - after the `tctx.urls` line: `tctx.mention_ids = frozenset(int(x) for x in re.findall(r"<@!?([0-9]{17,20})>", req.text)) if req.trigger == "human_message" else frozenset()`
  - an offer block after tools_builtin: `if req.tools_override is None and getattr(self.ctx, "reminders", None): allowed += await self.ctx.reminders.initial(persona, req.text); tctx.offered = allowed`
- core/agents/prompt_builder.py: `now.strftime('%Y-%m-%d %a %H:%M')`.
- core/discord/sinks.py: `send_notice` on DiscordReplySink and NullSink (verbatim in §5.4). The ReplySink Protocol is not changed. Only reminder code calls `send_notice`, and it calls it only on Discord sinks.
- core/discord/client.py setup_discord, after the voice block: `if getattr(ctx, "reminders", None) is not None: from core.reminders.ext import setup_discord as setup_reminders; setup_reminders(app)`.
- core/__main__.py finally: `if getattr(ctx, "reminders", None) is not None: await ctx.reminders.stop()`, placed before `pool.close()`.
- core/settings/service.py (§5.6).
- docs/helper/setup.md: settings and the enable step.

## 2. Actors and boundaries
- **Requester**: a human in an allowlisted channel, thread or allowed DM (trigger `human_message`, origin `discord`). The requester becomes the owner.
- **Mentioned members**: at most 5. Each must appear as a `<@id>` token in that human's message and be a non-bot guild member.
- **Approvers** (`APPROVER_ROLE_ID`, checked fresh each time): may cancel any reminder, but only through `/remind cancel`. The tool can cancel only the owner's own reminders.
- **Persona**: the persona that created the reminder posts it. A fired or missing persona falls back to `config.intake_persona`. A disabled persona is routed through Praw by the existing sinks.
- **Scheduler**: an asyncio task in the bot process. It uses no model and starts no agent run.
- **Untrusted inputs**: reminder text and task titles. Both are stored and posted as data only.
- **Trust boundary**: delivery re-checks the allowlist, membership, permissions and dm_ok on every send.
- **CLI**: the extension is DISCORD_ONLY, so the CLI has no tool and no loop.
- **Single instance**: the claim SQL, the lease and the marks are atomic, so a second process on the same database file cannot double-claim. Separate hosts with separate databases are covered by the existing one-process-per-application rule (docs/helper/discord-apps.md).

## 3. Detailed logic and flows
### 3.1 Constants (core/reminders/rules.py)
- TZ = "Asia/Bangkok" (no DST, so storing UTC is exact)
- TICK_S = 30
- MIN_AHEAD_S = 60
- MAX_AHEAD = 365 days
- LATE_MAX = 24 h
- LATE_MARK_S = 120
- LEASE_S = 120
- SEND_TIMEOUT_S = 15
- MAX_ATTEMPTS = 3
- BACKOFF_S = (60, 300)
- CLAIM_BATCH = 25
- DIGEST_WINDOW = 08:00–11:59 local
- TASK_DUE_WINDOW = 09:00–20:59 local
- RETAIN_CLOSED_DAYS = 90
- RETAIN_MARKS_DAYS = 35

There are **no per-person or per-day caps** (owner decision 2026-11-30). The input and safety bounds stay. Reminder deliveries post text only and never start an agent run, so the TASK-067 loop breaker does not apply to them.

### 3.2 Recurrence and time (PASTE VERBATIM, core/reminders/rules.py)
```python
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = "Asia/Bangkok"
DOW = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DOW_TH = ("จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์")


class RuleError(ValueError):
    pass


def normalize(rule: str | None) -> str:
    """Closed set: none | daily | weekdays | weekly:<dow,..> (stored in mon..sun order) | monthly:<1-31>."""
    r = (rule or "none").strip().lower()
    if r in ("none", "daily", "weekdays"):
        return r
    if r.startswith("weekly:"):
        days = r[7:].split(",")
        if not days or any(d not in DOW for d in days) or len(set(days)) != len(days):
            raise RuleError("repeat_invalid")
        return "weekly:" + ",".join(d for d in DOW if d in days)
    if r.startswith("monthly:") and r[8:].isdigit() and 1 <= int(r[8:]) <= 31:
        return f"monthly:{int(r[8:])}"
    raise RuleError("repeat_invalid")


def matches(rule: str, d: date) -> bool:
    if rule == "daily":
        return True
    if rule == "weekdays":
        return d.weekday() < 5
    if rule.startswith("weekly:"):
        return DOW[d.weekday()] in rule[7:].split(",")
    n = int(rule[8:])  # monthly: clamp to the month's last day, computed per month (no drift after February)
    return d.day == min(n, monthrange(d.year, d.month)[1])


def at_utc(d: date, hhmm: str, tz: str = TZ) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def next_after(rule: str, hhmm: str, after: datetime, tz: str = TZ, inclusive: bool = False) -> datetime:
    """Earliest occurrence > after (>= when inclusive). From the rule and wall time only, never from the last next_at."""
    d = after.astimezone(ZoneInfo(tz)).date()
    for _ in range(400):
        if matches(rule, d):
            t = at_utc(d, hhmm, tz)
            if t > after or (inclusive and t == after):
                return t
        d += timedelta(days=1)
    raise RuleError("repeat_invalid")


def parse_local(s: str, tz: str = TZ) -> datetime:
    """'YYYY-MM-DDTHH:MM' wall time in tz -> aware UTC. Calendar-checked (2027-02-29 refused)."""
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        raise RuleError("at_format") from None
```
- First occurrence: when `rule == "none"`, it is `parse_local(at)`. Otherwise it is `next_after(rule, hhmm, parse_local(at), inclusive=True)`, where `hhmm` is the HH:MM of `at`. Validation runs on the first occurrence `f`: `f - now >= 60 s` gives `at_too_soon`, and `f - now <= 365 d` gives `at_too_far`.
- Next occurrence after a delivery, a skip or a give-up: `next_after(rule, local_time, max(occurrence, now))`. This delivers at most one late occurrence and never fires twice for one downtime.

### 3.3 Tool `reminder` (create)
The handler runs these checks in order and returns the first error token that applies:
1. Not (`trigger == "human_message"` and `origin == "discord"` and `human_user_id`) → `not_allowed_here`. The spec also sets `needs_human_trigger=True`.
2. Setting `reminders.enabled != on` → `reminders_disabled`.
3. `ctx.tainted` and the call carries any `mentions` → `tainted_run`. A tainted run without mentions may create a self-only reminder (`deliver` here or dm). This departs from the task_create precedent; see §10 (OQ-2). Runs with attachments or link previews start tainted (OQ-2).
4. Missing `at` → `missing:at`. Missing `text` → `missing:text`.
5. Parse and window checks (3.2) → `at_format`, `at_too_soon`, `at_too_far`. `normalize(repeat)` → `repeat_invalid`.
6. Clean the text: `"".join(c if c == "\n" or c.isprintable() else " " for c in t)`, then `mask_secrets`, then `strip`. An empty result → `text_empty`. Store the cleaned text; it is not escaped at this point.
7. Target:
   - `deliver = "dm"`, or `ctx.guild_id is None` → `target_kind = 'dm'`. `gate.dm_ok(owner)` must hold, else `dm_not_allowed`. Any mentions → `mentions_in_dm`.
   - Otherwise `channel_id = ctx.thread_id or ctx.channel_id`. Approval, admin or settings channel (by id or parent id) → `target_not_allowed`. Resolve the channel object (`intake.get_channel`, else `fetch_channel`); `gate.channel_ok` must hold, else `target_not_allowed`.
8. Mentions:
   - Remove duplicates and the owner's own id.
   - Each id must be in `ctx.mention_ids`, else `mention_not_in_message`.
   - Look each one up with `gate.member(id)`. A missing member → `mention_not_member`. Bot members are **dropped silently**, because the persona's own `<@bot>` is in the text.
   - At most 5 after filtering (also enforced by the schema).
9. `INSERT … RETURNING id` with `next_at = try_at = utc_text(f)`. No transaction is needed. All Discord awaits happen before the insert.
10. Log `reminder.created code=RM-n by=discord:<id> persona=<id> repeat=<rule> target=<channel|dm> mentions=<count>`.
11. Return `ok=True`. Content: `RM-0042 set: 2026-12-01 (Tue / อังคาร) 13:30 Asia/Bangkok, repeat none, here`. Data: `{code, local, weekday, weekday_th, repeat, deliver}`.

The code is derived as `f"RM-{id:04d}"` and is not stored. It is parsed with `^RM-([0-9]{1,9})$` after `strip().upper()`.

### 3.4 Tool list and cancel
- **list**: `SELECT id, next_at, recurrence, target_kind, channel_id, text FROM reminders WHERE owner_user_id=?1 AND status IN ('active','sending') ORDER BY next_at LIMIT 50`. Each line is `RM-n · YYYY-MM-DD Ddd HH:MM · repeat · here|dm · text[:80]`. Display limit only: 50 rows.
- **cancel**: `code` is required, else `missing:code`. Run:
  `UPDATE reminders SET status='cancelled', cancelled_by=?2, claim_token=NULL, claimed_at=NULL, updated_at=?3 WHERE id=?1 AND owner_user_id=?4 AND status IN ('active','sending')`
  - rowcount 0 and no row with that id for this owner → `not_found` (a reminder owned by someone else gets the same token);
  - otherwise rowcount 0 → `already_closed`.
  - Log `reminder.cancelled code by reason=owner`.
- The tool is not added to UNTAINTED, so every call taints the run. This is deliberate: list returns user text.

### 3.5 Scheduler (core/reminders/service.py `Scheduler`)
- `setup_discord(app)` sets `svc.app = app` and registers `/remind`. If the task has not started yet (a `_started` flag guards this), it starts `asyncio.get_running_loop().create_task(svc.run())`.
- `run()` waits on `app.ready`, then loops: `try: await tick(clock())`, `except Exception` logs `reminder.tick_failed error=<Type>`, then `sleep(TICK_S)`.
- `stop()` cancels the task.
- `clock` is injectable for tests.

Each tick runs these steps:
1. If `reminders.enabled != on`, return. Rows stay active. When the switch is turned back on, rows more than 24 h overdue become missed or are skipped.
2. **Lease recovery**: `UPDATE reminders SET status='active', claim_token=NULL, claimed_at=NULL, try_at=?1, updated_at=?1 WHERE status='sending' AND claimed_at < ?2` (?1 = now, ?2 = now − LEASE_S).
3. **Digest** (3.7), then **task due** (3.6).
4. **Claim** (verbatim in §5.2). Process the returned rows one at a time, in order:
   - `attempts > MAX_ATTEMPTS` (a crash loop) → give up without sending (step 5).
   - `lateness = now − next_at`.
     - **> 24 h**: a one-off row becomes status `missed`. A recurring row is advanced (`last_error='missed'`) and never takes status missed. Either way the owner is queued for one missed-notice DM.
     - **≤ 24 h**: send. `late` is true when lateness > 120 s.
   - Send: `sink = await ctx.sinks.for_target("dm" if dm else "thread", owner if dm else channel_id, persona, SimpleNamespace(human_user_id=owner))`. Mentions are re-filtered to current non-bot members. Then `await asyncio.wait_for(sink.send_notice(render(...), (owner, *mentions) if channel else ()), 15)`.
   - Finalize. Every UPDATE carries `WHERE id=?id AND claim_token=?tok`, so a cancel made during the send wins.
     - Success, one-off: `status='done'`, `sent_count+1`, `last_sent_at`, `attempts=0`, token cleared.
     - Success, recurring: `status='active'`, `next_at=try_at=next`, `attempts=0`, `sent_count+1`.
     - Transient failure with `attempts < 3`: `status='active'`, `try_at = now + BACKOFF_S[attempts-1]`, `last_error=tok`.
     - Transient failure with `attempts == 3`, or a give-up: a one-off becomes `failed`. A recurring row is advanced with `attempts=0` and `last_error=tok`.
     - Permanent failure: `status='failed'` (this also ends a recurring series), `last_error=tok`.
5. **Missed notices**: one DM per owner per tick through the intake persona. It lists the codes, the scheduled local times and the texts, at most 10 lines plus "+N more", and is sent with `send_notice(…, ())`. A failure is only logged (`reminder.missed_notice_failed`).
- **Error mapping**:
  - `TargetError("target_not_allowed")`, `discord.Forbidden`, `discord.NotFound` → permanent: `target_not_allowed`, `forbidden`, `not_found`.
  - `TargetError("discord_not_found")`, other `discord.HTTPException` (`http_<status>`), `asyncio.TimeoutError` (`timeout`), any other exception (`error`) → transient.
- **Delivery semantics**: at-least-once. A crash between the Discord send and the finalize UPDATE causes one re-send after the lease (a window of milliseconds). The attempt counter stops crash loops after 3.

### 3.6 Task due notes
- Run when local time is 09:00–20:59, `reminders.enabled` is on and `reminders.task_due` is on.
- Query: `SELECT id, code, title, due, thread_id, assignee_agent, created_by_kind, created_by_id FROM tasks WHERE status IN ('open','in_progress') AND due IS NOT NULL AND due <= ?1 ORDER BY due, short_id` (?1 = local tomorrow).
- For each task:
  - Dedupe with `INSERT INTO reminder_marks (kind, ref, day) VALUES ('task_due', ?1, ?2) ON CONFLICT DO NOTHING RETURNING kind`. No row returned means the task was already noted today; skip it.
  - Labels: `due == tomorrow` → tomorrow / พรุ่งนี้. `due == today` → today / วันนี้ (OQ-4). `due < today` → overdue by N days / เลยกำหนด N วัน.
  - Target: `thread_id`, falling back to `tasks_channel_id`. Resolve the channel (get, else fetch), check the guild id and `gate.channel_ok`, then `sinks.for_channel(obj, persona)`, where persona is the assignee or the intake fallback.
  - A permanent failure on the thread (archived, locked, Forbidden) gets one retry in the tasks channel.
  - Ping the creator only when `created_by_kind = 'human'` and the creator is still a non-bot member.
  - At-most-once per day: the mark is written before the post.
  - Log `reminder.task_due task=<code> ok=<bool> error=<tok>`.

### 3.7 Morning digest
- Run when local time is 08:00–11:59, `reminders.enabled` is on and `reminders.digest_channel != none`. The once-per-day mark is `('digest','-',day)`.
- Rows: `status='active' AND target_kind='channel' AND next_at` falls inside today's local [00:00, 24:00), converted to UTC.
- Text is listed only for reminders whose target is the digest channel or a thread under it. All other reminders appear as one line, "+N more in other channels". DM reminders are never listed (OQ-3).
- At most 25 lines. The digest is split with `split_message`, posted by the intake persona with `send_notice(…, ())` (no pings), and the text is escaped as in `render`.
- If there are no rows, post "No reminders today / วันนี้ไม่มีนัดหมาย".

### 3.8 `/remind` (core/discord/reminder_commands.py, registered on the intake client, ephemeral replies)
- `list`: `_start` → the actor's own active and sending rows (the 3.4 list query with `owner_user_id = int(actor.user_id)`). Replies are sent with `_say` plus followups, as in `setting_view`. It works even while reminders are disabled.
- `cancel code:` (`max_length=24`): `_start`, then the regex, then the row by id. Allowed when `str(row["owner_user_id"]) == actor.user_id` or `await approver_policy.is_approver(actor)`.
  - Any exception fails closed with the `DENIED` reply. Not found gets the same `DENIED` reply.
  - The cancel UPDATE from 3.4 runs without the owner filter, with `cancelled_by = actor.ref`.
  - Replies: "RM-n cancelled. / ยกเลิกแล้ว" or "Already closed. / ปิดไปแล้ว".
  - Log `reminder.cancelled reason=owner|approver`.
  - Approver cancel of another owner's row (OQ-6, §10): after the cancel UPDATE changes one row, send one DM to the owner through the intake persona with `send_notice(…, ())`, text `RM-n was cancelled by an approver`. A failure is only logged (`reminder.cancel_notice_failed`). An owner's own cancel sends no DM.
### 3.9 Retention: `ctx.jobs.add_sweep(svc.purge)`, daily:
- `DELETE FROM reminders WHERE status IN ('done','cancelled','missed','failed') AND updated_at < ?1` (now − 90 d)
- `DELETE FROM reminder_marks WHERE day < ?2` (local date − 35 d)

### 3.10 Tool description (PASTE VERBATIM into the ToolSpec)
"Set, list or cancel reminders for the human talking to you. A reminder only posts a message at its time; it never runs an agent. create: `at` is local Asia/Bangkok wall time 'YYYY-MM-DDTHH:MM' (no seconds, no offset) that you compute from 'Now:' in the Runtime block; `text` is what to remind (max 500 chars; if the reminder is early, include the event time, e.g. 'ประชุมลูกค้า 14:00'). Thai: พรุ่งนี้ = Now date +1 day, มะรืน = +2 days, เที่ยง = 12:00, บ่ายโมง = 13:00, บ่ายสอง = 14:00, บ่ายสามโมง = 15:00, ห้าโมงเย็น = 17:00, หนึ่งทุ่ม = 19:00, สองทุ่ม = 20:00, เที่ยงคืน = 00:00 of the next day, แปดโมงเช้า = 08:00; 'ก่อน 30 นาที' / '30 minutes before' = subtract 30 minutes from the event time; 'อีก 2 ชั่วโมง' = Now + 2 hours. If the day or the hour is ambiguous, ask the human instead of guessing. repeat: none (default), daily (ทุกวัน), weekdays (วันธรรมดา, จันทร์-ศุกร์), weekly:<days> using mon,tue,wed,thu,fri,sat,sun (ทุกวันจันทร์ = weekly:mon; ทุกจันทร์และพฤหัส = weekly:mon,thu), monthly:<1-31> (ทุกวันที่ 5 = monthly:5; 31 means the last day of shorter months). For a repeat, `at` is the first time and may be today. mentions: up to 5 user ids copied only from <@id> tokens in the human's own message; the requester is always mentioned. deliver: here (this channel or thread, default) or dm. After create, tell the human the returned code, local date, weekday and time so they can check it. list: the human's active reminders. cancel: `code` (RM-…) of the human's own reminder."

## 4. Mermaid diagrams
```mermaid
sequenceDiagram
    participant H as Human
    participant E as Engine
    participant T as reminder tool
    participant G as Gate
    participant D as SQLite
    H->>E: message with text and optional mention tokens
    E->>E: tctx.mention_ids from the human text only
    E->>T: create {at, text, repeat, mentions, deliver}
    T->>T: trigger, enabled, tainted, parse, window, repeat
    T->>G: channel_ok or dm_ok, member per mention
    G-->>T: ok or token
    T->>D: INSERT reminders RETURNING id
    D-->>T: id
    T-->>E: RM-n, local time, weekday
    E-->>H: confirmation reply
```
```mermaid
flowchart TD
    Tick["tick every 30 s"] --> En{"reminders.enabled on?"}
    En -->|no| Stop["return"]
    En -->|yes| Lease["lease recovery<br/>sending older than 120 s to active"]
    Lease --> Dig["digest 08:00-11:59 once per day"]
    Dig --> Due["task due 09:00-20:59 once per task per day"]
    Due --> Claim["claim UPDATE ... RETURNING"]
    Claim --> Row{"lateness"}
    Row -->|"over 24 h"| Miss["one-off: missed<br/>recurring: advance<br/>queue DM notice"]
    Row -->|"24 h or less"| Send["for_target re-check<br/>send_notice with listed users only"]
    Send -->|ok| Fin["done or advance"]
    Send -->|transient| Retry["retry 60 s, 300 s<br/>then fail or advance"]
    Send -->|permanent| Fail["failed"]
    Miss --> Notice["one DM per owner"]
```

## 5. Data, API and error contracts
### 5.1 Migration 0011
File: core/migration/versions/0011_reminders.sql (PASTE VERBATIM)
```sql
CREATE TABLE reminders (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id  INTEGER NOT NULL CHECK (owner_user_id > 0),
  persona_id     TEXT NOT NULL CHECK (length(persona_id) BETWEEN 2 AND 32 AND persona_id NOT GLOB '*[^a-z0-9_-]*'),
  target_kind    TEXT NOT NULL CHECK (target_kind IN ('channel','dm')),
  channel_id     INTEGER CHECK (channel_id IS NULL OR channel_id > 0),
  text           TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
  mention_ids    TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(mention_ids) AND json_type(mention_ids) = 'array' AND json_array_length(mention_ids) <= 5 AND mention_ids NOT GLOB '*[^], 0-9[]*'),
  tz             TEXT NOT NULL DEFAULT 'Asia/Bangkok' CHECK (tz = 'Asia/Bangkok'),
  local_time     TEXT NOT NULL CHECK (length(local_time) = 5 AND local_time GLOB '[0-2][0-9]:[0-5][0-9]' AND substr(local_time, 1, 2) <= '23'),
  recurrence     TEXT NOT NULL DEFAULT 'none' CHECK (recurrence IN ('none','daily','weekdays')
                   OR (recurrence GLOB 'weekly:*' AND length(recurrence) BETWEEN 10 AND 34 AND substr(recurrence, 8) NOT GLOB '*[^a-z,]*')
                   OR (recurrence GLOB 'monthly:*' AND length(recurrence) BETWEEN 9 AND 10 AND substr(recurrence, 9) NOT GLOB '*[^0-9]*'
                       AND substr(recurrence, 9) NOT GLOB '0*' AND CAST(substr(recurrence, 9) AS INTEGER) BETWEEN 1 AND 31)),
  next_at        TEXT NOT NULL CHECK (next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  try_at         TEXT NOT NULL CHECK (try_at IS strftime('%Y-%m-%dT%H:%M:%fZ', try_at)),
  status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','sending','done','cancelled','missed','failed')),
  claim_token    TEXT CHECK (claim_token IS NULL OR (length(claim_token) = 32 AND claim_token NOT GLOB '*[^0-9a-f]*')),
  claimed_at     TEXT CHECK (claimed_at IS NULL OR claimed_at IS strftime('%Y-%m-%dT%H:%M:%fZ', claimed_at)),
  attempts       INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
  sent_count     INTEGER NOT NULL DEFAULT 0 CHECK (sent_count >= 0),
  last_sent_at   TEXT CHECK (last_sent_at IS NULL OR last_sent_at IS strftime('%Y-%m-%dT%H:%M:%fZ', last_sent_at)),
  last_error     TEXT CHECK (last_error IS NULL OR (length(last_error) BETWEEN 1 AND 40 AND last_error NOT GLOB '*[^a-z0-9_:]*')),
  cancelled_by   TEXT CHECK (cancelled_by IS NULL OR (cancelled_by GLOB 'discord:*' AND length(cancelled_by) BETWEEN 25 AND 28 AND substr(cancelled_by, 9) NOT GLOB '*[^0-9]*')),
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at IS strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  CHECK ((target_kind = 'channel') = (channel_id IS NOT NULL)),
  CHECK (target_kind = 'channel' OR mention_ids = '[]'),
  CHECK ((status = 'sending') = (claim_token IS NOT NULL AND claimed_at IS NOT NULL)),
  CHECK ((status = 'cancelled') = (cancelled_by IS NOT NULL))
) STRICT;
CREATE INDEX reminders_due_idx ON reminders (try_at) WHERE status = 'active';
CREATE INDEX reminders_lease_idx ON reminders (claimed_at) WHERE status = 'sending';
CREATE INDEX reminders_owner_idx ON reminders (owner_user_id, status);
CREATE TABLE reminder_marks (
  kind  TEXT NOT NULL CHECK (kind IN ('task_due','digest')),
  ref   TEXT NOT NULL CHECK (length(ref) BETWEEN 1 AND 36),
  day   TEXT NOT NULL CHECK (day IS date(day)),
  PRIMARY KEY (kind, ref, day)
) STRICT, WITHOUT ROWID;
```
- After this migration there are 24 tables (22 + 2). The head becomes 0011.
- `mention_ids` holds a JSON array of integers, and the service decodes it.
- The service always clears `claimed_at` together with `claim_token`.

### 5.2 Claim SQL (PASTE VERBATIM). Stock SQLite has no `UPDATE … LIMIT`, so a subquery is used.
```sql
UPDATE reminders
   SET status = 'sending', claim_token = ?1, claimed_at = ?2, attempts = attempts + 1, updated_at = ?2
 WHERE id IN (SELECT id FROM reminders WHERE status = 'active' AND try_at <= ?2 ORDER BY try_at, id LIMIT ?3)
RETURNING id, owner_user_id, persona_id, target_kind, channel_id, text, mention_ids, local_time, recurrence, next_at, attempts;
```
?1 = `secrets.token_hex(16)` (one per tick), ?2 = `utc_text(now)`, ?3 = 25.

### 5.3 Tool schema (PASTE VERBATIM)
- `ToolSpec("reminder", <3.10>, SCHEMA, handler, 20.0, needs_human_trigger=True, override_only=True)`.
- No oneOf. Per-action required fields are checked in the handler.
```python
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["action"],
          "properties": {"action": {"enum": ["create", "list", "cancel"]},
                         "at": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$"},
                         "text": {"type": "string", "minLength": 1, "maxLength": 500},
                         "repeat": {"type": "string", "maxLength": 40,
                                    "pattern": "^(none|daily|weekdays|weekly:[a-z,]{3,27}|monthly:[0-9]{1,2})$"},
                         "mentions": {"type": "array", "maxItems": 5, "uniqueItems": True,
                                      "items": {"type": "string", "pattern": "^[0-9]{17,20}$"}},
                         "deliver": {"enum": ["here", "dm"]},
                         "code": {"type": "string", "pattern": "^RM-[0-9]{1,9}$"}}}
```
`initial(persona, text)` returns `[spec]` when `reminders.enabled == on` and `not personas.is_fired(persona.id)`. Any exception returns `[]` and logs `reminder.initial_failed`.

### 5.4 Sink method (PASTE VERBATIM into DiscordReplySink; add `async def send_notice(self, content, user_ids=()): return 0` to NullSink)
```python
    async def send_notice(self, content: str, user_ids: tuple[int, ...] = ()) -> int:
        """TASK-066 reminders only: pings exactly user_ids (code-built), never everyone/here/roles; no unfurl."""
        await self._ensure()
        am = discord.AllowedMentions(everyone=False, roles=False, replied_user=False,
                                     users=[discord.Object(id=u) for u in user_ids[:6]])
        m = await self._chan.send(content=(self._prefix + mask_secrets(content))[:2000], allowed_mentions=am, suppress_embeds=True)
        return m.id
```

### 5.5 Render (PASTE VERBATIM, rules.py)
```python
def defuse(s: str) -> str:
    import discord
    return discord.utils.escape_markdown(s).replace("@", "@​")


def render(code: str, local: str, text: str, ping: tuple[int, ...], late: str | None) -> str:
    head = f"**Reminder / แจ้งเตือน {code}** · {local}" + (" " + " ".join(f"<@{u}>" for u in ping) if ping else "")
    if late:
        head += f" (late / ล่าช้า, scheduled {late})"
    return head + "\n" + "\n".join("> " + ln for ln in defuse(text).split("\n"))
```
- `ping` is `(owner, *mentions)` for a channel target and `()` for a DM.
- Task-due and digest messages use `defuse()` for titles and texts in the same way.

### 5.6 Settings (core/settings/service.py)
- `_REM_SEEDS = {"reminders.enabled": "off", "reminders.task_due": "on", "reminders.digest_channel": "none"}`. Add all three to `KEYS`.
- `seed()`: `if key in _REM_SEEDS: return _REM_SEEDS[key]`, placed before the dept fall-through.
- `validate()`: add `"reminders.enabled"` and `"reminders.task_due"` to the on/off tuple. Before the `code = key.rsplit` line, add:
  `if key == "reminders.digest_channel": low = raw.lower(); if low == "none": return "none"; if low == "hq" or (raw.isdigit() and int(raw) == self.cfg.approval_channel_id): raise bad; return self.validate_channel(raw)`
- `reminders.task_due` has an effect only while `reminders.enabled` is on. This is how two rules both hold: "task due on" (§3.6) and "all new switches seeded off" (OQ-1).

### 5.7 Error tokens (all match `^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$`)
- Tool: `not_allowed_here`, `reminders_disabled`, `tainted_run`, `discord_not_ready`, `missing:at|text|code`, `at_format`, `at_too_soon`, `at_too_far`, `repeat_invalid`, `text_empty`, `target_not_allowed`, `dm_not_allowed`, `mentions_in_dm`, `mention_not_in_message`, `mention_not_member`, `not_found`, `already_closed`.
- `last_error` values: `target_not_allowed`, `forbidden`, `not_found`, `discord_not_found`, `http_<nnn>`, `timeout`, `error`, `missed`.

### 5.8 Logs (never the reminder text or a task title)
`reminder.created`, `reminder.sent code late attempt`, `reminder.retry code error`, `reminder.failed code error`, `reminder.missed code`, `reminder.missed_notice_failed`, `reminder.cancelled code by reason`, `reminder.cancel_notice_failed` (§10, OQ-6), `reminder.task_due task ok error`, `reminder.digest count ok`, `reminder.tick_failed error`, `reminder.initial_failed`.

## 6. Security and privacy notes (Security Gate 1)
- **Mask**: text is passed through `mask_secrets` at create time and again in `send_notice`. Logs carry codes, ids and tokens only.
- **Defuse**: text and titles are posted as data. Markdown is escaped and `@` becomes `@​`. `AllowedMentions` lists only code-built user ids, so `everyone`, `roles` and `replied_user` are False. `suppress_embeds=True`. No model runs at delivery and no agent is woken, so text cannot steer an agent. The `list` result taints the run.
- **Mentions**: at most 5. Each must be a subset of the `<@id>` tokens in the triggering human message (an engine-set field, as G061-04 does for urls) and a non-bot guild member. They are re-filtered at delivery.
- **Targets**:
  - The model never supplies a channel id; the enum `here|dm` decides.
  - At create time: allowlist, the approval, admin and settings channels refused, and dm_ok.
  - At every delivery: `for_target` re-checks membership, guild, allowlist, approval and admin exclusion, the owner's view and send permission, and dm_ok. A failure makes the row `failed` with no further retries.
- **Authorization**:
  - The tool needs a human trigger and acts on the owner's own reminders only.
  - `/remind cancel` checks the owner, or a fresh approver lookup that fails closed with one uniform DENIED reply.
  - `/remind` is guild-only and passes through the global `cmd_gate`.
- **Tainted runs** (OQ-2, §10): a tainted run may create a self-only reminder (no mentions; `deliver` here or dm). Any `mentions` in a tainted run → `tainted_run`. This departs from the task_create precedent. The self-only path still posts model-supplied text to the owner's own target, so Gate 1 may override this and restore the refusal.
- **Resource bounds** that remain (owner decision: no count caps):
  - text ≤ 500 characters;
  - 60 s ≤ first occurrence ≤ 365 d;
  - at most 5 mentions;
  - claim batch of 25 per 30 s tick;
  - 3 attempts per occurrence with backoff;
  - a 15 s send timeout;
  - a 120 s lease.
  - The residual risk of a member creating many recurring reminders is accepted by the owner's decision. TASK-067's loop breaker does not cover reminders because they start no agent runs.
- **Duplicates and losses**:
  - Atomic claim with a token. Finalize is conditional on the token, so a cancel during a send wins.
  - At-least-once delivery with a millisecond duplicate window after a crash.
  - Marks give exactly one digest per day and one note per task per day, safe across restarts and a second process on the same database file.
- **Privacy**:
  - The digest shows text only for reminders whose target is the digest channel or one of its threads, never DM reminders, with no pings.
  - Missed notices and approver-cancel notices go only to the owner by DM (OQ-6, §10).
  - Closed rows are purged after 90 days. Database backups contain masked text, as they already contain messages.

## 7. Tests (fake clock injected; tests/reminders/) and invalidated assertions
- **rules**:
  - normalize: canonical order, duplicates, bad tokens, `monthly:0`, `monthly:32`, `monthly:05` → `monthly:5`;
  - `monthly:31` from Jan 31 gives Feb 28 2027, then Mar 31 (no drift); Feb 29 2028 in a leap year;
  - `monthly:29` in Feb 2027 gives Feb 28;
  - weekdays across a weekend; `weekly:mon,thu`;
  - inclusive first occurrence today;
  - `parse_local` refuses `2027-02-29T09:00`, accepts `2028-02-29T09:00`, refuses offsets and seconds;
  - a UTC round-trip for Bangkok 00:30 that lands on the previous UTC day.
- **tool**:
  - every error token in order;
  - window edges at 59 s, 60 s, 365 d and 365 d + 1 min;
  - masking a planted token; control characters and zero-width characters removed;
  - a mention not in the message; bot mention dropped; non-member refused; 6 mentions refused by the schema;
  - DM with mentions refused; approval, admin and settings channels refused;
  - a tainted run with mentions refused; a tainted self-only create accepted (OQ-2, §10); the `voice_note` trigger refused;
  - initial returns `[]` when off and `[]` for a fired persona.
- **claim**:
  - two concurrent ticks against one database each claim disjoint rows;
  - a cancel during sending means the finalize UPDATE updates 0 rows and the row stays cancelled;
  - lease recovery after 120 s; a crash loop gives up after 3 attempts;
  - a restart after a simulated crash between send and finalize re-sends once.
- **late and missed**:
  - lateness of 2 min, 23 h 59 m and 24 h 1 m;
  - a recurring row is never set to missed and advances past now;
  - one DM per owner listing several codes.
- **delivery**:
  - `AllowedMentions` users equal `{owner} ∪ mentions` and everyone/roles are False;
  - `@everyone` and `<@123…>` in the text are defused;
  - a channel removed from the allowlist gives `failed:target_not_allowed`;
  - an owner who left the guild gives failed;
  - 5xx retries at 60 s and 300 s, then the one-off fails or the recurring row advances.
- **task due**: tomorrow, today and overdue labels; one note per task per day across a restart; the thread-to-tasks-channel fallback; the human creator pinged and an agent creator not pinged; the window edges.
- **digest**: off when `none`; once per day; DM reminders and other channels are summarised only.
- **settings**: the digest value accepts `none` and an allowlisted id; refuses `hq`, the approval, settings and admin channels, and a non-allowlisted id; the seeds.
- **commands**: list shows only the caller's own rows; cancel by the owner, cancel by an approver (one owner DM sent; a failed DM only logged), a non-approver gets DENIED, an approver lookup exception gets DENIED.
- **migration**: `test_sql_equals_spec` for 0011, reading the spec section with the heading "### 5.1 Migration 0011" (document must keep that heading text stable); CHECK violations; no forbidden words.

### 7.1 Invalidated assertions
- `tests/test_migration_0008.py:53`: old `... == n7` ("table count unchanged" after migrating to HEAD). It must become `== n7 + 2`, or the fixture must migrate only to 0008.
- No other test asserts the table count, the `Now:` format, EXTENSIONS order (the code-ext index is kept) or `_TOOL_SEEDS` (untouched).

## 8. Open questions and enable order
### 8.1 Open questions (drafting defaults; answered in §10)
- OQ-1: `reminders.task_due` seeds `on` under the master switch `reminders.enabled=off`. This satisfies both "task due on" and "seeded off until Gate 2". Seed it off instead?
- OQ-2: Tainted runs, including any run with an attachment or link preview, cannot create reminders. A user must ask again in a plain message. Alternative: allow self-only reminders with no mentions in tainted runs.
- OQ-3: Digest scope is the digest channel and its threads only; other channels are counted, not listed. Alternative: list all channel reminders, with times only.
- OQ-4: Should task due notes include tasks due today? The draft includes them; the design names only tomorrow and overdue.
- OQ-5: Windows: digest 08:00–11:59 and task due 09:00–20:59. If the bot is down for the whole window, that day's post is skipped.
- OQ-6: An approver who cancels someone else's reminder sends no notice to the owner.
- OQ-7: Should the weekday be added to the system prompt `Now:` line? It is drafted as yes.

### 8.2 Enable order (after Gate 2)
Set `reminders.enabled on`. `task_due` is already effective by its seed. Set `digest_channel` when the owner picks a channel.

## 9. Book chapters affected
data.md (0011, 24 tables), modules/core.md (`core/reminders/`, engine offer, `send_notice`, `mention_ids`), operations.md (settings, enable order), architecture.md (folder map, status), 00-INDEX.md (status, Docs Map row for the spec).

## 10. Main-thread answers (2026-11-30)
- **OQ-1**: keep `reminders.task_due` seeded `on` under the master switch `reminders.enabled` (off until Gate 2). Rules in §3.6 and §5.6 unchanged.
- **OQ-2**: tainted runs may create self-only reminders (no mentions; `deliver` here or dm). Mentions in a tainted run → `tainted_run`. Applied in §3.3 step 3, §6 (Tainted runs) and §7 (tool tests). Gate 1 may override.
- **OQ-3**: digest scope as drafted (digest channel and its threads listed; other channels counted; DM reminders never listed). §3.7 unchanged.
- **OQ-4**: include tasks due today, label วันนี้. §3.6 unchanged.
- **OQ-5**: windows as drafted (digest 08:00–11:59, task due 09:00–20:59). §3.1 unchanged.
- **OQ-6**: when an approver cancels someone else's reminder, DM the owner once with `RM-n was cancelled by an approver`; a failure is only logged (`reminder.cancel_notice_failed`). Applied in §3.8, §5.8, §6 (Privacy) and §7 (commands). Thai wording for this DM is not decided; the English text is used until the owner supplies it.
- **OQ-7**: yes, add the weekday to the `Now:` line (`now.strftime('%Y-%m-%d %a %H:%M')`, §1). F-R9 records the current format without weekday.
- **Owner decision 2026-11-30**: no per-person or per-day caps (already reflected in §3.1, §6 and §7).


## 11. Gate 1 conditions (binding)
Gate 1 (docs/security/2026-11-30-gate1-task066.md) approved with conditions G066-01..11; they override this spec where they differ, including the §5.1 DDL fixes (G066-09: `IS` comparisons for function CHECKs, integer-only mention_ids). Builders read that report's findings and its spec-correction notes before coding. Functional consequence the owner was told: in busy channels runs start tainted, so mentions are refused there (self-only reminders still work).
