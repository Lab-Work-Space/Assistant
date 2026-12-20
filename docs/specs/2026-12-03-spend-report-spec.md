# Daily spend summary and alert — spec (TASK-082 phase 1)

Owner request 2026-12-03: pull spend and alert. Phase 1 (this spec): bot-side daily summary and threshold alert from usage_events. Phase 2 (later): real billing (§9). Requires security gate.

## Contents
1 Module · 2 Actors · 3 Requirements · 4 Diagrams · 5 Contracts · 6 Security · 7 Tests · 8 Live probes · 9 Phase-2 note · 10 Decisions · 11 Book · 12 Gate 1 conditions

## 1 Module
New core/budget/report.py (`SpendReport`). Wiring: core/budget/ext.py `ctx.spend = SpendReport(ctx)`; core/discord/notifier.py register_budget: `ctx.spend.app = app; ctx.spend.start()` and `/budget month`; core/settings/service.py two keys; migration 0013.

## 2 Actors and boundaries
In-process asyncio task; no model; reads aggregate usage_events only. Snowflake target → intake persona (Praw) `ctx.sinks.for_channel(ch, intake).send_notice(part, ())`. `admin` target → `app._admin_line` (System) only, never Praw (client.py treats Praw seeing #bot-log as a fault). Setting value is approver-only via /setting and re-validated on every use.

## 3 Requirements
- R-1 Own loop (not the reminders tick, not the job sweep): `run()` awaits app.ready; each iteration `tick(clock())`, catch+log, sleep `TICK_S = 60`. Injectable clock. `start()` idempotent; `stop()` cancels.
- R-2 Per tick: return if intake closed/not ready; return if `spend.report_channel == "none"` (turns off summary and alert).
- R-3 `local = clock().astimezone(ZoneInfo(config.app_timezone))`; usage_events.day is already the local date (guard.py), compare ISO strings.
- R-4 When `local.hour >= SUMMARY_HOUR` (constant 9) report D = local.date() - 1 once per D. Late restart still posts; a fully-down day is never backfilled (shortcut, documented).
- R-5 Claim before send: `INSERT INTO budget_notices (agent_id, day, level) VALUES ('_spend', D, 'summary') ON CONFLICT DO NOTHING RETURNING level`; None → skip. At most one post (crash between claim and send loses the post; accepted).
- R-6 Summary for D: totals by provider; by model top 8 by cost + "+N more"; by agent top 5 + "others"; image units `SUM(units) WHERE purpose='image'`; cache read/write tokens per model; estimated net cache saving; month-to-date from the 1st of D's month to D (on the 1st: whole previous month, label `YYYY-MM`).
- R-7 Saving per merged model row: `(rd*(pin-cr) - wr*(cw-pin)) / 1e6` USD with pin from `prices.token_price`, cr/cw from `prices.cache_price`; unknown-price models (incl. '') excluded with "(excl. unknown models)"; sign shown; labelled an estimate (today's prices).
- R-8 Model key `model.split('/',1)[-1]`, rows merged; empty model shown `(unknown)`.
- R-9 Alert: `spend.alert_cents` (0 off). Each tick `today_micro = SUM(cost)` for today; if limit>0 and `today_micro >= limit*10_000`, claim `('_spend:<limit_cents>', today, 'alert')`, send on success. Once per day per threshold.
- R-10 Delivery: `admin` → `_admin_line` (masked, no mentions, file-log fallback). Snowflake → `intake.get_channel` or `fetch_channel`; require guild id == discord_guild_id and not barred (id or parent is the approval, admin or settings channel, or `gate.channel_ok(ch)` False, as reminders/service.py); `send_notice(part, ())` for each `split_message` part, each bounded by `asyncio.wait_for(…, 15)`. Any snowflake failure → same text via `_admin_line` + `spend.post_failed` (error token). Never another persona. Claim stays.
- R-11 `/budget month`: ephemeral via `_say` (masked, 2000 chars): month-to-date through today, by provider, top 5 agents. Access per Gate 1 (§12).
- R-12 Lag documented: running worker meters reach the DB only when the job ends; alert delay otherwise ≤ 60 s.

## 4 Diagrams
```mermaid
flowchart TD
    T0["tick(now)"] --> G1{"intake ready and<br/>report_channel != none?"}
    G1 -- "no" --> X0["return"]
    G1 -- "yes" --> S1{"local hour >= 9?"}
    S1 -- "yes" --> C1["claim ('_spend', D, 'summary')"]
    C1 -- "inserted" --> B1["build summary for D + MTD"] --> P1["deliver(text)"]
    C1 -- "conflict" --> A0
    S1 -- "no" --> A0
    P1 --> A0{"alert_cents > 0 and<br/>today >= limit?"}
    A0 -- "yes" --> C2["claim ('_spend:limit', today, 'alert')"]
    C2 -- "inserted" --> P2["deliver(alert)"]
    C2 -- "conflict" --> X1["done"]
    A0 -- "no" --> X1
```

## 5 Contracts
### Queries (core/budget/repo.py, parameterised; never select `ref` or content)
- Q1 `SELECT provider, model, SUM(cost_micro_usd) c, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cache_read_tokens) r, SUM(cache_write_tokens) w FROM usage_events WHERE day=?1 GROUP BY provider, model` (provider totals derived in Python).
- Q2 `SELECT agent_id, SUM(cost_micro_usd) c FROM usage_events WHERE day=?1 GROUP BY agent_id ORDER BY c DESC`.
- Q3 `SELECT COALESCE(SUM(units),0) FROM usage_events WHERE day=?1 AND purpose='image'`.
- Q4 `SELECT provider, COALESCE(SUM(cost_micro_usd),0) FROM usage_events WHERE day BETWEEN ?1 AND ?2 GROUP BY provider`.
- Q5 `SELECT COALESCE(SUM(cost_micro_usd),0) FROM usage_events WHERE day=?1`.

### Message format (bilingual headers like reminders notices; `notifier._usd`; tokens K/M one decimal)
```
**Spend 2026-12-02 / ค่าใช้จ่าย 2026-12-02** · $3.42
By provider / ตามผู้ให้บริการ: anthropic $2.90 · google $0.52
By model / ตามโมเดล:
- claude-sonnet-5-5 $2.10 · in 1.2M · out 85.0K · cache read 3.4M · write 120.0K
- (unknown) $0.05 ...   (+N more)
Top agents / เอเจนต์ที่ใช้มากสุด: praw $1.20 · ... · others $0.30
Images / รูปภาพ: 4
Cache saving / ประหยัดจากแคช: ~$5.10 (excl. unknown models)
Month to date / ยอดเดือนนี้ 2026-12 (to 12-02): $7.80
Estimate from the bot's usage records, not a bill. / ประมาณการจากบันทึกของบอท ไม่ใช่ใบแจ้งหนี้
```
- No rows: `summary()` returns `**Spend <D> / ค่าใช้จ่าย <D>** · $0.00 (no usage / ไม่มีการใช้งาน)` + MTD line (for `/budget`), but the daily tick posts nothing: the day stays claimed and `spend.summary_skipped` is logged (TASK-086).
- Alert: `**Spend alert / แจ้งเตือนค่าใช้จ่าย** <today>: today $20.40 ≥ limit $20.00 (<tz>). Estimate, not a bill. / วันนี้ใช้ไปเกินเกณฑ์แล้ว (ประมาณการ)`
- No pings (send_notice with () → AllowedMentions(users=[], roles=False, everyone=False), masked, embeds suppressed; `_admin_line` uses AllowedMentions.none()).

### Settings (core/settings/service.py; add to KEYS and seed())
| key | validation | seed |
|---|---|---|
| `spend.report_channel` | `admin` \| `none` \| snowflake via validate_channel (rejects admin/settings/non-allowlisted); also reject `hq` and the approval channel id (as `reminders.digest_channel`); handle `admin` before validate_channel | `admin` |
| `spend.alert_cents` | _INTS range (0, 10_000_000); 0 = off | `2000` |

### Migration 0013 (`core/migration/versions/0013_spend_report.sql`)
- Rebuild budget_notices (0009 pattern: CREATE new, INSERT…SELECT, DROP, RENAME) keeping all columns; only change `level CHECK (level IN ('warn80','fallback100','stop120','summary','alert'))`.
- `CREATE INDEX usage_day_idx ON usage_events (day);`
- Retention: ~2 rows/day, no sweep (shortcut, noted in data.md).

### Logs (component "spend"; codes and numbers only)
| event | level | when |
|---|---|---|
| spend.tick_failed | ERROR | exception in tick (error=type) |
| spend.summary_sent | INFO | day, total_micro, target=admin\|channel |
| spend.alert_sent | INFO | day, limit_cents, total_micro |
| spend.post_failed | WARNING | snowflake path failed → admin; error ∈ forbidden, not_found, target_not_allowed, http_NNN, timeout, error |
DB read failure after the claim: claim stays, post lost for that day, spend.tick_failed.

## 6 Security (for Gate 1)
- No prompts/content read; messages contain provider, model, agent_id, numbers. agent_id/model treated as untrusted display text (no-ping sends + mask_secrets; T-9).
- Financial data: default #bot-log (admins); Founder room is private (Founder role + Praw).
- Target re-checked every use (guild, barred channels, allowlist); Praw never posts to #bot-log.
- Q-3: `/budget view` has no approver check today; should `/budget month` (and view) be approver-only?
- Limits: one 60 s loop, five indexed aggregates, bounded sends, 2000-char split. Setting changes audited.

## 7 Tests (tests/test_spend_report.py unless noted; fake clock, in-memory DB, fake sinks)
- T-1 seeded rows (2 providers, 3 models incl. `google/x` and '', 7 agents, image/tts/stt units) → exact totals, top-5 + others, images only purpose image, `(unknown)`.
- T-2 saving: Sonnet rd=1M wr=0 → +$1.90; wr=1M rd=0 → −$0.50; flash-lite 0; unknown excluded with note.
- T-3 MTD on the 15th = days 1..14; summary on the 1st = whole previous month with label.
- T-4 before 09:00 nothing; at 09:00 once; second tick nothing; new SpendReport on same DB nothing.
- T-5 no-usage line.
- T-6 alert_cents=0 never; below limit none; crossing one; next tick none; raising limit and crossing again exactly one more; next day resets.
- T-7 fetch fails / barred / guild mismatch / channel_ok False → `_admin_line`, claim stays.
- T-8 intake not ready or report_channel=none → no claim row.
- T-9 agent_id with `@everyone <@123> <@&456>` → no pings (channel user_ids=(), admin none()); repo SQL never selects `ref`.
- T-10 >2000 chars → several send_notice calls.
- T-11 (settings tests) alert_cents rejects -1, 10_000_001, "abc"; report_channel accepts admin/none/allowlisted snowflake, rejects hq, approval, admin, settings ids.
- T-12 (tests/test_discord_budget.py) `/budget month` totals through today, ephemeral, masked; access per §12.
- T-13 (core/migration/tests/test_migration.py) head 0013; TABLES unchanged; 'summary' and 'alert' accepted, 'bogus' rejected; pre-0013 row survives; usage_day_idx exists.
- T-14 exception in tick → spend.tick_failed, loop continues.

## 8 Live probes (bot under LaunchAgent local.employee.bot)
- P-SP1 `/setting spend.alert_cents 1`, one chat message → one alert within 60 s; restart → no second alert; reset setting.
- P-SP2 after 09:00 with no summary row → one summary; restart → no repost; compare with `SELECT SUM(cost_micro_usd) FROM usage_events WHERE day='<D>'`.
- P-SP3 `/setting spend.report_channel <Founder room id>` → next post lands there; non-allowlisted id refused.
- P-SP4 `/budget month` matches Q4.
- P-SP5 compare one day with Anthropic Console / AI Studio (record difference; bot over-records ~1.6-1.7x for Gemini by design, 2027 list prices).

## 9 Phase-2 design note (verify at phase 2 start)
- Google A: Cloud Billing export to BigQuery (link project gen-lang-client-0611589368 to a billing account, enable export, service account with BigQuery Data Viewer on the dataset + Job User on the project); daily query; lag hours to a day+; adds service-account secret and google-cloud-bigquery.
- Google B: Cloud Billing Budget + Pub/Sub notifications (pull subscription, pubsub.subscriber); near real time, totals only.
- Cloud Billing API itself returns no spend totals.
- Anthropic: Admin API usage/cost report endpoints (organization accounts; separate Admin API key never given to workers); show "billed" next to "estimated".
- Both: env names only, secret-scrubbing entry, switch seeded off, own Gate 1.

## 10 Decisions (main thread, 2026-12-03)
- Q-1 seed `admin`; after Gate 2 the owner's run sets `spend.report_channel` to the Founder room via /setting.
- Q-2 `spend.alert_cents` seed 2000 ($20/day), on.
- Q-4 no ping.
- Q-5 fixed 09:00 local.
- Q-3 → Gate 1.

## 11 Book
modules/core.md (spend), data.md (0013, budget_notices levels, usage_day_idx), operations.md (settings, enable step), 00-INDEX.md.

## 12 Gate 1 conditions
Verdict CONDITIONAL_APPROVE (docs/security/2026-12-03-gate1-spend-report.md). Q-3: `/budget month` and `/budget view` both approver-only.
- G1T082-01 0013 keeps `PRIMARY KEY (agent_id, day, level)`, STRICT, day/sent_at CHECKs; T-13 duplicate claim → None.
- G1T082-02 Shared origin + fresh `is_approver` helper (not `_loop_actor` as-is: loopguard clause, loop log code); refusal `budget.command_refused`; T-12 refused/allowed for month and view.
- G1T082-03 agent_id and model: cap 64, strip newlines/control chars, `defuse()`; T-9 adds masked link, `**`, newline, long id.
- G1T082-04 Snowflake target: @everyone must lack view_channel (thread → parent) at use, else admin fallback `target_not_allowed`; T-7 public case.
- G1T082-05 Stored report_channel re-validated before the claim; invalid → admin, never raise after the claim.
- G1T082-06 Whole deliver (incl. `_admin_line` and fallback) in one wait_for ≤ 60 s; timeout → post_failed timeout.
- G1T082-07 `/budget month` via `_say`; defused names and numbers only.
- G1T082-08 Keys written only via `SettingsService.set` (audited); no env override.
