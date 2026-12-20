---
title: "Persona settings from Discord — spec (TASK-087)"
date: 2026-12-19
status: "built; Gate 1 and Gate 2 CONDITIONAL_APPROVE, all findings closed"
design: docs/specs/2026-12-19-persona-settings-design.md
---

# Persona settings from Discord — spec (TASK-087)

## Contents
- 0 Trace · 1 Module · 2 Actors and boundaries · 3 Logic · 4 Diagrams · 5 Contracts · 6 Security notes · 7 Tests · 8 Open questions · 9 Files per agent · 10 Book

## 0 Trace (each design decision and the section that implements it)
- Commands `/persona view|set|reset` → §5.1, §5.6
- Owner only, agents get no tool → §2, §3.4, §6
- Overrides in `ov_*` columns, base values kept → §3.2, §5.2
- Effect from next run, no restart; reset returns to file or hired value → §3.5, §3.6, §3.4
- Model rules (priced, family, configured provider) → §3.3
- Tools rules (grantable list, deny list, wildcards refused) → §3.3, §6
- Name rules (charset, collision, alias, nickname) → §3.3, §3.7
- Audit and logs → §5.4
- Bilingual replies and error codes → §5.5, §5.6
- Migration 0015 with rollback → §5.2

## 1 Module
TASK-087 persona settings `/persona view|set|reset`:
- `core/growth/personas.py` (validators, `persona_view`, `persona_set`, `persona_reset`, reload merge).
- `core/discord/growth_commands.py` (`_ERR`, handlers, nickname task, `persona` group).
- `core/voice/session.py` (`VoiceManager.personas_changed()`).
- `core/agent_tools/registry.py` (`NEVER_GRANT`, `NEVER_DENY`, `listed()`, `grantable()`).
- `core/migration/versions/0015_persona_settings.sql` (exact §5.2).

## 2 Actors and boundaries
- Owner only: `OWNER_DISCORD_USER_ID` or a fresh Founder role, checked with `is_owner(cfg, policy, actor)` (`core/approvals/service.py`). The check applies to `view` too.
- Non-owner humans and agents: no access. No ToolSpec is added.
- DB guard: `personas_runtime.updated_by` CHECK allows only `discord:*` or `cli:*` (`0004_growth.sql:83`), so `agent:*` is refused by the database.
- Praw, intake and HQ personas are allowed. Do NOT reuse `StaffService._target`'s `persona_protected` rule.
- Flow: Discord interaction → `StaffService` (validation and owner check) → SQLite transaction → `RuntimePersonaRegistry.reload()`. The nickname edit is best effort and runs after the reply.

## 3 Logic

### 3.1 Pre-conditions and gate
- `ctx.growth.staff` must be present, else `growth_unavailable`.
- Persona must exist and not be fired: `reg.get(pid)` None → `already_fired` if `reg.is_fired(pid)`, else `persona_unknown`.
- Gate: `_start(app, interaction, cmd)`, then the service-side owner check.
- No settings-channel restriction (same as `/restart`).
- Replies are ephemeral, sent through `_say`.

### 3.2 Storage
Base values (`name`, `model`, ...) are never touched. Overrides live in new nullable columns `ov_name`, `ov_aliases`, `ov_model`, `ov_effort`, `ov_tools`, `ov_deny` on the same row id.
- File persona: row kind `override` is created on the first set by UPSERT (dept NULL, status `active`).
- Hired persona: its existing `hired` row is used. Base `name` and `model` stay at the hire-time values; `kind` is never changed.
- UPSERT, one column per call:
  `INSERT INTO personas_runtime (id, kind, <col>, updated_by) VALUES (?1,'override',?2,?3) ON CONFLICT(id) DO UPDATE SET <col>=excluded.<col>, updated_by=excluded.updated_by, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')`
  The `name` field sets `ov_name` and `ov_aliases` together.
- Reset: `UPDATE personas_runtime SET <col>=NULL ... WHERE id=?1`. The `name` field clears `ov_name` and `ov_aliases`. The `tools` field clears `ov_tools` and `ov_deny`. Empty override rows stay.

### 3.3 Field rules
`field` must be one of `name|model|effort|tools`, else `field_invalid`. The value is stripped and capped at 400 chars at the command layer.

effort:
- `low|medium|high`, else `effort_invalid`.

model:
- (a) `core/agents/persona.py` `_MODEL` fullmatch, else `model_invalid`.
- (b) `prov, mid = parse_model(value)` (`core/provider/registry.py`; `gemini` maps to `google`).
- (c) `anthropic` requires `mid` to start with `claude-`; `google` requires `gemini-`; else `model_invalid`.
- (d) `mid` must be in `core/budget/prices.py` `TOKEN`, else `model_unpriced`. Unit models are refused.
- (e) `prov` must be in `ctx.providers`, else `provider_unconfigured`.
- Stored as typed.
- `cheap_model` (voice runs, `engine.py` `_run`) is not changed (OQ-5).

name:
- (a) `StaffService._check_text(value, 1, 80, "name_invalid")` (charset `_NAME_OK`, no `discord` or `clyde` after `_nk`). This is stricter than the file loader because the name lands in every roster line (`prompt_builder.py` `build_system`) and in the nickname.
- (b) Collision: `others` = `reg.name_keys()` minus entries whose value equals `pid`; `vocab` = `set(others) | (reg.known_ids() - {pid})`; `k = _nk(value)`. `name_taken` if `k in others` or any token of `k` is in `vocab` (same rule as hire).
- Voice rule: `name_taken` if `bare(k) == bare(o)` for any `o` in `others`. `bare(s)` = normalise `s`, remove `PERSONA_NAME_SUFFIX` (`cfg.persona_name_suffix`), strip, remove one leading honorific from `core/voice/talk.py` `HONORIFICS` (`น้อง`, `พี่`, `คุณ`), strip. Use a lazy import.
- (c) If `k == _nk(current effective name)` → `no_change`.
- (d) The old effective name is kept as an alias: `ov_aliases = dedupe-by-_nk([*old ov_aliases, old_name])` minus entries whose `_nk` equals `k`. `old_name` is appended only if `2 <= len <= 32`; the reply says if it is not kept. Keep the last 10. A→B→C gives `[A, B]`; C→A gives `[B, C]`. Empty → NULL.

tools:
- Tokens are split on whitespace; 1..20 tokens; each matches `^[+-][a-z][a-z0-9_]{0,63}$`.
- A token containing `*` → `tool_wildcard` (checked first). Any other bad token → `tools_syntax`.
- The same name with both `+` and `-` → `tool_conflict`.
- Registry additions (`core/agent_tools/registry.py`, class `Registry`):
  - `NEVER_GRANT = frozenset({"screen_capture"})`.
  - `NEVER_DENY = frozenset({"respond"})` (the reply path).
  - `listed()` = names whose `spec.override_only` is False.
  - `grantable()` = `listed()` minus names starting with `approval_` minus `NEVER_GRANT`.
  - Source of truth = live `ctx.tools` at call time.
- `+x`:
  1. If `x` is in the effective deny list: remove `x` from `ov_deny` (restores department and switch access; never grants beyond that).
  2. Else if `x` is in `grantable()`: add `x` to `ov_tools`.
  3. Else if `x` is registered and `override_only`: `tool_not_persona` (it can only be removed).
  4. Else: `tool_not_grantable`.
- `-x`:
  1. `x` not registered → `tool_unknown`.
  2. `x` in `NEVER_DENY` → `tool_not_removable`.
  3. `x` is `override_only` → add `x` to `ov_deny`.
  4. `x` is listed → remove `x` from `ov_tools` (absent → no-op).
- Effective state before the edit:
  - `tools` = `{n in listed() if any(_allows(e, n) for e in entries)}` plus literal non-wildcard entries in `listed()`.
  - `deny` = the effective deny list.
  - Apply the `+`/`-` tokens, sort, store `ov_tools` and `ov_deny` as JSON arrays of concrete names.
  - If both lists are equal to the current ones → `no_change`.
  - Praw `"*"` becomes a frozen concrete list until reset (OQ-6).
- FACT: almost every agent tool (built-in, MCP, code, reminder, artifact, task and brainstorm) is `override_only`. It is offered by its module's `initial()` according to department access and `tools.*.enabled` switches, not by `persona.tools`. `persona.tools` controls about 15 registry tools. `-x` on an `override_only` tool is the only way to block it per persona.

### 3.4 Service operations
`persona_set(pid, field, value, actor)` under `StaffService._lock`:
1. Owner check (`not_owner`).
2. Resolve and validate; compute old and new effective values.
3. Transaction: UPSERT, audit rows (§5.4), commit.
4. `await reg.reload()`. On exception, log `persona.reload_failed` ERROR and raise `reload_failed`. The row stays committed.
5. If the field is `name` and `ctx.voice_manager` exists, call `ctx.voice_manager.personas_changed()`.
6. Log `growth` `persona.setting_changed` WARNING with `id`, `field`, `action=set`, `by=actor.ref`.
7. Return `(old, new)`. The Discord layer replies, then (for `name`) schedules the nickname task (§3.7).

`persona_reset(pid, field|all, actor)`:
- Owner check.
- If the targeted `ov_*` columns are all NULL → `nothing_to_reset`.
- Transaction: `UPDATE` plus one audit row per field that had a value; reload; voice invalidation on `name`; returns the list of fields reset.

`persona_view(pid, actor)`:
- Owner check.
- Returns base, override, effective values, the effective deny list, and sorted `grantable()`.

### 3.5 Merge order (`RuntimePersonaRegistry.reload`)
1. Files first, then rows `ORDER BY created_at, id` as today (dept override, fired, hired collision on base keys, template build).
2. `_base[pid]` = active persona after dept, before overrides. The names map is built from base as today (file names first).
3. For each row with any `ov_*` value and an active `pid`, validate each field independently. An invalid field is dropped and logged `persona.override_dropped` WARNING with `id`, `field`, `reason`; the other fields still apply.
   - `ov_model`: `_MODEL`, family check, `mid` in `TOKEN`; reason `model_unpriced`. The provider is not checked at reload.
   - `ov_effort`: `low|medium|high`.
   - `ov_tools`: JSON list of `^[a-z][a-z0-9_]{0,63}$`; reason `tools_invalid`.
   - `ov_deny`: JSON list of `^[a-z][a-z0-9_]{0,63}$`; reason `deny_invalid`. Unknown names are kept, because a tool may be registered later.
   - `ov_name` and `ov_aliases`: keys = `{_nk(ov_name), *_nk(a)}`. If any `names.get(k, pid) != pid`, drop both (reason `name_collision`; the file or the earlier persona wins). Else `names[k] = pid`.
4. Effective = `dataclasses.replace(base, model, effort, tools=tuple, deny=tuple, name=ov_name, aliases=dedupe(base.aliases + ov_aliases) minus effective name key)`. For a hired persona with `ov_name`, rebuild with `_build(row, name=ov_name)` so the `{name}` template uses it.
5. Swap `_by_id`, `_by_name`, `_names`, `_ov` together (no `await` between). New read methods: `base(pid)`, `overrides(pid)`.

### 3.6 Invalidation
- `reload()` is the invalidation. The reply gate (tier 1), voice `talk._names`, the prompt roster, brainstorm members and the provider `configured_models` read `personas.all()` on every call.
- `VoiceManager._stt` (`core/voice/session.py` `stt`) caches `persona_names()`. Add `VoiceManager.personas_changed()` that sets `self._stt = None`.
- Running runs keep their settings: `Engine.run` takes the frozen `Persona` once.

### 3.7 Nickname (name set and reset; after the reply; never fatal)
- `bot = app.client_for(pid)`; `g = bot.get_guild(cfg.discord_guild_id)` if `bot` else None.
- `g` is None → reason `no_bot`. `len(name) > 32` → `too_long`.
- Otherwise `await asyncio.wait_for(g.me.edit(nick=name), 10)`. `Forbidden` → `forbidden`. `HTTPException` or timeout → `http`.
- Log `growth` `persona.nick` INFO `ok=true`, or WARNING `ok=false` with `reason` and `id`.
- Run via `ensure_future`; catch everything.
- Reset of the name uses the base name.

### 3.8 Exceptions and concurrency
- DB error → rollback, log `persona.set_failed` ERROR with `exc_type`, reply `growth_unavailable`.
- `_lock` serialises writes; reload runs inside the lock.
- Service work is DB-only (under 3 s); the nickname runs after the reply.
- Commit OK but reload fails → `reload_failed` reply.

## 4 Diagrams
```mermaid
sequenceDiagram
    participant O as Owner (Discord)
    participant C as growth_commands.persona_set
    participant S as StaffService
    participant DB as SQLite
    participant R as RuntimePersonaRegistry
    participant V as VoiceManager
    participant D as Discord API
    O->>C: /persona set persona:mali field:model value:anthropic/claude-haiku-5-5
    C->>C: _start (origin, actor)
    C->>S: persona_set(pid, field, value[:400], actor)
    S->>S: is_owner(cfg, policy, actor)
    alt not owner
        S-->>C: GrowthError not_owner
        C-->>O: ephemeral refusal (EN/TH), command.denied log
    else owner
        S->>S: validate field and value (3.3)
        alt invalid
            S-->>C: GrowthError code
            C-->>O: ephemeral error (EN/TH)
        else valid
            S->>DB: BEGIN; UPSERT ov_model; INSERT audit_log; COMMIT
            S->>R: reload() (dict swap)
            opt field is name
                S->>V: personas_changed()
            end
            S-->>C: (old, new)
            C-->>O: "mali model: old -> new. Applies from the next run."
            opt field is name
                C->>D: guild.me.edit(nick) best effort
            end
        end
    end
```

## 5 Contracts

### 5.1 Commands and service
Commands: `py-cord` `SlashCommandGroup("persona", "Persona settings (owner only)")`, registered in `register_growth_commands`.
- `view persona:str<=32`
- `set persona:str<=32`, `field` choices `name|model|effort|tools`, `value:str<=400`
- `reset persona:str<=32`, `field` choices `name|model|effort|tools|all`

Service (`StaffService`; `actor` is an Actor object, not `actor.ref`):
- `async def persona_view(self, pid, actor) -> dict`: `{"id", "source": "file"|"hired", "base": {name, aliases, model, effort, tools}, "override": {...}|None, "effective": {...}, "deny": [...], "grantable": [...]}`.
- `async def persona_set(self, pid, field, value, actor) -> tuple[str, str]`.
- `async def persona_reset(self, pid, field, actor) -> list[str]`.

### 5.2 Migration 0015
File: `core/migration/versions/0015_persona_settings.sql` (paste verbatim; the test compares the file to this block).

```sql
-- migrate: foreign_keys=off
CREATE TABLE personas_runtime_new (
  id         TEXT NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 2 AND 32 AND id GLOB '[a-z]*' AND id NOT GLOB '*[^a-z0-9_-]*'),
  kind       TEXT NOT NULL CHECK (kind IN ('hired','override')),
  name       TEXT CHECK (name IS NULL OR length(name) BETWEEN 1 AND 80),
  aliases    TEXT CHECK (aliases IS NULL OR (json_valid(aliases) AND json_type(aliases) = 'array' AND json_array_length(aliases) BETWEEN 1 AND 10)),
  role       TEXT CHECK (role IS NULL OR length(role) BETWEEN 1 AND 300),
  model      TEXT CHECK (model IS NULL OR length(model) BETWEEN 3 AND 80),
  dept       TEXT CHECK (dept IS NULL OR (length(dept) BETWEEN 2 AND 32 AND dept GLOB '[a-z]*' AND dept NOT GLOB '*[^a-z0-9_-]*')),
  status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','fired')),
  updated_by TEXT NOT NULL CHECK (updated_by GLOB 'discord:*' OR updated_by GLOB 'cli:*'),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  ov_name    TEXT CHECK (ov_name IS NULL OR (length(ov_name) BETWEEN 1 AND 80 AND ov_name = trim(ov_name))),
  ov_aliases TEXT CHECK (ov_aliases IS NULL OR (json_valid(ov_aliases) AND json_type(ov_aliases) = 'array' AND json_array_length(ov_aliases) BETWEEN 1 AND 10 AND length(ov_aliases) <= 1000)),
  ov_model   TEXT CHECK (ov_model IS NULL OR (length(ov_model) BETWEEN 3 AND 80 AND ov_model GLOB '?*/?*' AND ov_model NOT GLOB '*[^A-Za-z0-9._/-]*')),
  ov_effort  TEXT CHECK (ov_effort IS NULL OR ov_effort IN ('low','medium','high')),
  ov_tools   TEXT CHECK (ov_tools IS NULL OR (json_valid(ov_tools) AND json_type(ov_tools) = 'array' AND json_array_length(ov_tools) <= 64 AND length(ov_tools) <= 4000 AND instr(ov_tools, '*') = 0)),
  ov_deny    TEXT CHECK (ov_deny IS NULL OR (json_valid(ov_deny) AND json_type(ov_deny) = 'array' AND json_array_length(ov_deny) <= 128 AND length(ov_deny) <= 6000 AND instr(ov_deny, '*') = 0)),
  CHECK (kind = 'override' OR (name IS NOT NULL AND aliases IS NOT NULL AND role IS NOT NULL AND model IS NOT NULL AND dept IS NOT NULL)),
  CHECK (kind = 'hired' OR (name IS NULL AND aliases IS NULL AND role IS NULL AND model IS NULL)),
  CHECK (ov_aliases IS NULL OR ov_name IS NOT NULL),
  CHECK (kind = 'override' OR id NOT IN ('system','praw','admin','hq','everyone','here'))
) STRICT;
INSERT INTO personas_runtime_new (id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at)
SELECT id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at FROM personas_runtime;
DROP TABLE personas_runtime;
ALTER TABLE personas_runtime_new RENAME TO personas_runtime;
```

Rollback. The runner is forward-only (`core/migration/runner.py`). The supported rollback is the automatic pre-migrate backup (`backups/pre-migrate-*`). The manual SQL below is kept in the spec only (it is not a numbered file). It drops all override values (`ov_*`, including `ov_deny`) and keeps the rows, except rows with a reserved id (such as Praw's override row), which it deletes. Rollback therefore restores file-level tool access: every tool the owner blocked comes back. Before a rollback, export the settings with `SELECT id, ov_name, ov_aliases, ov_model, ov_effort, ov_tools, ov_deny FROM personas_runtime` so they can be re-applied by hand (G1T087-06b). Run it with `PRAGMA foreign_keys=OFF` inside `BEGIN IMMEDIATE ... COMMIT`, then restart the old code.

```sql
-- Manual rollback to the 0004 schema. ov_* columns (including ov_deny) are dropped; rows are kept.
CREATE TABLE personas_runtime_old (
  id         TEXT NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 2 AND 32 AND id GLOB '[a-z]*' AND id NOT GLOB '*[^a-z0-9_-]*' AND id NOT IN ('system','praw','admin','hq','everyone','here')),
  kind       TEXT NOT NULL CHECK (kind IN ('hired','override')),
  name       TEXT CHECK (name IS NULL OR length(name) BETWEEN 1 AND 80),
  aliases    TEXT CHECK (aliases IS NULL OR (json_valid(aliases) AND json_type(aliases) = 'array' AND json_array_length(aliases) BETWEEN 1 AND 10)),
  role       TEXT CHECK (role IS NULL OR length(role) BETWEEN 1 AND 300),
  model      TEXT CHECK (model IS NULL OR length(model) BETWEEN 3 AND 80),
  dept       TEXT CHECK (dept IS NULL OR (length(dept) BETWEEN 2 AND 32 AND dept GLOB '[a-z]*' AND dept NOT GLOB '*[^a-z0-9_-]*')),
  status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','fired')),
  updated_by TEXT NOT NULL CHECK (updated_by GLOB 'discord:*' OR updated_by GLOB 'cli:*'),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  CHECK (kind = 'override' OR (name IS NOT NULL AND aliases IS NOT NULL AND role IS NOT NULL AND model IS NOT NULL AND dept IS NOT NULL)),
  CHECK (kind = 'hired' OR (name IS NULL AND aliases IS NULL AND role IS NULL AND model IS NULL))
) STRICT;
-- 0004 forbids reserved ids in every row; drop override rows such as praw first (their settings are lost)
DELETE FROM personas_runtime WHERE id IN ('system','praw','admin','hq','everyone','here');
INSERT INTO personas_runtime_old (id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at)
SELECT id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at FROM personas_runtime;
DROP TABLE personas_runtime;
ALTER TABLE personas_runtime_old RENAME TO personas_runtime;
DELETE FROM schema_version WHERE version = 15;
```

Table count is unchanged from version 14 (26 application tables; `sqlite_master` also lists internal tables, so tests compare against version 14, not a fixed number). Retention: rows live as long as the persona.

### 5.3 Existing test assertions
None invalidated. Base CHECKs are unchanged, and HEAD constants are computed.

### 5.4 Audit and logs
No migration: `audit_log` from 0008 allows scope `persona` and actions `set` and `reset`.
- `audit_log`: `scope='persona'`, `ref=pid`, `action` set|reset, `field` name|model|effort|tools.
- `old` and `new` = effective values before and after. `tools` is stored as compact JSON `{"tools":[...],"deny":[...]}`.
- Values pass through `mask_secrets()[:4000]`. `actor` = `actor.ref`.
- Reset all: one row per field, in the same transaction.
- Logs (component `growth`, ids and fixed tokens only, never names or aliases, G033-11):
  - `persona.setting_changed` (`id`, `field`, `action`, `by`)
  - `persona.override_dropped` (`id`, `field`, `reason`)
  - `persona.reload_failed` (`exc_type`)
  - `persona.set_failed` (`exc_type`)
  - `persona.nick` (`id`, `ok`, `reason`)
  - `agent.tool_denied` (`id`, `tool`) when a denied tool is called (§3.3, §6)
- Denials: `command.denied` through `_deny_log` (kind `persona_view|persona_set|persona_reset`, `by`, `reason=<code>`).

### 5.5 Error codes
`GrowthError` → `_ERR` in `growth_commands.py`. Reuse `persona_unknown`, `already_fired`, `name_taken`, `name_invalid`, `growth_unavailable`.
- `not_owner` "Only the owner can change persona settings. / เฉพาะเจ้าของเท่านั้นที่ตั้งค่าพนักงานได้"
- `field_invalid` "Unknown field (name, model, effort, tools). / ไม่รู้จักช่องนี้"
- `model_invalid` "Model must be provider/id, e.g. anthropic/claude-sonnet-5-5. / รูปแบบโมเดลไม่ถูกต้อง"
- `model_unpriced` "This model has no price in the spend table. / โมเดลนี้ไม่มีราคาในตารางค่าใช้จ่าย"
- `provider_unconfigured` "That provider has no API key on this bot. / ผู้ให้บริการนี้ยังไม่ได้ตั้งค่า"
- `effort_invalid` "Effort must be low, medium or high. / ระดับต้องเป็น low, medium หรือ high"
- `tools_syntax` "Use +tool or -tool, space-separated (max 20). / ใช้ +ชื่อ หรือ -ชื่อ คั่นด้วยช่องว่าง (ไม่เกิน 20)"
- `tool_wildcard` "Wildcards (*) are not allowed. / ห้ามใช้ *"
- `tool_conflict` "The same tool is both added and removed. / เพิ่มและลบเครื่องมือเดียวกันพร้อมกันไม่ได้"
- `tool_unknown` "Unknown tool. / ไม่รู้จักเครื่องมือนี้"
- `tool_not_grantable` "That tool cannot be granted. See /persona view for the list. / ให้เครื่องมือนี้ไม่ได้ ดูรายการใน /persona view"
- `tool_not_persona` "That tool follows department access and switches; it can only be removed. / เครื่องมือนี้ควบคุมด้วยสิทธิ์แผนกและสวิตช์ ถอดได้อย่างเดียว"
- `tool_not_removable` "This tool cannot be removed. / ถอดเครื่องมือนี้ไม่ได้"
- `no_change` "Nothing changed. / ไม่มีอะไรเปลี่ยน"
- `nothing_to_reset` "No override to reset. / ไม่มีค่าที่ตั้งไว้ให้รีเซ็ต"
- `reload_failed` "Saved, but active only after a restart. / บันทึกแล้ว แต่มีผลหลังรีสตาร์ท"

Success replies:
- set: `"{pid} {field}: {old} -> {new}. Applies from the next run. / มีผลตั้งแต่งานถัดไป"`. For tools, show the `+a -b` diff.
- name adds: `" Old name kept as alias. / ชื่อเดิมใช้เรียกได้"` or `" Old name too long to keep as alias. / ชื่อเดิมยาวเกินจะเก็บเป็นชื่อเล่น"`, plus `" Server nickname updates if the bot has permission. / ชื่อในเซิร์ฟเวอร์จะเปลี่ยนถ้าบอทมีสิทธิ์"`.
- reset: `"{pid}: {fields} back to the {file|hired} value. / กลับเป็นค่าเดิมแล้ว"`.

### 5.6 `/persona view`
Ephemeral, split when over 2000 chars, sent through `_say`.
- Header: `"{pid} · {file|hired} · dept {dept}"`.
- Per field: `"{field}: {effective}  [override; {source}: {base}]"` or `"{field}: {effective}  [{source}]"`.
- `"aliases kept: a, b"` when `ov_aliases` is set.
- `"tools: ..."` effective.
- `"blocked: ..."` effective deny list (A1).
- `"grantable: ..."` sorted.
- Footer: `"Applies from the next run; running work keeps its settings. / มีผลตั้งแต่งานถัดไป"`.

## 6 Security notes
- AuthZ: the owner check inside the service (fresh role lookup) covers every caller. View is owner-only. Agents have no tool. The DB CHECK refuses `agent:*`.
- Tool grants:
  - The allow-list is the live `Registry.grantable()`.
  - `override_only` tools never match a persona list (`registry.py` `for_agent`).
  - `approval_*` and `screen_capture` are never grantable. `respond` cannot be removed.
  - Wildcards are refused at input and by the DB CHECK.
  - Reload re-validates every list.
  - Built-in switches stay authoritative.
- Tool blocks (A1): the deny list is a per-persona block list. It narrows only; it never grants.
  - Enforcement is central, not per module. It applies (1) at the final tool offer for every run, including `tools_override`, catalog and `tool_use` loading (TASK-078), and module `initial()` offers (`registry.py` `for_agent` is the offer chokepoint); and (2) at call time in the engine tool dispatch (`core/agents/engine.py`). A call to a denied tool by name is refused with a tool error and logged (`agent.tool_denied`), so a model that remembers a name cannot call it.
  - The exact chokepoint lines are to be cited by the backend handoff.
- Cost: `image_generate` is grantable, paid, and has no switch. An owner grant adds spend. This is accepted and recorded here.
- Models: priced ids only; family check; configured provider; reload drops an override whose id has left `TOKEN`.
- Names: `_NAME_OK` charset (no `@ < > \` |`, so no mention or markdown injection into the roster prompt or the nickname); exact, token and voice-bare collision checks; reload drops a colliding override, and the file wins.
- Logs: ids and tokens only. Values go only to `audit_log` (masked, 4000 char cap).
- Limits: value 400 chars; 20 tool tokens; `ov_tools` 64 items; `ov_deny` 128 items; `ov_aliases` 10 items; one lock.
- Residual: file persona prompt bodies may still state the old name (OQ-1).

### 6.1 Gate 1 conditions (binding, 2026-12-19)

Security Gate 1 is CONDITIONAL_APPROVE (`docs/security/2026-12-19-gate1-task087-persona-settings.md`). Each condition below is required and is built test-first; the full text, required behaviour and tests are in that file, section 3. Where it conflicts with §3 to §5 of this spec, the gate wins.

- G1T087-01 High — the block list must hold on every offer path and at call time.
- G1T087-02 Medium — `-x` on a listed tool must also block it centrally.
- G1T087-03 Medium — `reload` must re-check each override and drop any that are not allowed now.
- G1T087-04 Low — `grantable()` must be an allowlist.
- G1T087-05 Low — names that are common words (employee rule 1).
- G1T087-06 Low — migration, rollback and audit size.
- G1T087-07 Low — bundled actor fix (`growth_commands._run` "`call(s, actor.ref)`").
- G1T087-08 Info — what the replies say.

## 7 Tests
New file `tests/test_migration_0015.py`:
- File equals §5.2.
- Both row kinds and all columns preserved from 14.
- Table count (26) and `integrity_check`.
- CHECK refusals: `ov_effort 'max'`; `ov_tools` with `*`; non-array or 65 items in `ov_tools`; `ov_deny` with `*`; `ov_deny` non-array; `ov_model 'nomodel'` or with a space; `ov_aliases` without `ov_name`; `ov_name ' x'`; `updated_by 'agent:x'`.
- A hired row accepts `ov_*` with base `name` and `model` intact.
- Manual rollback SQL restores the 0004 schema with all rows.

New file `tests/test_persona_settings.py`:
- AG1: non-owner → `not_owner`, no row, no audit. Owner ID ok. Founder ok. CLI refused. No ToolSpec name contains `persona`. View by non-owner refused.
- AG2 (tools):
  - `+approval_decide` → `tool_not_persona`.
  - `+approval_request` → `tool_not_grantable`.
  - `+screen_capture` refused.
  - `+x` on an `override_only` tool that is not denied → `tool_not_persona`.
  - `+*`, `-*`, `+knowledge_*` → `tool_wildcard`.
  - `+x -x` → `tool_conflict`.
  - `-respond` → `tool_not_removable`.
  - `-nosuchtool` → `tool_unknown`.
  - Tampered `ov_tools` `["approval_decide","screen_capture"]` is not offered by `for_agent`.
  - `BuiltinTools.initial` unchanged while the switch is off.
- AG2 (deny, A1):
  - `-web_search` blocks the offer and the call (call-time refusal logged `agent.tool_denied`).
  - `+web_search` restores the offer, still subject to the switch.
  - `-respond` refused.
  - `-approval_decide` on a department head removes it from the head's offer.
  - The deny list survives reload.
  - Tampered `ov_deny` containing `*` is refused by the CHECK.
  - The catalog and `tool_use` path cannot load a denied tool.
- AG3: unpriced → `model_unpriced`; `gemini/claude-opus-5-5` → `model_invalid`; provider missing → `provider_unconfigured`; reload with the id removed from `TOKEN` → override dropped and logged.
- AG4 (names): another persona's name or alias → `name_taken`; token rule; `"น้องมะลิ"` vs `"มะลิ"` → `name_taken`; a later file persona with the same name → reload drops `ov_name`; after rename, the reply gate `tier1` hits `pid` for the old and new names; `talk.address` resolves the new name; `personas_changed` resets `_stt`.
- Other:
  - Hired: set model, then reset → hire-time model.
  - Reset all.
  - `nothing_to_reset`; `no_change`.
  - Aliases A→B→C gives `[A, B]`; 11 renames keep 10.
  - A 33-char old name is not kept.
  - Praw `"*"` expansion.
  - An in-flight run keeps the old model.
  - Audit fields exact and masked; `tools` audit is `{"tools":[...],"deny":[...]}`.
  - Reload failure → `reload_failed` with the row committed.
  - Fired persona → `already_fired`.

New file `tests/test_growth_commands.py`:
- View, set and reset replies in EN and TH.
- Denials logged as `command.denied`.
- Nickname `Forbidden` logged with an ok reply.
- Name over 32 → `too_long`.
- No bot → `no_bot`.

Backend regression (main thread finding, §9): a test with the real `StaffService` for `/hire`, `/fire`, `/move` (the `actor.ref` fix), because the existing tests use a fake service.

## 8 Open questions
- OQ-1: Rename updates the roster line, aliases, routing, voice and nickname. File prompt bodies keep their text. Default: no prompt change.
- OQ-2: `approval_request` counts as an approval tool: removable, and restorable only by reset. Default: yes.
- OQ-3: RESOLVED by the owner, 2026-12-19. `-tool` works for every registered tool through the per-persona deny list (`ov_deny`). `+tool` grants only `grantable()` tools. Folded into §3.3, §5, §6 and §7 as Amendment A1.
- OQ-4: No settings-channel restriction. Default: none.
- OQ-5: `cheap_model` is not editable. Default.
- OQ-6: Praw `"*"` freezes into a concrete list after its first tools edit. Default: accept.

## 9 Files per agent
- Database: `core/migration/versions/0015_persona_settings.sql` (exact §5.2); `tests/test_migration_0015.py`.
- Backend:
  - `core/agent_tools/registry.py`: `NEVER_GRANT`, `NEVER_DENY`, `listed`, `grantable`, and the deny-aware offer.
  - `core/agents/engine.py`: call-time deny check and `agent.tool_denied` log.
  - `core/growth/personas.py`: reload merge (§3.5), `_build` `name` argument, `base()`, `overrides()`, `persona_view`, `persona_set`, `persona_reset`, validators.
  - `core/voice/session.py`: `personas_changed`.
  - `core/discord/growth_commands.py`: `_ERR`, handlers with the `_start` gate, nickname task, `persona` group.
  - `CHANGELOG.md`.
  - Tests listed in §7.
- Main thread finding, in backend scope: `growth_commands._run` calls `call(s, actor.ref)` (`core/discord/growth_commands.py:68`), but `StaffService.hire`, `fire`, `move`, `_clear_head` and `_audit` read `actor.ref` (`core/growth/personas.py:186,230,251,260`). This raises `AttributeError` on `/hire`, `/fire` and `/move`; `dept_add` is likely affected too. The tests use a fake service, so they do not catch it. Fix: pass the `Actor` to the staff calls (check what lessons and overlays callers expect; they may expect a str), and add a test with the real `StaffService`.

## 10 Book
Chapters affected (updated 2026-12-19 after the build):
- `data.md`: migration 0015, `head`, `ov_*` columns including `ov_deny`.
- `modules/core.md`: runtime personas, `/persona`, merge order.
- `modules/tools-and-extensions.md`: grantable rule, deny list, call-time enforcement.
- `operations.md`: Change Nickname permission for persona bots.
- `00-INDEX.md`: the stale "0001 to 0013 (24 tables)" line is fixed (now 0001 to 0015, 26 tables).
