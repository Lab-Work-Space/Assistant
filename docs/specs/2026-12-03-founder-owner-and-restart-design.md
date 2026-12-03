# Founder role as owner, and a founder-only restart command — design (TASK-081)

Owner request 2026-12-03: owner-only features should belong to everyone with the Founder role (today a single `OWNER_DISCORD_USER_ID`, unset, so `screen_capture` returns `owner_not_configured`); and founders should be able to restart the bot from Discord.

## Contents
- Facts · Intent · Decisions · Constraints · Non-goals · Left to the sa spec

## Facts (2026-12-03)
- `core/config.py`: `OWNER_DISCORD_USER_ID` (int, optional, unset in .env.local) and `FOUNDER_ROLE_NAME` (default "Founder").
- Owner checks read `owner_discord_user_id`: `tools/screen/capture/tool.py` (run gate and on_decision approve gate) and `core/approvals/service.py` (owner decide gate for HQ cards).
- `core/voice/session.py` already resolves the Founder role by name (exactly one, not managed, not @everyone) with `founder_role_id` / `is_founder(member)` and warns on missing/ambiguous roles.
- Founder role has Administrator; members today: two founders. Guild has an approver role (AI-Admin) for approval cards.
- The dev-Mac bot now runs under a LaunchAgent (`local.employee.bot`, KeepAlive, ThrottleInterval 30): a clean process exit is restarted by launchd within ~30 s. The VPS runs under systemd (`deploy/employee.service`).

## Intent
Any founder can do what "the owner" can do, without one hard-coded id; founders can restart the bot from Discord when it misbehaves.

## Decisions
- D1 Owner = member of the guild's Founder role (resolved by `FOUNDER_ROLE_NAME` with the same safety rules as voice: exactly one match, not managed, not @everyone). `OWNER_DISCORD_USER_ID`, when set, stays an additional owner (backward compatible). If the role cannot be resolved and no id is set, owner-only features keep refusing (fail closed).
- D2 Share one resolver for owner checks (screen_capture run/approve, approvals owner gate) instead of separate copies; voice may keep its own or reuse it — sa decides.
- D3 New slash command `/restart` (founders only): replies ephemerally, writes an audit/log line with the actor, posts one admin line, then shuts the process down cleanly with a non-zero/clean exit so the supervisor (LaunchAgent locally, systemd on the VPS) starts it again. Optional confirmation step (button) to avoid accidental restarts — sa decides.
- D4 Rate limit: at most one restart per few minutes; refuse while a restart is already in progress.

## Constraints
- Founder check uses the server-resolved member roles of the interaction, never message text.
- No new dependency; no migration unless an audit table needs it.
- Tests: founder allowed / non-founder refused / role missing fails closed / id fallback; restart only for founders, audited, rate limited, triggers the existing shutdown path.

## Non-goals
- Restarting other services (SearXNG), updating code (git pull), or remote shell from Discord.

## Left to the sa spec
- Where the resolver lives, how on_decision (approval click) checks founder membership, exact exit code for launchd/systemd restart semantics (KeepAlive true restarts on any exit; systemd `Restart=` setting must be checked), confirmation UX, audit row, error tokens, tests, live probes.
