---
title: "Security Gate 1 — TASK-082 daily spend summary and alert (phase 1)"
date: 2026-12-03
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-03-spend-report-spec.md
---

# Security Gate 1 — TASK-082 spend report

## Contents
1 Verdict · 2 Scope · 3 Q-3 decision · 4 Conditions · 5 Checked and fine · 6 Residual risk · 7 Missing context

## 1 Verdict
CONDITIONAL_APPROVE. Build may start; Gate 2 verifies G1T082-01..08.

## 2 Scope
Spec §1-§8 against core/budget/{guard,repo,prices,ext}.py, core/discord/notifier.py (`budget_view`, `_loop_actor`, `_say`), core/reminders/service.py (`_barred`, `_digest`, `_post_task`), core/reminders/rules.py (`defuse`), core/discord/sinks.py (`send_notice`), core/discord/client.py (`_admin_line`), core/discord/allowlist.py (`channel_ok`), core/settings/service.py (`validate_channel`, `reminders.digest_channel`), migrations 0001 (budget_notices), 0009, runner.py.

## 3 Q-3 decision
Both `/budget month` and `/budget view` become approver-only (origin check plus a fresh `is_approver`).
Reason: §6 limits the pushed summary to admins and the private Founder room, but `budget_view` has no origin or approver check. Any guild member could pull the same per-agent spend on demand, and `/budget month` would add month-to-date totals. Cost accepted by this gate: existing `/budget view` behaviour changes and tests/test_discord_budget.py must be updated. The budget stop notices have been dormant since TASK-067, so non-approvers lose little.

## 4 Conditions
- **G1T082-01 (High) Migration keeps the claim key.** 0013 rebuilds budget_notices with `PRIMARY KEY (agent_id, day, level)`, `STRICT`, `CHECK (day = date(day))` and the `sent_at` CHECK exactly as in 0001; only the `level` CHECK list grows. Without the PK, `ON CONFLICT DO NOTHING RETURNING` always inserts and R-5/R-9 post every 60 s. T-13 adds: a duplicate `('_spend', D, 'summary')` insert returns None.
- **G1T082-02 (Medium) Approver helper for /budget.** Do not reuse `_loop_actor` as-is: it refuses when `ctx.loopguard is None` and logs `loop.command_refused`. Extract the origin + `is_approver` part (fail closed on exception) into a shared helper. /budget uses it with its own refusal code (`budget.command_refused`, by=actor ref, reason). T-12 covers a non-approver refused, a non-guild origin refused, and an approver allowed, for both month and view.
- **G1T082-03 (Medium) Sanitise display text.** No-ping sends stop pings but not markdown or masked-link injection in a Praw-authored message. Every `agent_id` and model key passes `defuse()` (core/reminders/rules.py) after a 64-char cap and after newlines and control characters are removed. T-9 extends to `[x](https://e.x)`, `**`, a newline and a 200-char id, for both summary and `/budget month`.
- **G1T082-04 (Medium) Snowflake target must be private.** At use, also require `not ch.permissions_for(ch.guild.default_role).view_channel` (threads: check the parent). Failure → `target_not_allowed`, then the admin fallback. Reason: when the allowlist is full (`channel_ok` True for every channel), `validate_channel` accepts public channels, and financial totals would go to every member. T-7 adds a public-channel case.
- **G1T082-05 (Low) Re-validate the stored value before the claim.** Each tick, run the stored `spend.report_channel` through the same validator as `/setting`. If it is unparseable or now invalid, use `admin` and log `spend.post_failed error=target_not_allowed`. It must never raise after the claim, or the day's post is lost.
- **G1T082-06 (Low) Bound the whole delivery.** Wrap `deliver()`, including the `_admin_line` path and the fallback, in one `asyncio.wait_for` (≤ 60 s) so a rate-limited System send cannot stall the loop. Timeout → `spend.post_failed error=timeout`; the claim stays.
- **G1T082-07 (Low) /budget month reply.** Use the existing `_say` (masked, 2000 chars, ephemeral). Its text carries only defused names and numbers (G1T082-03). No `ref`, no prompt, no thread link.
- **G1T082-08 (Low) Settings audit.** Both keys are written only through `SettingsService.set` (approver-only /setting, audited). Add no other writer, and no env override.

## 5 Checked and fine
- Praw never reaches #bot-log: the `admin` value is routed to `_admin_line` (System, `AllowedMentions.none()`); `validate_channel` rejects the admin and settings ids; `_barred` re-checks at use (approval/admin/settings, id or parent, `channel_ok`).
- Pings: `send_notice(part, ())` sends `users=[]`, `roles=False`, `everyone=False`, masked, embeds suppressed.
- Queries are parameterised aggregates, never select `ref` or content, and use `usage_day_idx`. Output size is bounded (top 8 models, top 5 agents, split at 2000).
- At most once: claim before send; crash loss accepted and documented. Each distinct threshold alerts once per day, and only an approver can change it. budget_notices is dormant (repo.py docstring), so the rebuild has no live-data risk. The runner wraps each file in `BEGIN IMMEDIATE`.
- Logs: codes and numbers only. The `_admin_line` file fallback writes the text, but logsystem.py masks it, and the text has no secrets.
- Supply chain: no new dependency. Native memory and containers: N/A (Python, LaunchAgent).

## 6 Residual risk
- Estimates differ from the bill (P-SP5). The labels say so.
- A spend alert can lag by a running job's length (R-12). It is a notice, not a control.
- An approver can still choose a private channel with broad membership. This is owned by the approver and audited.

## 7 Missing context
No `<PROJECT_ROOT>/.claude/rules/`; the project Book index was not read (the brief listed exact inputs).
