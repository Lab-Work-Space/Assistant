---
title: "Security Gate 2 — TASK-092 never-pinned MCP tools logged at INFO (fix/mcp-unpinned-log)"
date: 2026-12-24
status: approved
verdict: APPROVED
task: TASK-092 (branch fix/mcp-unpinned-log)
tree: origin/master...7d3aaa6
inputs: docs/specs/2026-11-24-phase2a-integrations-spec.md 3.7 (R9), docs/helper/setup.md 10.5
---

# Security Gate 2 — TASK-092 never-pinned MCP tools

## Contents
1. Verdict
2. Questions settled
3. Findings G2T092-01..03
4. What was run
5. Not checked, missing context, audited files

## 1. Verdict
**APPROVED.** No Critical, High or Medium finding. The change relabels a tool that was already blocked: status `changed` becomes `unpinned`, WARNING becomes INFO. No path makes such a tool callable. One Low and two Info items are open and do not block the merge.

## 2. Questions settled

### Q1. Can a tool with an empty, whitespace or malformed hash become callable? No.
- **Loader.** `policy.py` `_parse_tool` accepts only `""` or 64 lowercase hex characters (`_HEX64.fullmatch`). Whitespace, upper case, a trailing newline, a short value and non-strings raise `policy_bad_hash`. A missing key becomes `""`.
- **Comparison.** `host.py` `_compare` tests the empty hash before the hash match, and `active` is set only in the last branch. Bad values placed past the loader also stayed blocked: falsy ones are `unpinned`, the others `changed`.
- **Every reader tests for `active`, not for a list of blocked values.** `McpHost.active` filters on `st == "active"`; `McpHost.call` refuses `!= "active"`.
- **Gateway.** `offer_service`, `handle` and the host-initiated call all resolve the tool through `host.active()`. A cached tool spec still goes through `handle`.
- **Replay of approved calls.** `replay.py` `_checks` refuses when `host.active(svc).get(tool)` is None, before it compares hashes, so an empty stored hash cannot match an empty policy hash.
- **`list_changed` re-run.** It calls the same `_compare`, which builds a new status map and replaces the old one. A pinned tool whose policy entry was blanked became inactive on the re-run.

### Q2. Does INFO hide something an operator needs? Not in a way that blocks the merge.
- INFO is still written to the log file (`write_log` has no level filter). Only the copy to `#bot-log` stops.
- **The change makes real alerts easier to see.** `syslog.py` drops repeats of the same level, system and event within 60 s and does not look at the tool name. Five unpinned tools followed by one changed tool gave one message, naming the first unpinned tool; the changed tool was only a `+5` count. The policy files hold 106 empty hashes (github 100, google 5, clickup 1), so this could happen at any start where some of those tools are live.
- **A server update that exposes a tool.** Not in the policy: still WARNING `mcp.tool_unclassified`. In the policy with an empty hash: INFO, blocked. Server version files under `mcp/` are held from auto-deploy, so an update is a manual step.
- **A pinned hash that is blanked:** see G2T092-01.

### Q3. Does any consumer rely on the old status value or event name? No.
- `/mcp status` uses `active`, `blocked` (all that are not active) and `unclassified`. Its numbers do not change.
- Growth signals fire only on ERROR and CRITICAL, and `gaps.py` lists `mcp` as an excluded system.
- `deploy/watch.py` reads no log events. No SQL, script or other module names `mcp.tool_changed`.
- The `changed` status in `core/artifacts` is a separate database field.

## 3. Findings
| ID | Sev | Where | Finding | Status / remediation |
| :--- | :--- | :--- | :--- | :--- |
| G2T092-01 | Low | `host.py:528` `elif not tp.tool_sha256` | The host cannot tell "never pinned" from "pin removed". A commit that blanks a pinned hash turns the tool off with only INFO lines (`mcp.tool_unpinned`, and `mcp.call` with `tool_blocked` when it is used). `policy.toml` is not held, so the commit auto-deploys after merge. The effect is loss of the tool, not extra access. | Accept. Such a PR is outside the auto-merge zone (`tools/self/` only), so a person sees the diff, and the blocked count in `/mcp status` rises. |
| G2T092-02 | Info | `host.py:330` `_Svc.status` comment | The comment lists `active, changed, unclassified, invalid` and omits `unpinned`. | Optional one-word fix. Owner: backend. |
| G2T092-03 | Info | `syslog.py` `format_line` key; `host.py` `status()` | Already present before this change. When one update changes several tools, `#bot-log` names only the first, and `/mcp status` never names changed tools. The log file has all of them. | Accept, or add the tool name to the key later (needs a spec edit). |

## 4. What was run
- MCP host, policy, gateway and replay tests: `189 passed in 70.22s`.
- MCP commands, configs, settings and masking, auto-deploy, growth gaps and artifact gateway tests: `267 passed in 21.17s`.
- The new test against master's `host.py` in a scratch copy: it fails there (`1 failed, 1 passed`), so it does test the fix.
- Probe: 13 hash values through the loader and 9 past it into `_compare`, each with a re-run on a changed description; plus pin, then blank, then re-run. Only the exact correct hash became active, and it lost that on the changed description.
- Probe: forwarder with 5 unpinned and 1 changed event, as described in Q2.
- `setup.md` 10.5 and the spec's R9 text match the code.

## 5. Not checked, missing context, audited files
- Not checked: the VPS, GitHub, CI, the full test suite, and how many of the 106 unpinned tools the live servers offer.
- Not relevant to this diff: dependencies, containers, transport, native memory. None changed.
- Missing context: no `CLAUDE.md` and no `.claude/rules/` in the project.
- `docs/security/_index.md` has no entry for this file yet; it was out of this audit's write scope.

md5 (first 12 hex) at 7d3aaa6:
```
2188d26a5135 core/mcp/host.py
5639f32afae0 core/mcp/policy.py
0e8c7ba68117 core/mcp/gateway.py
dbe61bbd3103 core/mcp/replay.py
a8c2009d0eec core/mcp/ext.py
dcddc453194b core/discord/mcp_commands.py
b1b2063f2bd6 core/discord/syslog.py
4d4d4a49b498 tests/test_mcp_host.py
96d6dd6d7773 docs/helper/setup.md
e71710cd14d1 docs/specs/2026-11-24-phase2a-integrations-spec.md
```
