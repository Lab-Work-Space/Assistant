---
title: "Department huddles: AI personas talk in department channels (spec, TASK-068)"
date: 2026-11-30
status: "ready for Gate 1"
---

# Department huddles: AI personas talk in department channels (spec, TASK-068)

Plan ref: none (TASK-068 brief); builds on docs/specs/2026-11-30-no-budget-loop-breaker-spec.md §9 OQ-1.
Target template: freeform (Contents first).
Status: ready for Gate 1. REQUIRES SECURITY GATE 1. The owner answers of 2026-11-30 are in §10 and are already applied in §1 to §7.

## Contents
1 Module · 2 Actors and boundaries · 3 Detailed logic (D1 to D7) · 4 Mermaid diagrams · 5 Data, API and error contracts · 6 Security and privacy · 7 Open questions (answered) · 8 Tests and Gate 1 notes · 9 Book chapters affected · 10 Owner answers (2026-11-30)

## 1. Module
TASK-068 "Department huddle". It reuses the brainstorm Orchestrator (core/tasks/brainstorm.py) and adds no new engine trigger.

## 2. Actors and boundaries
- Humans in an allowlisted department channel or its huddle thread. Anyone in the department channel may start a huddle (owner OQ-5).
- Personas: department members, with the head as owner. A persona joins a huddle only when it is in the department or is named as an extra participant (owner OQ-1). Praw (`intake_persona`) joins only when a starter names it.
- Trust: persona text is untrusted input to the next persona. Only the human's own text comes from a human. Threads are created only under an allowlisted parent (threads.py:64).

## 3. Detailed logic and flows

D1 Trigger model (recommendation: orchestrated huddle, not `agent_message`)
- Reuse `Orchestrator.start/_loop` with trigger `brainstorm_turn`. That trigger is already in AGENT_TRIGGERS (loop.py:10), in `_SOURCE` (engine.py:19) and in usage purpose `brainstorm`. Result: no Trigger Literal change (interfaces.py:11) and no migration.
- Keep the bot and persona drop at reply_gate.py:165 and client.py:308 unchanged. A free-form `agent_message` would turn every persona post into a trigger: it changes the mention rules and creates an open-ended injection chain.
- Delete the reserved comment at loop.py:10. Do not add `agent_message`.

D2 Start
- (a) Human: new `/huddle start topic:<1-200> [extra:<persona id>] [extra2:<persona id>]`, run in a channel mapped by `dept.channel.<code>` (the channel itself, not a thread). Up to 2 extra participants (two options because Discord allows one value per option name; still at most 6 in the roster). Refuse in any other channel with `not_dept_channel`.
- (b) Persona: `brainstorm_start` gets an optional `dept` field (slug or code). `participants` becomes optional, and one of the two is required. A head names cross-department participants in `participants`.
- Only the department head may start through `brainstorm_start`, and only in an untainted run (owner OQ-5).
- Channel for a persona start: `dept.channel.<code>` if mapped; otherwise today's rule (brainstorm.py tool :23).
- `brainstorm_start` refuses when `ctx.tainted` → `tainted_run` (same pattern as task.py:23). It still refuses inside BLOCKED triggers.

D3 Roster (computed at start)
1. The head, from `settings.head(code)`.
2. Other personas whose `p.dept == slug` and that are not disabled, sorted by id.
3. Praw (`intake_persona`) only when a starter named it as an extra or in `participants`. It is never added automatically (owner OQ-1).
4. The named extras: `extra` and `extra2` from `/huddle start`, or the `participants` list from `brainstorm_start`.
5. Truncate to 6. This is the DB CHECK in 0001_phase1.sql:44. Log `huddle.roster_truncated`. Named extras come last in the order, so a full department drops them first.
6. If fewer than 2 members remain, refuse with `invalid_participants` and a hint to add `extra`. A one-person department therefore never starts alone.
- Owner = head, or ids[0] when there is no head.
- Fact: every department except dev has exactly 1 persona; dev has 6 including Tek. Dev never adds Praw, because Praw would be a seventh member.

D4 Turns
- Round robin, unchanged. Each turn's `AgentRequest` gets `start_tainted=True`, closing a taint gap that exists today.
- `tools_override` stays the knowledge reads plus `brainstorm_end` for the owner only (brainstorm.py:70). A non-None override already skips the MCP, artifact, code, builtin and reminder offers (engine.py:131-145).
- `human_user_id=None`, so every `needs_human_trigger` tool is refused (registry.py:71).
- Owner turn text adds one line: "When the team agrees or the topic is covered, call brainstorm_end." No consensus classifier (it would cost an LLM call per turn).

D5 Humans in an open huddle thread
- New branch in `ReplyGate.handle`, after `lg.human(ch.id)` (:173). If `Repo.by_thread(ch.id)` is kind `brainstorm` with status `open` and there is no Tier-0 mention or reply-to-persona:
  - push the message to the buffer,
  - log the rule `huddle_context`,
  - return.
- The text reaches the next turn through `port.history` as `human:<name>` untrusted context (threads.py:100). This resets R1 and R2 and clears a paused scope.
- With a Tier-0 mention, today's `human_message` path runs, out of turn and under normal rules.

D6 Stop conditions (no turn cap; no automatic stop for a quiet huddle)
- The owner calls `brainstorm_end`, then the summary runs.
- `/huddle end` inside the thread, by any non-bot human there (ending only cuts cost). It runs `begin_summary(row,'cancelled')`. If `lg.blocked(thread)`, it runs `orch.cancel` instead and posts the closed embed itself, because the loop sits in `wait()` and would never see the change.
- 2 consecutive errors abort the huddle (existing).
- Loop breaker: R1 repeat pauses the scope; R2 human gap is seeded 0 (off) and never pauses, so a quiet huddle is not stopped (owner OQ-3); R3 spend pauses globally.
- Pause timeout (new; applies only after a loop-breaker pause, not a turn cap):
  - Change brainstorm.py:80 to `wait_for(lg.wait(tid), PAUSE_CLOSE_S=3600)`.
  - On timeout with only the scope paused: `begin_summary('cancelled')`. With a global pause: `abort('cancelled')` and no summary.
- Restart sweep (new):
  - At startup, set every row with status `open` or `summarising` to `aborted` with close_reason `restart`. The enum value exists but nothing writes it today, so orphan rows stay `open` forever.
  - Post the "Brainstorm closed" embed best-effort.

D7 Alternate flows
- The department has one persona, or none, and the starter names no extra: the start is refused with `invalid_participants` (hint: add `extra`). Praw is included only when named. A department with no persona and no head starts only from named extras, and needs at least 2.
- A participant cannot see the channel: the sink already falls back to Praw with a name prefix (threads.py:2). This fallback is a sink behaviour for display, not roster membership.
- A Discord error at start aborts with `discord_error` (existing).

## 4. Mermaid diagrams
```mermaid
sequenceDiagram
    participant H as Human
    participant G as ReplyGate/Slash
    participant O as Orchestrator
    participant E as Engine
    participant L as LoopGuard
    H->>G: /huddle start topic (dept channel)
    G->>G: channel→dept, roster, allowlist
    G->>O: start(participants, caller=head, kind=human)
    O-->>H: embed + thread
    loop each turn until end
        O->>L: wait_for(wait(thread), 3600)
        O->>E: brainstorm_turn, start_tainted, tools_override
        E->>L: after_turn(R1,R2,R3)
        E-->>H: post as persona in thread
    end
    H->>G: message in thread (no mention)
    G->>L: human(thread) reset
    G-->>O: context via history next turn
    H->>G: /huddle end
    G->>O: begin_summary or cancel
    O-->>H: summary + closed embed
```
```mermaid
flowchart TD
    A["Turn done"] --> B{"status open?"}
    B -- "no: summarising" --> S["Owner summary, close"]
    B -- "no: aborted" --> X["Stop"]
    B -- "yes" --> C{"Loop paused?"}
    C -- "no" --> T["Next speaker"]
    C -- "yes" --> W{"Resumed within 3600 s?"}
    W -- "yes" --> T
    W -- "no, scope pause" --> S
    W -- "no, global pause" --> X
```

## 5. Data, API and error contracts

Settings
- New `dept.channel.<code>`: seed `none`. Value: `none` or a snowflake that passes `validate_channel` (settings/service.py:134) and is not an `approval.channel.*` value.
- Add it to KEYS (settings/service.py:32) and `register_dept` (settings/service.py:35).
- Not seeded from `CHANNEL_SEEDS` (core/approvals/depts.py:10). Those ids are the ✅-approval channels, not chat channels (owner OQ-4). The owner or the main thread sets each mapping.
- Expected chat channels for the mapping (owner): 💬-hr-general, 💬-finance-general, 💬-marketing-general, 💬-sales-general, 💬-it-general, 💬-ops-general. The dev and product equivalents are supplied by the owner.
- Deployment step (owner action, not code): add every mapped channel id to `CHANNEL_ALLOWLIST` (core/config.py:50). Threads are created only under an allowlisted parent (threads.py:64), so an unlisted mapped channel cannot host a huddle.
- Optional: a `channel_chat` parameter on `/dept add`.

`brainstorm_start` schema
- `required: ["topic"]`.
- New optional field `dept`: string, pattern `^[A-Za-z]{2,12}$`.
- `participants` optional. Error `invalid_participants` when neither `dept` nor `participants` is given, or when the roster has fewer than 2 members (D3 step 6).
- Fix the stale description "max 3 agent-initiated per day" and the matching wording in delegation.md:5.

Slash commands: `/huddle start`, `/huddle end`
- `/huddle start` options: `topic` (1-200), `extra` and `extra2` (persona ids, optional, at most 2 extra).
- Errors (ephemeral, bilingual): `not_dept_channel`, `not_in_huddle`, `invalid_participants`, `discord_error`, `not_open`.

Schema and storage
- No migration. 0011 is the head.
- Reuse kind `brainstorm`. `initiated_by_kind` is `human` or `agent`.

Cost visibility
- The closed embed adds a "Tokens" field from `row["tokens_used"]`.
- Per-persona usage is already recorded with purpose `brainstorm`.

Logs (ids only)
- `huddle.started`, `huddle.roster_truncated`, `huddle.ended` (by), `huddle.pause_closed`, `brainstorm.restart_swept`.

## 6. Security and privacy (requires security gate)
- Injection chain: persona and human lines are wrapped untrusted (engine.py:121). Turns start tainted. Tools are a fixed read-only set. No approval, task, MCP, code or reminder tool is reachable. Approvals still require humans.
- Starting needs an untainted run or a human slash command. A tainted persona run cannot spawn huddles. Any human in the department channel may start (owner OQ-5), so the start is not restricted to approvers.
- Knowledge reads inside a public department thread can surface members-only entries. Gate 1 should check the knowledge visibility rules for `brainstorm_turn` (this exists today and is not new). Cross-department extras widen the same exposure, because an extra persona's reads inside the thread follow the same rule.
- Mask: thread and topic names already pass through `mask_secrets` (threads.py:67). Logs never contain text.
- Resource exposure:
  - R2 is seeded 0 (off), accepted by the owner (OQ-3). A quiet or looping huddle is therefore stopped only by the owner, `/huddle end`, the 2-error abort, R1, or R3.
  - R3 at 1000 cents per 10 minutes lets one huddle spend about $60/hour before a global trip. This is the accepted residual risk.
  - Concurrent huddles are unbounded, but the engine semaphore (`agent_max_concurrency`) and R3 still apply.

## 7. Open questions (answered 2026-11-30)
- OQ-1 (one-person department): answered. Praw is not the default second voice. A cross-department persona is named as `extra` (or in `participants`); a one-person department with no extra is refused with `invalid_participants`. See §10.
- OQ-2 (6-participant cap): answered. Keep 6, no migration.
- OQ-3 (R2 human gap): answered. Keep `loop.human_gap_turns` = 0. No automatic stop on a no-human streak. See §10.
- OQ-4 (`CHANNEL_SEEDS`): answered. They are approval channels. `dept.channel` is not seeded from them. See §5 and §10.
- OQ-5 (who can start): answered. Anyone in the department channel can `/huddle start`. Personas start only as head, untainted.
- OQ-6 (3600 s pause-close): answered. Accepted by the main thread. See §10.

## 8. Tests and Gate 1 notes
Extend tests/test_tasks.py, tests/test_loop_breaker.py and tests/test_discord_threads.py with:
- the roster (1-member, dev, truncation, no head),
- `start_tainted` and `tools_override` on turns,
- the tainted start refused,
- the D5 gate branch (no run, `lg.human` called; a mention still replies),
- `/huddle end` both while running and while blocked,
- the pause timeout in both its scope and global branches,
- the restart sweep,
- `dept.channel` validation.

## 9. Book chapters affected
modules/core.md (tasks, gate), operations.md (settings, /huddle), modules/prompts.md (delegation).
Not checked (from the brief): knowledge visibility for `brainstorm_turn` reads, and how `sinks.for_channel` posts for a disabled persona.

## 10. Owner answers (2026-11-30)
- OQ-1 (one-person departments): the second voice is a relevant persona from another department, not Praw. The starter names cross-department participants: a human with `/huddle start ... extra:` (and `extra2:`, at most 2 extra), or the head with `brainstorm_start` `participants`. A one-person department that starts without naming anyone is refused with `invalid_participants` and a hint to add `extra`. Praw stays available only as an explicit choice (named as an extra). Applied in §1, D2, D3, D7, §5.
- OQ-2 (cap): keep the 6-participant cap (no migration). Applied in D3 step 5.
- OQ-3 (quiet huddle): no automatic stop on a no-human streak. `loop.human_gap_turns` stays 0. Stops are: owner `brainstorm_end`, `/huddle end`, 2 errors, loop breaker R1 repetition and R3 spend, and the pause-close timeout (3600 s). The timeout is kept because it only applies after the loop breaker has already paused the run; it is not a turn cap. Applied in D6 and §6.
- OQ-4 (channels): huddles run in each department's 💬-*-general channel (see §5 for the list). `dept.channel.<code>` is the mapping setting; seed `none`; the owner or the main thread sets the ids. Dev and product equivalents are mapped by the owner. The `CHANNEL_SEEDS` ids are the ✅-approval channels and are not used to seed `dept.channel`.
- OQ-5 (who starts): anyone in the department channel can `/huddle start`. Personas start only through `brainstorm_start` as department head, in an untainted run. Applied in §2, D2 and §6.
- OQ-6 (pause-close): 3600 s accepted by the main thread.
- Deployment steps (owner actions, not code): (1) add each mapped 💬-*-general channel id to `CHANNEL_ALLOWLIST`; (2) set `dept.channel.<code>` for each department (dev and product included) through `/setting`.
- Test plan additions (§8 is not edited; these cases join the §8 list at Stage 5): `/huddle start` with `extra` and `extra2` (2 extra accepted, a third option not accepted); one-persona department with no extra refused with `invalid_participants`; Praw absent unless named; a named extra truncated first in a full department; `dept.channel` not seeded from `CHANNEL_SEEDS`; `/huddle start` refused outside a mapped channel with `not_dept_channel`.

## 11. Main-thread decisions (2026-11-30)
- `/huddle start` options are `extra` and `extra2` (one value per option name).
- When the roster with the named extras would exceed 6, refuse with `too_many_participants` (listing how many fit) instead of silently dropping a human's explicit pick. Department members beyond the cap are still truncated in id order only when no extra was named (log `huddle.roster_truncated`).

## 12. Gate 1 conditions (binding)
Gate 1 (docs/security/2026-11-30-gate1-task068.md) approved with conditions G068-01..09; they override this spec where they differ (restart sweep only for kind='brainstorm' in the Discord process; explicit seed/validate branches for dept.channel.<code> with uniqueness and approvals/settings/admin/hq refusal; re-read the row after every wait/timeout, global branches abort with no summary; head-of-same-dept fresh check for persona starts; D5 branch placement with inline Tier-0 check; slash commands through commands._start; /huddle end refuses task threads and also ends ordinary brainstorms; leak tests). Owner decision on G068-04 (2026-11-30): one open huddle per mapped department channel (`huddle_open` refusal while one is open) — a concurrency bound, not a turn cap. Residuals R-H1, R-H2 and R-H4 are accepted with the owner's earlier decisions.
