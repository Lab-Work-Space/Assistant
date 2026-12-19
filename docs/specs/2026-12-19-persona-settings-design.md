# Persona settings from Discord — design (TASK-087)

Owner request 2026-12-19: the system should run smoothly and on its own end to end, with name, model, tools and effort configurable per persona. Approved by the owner 2026-12-19 (design below). First of three projects; the other two are the self-change pipeline (TASK-088) and capability-gap logging (TASK-089), designed later.

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions · Constraints · Left to the sa spec

## Facts (2026-12-19)
- Persona files (`prompts/<dept>/*.md`) already carry `name`, `model`, `effort` (`low|medium|high`) and `tools` in frontmatter (`docs/development/persona-format.md` §2; loader `core/agents/persona.py:60`). Changing them needs a file edit and a deploy.
- `/hire` writes `personas_runtime` rows (kind `hired`, migration 0004). A hired persona gets `cheap_model = DEFAULT_CHEAP_MODEL` and tools from the fixed `HIRED_TOOLS` list (`core/growth/personas.py:19`). It cannot change model, effort or tools afterwards.
- `personas_runtime` kind `override` rows may only change `dept` and `status`: a table CHECK forces `name`, `aliases`, `role` and `model` to NULL for overrides (`core/migration/versions/0004_growth.sql:87`).
- Tool offer: `core/agent_tools/registry.py:49`. `override_only` tools (the approval tools, `core/agent_tools/approval.py:71`) are offered only through `tools_override`, never through persona tool lists. Built-in tool switches (`tools.*.enabled`) still gate every built-in tool.
- Prices: `core/budget/prices.py`. A model missing there cannot be costed in the spend report.
- Owner check: Founder role or `OWNER_DISCORD_USER_ID` (TASK-081).

## Intent
The owner tunes the team (cost, quality, what each persona may do) from Discord in seconds, without a code change or deploy, and can always go back to the reviewed file values.

## Goals
- `/persona view|set|reset` for `name`, `model`, `effort`, `tools`, on file personas and hired personas.
- The change takes effect from the next agent run, with no restart.
- Every change is audited: who, persona, field, old value, new value, when.

## Non-goals
- Editing `role`, `traits`, `fragments`, `color`, `avatar` or prompt text (prompts stay human-written, persona-format §6).
- Changing the Discord bot account username (rate-limited by Discord); only the server nickname.
- Self-change by agents (TASK-088).

## Anti-goals (failure even if it works)
- An agent, or a non-owner human, can change any persona setting.
- A tool grant that bypasses `override_only`, owner-only tools (`screen_capture`), or a `tools.*.enabled` switch.
- A model whose cost the spend report cannot compute.
- A name that collides with another persona's name or alias, so routing or voice wake-words become ambiguous.

## Approaches
1. **Override columns in `personas_runtime` (chosen).** Migration 0015 rebuilds the table so `override` rows may also hold `name`, `model`, `effort`, `tools`; the runtime registry merges file values with the override. Reuses the existing override path, `/persona reset` clears one column. Trade-off: a table rebuild migration.
2. Settings keys (`persona.<id>.model` in the settings table). No migration, but per-persona keys explode, collision and grant checks land in a generic settings layer, and hired personas would need two places.
3. Bot edits persona files and commits. Needs the self-change pipeline (TASK-088) and a deploy per change; rejected for speed and because prompts stay human-written.

## Decisions (owner-approved 2026-12-19)
- Commands: `/persona view persona:<id>`, `/persona set persona:<id> field:<name|model|effort|tools> value:<v>`, `/persona reset persona:<id> field:<f|all>`. Tools value: `+tool` adds, `-tool` removes (several, space-separated).
- Who: owner only (Founder role or `OWNER_DISCORD_USER_ID`). Agents get no tool for this.
- Effect: from the next agent run; files are never edited; `reset` returns to the file (or hired) value.
- `model`: must be `provider/id` with the id present in `core/budget/prices.py` and the provider configured.
- `effort`: `low|medium|high`.
- `tools`: removing is always allowed; adding only tools on a grantable list (registered tools, not `override_only`, not owner-only, not approval tools). A switch that is off still blocks the tool.
- `name`: 1–80 chars, same rules as the persona file (no `discord`/`clyde`), unique against every persona name and alias after normalisation; the old name stays as an alias; the bot's server nickname is updated when it has permission (failure is logged, not fatal).

## Constraints
- SQLite, migration 0015 with rollback (table rebuild keeps all rows).
- Bilingual (EN/TH) replies like other commands; audit to the existing audit/log path, no secrets.
- Running agent runs keep the settings they started with.

## Left to the sa spec
- Exact column types and CHECKs, merge order with `dept`/`status` overrides, cache invalidation in the runtime registry.
- Grantable tool list source of truth and how `+*` / wildcards are refused.
- Interaction with voice wake-words and `aliases` normalisation (`core/agents/persona.py`).
- Error codes and EN/TH strings; `/persona view` output format (shows file value vs override).
