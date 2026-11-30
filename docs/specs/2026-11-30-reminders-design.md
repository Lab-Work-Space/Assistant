---
title: "Reminders and appointments (design)"
date: 2026-11-30
status: approved by owner 2026-11-30 ("ทำให้เลยได้ไหม"; defaults chosen by the main thread)
prd: docs/prd/2026-11-23-ai-team-prd.md (§1 row 4 backlog)
task: TASK-066
---

# Reminders and appointments (design)

## Contents
- 1. Intent
- 2. Goals, non-goals, anti-goals
- 3. Approaches
- 4. Design
- 5. Defaults chosen by the main thread
- 6. Left to the spec

## 1. Intent
The team has no way to note an appointment and be reminded in Discord. Google Calendar (via MCP) can hold events, but its alerts go to email or phone, not to the team chat; tasks have due dates but nobody is reminded. The owner asked for a reminder and appointment system ("ระบบแจ้งเตือน แบบจดบันทึกนัดหมาย") and approved building it right away.

## 2. Goals, non-goals, anti-goals
Goals:
- A member asks any persona in natural Thai or English ("เตือนประชุมลูกค้าพรุ่งนี้บ่ายสอง ก่อน 30 นาที") and the reminder is stored and delivered on time in Discord.
- One-off and recurring reminders (daily, weekdays, weekly, monthly).
- List and cancel by command and through the agent.
- Task due reminders: a daily note for tasks due tomorrow and overdue tasks.
- Optional morning digest of today's appointments in a configured channel.

Non-goals:
- Replacing Google Calendar; the agent can still create calendar events through the existing Google MCP when asked.
- Reminders that run agent actions (a reminder only posts a message).

Anti-goals:
- Duplicate or lost reminders across restarts.
- A reminder used to spam: mass mentions, @everyone, or posting into channels the bot is not allowed in.
- Reminder text changing what an agent does (it is stored and posted as data).

## 3. Approaches
| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Reminders table in the bot DB, a scheduler loop in the bot process (tick every 30 s, atomic claim), an agent tool and `/remind` commands. | Small, reuses DB, sinks, allowlist, masking; works on the Mac and the VPS. |
| B | Store everything as Google Calendar events and poll Calendar. | Depends on Google, polling quota and calendar scopes; alerts still need our own scheduler. |
| C | OS cron or launchd jobs. | Not portable to the VPS design, no per-user state, hard to cancel. |

## 4. Design
- Table `reminders` (migration): id, code, owner human id, created_by persona, channel/thread or DM target, text (masked, ≤ 500), next_at (UTC), timezone Asia/Bangkok, recurrence rule, status (active, done, cancelled, missed), mentions (explicit user ids), timestamps.
- The agent turns natural language into ISO local time and recurrence; the tool validates (future, ≤ 1 year ahead, ≥ 1 minute ahead) and stores it.
- Scheduler: every 30 s claims due rows with one UPDATE … RETURNING, posts, then advances recurring rows or marks one-off rows done. After downtime, rows overdue by ≤ 24 h are delivered marked late; older ones are marked missed and reported to the owner of the reminder.
- Delivery goes to the channel or thread where it was set (must still pass the allowlist), or by DM; mentions only the requester and explicitly named members; never @everyone/@here/roles.
- Commands `/remind list` and `/remind cancel code:` (own reminders; approvers may cancel any).
- Task due reminders and the morning digest run from the same scheduler, controlled by settings.

## 5. Defaults chosen by the main thread
- Anyone in an allowlisted channel or DM may set reminders for themselves and may mention other members by name; at most 5 mentions per reminder.
- Caps: 50 active reminders per person; 200 deliveries per day per process.
- Task due reminders on (posted in the task's thread or the tasks channel); morning digest off until the owner sets a channel.
- All new switches follow the usual rule: seeded off, the owner enables after Gate 2.

## 6. Left to the spec
Exact schema and migration, recurrence rule format, claim SQL, tool schema, settings keys, digest format, Thai time phrasing guidance in the tool description, tests and probes.
