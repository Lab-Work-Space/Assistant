# Founder role as owner, and a founder-only restart command — spec (TASK-081)

Design: docs/specs/2026-12-03-founder-owner-and-restart-design.md. Requires security gate.

## Contents
R · 1 Module · 2 Actors · 3 Logic (3.1 resolver, 3.2 call sites, 3.3 /restart) · 4 Diagram · 5 Contracts · T Tests · P Live probes · 6 Security · 7 Open questions · 8 Book · 9 Gate 1 conditions

## R Requirements
- R1 Owner = member of the Founder role (fresh `fetch_member`) or the user in `OWNER_DISCORD_USER_ID` (optional, no lookup).
- R2 One resolver for all three owner checks: screen_capture run, approvals decide gate, screen_capture on_decision.
- R3 Fail closed: unresolvable role, fetch error or non-Discord actor = not owner.
- R4 `/restart` is owner-only: confirm, rate-limit, audit, log, one admin line, then the existing shutdown path, exit code 75.
- R5 No new dependency, no migration.
- R6 Voice keeps its own resolver (`resolve_founder` blanks the name while VOICE_FOUNDER_FOLLOW=false, and the voice manager exists only with voice enabled).

## 1 Module
core/discord/approver.py, core/approvals/service.py, tools/screen/capture/tool.py, core/discord/commands.py, core/discord/client.py, core/__main__.py.

## 2 Actors and boundaries
Founder, other members, Discord API (roles from the server). Supervisors: launchd `local.employee.bot` (KeepAlive true, ThrottleInterval 30), systemd `employee.service`. Only the interaction user id is trusted input; roles always from `guild.fetch_member`; message text never used.

## 3 Logic
### 3.1 Resolver (`DiscordRoleApproverPolicy`, core/discord/approver.py)
- Constructor gets 4th arg `founder_name: str = ""`; client.py setup_discord passes `ctx.config.founder_role_name`. Existing 3-arg calls keep working (founders off).
- `founder_role_id() -> int | None` (sync, resolved every call, no cache): None if guild None or name blank (no log). `hits = [r for r in g.roles if r.name == name]`; valid only if `len(hits) == 1`, `not hits[0].managed`, `hits[0].id != g.id`, `hits[0].permissions.administrator`. Otherwise `log.write_log("approvals","owner.founder_role_unresolved","WARNING",matches=len(hits))` and None.
- `async is_founder(actor) -> bool`: False if `actor.kind != "discord"`. In try: `rid = self.founder_role_id()`; None → False; `m = await guild.fetch_member(int(actor.user_id))`; return `not m.bot and any(r.id == rid for r in m.roles)`. Any exception → log `approval.policy_error` (as is_approver) and False.
- core/approvals/service.py replaces `_is_owner` with:
```python
async def is_owner(cfg, policy, actor) -> bool:
    """TASK-081: OWNER_DISCORD_USER_ID (no lookup) or a fresh Founder-role check; anything else is False."""
    if actor is None or actor.kind != "discord":
        return False
    owner = getattr(cfg, "owner_discord_user_id", None)
    if owner is not None and actor.user_id == str(owner):
        return True
    fn = getattr(policy, "is_founder", None)  # DenyAll / CLI / test policies have none: id only
    try:
        return fn is not None and bool(await fn(actor))
    except Exception:
        return False
```

### 3.2 Call sites
- a) `PgApprovalService.decide`: after the `is_approver` check, before the transaction: `own = action == "approve" and await self.pool.fetchval("SELECT kind FROM approvals WHERE id=?1", aid) == "screen_capture" and await is_owner(self.cfg, self.policy, actor)`; pass `int(own)` as ?6 instead of `int(_is_owner(...))`. The SQL clause `(kind != 'screen_capture' OR ?2='rejected' OR ?6=1)` stays authoritative. `deny("owner_only")` path unchanged.
- b) tool.py `run`:
```python
owner, pol, a = getattr(app.config, "owner_discord_user_id", None), getattr(app, "approver_policy", None), t.human_actor
if owner is None and (not hasattr(pol, "founder_role_id") or pol.founder_role_id() is None):
    raise ToolErr("owner_not_configured")
if not (t.trigger == "human_message" and t.origin == "discord" and a is not None and a.user_id == str(t.human_user_id)
        and await is_owner(app.config, pol, a)):
    raise ToolErr("owner_only")
```
- c) tool.py `on_decision`: `dby = claimed["decided_by"] or ""`; `own = dby.startswith("discord:") and await is_owner(app.config, getattr(app, "approver_policy", None), Actor("discord", dby[8:]))`; in the `bad` chain `or (None if own else "decider")`. Fresh re-check at capture time; role lost in the claim window → `refused:decider`.

### 3.3 /restart
- Register one top-level command in `register_commands` (growth_commands `discord.slash_command(...)` + `add_application_command` pattern): `name="restart"`, `description="Restart the bot (founders only)"`, `default_member_permissions=discord.Permissions(administrator=True)` (UI only; drop if the pinned py-cord rejects it), one required option `confirm: discord.Option(str, "pick restart to confirm", choices=["restart"])`. Not a button (Router answers unknown custom_ids with BUTTON_INACTIVE).
- `cmd_gate` runs first; handler `restart(app, interaction, confirm)` in commands.py:
  1. `actor = await _start(app, interaction, "restart")`; None → stop.
  2. `confirm != "restart"` → `_deny_log(reason="unconfirmed")`, `_say(RESTART_UNCONFIRMED)`.
  3. `not await is_owner(app.cfg, app.ctx.approver_policy, actor)` → deny `not_owner`, `_say(RESTART_DENIED)`.
  4. `getattr(app, "restarting", False)` → deny `in_progress`, `_say(RESTART_IN_PROGRESS)`; else `app.restarting = True` (no await between test and set).
  5. `row = await app.ctx.db.fetchrow(RESTART_SQL, actor.ref)`; exception → `app.restarting = False`, deny `audit_failed`, `_say(RESTART_UNAVAILABLE)`; `row is None` → `app.restarting = False`, deny `cooldown`, `_say(RESTART_COOLDOWN)`.
  6. `app.exit_code = RESTART_EXIT` (`app.refusal` stays None).
  7. `try: await _say(interaction, RESTART_OK)` / `except Exception: pass`.
  8. `app.log.write_log("commands","bot.restart","WARNING",by=actor.ref,exit=RESTART_EXIT)`.
  9. `await app._admin_line(f"restart: by {actor.ref} on {socket.gethostname()}")` (direct, not via the log tap).
  10. `app._restart_task = asyncio.ensure_future(app.shutdown())` (same path as SIGTERM).
- Then `run()` returns via `_closing`, amain returns 75 (`_refuse(app.refusal) if code and app.refusal else code`), finally block stops approvals/reminders/jobs and closes the pool, `sys.exit(75)`.
- `RESTART_EXIT = 75` (EX_TEMPFAIL), `RESTART_COOLDOWN_S = 300` in client.py next to STAGGER_S. `__main__.py` docstring: "Exit: 0 clean, 2 refusal, 75 restart requested (supervisor restarts)".
- Why 75: systemd `Restart=on-failure` + `RestartPreventExitStatus=2` (0 and 2 not restarted; 1 = crash/die). launchd KeepAlive true restarts on any exit; dev-discord.sh `exec`s python so the status reaches launchd. 300 s cooldown stays under systemd `StartLimitBurst=5` / `StartLimitIntervalSec=300`; stored in the DB so it survives the restart.

```python
RESTART_SQL = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
               "SELECT 'tool','bot_restart','call','restart',NULL,NULL,?1 WHERE NOT EXISTS (SELECT 1 FROM audit_log "
               "WHERE scope='tool' AND ref='bot_restart' AND action='call' AND at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-300 seconds')) "
               "RETURNING id")
```

## 4 Diagram
```mermaid
sequenceDiagram
    participant F as Founder
    participant D as Discord
    participant B as Bot
    participant DB as SQLite
    participant S as Supervisor
    F->>D: /restart confirm:restart
    D->>B: interaction (user id)
    B->>B: cmd_gate, _start
    B->>D: fetch_member(user id)
    D-->>B: roles
    alt not owner / in progress
        B-->>F: ephemeral refusal
    else owner
        B->>DB: INSERT ... WHERE NOT EXISTS (300 s)
        alt no row
            B-->>F: ephemeral cooldown
        else row
            B-->>F: RESTART_OK
            B->>D: admin line
            B->>B: shutdown(), exit 75
            S->>B: relaunch
        end
    end
```

## 5 Contracts
- Strings (commands.py, bilingual):
  - RESTART_OK = "Restarting now; back in about a minute. / กำลังรีสตาร์ท จะกลับมาในราว 1 นาที"
  - RESTART_DENIED = "Only founders can restart the bot. / เฉพาะ Founder เท่านั้นที่รีสตาร์ทบอทได้"
  - RESTART_COOLDOWN = "The bot restarted less than 5 minutes ago; try later. / เพิ่งรีสตาร์ทไปไม่ถึง 5 นาที โปรดรอสักครู่"
  - RESTART_IN_PROGRESS = "A restart is already in progress. / กำลังรีสตาร์ทอยู่แล้ว"
  - RESTART_UNAVAILABLE = "Restart unavailable; check the log. / ยังรีสตาร์ทไม่ได้ โปรดดู log"
  - RESTART_UNCONFIRMED = "Pick confirm: restart. / โปรดเลือก confirm: restart"
- Log tokens: `commands/command.denied` kind=restart reason ∈ {origin, unconfirmed, not_owner, in_progress, cooldown, audit_failed}; `commands/bot.restart`; `approvals/owner.founder_role_unresolved` matches=n.
- Tool tokens unchanged (`owner_not_configured` = id unset and role unresolvable; `owner_only`); on_decision `refused:decider` unchanged.
- Audit: ('tool','bot_restart','call','restart',NULL,NULL,'discord:<id>') for accepted restarts only.
- No config keys, no schema change. Update .env.example comment (FOUNDER_ROLE_NAME also grants owner rights) and docs/helper/setup.md owner note.

## T Tests (no existing assertion invalidated: test_tool_screen_capture.py owner_not_configured/not_approver cases, test_tool_catalog*.py id fast path, test_discord_approver.py 3-arg, voice tests, test_coexist.py)
- T1 founder_role_id: one valid admin role → id; 0 / 2 matches, managed, @everyone, no administrator → None + warning; blank name → None no log; guild None → None.
- T2 is_founder: with role True; without False; bot member False; fetch raises → False + approval.policy_error; cli actor False.
- T3 is_owner: id match True without calling is_founder; founder True; policy None False; is_founder raising False.
- T4 run: id None + policy (founder_role_id=7, is_founder True) → card filed; non-founder → owner_only; founder actor with human_user_id mismatch → owner_only; role unresolvable + id None → owner_not_configured.
- T5 decide: founder approver approves screen card → approved; non-founder approver → not_approver + refuse audit row; generic card → is_founder called 0 times.
- T6 on_decision: founder still in role → done; role removed before capture → refused:decider, nothing captured.
- T7 /restart founder: RESTART_OK; one audit row; admin line "restart: by discord:<id> on <host>"; exit_code 75; shutdown once.
- T8 non-founder / role unresolvable: RESTART_DENIED, no audit row, exit_code 0, no shutdown.
- T9 call row < 300 s on a fresh app → RESTART_COOLDOWN, restarting reset; aged to -301 s → accepted.
- T10 restarting True → RESTART_IN_PROGRESS, no row; DB raise → RESTART_UNAVAILABLE, flag cleared.
- T11 wrong guild / bot user → origin refusal, no fetch.
- T12 amain with fake app run → 75 and refusal None → returns 75 (tests/test_discord_layer.py harness).

## P Live probes (dev Mac)
- P1 founder /restart → ephemeral reply, #bot-log restart line, "online:" within ~60 s; `launchctl print gui/$(id -u)/local.employee.bot` shows last exit code 75, runs +1.
- P2 repeat within 5 min → cooldown.
- P3 non-founder → denied, `command.denied reason=not_owner`.
- P4 both founders hold AI-Admin; screen_capture as founder with OWNER_DISCORD_USER_ID unset → card → approve → capture.
- P5 (VPS later) `systemctl show employee -p ExecMainStatus -p NRestarts` → 75, +1, active.

## 6 Security (for Gate 1)
- Roles from fresh fetch_member, never cached; every error path False.
- Name spoofing: a role named "Founder" created by someone with Manage Roles is blocked by the administrator requirement (Discord does not let users grant permissions they lack). A duplicate name disables owner rights (DoS only).
- Restart cannot be triggered from message text: cmd_gate allowlist, confirm option, atomic DB cooldown, in-process flag.
- Admin lines/reply carry no user text.
- Residual: an attacker who becomes a founder can restart at most once per 5 min (availability).

## 7 Open questions (defaults chosen)
- OQ1 decide/needs_human_trigger still require the approver role (AI-Admin) in addition to owner — keep; P4 checks both founders hold it.
- OQ2 /restart accepts legacy OWNER_DISCORD_USER_ID too — yes.
- OQ3 DB down → refuse restart (fail closed).
- OQ4 administrator requirement on Founder role — on.

## 8 Book
modules/core.md (owner resolver, /restart), operations.md (exit 75, FOUNDER_ROLE_NAME meaning, LaunchAgent, slash commands).

## 9 Gate 1 conditions
Verdict CONDITIONAL_APPROVE (docs/security/2026-12-03-gate1-founder-owner-and-restart.md). OQ1 keep, OQ2 yes, OQ3 refuse, OQ4 on (required, not sufficient).
- G1T081-01 [Medium] `on_decision` audit actor = `claimed["decided_by"]` (today `f"discord:{owner}"` → `discord:None` with founders only). Test: T6 with id unset, call row actor = founder ref.
- G1T081-02 [Low] RESTART_SQL subquery adds `AND actor GLOB 'discord:*'`; interval from `RESTART_COOLDOWN_S` (one source). Test: 10 s old `agent:x` bot_restart row does not block a founder.
- G1T081-03 [Low] Steps 6-9 in try/finally so step 10 always runs after the row insert; step 4 also refuses `in_progress` when `app._closing`. Tests: `_admin_line` raising RuntimeError → shutdown once, exit_code 75; `_closing` True → RESTART_IN_PROGRESS, no row, exit_code unchanged.
- G1T081-04 [Low] Step 10 arms a daemon `threading.Timer(RESTART_DEADLINE_S≈60, os._exit, (75,))` (exit fn injectable). Test: never-returning shutdown → fake exit(75) fires.
- G1T081-05 [Low] T12 also: `_persona_failed` during the restart shutdown cannot turn 75 into 2.
- G1T081-06 [Low, ops] Live probe P6: roles with Manage Roles/Administrator and their holders vs Founder/AI-Admin position; pass if only founders hold them or Founder is above every such non-founder role. operations.md: assigners of Founder are effectively owners; any founder can request/approve a screen capture of the bot host; duplicate Founder name disables owner rights.
- G1T081-07 [Low] T5/T6 on real decide/CLAIM SQL, T7-T10 via the registered handler and real RESTART_SQL on a migrated DB (rule 29). Gate 2 greps `owner_discord_user_id|_is_owner`: reads only in `is_owner` and the run `owner_not_configured` check.
- Wording fix §3.3: dev-discord.sh `exec`s inside a `run() ( )` subshell; exit 75 still reaches launchd via `set -e`.
