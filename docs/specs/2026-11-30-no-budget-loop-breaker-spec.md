---
title: "Remove budgets and count caps; loop breaker (spec, TASK-067)"
date: 2026-11-30
status: "built (Gate 1 and Gate 2 passed with conditions; owner sign-off 2026-11-30)"
---

# Remove budgets and count caps; loop breaker (spec)

Plan ref: none (TASK-067, Stage 3). Owner decision 2026-11-30: remove spending budgets and per-day and count caps; keep usage tracking; add a loop breaker instead; keep all security limits (see the last section).
Target template: freeform, Contents first (index-first rule).
Status: ready for Gate 1. REQUIRES SECURITY GATE 1: the change touches sandbox proxy code that passed Gate 2, removes a spend control from oversight paths, and adds a new pause control.
Line numbers in this spec are hints taken at commit 312967c. Match code by the quoted anchor, not by line number.

## Contents
1 Inventory · 2 Actors and boundaries · 3 Detailed logic (3.1 inventory, 3.2 removal flow, 3.3 loop breaker) · 4 Mermaid diagrams · 5 Data, API and error contracts · 6 Security and privacy notes · 7 Open questions · 8 Book chapters affected · 9 Main-thread answers (2026-11-30)

## 1. Scope and module identifier
MODULE IDENTIFIER: TASK-067. It changes core/budget, core/agents/engine, core/tasks, core/settings, core/config, core/artifacts, core/code, core/jobs/kinds, core/sandbox, core/mcp/gateway, core/discord/notifier, core/gate/reply_gate, tools/search/web, plus small edits in tools/analysis/*, tools/screen/capture, core/voice and prompts/_system/wrapper.md.

## 2. Actors and boundaries
- Actors:
  - Humans: guild members and approvers.
  - Personas, through engine runs.
  - Sandboxed workers (artifact_build, code_task).
  - The System bot, which posts admin notices.
  - The intake client (Praw), which owns the slash commands.
- Trust boundary: persona text is untrusted. The breaker reads persona output text only to measure similarity. That text is never logged and never posted.
- Process boundary: breaker state lives in memory in the bot process. Workers are outside it.

## 3. Detailed logic and flows

### 3.1 Inventory

(A) Spending budgets. All are removed.

| Item | Where | Action |
|---|---|---|
| Guard.level, levels warn/fallback/stop | core/budget/guard.py:29-52 `async def level` | Delete `level`, `_notice`, `_NOTICE`, `set_limit`, the notifier and `_warned`. Keep `record` and `_cost`. |
| BUDGET_DEFAULT_DAILY_USD, BUDGET_GATE_DAILY_USD | core/config.py:49, bounds :214 | Delete from `_SPEC` and from `_check_bounds`. |
| Per-persona limit, budget_notices | core/budget/repo.py `limit`, `first_notice`, `upsert_limit` | Delete these functions. The tables stay, unused (see §5). |
| /budget set, CLI /budget set | core/discord/notifier.py:80-95 `budget_set`, :105-107; core/cli/script.py:116-123 | Delete. |
| /budget view limit and percent | notifier.py:59-77 | Show spend only: `agent: $x.xx today`. Keep the reset line. |
| 80/100/120 notifier | notifier.py:20-21 `_TEXT`, :31-42 `make_notifier` | Turn into the loop notifier (§3.3). |
| Engine stop and fallback | engine.py:83-91, :142-146, :166, :175, `_stop_notice` | Delete. The model is always `persona.model`. |
| Strings | core/agents/messages.py:2 `BUDGET_STOP`; core/discord/strings.py:25 `"budget_exhausted"` | Delete. |
| level() callers | agent_tools/image.py:17; approvals/router.py:62; artifacts/service.py:281; code/service.py:168; gate/reply_gate.py:135; growth/lessons.py:67; tools_builtin/vision.py:20; voice/session.py:222,:356; voice/tts.py:92; tools/search/web/tool.py:90; tools/analysis/audio/tool.py:45; tools/screen/capture/tool.py:214 (keep its `gemini_paid_tier_confirmed` check) | Delete each branch. |
| Protocol | interfaces.py:14 `BudgetLevel`, :233-251 (`level`, `set_limit`, `SetLimitOutcome`) | Delete. NoopBudgetGuard keeps `record`. `require_real_budget` (interfaces.py:365) stays. |
| artifact.build_cap_cents | settings/service.py:14,:26; artifacts/service.py:283,:306; jobs/kinds/artifact_build.py:8,:208,:288,:292,:296-297,:530 | Delete. |
| code.task_cap_cents | settings/service.py:16,:18; code/service.py:314; jobs/kinds/code_task.py:3,:29,:35 (`and v.cap_cents > 0`),:57,:62,:67-68,:117 | Delete. |
| Proxy per-job cap | sandbox/__init__.py:16-20 `cap_micro_usd`; sandbox/proxy.py:410-411 `"build budget reached"`; comment :278 | Delete the field and the check. Comment: "per-job spend is bounded by max_turns and the job timeout (TASK-067)". Keep Meter, because usage recording needs it. |
| Worker SDK budget | artifacts/worker_main.py:4,:23 `max_budget_usd=req["max_budget_usd"]` | Drop the key from the request and from the options, so the SDK default applies. `assumed`: the default is None (no limit). Probe P-NB1 in §4. |
| BRAINSTORM_TOKEN_BUDGET | config.py:41,:208; tasks/brainstorm.py:22-25 `limit_reason`,:61,:92; tasks/service.py:55 | Delete. Keep counting `tokens_used` so it stays visible. |

(B) Per-day and count caps. All are removed.

| Item | Where |
|---|---|
| artifact.builds_per_day | settings/service.py:14,:26; artifacts/service.py:283,:288-290 (`raise _Refused("daily_limit")`) |
| code.tasks_per_day | settings/service.py:16,:18; code/service.py:170,:175-178 (remove only the count `if`; keep the transaction) |
| mcp.calls_per_day | settings/service.py:13,:75-76; mcp/gateway.py:299 (the `or await self._day_count(...)` clause), :304 (day window append); delete `_day_count` (:222) if it has no other caller |
| BRAINSTORM_TURN_LIMIT | config.py:41,:207; brainstorm.py:51,:61,:69 (the "Turns" embed field),:76,:88 (`for i in range(row["turn_limit"])`),:118; agent_tools/brainstorm.py:12,:27 (schema property `turn_limit`); cli/script.py:66 |
| BRAINSTORM_AGENT_DAILY_MAX | config.py:42; brainstorm.py:62-64 (`daily_limit_reached`); tasks/repo.py:61-71 (`daily_max`, `tz`, count block) |
| Task-thread turn cap | tasks/repo.py:87-91: drop `AND turns_used < turn_limit` but keep `status='open'`; brainstorm.py:128-141 `after_task_turn` keeps `add_tokens` but no longer summarises at caps; discord/threads.py:135-137 log event `task.followup_limit` becomes `task.followup_closed` |
| web_search PER_HOUR, PER_DAY | tools/search/web/tool.py:31-55 `_cap`. Keep PER_RUN, `_RUNS` and `search_limit:run`. Delete `_HOUR`, `_DAY` and the hour and day tokens. |

(C) Limits to keep. The builder must not touch any of these.
- Approval and oversight:
  - `approval.rate_per_day` (approvals/service.py:133).
  - `approval.ai_daily_max` (:244).
  - `growth.lessons_per_day` is C, decided. Lesson cards are excluded from the approval rate cap (service.py:135 `json_extract(payload,'$.lesson') IS NULL`), so this is the only limit on lesson approval cards. The value 0 is also its off switch.
- MCP:
  - `mcp.calls_per_min`, `mcp.writes_per_min`.
  - Per-service `rate_per_min`.
  - RUN_CAP 40.
- Runs and jobs:
  - AGENT_MAX_TOOL_ROUNDS, AGENT_MAX_OUTPUT_TOKENS, AGENT_RUN_TIMEOUT_S, PROVIDER_IDLE_TIMEOUT_S.
  - BRAINSTORM_TURN_MAX_OUTPUT_TOKENS, which bounds one turn.
  - STREAM_MAX_MESSAGES.
  - Brainstorm participants 2..6.
  - Gate MAX_WAITING.
  - JOB_* (concurrency, timeout, output cap, memory).
  - `artifact.build_timeout_s`, `artifact.worker_max_turns`, `code.task_timeout_s`, `code.worker_max_turns`, `code.workspace_max_mb`.
  - The sandbox's fsize, nofile, time and memory limits.
  - Proxy MAX_BODY, MAX_TOKENS, COUNT_PER_MIN.
- Anti-abuse:
  - web_search PER_RUN=5. This is the Gate 1 TASK-063 R-A1 exfiltration bound of 5×200 characters per run.
  - DM_MAX_PER_HOUR_PER_AGENT and PULL_MAX_PER_TARGET protect humans from spam.
  - REPLY_TIER2_MAX_PER_MIN_CHANNEL.
  - USER_MAX_RUNS_PER_HOUR is borderline; I recommend keeping it (OQ-5).
  - The reply gate ignores persona and bot authors (mention rules).
- Input bounds:
  - PDF MAX_BYTES, MAX_PAGES=50, OCR_PAGES=3 (tools/analysis/PDF/child.py:14-15).
  - All byte and size caps, VOICE_*, TTS_MAX_CHARS.
- Policy: "payment tools never offered".

### 3.2 Removal flow and pre-conditions
- Config.load iterates only `_SPEC` (config.py:146). A stale `BUDGET_*` or `BRAINSTORM_*` line in .env.local is ignored, so nothing breaks.
- A removed settings key that still has a DB row stays inert:
  - `view()` lists only `KEYS` (settings/service.py:195-199).
  - `get` and `reset` refuse it with `unknown_key`.
  - The history stays in audit_log.
  - No migration is needed (OQ-7).
- `brainstorm_threads.turn_limit` (CHECK 1..50) and `token_budget` (NOT NULL, >0) stay as legacy columns. tasks/repo.py inserts them from constants: `LEGACY_TURN_LIMIT, LEGACY_TOKEN_BUDGET = 50, 2**31 - 1`, with the comment "0001 NOT NULL/CHECK columns, not enforced since TASK-067; drop at the next brainstorm_threads rebuild". No migration, because a breaker trip pauses a brainstorm instead of closing it, so no new `close_reason` is needed.
- Brainstorm `_loop` becomes `i = 0; while True:`. At the top of each iteration:
  1. `await ctx.loopguard.wait(thread_id)`.
  2. Re-read the row. Break if the status is not open.
  3. Speaker = `participants[i % n]`, then `i += 1`.
- The loop ends only on these:
  - owner_ended, through `brainstorm_end`.
  - cancel.
  - 2 consecutive errors.
  - Restart (rows are aborted with reason restart).
- After the loop, only an explicit `summarising` status runs the summary. Delete the `begin_summary(limit_reason...)` call.
- A run result with `error == "loop_paused"` does not count as an error (do not `+1`).
- Prompts and tool text:
  - wrapper.md:15 "(budgets, models, ...)" becomes "(models, permissions, schedules)".
  - "costs budget" becomes "is paid" in tools/analysis/PDF/tool.py:21,:62; audio/tool.py:20; docs/tool.py:18; image/tool.py:13; screen/capture/tool.py:29.
  - The `budget_exhausted` comments in docs/tool.py:66 and image/tool.py:35 get the same change.
  - No persona file mentions a budget limit.
  - The tools signer check covers binaries only, so edits to tool.py need no re-signing.

### 3.3 Loop breaker

New file core/budget/loop.py, about 90 lines. ctx.loopguard is created in core/budget/ext.py `init`. Add `loopguard: Any = None` to AppContext.
- Agent turn: `req.trigger in AGENT_TRIGGERS = {"brainstorm_turn", "task_assigned"}`. A future "agent_message" trigger joins this set (OQ-1).
- Never blocked: human_message, voice_note, approval_review, approval_decided, brainstorm_summary.
- Scope: `req.thread_id or req.channel_id`.

Before the run (engine `_run`, before `sink.start()`): if the trigger is an agent trigger and `lg.blocked(scope)` is true (the scope is paused or the global pause is set):
- Set `res.ok=False, res.error="loop_paused"`.
- Make no provider call and no sink output.
- Log `loop.blocked` at INFO.

After the run (engine, after the final text): `await lg.after_turn(req, res.text)`, which runs for agent triggers only. Rules are evaluated in this order:
- R1 repetition. Setting `loop.repeat_max`, default 3, 0 = off.
  - Keep the last 8 non-empty agent texts per scope.
  - Normalise: casefold, collapse whitespace, cut to 2000 characters.
  - The new text trips when it reaches `difflib.SequenceMatcher.ratio() >= 0.90` with at least `repeat_max - 1` earlier texts. Use `quick_ratio()` as a prefilter.
- R2 no-human streak. Setting `loop.human_gap_turns`, default 0 = off (OQ-2).
  - Count agent turns in the scope since the last human message.
  - Trip when the count reaches the setting.
- R3 spend rate, process-wide. Setting `loop.spend_10min_cents`, default 1000, 0 = off.
  - Trip when `ctx.budget.recent_micro(600) >= cents * 10_000`.
  - Guard.record appends `(time.monotonic(), cost)` to a deque. This includes the `_unrecorded` path and worker purposes.
  - Sets the global pause.

On a trip:
- Mark the pause with its reason. Only the first trip notifies.
- Call `notifier(scope or None, rule)`:
  - The intake client posts a constant text in the scope with `AllowedMentions.none()`: "Agents paused here (loop breaker: <rule>). Post any message to continue. / หยุดเอเจนต์ชั่วคราว พิมพ์ข้อความใดก็ได้เพื่อให้ทำงานต่อ".
  - The System channel posts `<@&approver> loop breaker: <rule> in <#scope>|process-wide`. Reuse the `make_notifier` body and its RuntimeError on an unavailable channel. The caller logs `loop.notice_failed`.
- A global trip posts the admin notice only.

Resume:
- reply_gate.handle (after the ignore filter at :168-172, before task_followup at :175) calls `lg.human(ch.id)`. This resets R1 and R2 state and clears the scope pause (sets its asyncio.Event). It does not clear the global pause. The CLI human path (cli/script.py:34 area) calls the same.
- `/loop resume` (approver) clears the global pause and every scope pause.
- A restart clears all state. Add the comment `shortcut: in-memory state lost on restart, persist if restart loops matter`.

State limits: an OrderedDict of scopes holding at most 1024 entries, LRU eviction.

Alternate and exception flows:
- A settings read fails: use the seed value.
- A notifier error: log it. The pause stays.
- The engine raises: after_turn is skipped. This is safe, because the run produced nothing.
- A paused brainstorm waits forever until a human posts, `/loop resume` runs, the brainstorm is cancelled, or the bot restarts.

Workers: no breaker inside a job. Each job stays bounded by max_turns and its timeout. The spend from a worker reaches R3 when its usage is recorded at the end of the job.

Cross-module: the breaker covers agent-to-agent turns that exist today (brainstorm, agent-created tasks). Fan-out across new threads is caught only by R3.

## 4. Mermaid diagrams
```mermaid
flowchart TD
    Run["engine._run(req)"] --> IsAgent{"trigger in<br/>AGENT_TRIGGERS?"}
    IsAgent -- "no" --> Normal["run normally"]
    IsAgent -- "yes" --> Blocked{"scope or global<br/>paused?"}
    Blocked -- "yes" --> Refuse["res.error = loop_paused<br/>no provider call"]
    Blocked -- "no" --> Exec["provider rounds"] --> After["loopguard.after_turn"]
    After --> R1{"R1 repeat >= repeat_max"}
    R1 -- "yes" --> TripScope["pause scope + notices"]
    R1 -- "no" --> R2{"R2 streak >= human_gap_turns > 0"}
    R2 -- "yes" --> TripScope
    R2 -- "no" --> R3{"R3 10-min spend >= threshold"}
    R3 -- "yes" --> TripGlobal["global pause + admin notice"]
    R3 -- "no" --> Done["continue"]
```
```mermaid
sequenceDiagram
    participant BS as "Brainstorm loop"
    participant LG as "LoopGuard"
    participant EN as "Engine"
    participant DC as "Discord (intake/System)"
    participant HU as "Human"
    BS->>LG: wait(thread_id)
    LG-->>BS: not paused
    BS->>EN: run(brainstorm_turn)
    EN->>LG: after_turn(req, text)
    LG->>LG: R1 similarity >= 0.90 x3
    LG->>DC: notify(scope, "repeat") scope notice + admin ping
    BS->>LG: wait(thread_id) blocks
    HU->>DC: message in thread
    DC->>LG: human(thread_id) clears pause
    LG-->>BS: resume
```

## 5. Data, API and error contracts
- New settings (type int; add to `_INTS` and a `_LOOP_SEEDS` dict; read with `settings._int`, as gateway.py:298 does):
  - `loop.repeat_max`: range 0..8, seed "3".
  - `loop.human_gap_turns`: range 0..10000, seed "0".
  - `loop.spend_10min_cents`: range 0..1000000, seed "1000".
  - All three are changed with the existing `/setting set`.
- Removed settings keys: artifact.builds_per_day, artifact.build_cap_cents, code.tasks_per_day, code.task_cap_cents, mcp.calls_per_day.
- Removed env keys: BUDGET_DEFAULT_DAILY_USD, BUDGET_GATE_DAILY_USD, BRAINSTORM_TURN_LIMIT, BRAINSTORM_TOKEN_BUDGET, BRAINSTORM_AGENT_DAILY_MAX.
- Slash group `/loop` on the intake client, guild-scoped:
  - `status`: approver, ephemeral. Shows the global pause and its reason, the paused scope ids and their rules, and the trailing 10-minute spend in USD.
  - `resume`: approver. Checks `_origin_ok` plus a fresh `is_approver`. Replies "Resumed. / ทำงานต่อแล้ว". A non-approver gets NOT_APPROVER.
- Python API:
  - `LoopGuard.blocked(scope:int)->bool`
  - `async wait(scope:int)->None`
  - `async after_turn(req:AgentRequest, text:str)->None`
  - `human(scope:int)->None`
  - `resume(actor_ref:str)->None`
  - `notifier: Callable[[int|None,str],Awaitable[None]]|None`
  - `Guard.recent_micro(window_s:float)->int`
- Error tokens:
  - Added: `loop_paused` (engine AgentResult.error).
  - Removed: `budget_exhausted`, `daily_limit`, `daily_limit_reached`, `budget_cap`, `search_limit:hour`, `search_limit:day`.
- Logs (component "loop"; scope ids and numbers only, never text):
  - `loop.tripped` WARNING with scope, rule (`repeat|human_gap|spend`), agent, value.
  - `loop.resumed` WARNING with scope|all and by (`human|<actor_ref>`).
  - `loop.blocked` INFO with agent, scope, trigger.
  - `loop.notice_failed` ERROR with error type.
- Storage: no migration. `budgets` and `budget_notices` stay dormant. Retention leaves them alone.
- Tests:
  - Add tests/test_loop_breaker.py:
    - R1 trips on the third near-duplicate and not on varied text.
    - R2 off at 0 and trips at N.
    - R3 trips at the threshold and stays off at 0.
    - A human message resumes the scope but not the global pause.
    - `/loop resume` clears both and refuses a non-approver.
    - The engine refuses agent triggers while paused and never refuses human_message.
    - The brainstorm waits and resumes, and loop_paused does not count as an error.
    - Only one notice per trip.
  - Add a removal regression test: a persona whose spend is far over the old limit still runs on `persona.model`.
  - Probe P-NB1: build_options without max_budget_usd runs the SDK (assumed default None).
- Test assertions this invalidates (sa rule 4). Delete or rewrite them:
  - test_budget.py (level, set_limit, notice).
  - test_discord_budget.py (set, the percent in view).
  - test_config.py:45-47,:53.
  - test_tasks.py:71-72,:162,:209,:255.
  - test_agent_engine.py (fallback/stop cases).
  - test_reply_gate.py (tier2 budget skip).
  - test_approvals_routing.py (GATE budget classifier skip).
  - test_growth_lessons.py ("budget" skip).
  - test_image_tool.py.
  - tools_builtin/test_tb_vision.py, test_tool_audio.py, test_tool_search.py:174-185 (keep the :174 run case), test_tool_screen_capture.py, test_task063_stage6.py.
  - voice/test_session.py, voice/test_tts.py, acceptance_b2/test_b2_tts_budget.py.
  - acceptance_b1/test_threads_pull_budget.py:38-54, harness.py:221, acceptance/run_case.py:53, test_cli.py:50,:147, fixtures/cli_smoke.txt:5.
  - test_discord_threads.py:246.
  - test_artifact_settings.py:9-10,:19-20,:30,:33; test_code_settings.py:11; test_mcp_settings.py:10,:18,:27,:31; test_mcp_gateway.py:350,:626.
  - artifacts/test_service.py:62-71, test_task050_acceptance.py:215, test_build.py:71,:484, test_worker_options.py:17,:26.
  - code/test_code_service.py:270-275, test_code_job.py:189,:195.
  - sandbox/test_api_forward.py:59,:138-163.
  - test_interfaces_ext.py (BudgetLevel/set_limit).
  - Acceptance check: `grep -rnE "budget_exhausted|\.level\(|set_limit|BUDGET_|daily_limit|turn_limit|search_limit:(hour|day)|cap_cents|builds_per_day|tasks_per_day|calls_per_day" core tools tests prompts` matches only the legacy repo constants and the migration SQL.

## 6. Security and privacy notes (Gate 1)
- Oversight is unchanged: approval.rate_per_day, approval.ai_daily_max, growth.lessons_per_day and every approval card are still enforced.
- Cost exposure is accepted by the owner. What remains:
  - R3 spend breaker (agent loops only; humans are never blocked).
  - Per-job bounds: max_turns (60/80) and the timeout (1800/2400 s). Worst case is roughly tens of USD per job (assumed, not measured).
  - The proxy per-job cap is removed (OQ-4). It was Gate-2-reviewed code.
- R-A1 web_search: the per-run bound of 5×200 characters is unchanged. Daily query volume is now unbounded by count.
- MCP: without the per-day count, writes are bounded at 6 per minute per persona per service.
- The tier2 and approval classifiers lose the GATE budget. They are still bounded by REPLY_TIER2_MAX_PER_MIN_CHANNEL and 8 output tokens.
- Notices are constant text with no model output, use AllowedMentions.none() in the scope, and ping only the approver role in admin.
- `/loop resume` uses the fresh approver check (G2-07 pattern).
- The similarity check reads persona text in memory only.
- Breaker state is in memory: a restart resets it. Pauses fail open on restart.

## 7. Open questions (answers in §9)
- OQ-1: Agent-to-agent chat in department channels does not exist today. reply_gate.py:168 and client.py:308 drop persona and bot authors. Enabling it changes the mention rules the owner chose to keep, and adds an injection chain (persona text becomes a trigger). Recommendation: a separate TASK-068 with its own Gate 1. The breaker is ready for it: add "agent_message" to AGENT_TRIGGERS.
- OQ-2: R2 `loop.human_gap_turns`. Default 0 (off) honours "no turn cap", but then a brainstorm that is varied and slow (under $10 per 10 min, about $2–3 assumed) runs until someone stops it. Recommend 0 now. 100 is an option.
- OQ-3: R3 threshold of $10 per 10 minutes, process-wide. Is that acceptable?
- OQ-4: Remove the per-job worker cost cap entirely (per the owner; recommended), or keep a fixed internal ceiling?
- OQ-5: Keep USER_MAX_RUNS_PER_HOUR=30 as anti-flood (recommended), or remove it?
- OQ-6: A global spend pause also blocks the first run of tasks that humans created (task_assigned). Accept?
- OQ-7: Leave removed settings rows inert (recommended), or delete them in a migration?

## 8. Book chapters affected
modules/core.md (budget, engine, tasks), operations.md (settings, env names, /budget, /loop), modules/tools-and-extensions.md (web_search caps, artifact and code caps, proxy), data.md (budgets tables dormant, brainstorm legacy columns), architecture.md (decision).

## 9. Main-thread answers (2026-11-30)
- Owner decision: remove spending budgets and per-day and count caps; keep usage tracking (Guard.record, Meter and `recent_micro`); add the loop breaker (§3.3) instead; keep all security limits (§3.1 (C) and §6).
- OQ-1: agent-to-agent chat in department channels is a separate TASK-068 with its own Gate 1 (the owner asked for it earlier). "agent_message" joins AGENT_TRIGGERS there, not in this task.
- OQ-2: `loop.human_gap_turns` seed 0 (R2 off), per the owner's "no turn cap". §5 seed "0" stands.
- OQ-3: `loop.spend_10min_cents` seed 1000 ($10 per 10 minutes, process-wide). The owner can adjust it with `/setting set`. The owner has been informed.
- OQ-4: remove the per-job worker cost cap (owner decision). Jobs stay bounded by max_turns and timeouts (§6). The proxy per-job cap is removed as §3.1 (A) states.
- OQ-5: keep `USER_MAX_RUNS_PER_HOUR` as an anti-flood security limit (§3.1 (C)).
- OQ-6: accepted. A global spend pause also blocks task_assigned runs until a human posts or `/loop resume` runs.
- OQ-7: removed settings rows stay inert, with no migration (§3.2).
- Effect on drafted text: none beyond the owner decision above. The rule text in §3 to §6 already carries these answers.


## 10. Gate 1 conditions and owner re-confirmation (binding)
Gate 1 (docs/security/2026-11-30-gate1-task067.md) approved with conditions G067-01..08 and spec corrections; they override this spec where they differ. G067-01 corrected the per-job worst case (Bash inside a worker can call the proxy until the timeout: roughly $100–500 per job, estimated). Owner re-confirmed OQ-4 on 2026-11-30 with that figure and chose: no per-job cost cap, but the loop breaker's R3 must see running jobs — read each running job's meter (live usage, not only the end-of-job record) into the 10-minute spend window, and on a global trip cancel the running worker jobs (artifact_build, code_task) through the existing job cancel path, post the admin notice, and record usage as usual. Residuals R-1..R-4 in the Gate 1 report are accepted by the owner's decision.
