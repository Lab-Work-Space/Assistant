---
title: "Security Gate 2 — TASK-088 + TASK-089 release (red-team fix verification)"
date: 2026-12-22
status: conditional
verdict: CONDITIONAL_APPROVE
task: TASK-089 / T89-37
tree: 1f06c4d (re-check b3bbcc4)
inputs: docs/security/2026-12-21-redteam-a-self-change.md, docs/security/2026-12-21-redteam-b-system.md, docs/security/2026-12-21-gate2-task088-self-change.md, docs/specs/2026-12-21-self-grow-spec.md (A6)
---

# Security Gate 2 — TASK-088 + TASK-089 release

## Contents
1. Verdict
2. Red-team fixes verified
3. New findings G2T089-01..06 (re-check status per finding)
4. Remaining Low items: deploy or later
5. Conditions before each switch goes on
6. Consolidated VPS / GitHub probe list
7. Main-thread notes: rulings
8. Tests run, missing context, audited files

## 1. Verdict
**Re-check at b3bbcc4 (2026-12-22): CONDITIONAL_APPROVE.** G2T089-01, -02, -03 and -05 are Fixed (§3). The `code.enabled` / G2T089-03 condition is lifted. The release may deploy under these conditions:
- `growth.self_grow.enabled`, `code.self_enabled` and `tools.self.enabled` stay `off` until their §5 conditions are met.
- `code.enabled` follows the Book rule: off until setup §12.1 is signed. It no longer waits on G2T089-03.
- Probes B1, B2, P0-CG, B3 and B8 are done, and the owner decides G2T089-04.

Original verdict at 1f06c4d: CONDITIONAL_APPROVE, with `code.enabled` off until G2T089-03 was fixed.

Results (re-check b3bbcc4):
- Of the 18 red-team findings, 13 are fixed. RT-B-05 is fixed as a side effect of RT-B-02. RT-A-01 and RT-A-05 are fixed through G2T089-01 and -02.
- Five Low items are open: RT-A-07 and RT-B-06..09.
- G2T089-01, -02, -03 and -05 are fixed. G2T089-04 waits for the owner.
- G2T089-06 is new. Its extension-module part is a condition before `growth.self_grow.enabled`; its root-level `.py` part is Info.

## 2. Red-team fixes verified
The red-team PoCs were re-run against HEAD in a separate worktree (`scratchpad/g2_poc_run.txt`): 25 failed and 33 passed. Each failure is a PoC that asserted the old vulnerable behaviour, so a failure means the fix holds. Each failure fails for the expected reason (`protected_path`, `off`, `tainted_run`, `rate_limited`, `gg1`, `&lt;`). At 1f06c4d, two vulnerable PoCs still passed: `test_rta01_..[tools/calc/tool.py]` and `test_rta05_gap_build_row_can_rewrite_trusted_tool`. At b3bbcc4, the first fails (fixed). The second still passes only because it is a unit call with `locked=()` (see the RT-A-05 row).

| ID | Status | Bypass check |
| :--- | :--- | :--- |
| RT-A-01 | Fixed (re-check b3bbcc4; residual Info G2T089-06) | See G2T089-01. Case, `./`, `..`, `//` and leading `/` are still caught for the new prefixes, and a rename is caught as a delete. A symlink from `tools/self/x/` into `mcp/` or `core/` is not a write to the target, and its mode 120000 makes the PR founder tier (`self_classify` `mode`). Package shadows and ancestor `__init__.py` files are caught since 0f3a411; root-level and `.so` shadows are G2T089-06. |
| RT-A-02 | Fixed | `setting_set` checks the truncated value that is stored. The check and `validate` share the same strip and lower, and `reset` returns to seed `off`. |
| RT-A-03 | Fixed | One line per requester. Signal rows are host-made, and rows with no human id are tainted. |
| RT-A-04 | Fixed | U+2039, U+3008 and U+27E8 never normalise to `<`, and no NFD/NFKD step runs before the model. Side effect: every `<` in every tool result now reaches the model as `&lt;`. |
| RT-A-05 | Fixed (re-check b3bbcc4) | See G2T089-02. `test_rta05_gap_build_row_can_rewrite_trusted_tool` still passes by design: it calls `path_rule` with `locked=()`. The service now passes `locked` for gap_build rows. |
| RT-A-06 | Fixed | The 50/day cap applies only to rows with no human id. Human rows keep the 200 cap. |
| RT-A-08 | Fixed | `decide` computes `gated` outside the transaction. Its inputs are never rewritten: lesson scope is set only at INSERT, and the only `json_set` on approvals touches `$.artifact`/`$.mcp`. `decide_as_head` needs `level='dept'`, and Praw cards are `hq`. Praw's dept block (`HQ`) is always empty, because `HQ_ONLY` (`praw`, `exec`) never gets dept-scope lessons. Lesson cards exist only from `LessonService.propose`, and self tasks are Praw-only. Hardening (Info): move `gated` into the UPDATE `WHERE`. |
| RT-B-01 | Fixed | Covers all three `OWNER_ON` keys. |
| RT-B-02 | Fixed | The refusal runs before `_request`. It also covers dispatch classes (`manage_calendar`, Hostinger `execute`). No pinned `read` tool has a write-like name that dispatch does not raise. In the engine, taint is set per call, so a read then a write in one round is refused. Callers without `tainted`: `call_for` is a host-only PR flow (see G2T089-03), and replay needs a human-approved card. `drive_host` is a named exception to "block writes after reading", accepted as Info: `file_library` `save` has no taint refusal, but the file is a human attachment, a recent file or a URL the human typed, and the target is the room's fixed company Drive root. The model chooses only the category name (a Drive folder name) and local metadata. |
| RT-B-03 | Fixed | The cap counts the human id, or the persona id for runs with no human id. Residual Low: no taint refusal. |
| RT-B-04 | Fixed | The residual DoS needs Manage Roles. Set `APPROVER_ROLE_ID`. |
| RT-B-05 | Fixed (moot) | Tainted runs never reach the card. |
| RT-B-10 | Fixed | `_CappedText` replaces `_stdio.TextReceiveStream`, which the SDK looks up at call time. PoC: 32 MiB raised after 0.1 s at 174 MiB (`scratchpad/g2_poc_mcp_line_head.txt`). Restart uses backoff (`_supervise`). |

## 3. New findings

### G2T089-01 (Medium) RT-A-01 residual: the protected list is a denylist with bypass classes
**Re-check (b3bbcc4): Fixed** (0f3a411). Every path listed below now gives `protected_path`, and the RT-A-01 PoC paths fail as expected. Self-tool discovery does not need `__init__.py`: `core/selftools/discovery.py` `FILES` is the three-file set, and `self_classify` `ZONE_RE` matches the same set. Side effect (availability): a grow `bug` row cannot add or edit any `__init__.py`, including under `tests/`. The residual class is G2T089-06.
- **Evidence.** `path_rule(p, True, True, ())` returns None for these paths:
  - `tools/calc/tool.py` and the other `tools/<cat>/tool.py` files, which `core/tools_builtin/loader.py` imports in the bot process
  - `core/tools_builtin/{access,service,pins,loader,run,fetch_child}.py`. `service.py` `url_ok` is the G061-04 URL gate.
  - `core/config/__init__.py`, `core/interfaces/__init__.py`, `core/discord/commands/__init__.py`, `core/tools_builtin/net/__init__.py`. A package directory beats a same-named `.py` module on import, so each one shadows a protected file.
  - `core/__init__.py`, `core/discord/__init__.py` and `core/jobs/kinds/__init__.py`, which run before protected modules
  - `core/jobs/runner.py` and `core/discord/buttons.py`
- **Impact.** A staff-backed grow row can propose authority or sandbox changes. The PR is founder tier, so owner review is the last control, the same as the original finding.
- **Fix (backend).** In `core/code/checks.py` `PROTECTED`:
  - drop `.py` from single-file entries so `core/config` also covers `core/config/`
  - add `core/tools_builtin/` and `core/jobs/`
  - refuse any `__init__.py` under `core/` for grow rows
  - add `tools/` except `tools/self/`
  - extend `test_held_protected_forms` with every path above
- **When.** Before `growth.self_grow.enabled`.

### G2T089-02 (Low) RT-A-05 residual: a gap_build row can still rewrite a trusted tool
**Re-check (b3bbcc4): Fixed** (faa4dda). `_enqueue` passes `locked` for gap_build rows. `_hits_trusted` re-reads trust at ship time. `_after` passes `locked` to `prefilter`. Carve-out: the row's own trust row (`code=this`, `origin='gap_build'`) exists only if `_trust` inserted it when the row was created. `_trust` inserts only when the name is not yet trusted, no `tools/self/<name>/` folder exists and nothing is in flight (`ON CONFLICT DO NOTHING`). So a gap_build row cannot launder another tool's trust. PoC: a gap_build row with `tool_name` set to an already-trusted name keeps that name in `locked` and gets `protected_path`.
- **Evidence.** `core/code/service.py` `_enqueue` sets `locked` only when `origin='self_grow'`, and `_hits_trusted` returns False for other origins. `path_rule("tools/self/pdfcsv/manifest.toml", True, False, ())` is None. ef82f8d changes only the goal text.
- **Impact.** Staff text in the goal can steer the worker into `tools/self/<trusted>/`. The row is clean, so the PR gets auto tier. `/gap build` is Founder-started and skips the grow switch, so `code.self_enabled` gates it.
- **Fix (backend).** Apply `_hits_trusted` and `locked` to `origin IN ('self_grow','gap_build')`, without the row's own `tool_name`.
- **When.** Before `code.self_enabled`, or the owner accepts it. Spec A6 says "never rewrites", which overstates the fix.

### G2T089-03 (High while `code.enabled` is on) A tainted run can start a repo code task (sibling of RT-B-02)
**Re-check (b3bbcc4): Fixed** (2b73353). The PoC now gets `code_refused:tainted_run`. The check sits in the repo branch of `_request`, which serves new tasks and follow-ups (`prior` target). No other path starts a pushing task:
- `/code` commands are list, show and cancel only.
- Artifacts and `drive_host` never reach `CodeService`.
- `start_grow` is host-only: `/gap build` needs a Founder `human_message`, and `gaps.py` uses the `self_grow` trigger.
- `_start` and `_enqueue` only run rows that an allowed request created.
- PR review text in follow-ups is the pre-existing R-1 accepted path, and it needs a clean request.

Across runs, it inherits RT-B-02's model: "ask again in a new message" needs a new clean human turn. The Praw prompt (b3bbcc4) matches the enforcement. This fix widens G2T089-04: repo tasks are now refused too after any read.
- **Evidence.**
  - In `core/code/service.py` `_request`, the non-self branch (`owner = access.github_default_owner`) has no `ctx.tainted` check. Only the self branches refuse `tainted_run`.
  - The bot then pushes `ai/ct-*` and opens the PR through `call_for`, whose `SimpleNamespace` has no `tainted`.
  - PoC `scratchpad/g2t089_03_poc.py` passes at 1f06c4d, which confirms the behaviour. It uses the `tests/code/test_code_service.py` fixtures: a tainted Praw ctx asks for a repo task, and the result is `ok`, `CT-HQ-0001`, with a `code_task` job queued.
- **Origin.** This predates the release (Phase 3A, TASK-060). That gate accepted R-1, "human PR review is the gate against malicious code". It did not consider data published at push time. Asking for this fix is a re-decision under the owner's RT-B-02 choice, like OQ-10. `code.enabled` seeds `off`, and the Book (operations.md) says it stays off until setup §12.1 is signed. Its live state on the VPS is unknown.
- **Impact.** Text Praw reads can make it start a repo task on any org repo (DEV personas: their own scope), with a goal that carries data read in the run. The push publishes that data at push time, before any human review, if the repo is public. This is the same exfiltration that the owner's RT-B-02 decision blocks for MCP writes.
- **Fix (backend, one check).** Refuse `tainted_run` for every `code_task` request, new task or follow-up, when `ctx.tainted`. Add a test for the repo path.
- **When.** Before `code.enabled` is on, so before deploy if the VPS has it on.

### G2T089-04 (Info, availability) `mcp_use` taints the run
**Re-check (b3bbcc4): Open (owner decision).**
- **Evidence.** `untainted("mcp_use", ...)` is False, while `tool_use` is True. The result of `Gateway.use` is fixed text: a count plus pinned tool names.
- **Impact.** After `mcp_use`, every MCP write is refused with `tainted_run`. A write works only when the human's own message names an alias (`ALIASES`), so "ask again" can loop. A run that starts tainted refuses writes too: other members' lines in the context, link previews and attachments all start a tainted run. This fails closed and is not a security gap. It does mean the owner's "block writes after reading" also blocks many plain requests.
- **Fix if the owner wants those writes.** Add `mcp_use` to `UNTAINTED` in `core/agents/engine.py`, with a test. This decision is recommended before deploy.

### G2T089-05 (Low) The `updateTask` carve-out is wide in fields
**Re-check (b3bbcc4): Fixed** (96b0b8f). `set(final) - {"task_id","status"}` runs on the final args that `host.call` sends. Attribution adds `description` only when it is already present (`set_if_absent = false`). These were refused: odd-case keys, an empty key and `custom_fields`. Nested values: a dict or list `status` reaches the server only if a caller skips the registry. In the real path, `ToolRegistry` jsonschema-validates against `offered_schema`, a deep copy of the server `inputSchema` (`status` is a string). The pinned server also checks `status: z.string()`.
- **Bound.** It applies only in a tainted run and only to ClickUp `updateTask`. The task id must be at least 6 characters and appear in the human's own message. Praw is unscoped, and every field is writable (name, description, status, assignees, dates). The target stays inside ClickUp.
- **Impact.** Injected text can rewrite the named task, or copy data read in the run into its description.
- **Fix (backend).** In a tainted run, allow only `{task_id, status}`, which is the cancel use case in `prompts/assistant/Praw.md`.
- **When.** After deploy.

### G2T089-06 (Low: `.so`; Info: root-level `.py`) Denylist residual: module shadowing
- **Evidence.** `path_rule(p, True, True, ())` is None for a repo-root `discord.py`, `anthropic.py` or `json.py`, and for `core/interfaces.so`. The unit runs `python -m core` from `/opt/employee/app` (deploy/employee.service), so the repo root is `sys.path[0]`. Extension loaders come before `.py` in `_get_supported_file_loaders()`.
- **Root-level `.py` (Info).** A grow row can already edit unprotected modules that run in the bot process, such as `core/agent_tools/respond.py` and `core/core.py`. So this adds no new capability. Any path outside `ZONE_RE` makes the PR founder tier, and owner review stays the control.
- **`.so` beside a protected module (Low).** This replaces a protected module, which is the class G2T089-01 closed for packages. It is also a binary the owner cannot read in the PR diff, and owner review is the control this rests on.
- **Fix (backend, one check).** For grow rows, refuse binary extension suffixes (`.so`, `.pyd`, `.pth`) at any depth. Refusing new top-level `*.py` files is optional.
- **When.** Before `growth.self_grow.enabled`.

## 4. Remaining Low items: deploy or later
| ID | Call |
| :--- | :--- |
| RT-A-07 | Deploy; fix if seen in production. |
| RT-B-03 residual | Deploy; add a taint refusal later. |
| RT-B-06 | Deploy; the owner chooses a human-spend ceiling later. |
| RT-B-07 | Deploy; fix before `reminders.enabled` goes on (seed `off`). |
| RT-B-08 | Deploy; extend masking later (`[MNO]`, `sk-proj-`, JWT, `AKIA`). |
| RT-B-09 | Deploy. Add `MemorySwapMax=0` at deploy if probe B2 shows swap; restore the rest after the P0 re-probe. |
| G2T089-02, G2T089-05 | Fixed at b3bbcc4. |
| G2T089-06 | Extension-suffix refusal before `growth.self_grow.enabled`; root-level `.py` Info. |

## 5. Conditions before each switch goes on
**Deploy (all three self switches off):**
- `code.enabled` follows the Book (off until setup §12.1 is signed). G2T089-03 is fixed at b3bbcc4.
- Probes B1, B2, P0-CG, B3 and B8 are done.
- The owner decides G2T089-04.

**`tools.self.enabled`:**
- P-SC5-CG passes (TASK-088 Gate 2 §11.4.2).
- Probe A2 (self-tool sandbox on Linux) passes.

**`code.self_enabled`:**
- `code.enabled` is on (G2T089-03 fixed at b3bbcc4).
- TASK-088 P-SC1..P-SC12 pass.
- The owner signs setup.md §12.7.
- Probe A3 (classifier on real GitHub) passes.
- G2T089-02: fixed at b3bbcc4.
- The owner reviews the active Praw overlay (`/lesson list`, scope `persona:praw`), because lessons approved before 2f6f374 by any approver are still in it.

**`growth.self_grow.enabled`:**
- Every `code.self_enabled` condition is met.
- G2T089-01: fixed at b3bbcc4.
- G2T089-06: grow rows refuse `.so`, `.pyd` and `.pth` (or the owner accepts it in writing).
- P89-1 (T89-36) is recorded, with probe A1.
- Probe A4 passes.

## 6. Consolidated VPS / GitHub probe list
| # | Probe | Source | Before |
| :--- | :--- | :--- | :--- |
| B1 | `grep -c '^APPROVER_ROLE_ID=' /etc/employee/employee.env` (count only) | RT-B §5.1 | deploy |
| B2 | `swapon --show`, `systemd-analyze security employee.service`, the unit's `memory.max` is root-owned | RT-B §5.2 | deploy |
| P0-CG | the full new `[Service]` block as `employee`, run as listed in TASK-088 §11.4.1 | TASK-088 Gate 2 | deploy (unit) |
| B3 | GitHub: master ruleset, who can push, CI required, rename history, `MCP_GITHUB_TOKEN` excludes Assistant, list of public org repos | RT-B §5.3 | deploy |
| B8 | autodeploy P-AD0 | RT-B §5.8 | relying on the timer |
| B4 | does Google `manage_event` invite external attendees | RT-B §5.4 | Info now (tainted writes are refused) |
| B5 | `ARTIFACT_WORKER_VENV` configured | RT-B §5.5 | Info |
| B6 | `stat` on the env file, DB and backup dir; plan an off-host backup | RT-B §5.6 | after deploy |
| B7 | `sysctl kernel.dmesg_restrict kernel.unprivileged_userns_clone` | RT-B §5.7 | `tools.self.enabled` |
| B9 | bot peak RSS with every MCP server up; largest read result (over 4 MiB now drops the service) | RT-B §5.9, RT-B-10 | after deploy |
| P-SC5-CG | self-tool memory, fork, tmpfs and cgroup-escape probe | TASK-088 §11.4.2 | `tools.self.enabled` |
| A2 | self-tool sandbox: `memory.max`, swap 0, `pids.max`, tmpfs and `/dev/shm` charged to the leaf, two concurrent calls against VPS RAM, userns, `/proc`, ptrace, `cgroup.kill` on timeout | RT-A §4 | `tools.self.enabled` |
| P-SC1..12 | the TASK-088 §6 list | TASK-088 Gate 2 | `code.self_enabled` |
| A3 | classifier on real GitHub: crafted bot-fork branch and marker, `edited` after a marker strip, `allow_auto_merge` off | RT-A §4 | `code.self_enabled` |
| P89-1 | fork PR CI runs (T89-36, owner prerequisites G-1/G-2) | T89-36 | `growth.self_grow.enabled` |
| A1 | a run that matches all six fields but belongs to another PR on the bot fork's branch (`pr_ci_verdict` / `grow_ci` check no PR number or author) | RT-A §4, main-thread T89-24 note | `growth.self_grow.enabled` |
| A4 | N2 `isdir` check after autodeploy: `self.root` is the running tree | RT-A §4 | `growth.self_grow.enabled` |

## 7. Main-thread notes: rulings
| Note | Ruling |
| :--- | :--- |
| T89-01: `strftime(x) = col` CHECKs pass on NULL | Accept (Info). Only the host writes these columns. Add `IS NOT NULL` when the migration is next touched. |
| `parse_status` drops the rename origin | Held: `check_index --no-renames` sees D plus A (RT-A §3). |
| grow `path_rule` extras (`..`, `"`) and `codeowners` | Accept. |
| Overall gap cap counts `source='agent'` only | Accept. A6 split it by human id (RT-A-06). |
| Inventory scan globs untracked files | Accept (Info). Only the host writes the tree. |
| Trust-write audit actor `agent:<persona>` (gap_build row uses `discord:{id}`) | Accept. Record it in spec §5.10. |
| Goal length not rechecked after the args replace | Held: `render` caps at `GOAL_MAX` 4000 plus a header. A short goal hits the CHECK and fails closed. |
| `grow_ci` has no author check | Bound: a foreign run can only turn `failed` into `ok`/`pending`, never merge. Probe A1. |

## 8. Tests run, missing context, audited files
Tests, re-check at b3bbcc4, in a separate worktree:
- G2T089-03 PoC: 1 failed with `code_refused:tainted_run`, which means the fix holds.
- RT-A PoCs: 22 failed and 32 passed. `test_rta01_..[tools/calc/tool.py]` now fails (fixed). `test_rta05_gap_build_row_can_rewrite_trusted_tool` still passes by design (unit call with `locked=()`; see §2).
- Re-check PoCs (temporary worktree, removed after the run): the gap_build trust-laundering attempt passed (the name stays locked). Extra and odd keys on a tainted `updateTask` were refused.
- `.venv/bin/python -m pytest -q tests/code tests/test_mcp_gateway.py tests/growth tests/selftools` gave `1067 passed, 2 skipped in 154.57s`.

Tests at 1f06c4d:
- G2T089-03 PoC (`scratchpad/g2t089_03_poc.py`): 1 passed, which means the behaviour is present.
- PoCs: RT-A (4 files) and RT-B (`test_rtb_poc.py`, `test_rtb_mcp.py`, `test_rtb_art.py`) gave 25 failed and 33 passed, as §2 explains. `poc_mcp_line` was re-run with the fix imported.
- Targeted tests in a worktree at 1f06c4d: `.venv/bin/python -m pytest -q tests/test_mcp_gateway.py tests/test_mcp_host.py tests/artifacts/test_service.py tests/test_discord_layer.py tests/discord/test_gap_commands.py tests/growth tests/code tests/acceptance_tools/test_stage6_task065.py tests/test_approvals.py tests/test_approvals_routing.py` gave `1129 passed in 189.22s`.
- The full suite was not run here; it is the main thread's background run.

Missing context: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` do not exist. Of the Book, only operations.md was read (for the `code.enabled` state); the rest was skipped because the scope was the fix diffs.

md5 (first 12 hex) at the end of the re-check (b3bbcc4):
```
8f5211d982b6 core/discord/commands.py
3eacdf1ddd79 core/discord/client.py
30fd7eb9328f core/artifacts/service.py
0e8c7ba68117 core/mcp/gateway.py
4eeb46d7d1cc core/mcp/host.py
28b8f69ac1a0 core/code/checks.py
d6d7529fb15a core/code/service.py
d697de5e04e3 core/code/tools.py
ab32627757e4 core/jobs/kinds/code_task.py
0c3a996ee7a0 core/agents/untrusted.py
deba16d84a5f core/agents/engine.py
769ddb338167 core/growth/gaps.py
181905a93549 core/growth/lessons.py
c196336eb0b9 core/growth/overlays.py
886200b8c0bb core/approvals/service.py
89beb284c13b core/library/service.py
761358dbc9ea prompts/assistant/Praw.md
ce5064cb3161 mcp/google/policy.toml
f41faf6e9229 mcp/clickup/policy.toml
2e16e96a0dda core/settings/service.py
5639f32afae0 core/mcp/policy.py
94df8c915a3e mcp/hostinger/policy.toml
5932218af9f5 core/tools_builtin/service.py
acfbd8a90372 .github/scripts/self_classify.py
be09a99bdc22 tools/file/library/tool.py
ab8d65ea56b4 core/approvals/depts.py
e5044d5ac154 core/selftools/discovery.py
375c84ee9a58 core/agent_tools/registry.py
```

## Main-thread record (2026-12-22)
- G2T089-04: decided by the owner on 2026-12-22. The RT-B-02 question named MCP results as outside content, and the owner chose "block writes after reading". `mcp_use` stays tainting; no change to `UNTAINTED`.
- G2T089-06 part 1: Fixed in 322fbc0. Grow rows refuse `.so`, `.pyd`, `.pth` and `.dylib` paths at any depth (test `test_grow_refuses_native_and_pth_files`, red before the fix).
- Pre-deploy probes, 2026-12-22 (VPS read-only as the ops account with sudo; GitHub via the API):
  - B1: `APPROVER_ROLE_ID` is NOT set (count 0). After RT-B-04 the bot refuses to start if two Discord roles share the approver role name. Before or at deploy: confirm the name is unique, or set `APPROVER_ROLE_ID` (owner). A failed start is covered by the deploy rollback.
  - B1b: the env sets neither `JOB_MAX_CONCURRENCY` nor `JOB_MEMORY_LIMIT_MB`, so the defaults (1 job, 1024 MB) apply and fit `MemoryMax=2600M`.
  - B2: swap is `/swapfile`, 2 GiB, 21 MiB used. `systemd-analyze security employee.service` gives 2.9 OK. The unit's `memory.max` is `root:root 0644`, 2726297600 (2600M). The delegated-subtree check waits for the new unit (P0-CG).
  - B3: ruleset `master-protection` is active on the default branch with an empty bypass list. It allows no deletion and no force push, and requires a pull request and status check `test`. `allow_auto_merge=false`. The only public org repo is Assistant. Collaborators: 3 admins, including the bot account Labworkspace309 (O-4 lowers it to write). The rename history and the `MCP_GITHUB_TOKEN` repo list are owner checks in the web UI.
  - B6: env `root:employee 0640`, DB `employee:employee 0600`, predeploy backup dir `root:root 0700`.
  - B7: `kernel.dmesg_restrict=1`, `kernel.unprivileged_userns_clone=1`.
  - B8: P-AD0 passed on 2026-12-04 (setup.md 8.2.2). The timer is enabled. This release changes `deploy/autodeploy.py`, so reinstall the deployer after the manual deploy.
  - P0-CG: needs the new unit and code on the VPS. It is not run yet and waits for the owner's deploy OK.
- Deploy of 3ad191a, 2026-12-22 13:06 +07 (manual: `install.sh <sha>` under the deploy lock, DB backup `daily-20261222T060500821041Z.db` taken first). `schema_version=17`; tables gap_groups, gaps, gap_tasks, grow_runs and self_tool_trust are present. The startup log matches the previous restart (106 `mcp.tool_missing` INFO, no WARNING or ERROR, no `approver_role_invalid`, so the approver role name is unique). The deployer was reinstalled from the new `deploy/autodeploy.py` (`cmp` equal, units verified, timer enabled). The self switches have no settings rows, so the seeds apply (off). `code.enabled` is on.
- P0-CG on the VPS, 2026-12-22, with the deployed unit:
  - The bot's `/proc/<pid>/cgroup` is `0::/system.slice/employee.service/main`. The unit dir is `employee:employee 755`, `main/` is 700, and `memory.max` is `root:root 644` (2600M).
  - As `employee`, writing the unit's `memory.max` or `memory.swap.max` fails with Permission denied.
  - The real unit with a drop-in `JOB_MEMORY_LIMIT_MB=4096` fails to start with `bounds:MEMORY_MAX`, exit 2, and no restart loop (`RestartPreventExitStatus=2`). A transient unit with `MemoryMax=2600M` refuses 2x1024 and 1x4096 and accepts 1x1024. The drop-in was removed and the bot was started again.
  - Two `systemctl restart` runs and one `kill -9` of the main PID: each time the bot comes back in `/main`, the only child cgroup is `main/`, there is no `cgroup.setup_failed`, and `memory.events` shows 0 oom and 0 oom_kill.
  - Non-self bwrap tool call (closed 2026-12-22 12:37 UTC): `cmd` ran `uname -sm` and returned `Linux x86_64`.
  - `code_task` job under the new unit (closed 2026-12-22 13:03 UTC): CT-HQ-0003 on `http-error-pages`, job `f58df907` succeeded in 19 s and the task ended `no_changes`. Unit `memory.events` and `memory.events.local` were all 0, `memory.peak` 745 MB, no `cgroup.setup_failed`, NRestarts 0, and the only child cgroup was `main/`.
- P-SC5-CG and A2 on the VPS, 2026-12-22 13:05-13:16 UTC, deployed unit, bot as `employee`. A temporary tool `tools/self/probe` (root:root 0644, never committed) was loaded by a restart. `tools.self.enabled` was set on with `/setting set` in the settings channel, and Praw called `self_probe` from Discord. A `code_task` job (CT-HQ-0004, 13:10:16-13:11:47) held the one job slot during the memfd, fork, tmpfs, shm and hang calls. Deviation: TASK-088 §11.4.2 says "both job slots busy"; `JOB_MAX_CONCURRENCY` is now 1, so one slot was busy.
  - echo: returned `echo ok`.
  - Inside the sandbox: uid 994, `/proc/self/cgroup` is `0::/self-<botpid>-<n>`, `/sys` and `/sys/fs/cgroup` are absent, `/proc/self/mountinfo` has 0 `cgroup2` lines, 2 PIDs are visible, and `/dev/shm` exists.
  - Escape attempts: `unshare(CLONE_NEWUSER)` fails with errno 28 (`--disable-userns`). `/proc/1` is the sandbox's own bwrap, and its environ has only the sandbox env. Opening the parent's `/proc/<ppid>/mem` fails. `ptrace(PTRACE_ATTACH, ppid)` returns EPERM. Writing `/sys/fs/cgroup/cgroup.procs` fails with FileNotFoundError.
  - memfd: stopped at 16 MiB with EFBIG (RLIMIT_FSIZE 16 MiB), before the leaf limit.
  - tmpfs (`$TMPDIR`): stopped at 16 MiB with EFBIG.
  - `/dev/shm`: stopped at 4 MiB with ENOSPC.
  - A 200 MiB allocation in one process fails with MemoryError (RLIMIT_AS 128 MiB).
  - forkalloc (up to 30 children x 64 MiB): the leaf reached `memory.max` 256 MiB. The kernel logged `oom_memcg=/system.slice/employee.service/self-298063-7` and killed every task in the leaf (`memory.oom.group`). The call returned `self_tool_error` after 2.1 s.
  - hang (a setsid grandchild that ignores SIGTERM, then the parent sleeps): `tool_timeout` at 25.06 s. The leaf held 5 PIDs until the timeout, then it was removed. No process of the tool was left (`ps -u employee` shows only the bot and the MCP servers).
  - Two concurrent calls: hang in a thread (leaf -11, 7.7 MB, 5 PIDs) and forkalloc in the channel (leaf -12) ran at 13:13:22. Leaf -12 was OOM-killed at 258 MB. Leaf -11 was not affected and was killed later at its own timeout. Unit `memory.current` stayed at about 489 MB.
  - Unit `memory.events` (hierarchical) counted oom_kill 14 from the leaves. Unit `memory.events.local` and `main/memory.events.local` stayed all 0. MainPID 298063 did not change, NRestarts 0, and no self-* leaf was left after the calls.
  - Not tested: many memfds or files that each stay under 16 MiB but together go past 256 MiB. Shmem is charged to the leaf, so the leaf OOM should stop it.
  - Revert: `tools.self.enabled` was set off with `/setting set` at 13:14 UTC. The probe directory was deleted and the bot restarted (MainPID 304585, NRestarts 0). `git status --porcelain --untracked-files=all` in `/opt/employee/app` is empty, HEAD is 3ad191a, and the only child cgroup is `main/`.
  - Verdict: P-SC5-CG and A2 pass. Gate 2 still requires the TASK-089 conditions in section 5 before `tools.self.enabled` goes on for real use.
- Unexplained restart, 2026-12-22 12:42:55 UTC. PID 1 queued a stop job for `employee.service` from an external client, followed by a start. It was not the deployer, the bot's `/restart` (no `bot.restart` log), the ops sudo commands, a qemu-ga guest-exec, or an SSH session open at that time. It fell inside the autodeploy health window for b70e1b6, so that deploy rolled back with reason `restarted` and b70e1b6 is marked `bad_sha`. b70e1b6 changes docs only, and the next master commit deploys normally. The cause is still open.
- Usability finding (no fix yet; needs a Gate review): a refused tainted request taints the channel again. Praw's refusal reply goes into the channel's ContextBuffer as tainted content, so the next channel run starts tainted for 30 minutes. That happens even though the reply asks the user to send the request again. A fresh thread works around it.
- TASK-088 GitHub probes, 2026-12-22 14:40-16:30 UTC. Tokens A and C ran from the VPS as root via short scripts that print only status codes; admin steps used the owner's `gh`. Throwaway PRs #13-#25 are closed and every probe branch on the fork and upstream is deleted.
  - P-SC9 PASS: CI run 51085059185 on 52c523a: 5485 passed, 264 skipped. `tests/selftools/*` and `tests/sandbox/test_linux_real.py` ran; only `tests/sandbox/test_cgroup.py:111` skipped (no delegated cgroup on the runner; covered by P0-CG).
  - P-SC7 PASS: unauthenticated runs API 200; token C compare 200.
  - P-SC6 PASS: token A `ls-remote` and depth-1 clone of upstream rc 0; depth-1 push to a fork one commit behind rc 0; `merge-upstream` 200.
  - P-SC1 PASS: token C opened #13 from `Labworkspace309:probe/p-sc1` (201).
  - P-SC3 PASS: collaborator permission `write`, org role `member`, 0 teams. Ruleset bypass is only `OrganizationAdmin` with `pull_request` (no App). App installation 196133294 has `repository_selection=selected` (Assistant only). Tokens A, B, C: merge 403, ruleset PUT 403, repo PATCH 403, push to master 403; approve 403/403/422 (C is the author). Ruleset `updated_at` unchanged.
  - P-SC3c PASS: `allow_auto_merge` set true; `enablePullRequestAutoMerge` with `expectedHeadOid` is FORBIDDEN for tokens A, B, C.
  - P-SC4 PASS: #14 changed `decide` to `if: false` in the fork copy; master's copy ran and labeled `self:founder`.
  - P-SC12 PASS: after the fork branch was deleted, reopening #14 gives 422 for token C and for an org admin.
  - P-SC11 PASS: a commit status `test=success` posted by an org admin on #15's head (stronger than a fork-side check) left #15 BLOCKED; it merged only after the Actions `test` check run completed (check run `completed_at` 15:34:52Z, app `github-actions`; `mergedAt` 15:34:58Z).
  - P-SC2 PASS: #15 (`tools/self/probewc`, marker CT-PRB-0001) got `self:auto`, an App approval and auto-merge; it merged as 969bd9f by `app/labworkspace-self-merge` after `test`, the push run passed, and autodeploy shipped it (15:48 UTC). The delete PR #18 went the same way (7ed895c, deployed; `tools/self` holds only README.md). The P-SC2 re-run after P-SC3b is still open: #18 was classified before P-SC3b, and it is a delete path.
  - P-SC3b: steps 1 and 3-6 PASS. Step 2 PARTIAL: (1) `codeowners/errors` is empty. (2) Founder-authored #22 (core/ and CODEOWNERS) approved by token C: `reviewDecision=REVIEW_REQUIRED`, BLOCKED. Bot fork PR #20 (core/) got `self:founder`, no App approval. NOT EXECUTED: the half where a Founder approval unblocks a bot `core/` PR. Auto mode refused submitting a review in the owner's name. It needs a fresh bot `core/` fork PR that a Founder approves; #20 is closed. (3) Zone-only #15 merged on the App approval (documented residual). (4) App approval satisfied the rule on #15 and #18. (5) Rename `core/extensions.py` to `tools/self/x/tool.py`: bot PR #19 got `self:founder`; Founder-authored #23 approved by token C stays REVIEW_REQUIRED/BLOCKED, so the old path's code owner is required. (6) Bot PR #21 editing `.github/CODEOWNERS` got `self:founder`.
  - P-SC8 PASS: the App labels, comments, approves, dismisses its own review and disables auto-merge (#16, #24). The `self-merge` environment admits `act`. Fork-PR `ci.yml` runs without manual approval. Re-running `act` alone (#16, attempt 2) dismissed the App approval and turned auto-merge off. Event policy read-back (repo Actions policies): one policy `self-classify-pull-request-target`, active, target path `.github/workflows/self-classify.yml`, allowed event `pull_request_target`, no actor restriction. A second `pull_request_target` workflow (#17, throwaway base branch) got no run, and Policy insights lists it: "Pakawat-Tan triggered a pull_request_target workflow run", status Blocked. Not forced on GitHub: a `decide` failure; it takes the same `valid` branch as the re-run and is unit-tested.
  - P-SC10 PASS: on #18 each stop left the auto PR unmerged: (1) `allow_auto_merge` off: verdict auto, act applied pending `auto_merge_off`, no label, no approval; token C's `GET /repos` has no `allow_auto_merge` field. (2) Workflow disabled: an `edited` event got no run. (3) App suspended: `create-github-app-token` failed "This installation has been suspended", act failed, nothing applied. All three were restored (installation unsuspended, workflow active, `allow_auto_merge=true`), then #18 merged. Not run: removing the event policy. The #17 Policy insights entry shows that a `pull_request_target` workflow outside the policy is blocked, which is the state with the policy removed.
  - Clean-status text (P-SC10 fixture): GitHub returns `Pull request Pull request is in clean status`, and `Pull request Pull request is in unstable status` while a non-required check is pending (#25, a throwaway base). Finding: when `act` runs after `test` has passed (#24, marker re-added by `edited`), the PR is UNSTABLE because the `act` check itself is running, so the old code raised `gql`, undid, and the PR waited. Fail-closed, availability only. Fixed in this branch: `self_classify.py` also accepts the unstable text (the `PUT /merge` with the head sha is still gated by the ruleset), tests `test_put_merge_on_clean_or_unstable_status` and `test_put_merge_refused_undoes` (405/409 from the merge gives undo and exit 1). Security review of the fix: APPROVE after that test. Residual (Low/Medium): merging on UNSTABLE relies on the ruleset's required `test` check alone; before, CLEAN also needed every check green. If an admin drops the required check or disables the ruleset, a zone PR with a failed `test` could merge. Keep the ruleset as set; optional hardening: check that the `test` check run on H succeeded from GitHub Actions before the PUT.
  - A3 PASS (#24): marker code CT-PRB-0099 on branch `ai/ct-prb-0007-...` gave founder `marker_branch`, App approval dismissed, auto-merge off; a valid marker restored auto; a stripped marker gave founder `marker_missing` with the same undo.
  - State after the probes: `tools.self.enabled` on, `code.self_enabled` off, `growth.self_grow.enabled` off. Not executed: the P-SC3b step 2 Founder half, a forced `decide` failure on GitHub, and removing the event policy. Remaining before `code.self_enabled`: merge #26 and replay #24 (auto PR, `test` passes, `edited`, the App merges), then the owner signs setup §12.7 with the items not executed listed. Remaining before `growth.self_grow.enabled`: P89-1, A1, A4 (they need `code.self_enabled` on).
- Follow-up probes, 2026-12-22 17:00-17:55 UTC, after #26 (ac96b8c) merged.
  - #24 replay (P-SC2 re-run, unstable path) PASS: bot fork PR #27 (`tools/self/probewz`, CT-PRB-0008) was opened with the marker stripped (founder), `test` passed, then the valid marker was restored (`edited`). `decide` and `act` succeeded with verdict auto and #27 merged 17:16:01Z as 0d51289 by `app/labworkspace-self-merge`. The `act` log does not show whether the merge came from the PUT fallback or from auto-merge; either way the App merged a PR whose `test` had already passed, which failed closed before #26. Delete PR #29 (CT-PRB-0010) merged the same way as f031b96.
  - Deviation: probe PR #28 (CT-PRB-0009, one comment line in `core/__init__.py`, opened for the P-SC3b step 2 Founder half) was merged by an org admin through the ruleset bypass with no review (classifier: `self:founder`, no App approval). It is not the Founder-approval check. #30 (opened by the main thread) removed the line; the owner merged it with bypass.
  - Autodeploy held ac96b8c (`manual_required`, `.github/scripts/self_classify.py`), so the P-SC2 re-run did not exercise its autodeploy leg. f031b96 was deployed by hand (setup §8.2, `install.sh --shared-host` under the deploy lock) at 17:45 UTC: bot MainPID 341245, NRestarts 0, Discord clients connected, no new ERROR; VPS `tools/self` holds only README.md. `deploy-status.json` still shows ac96b8c `manual_required` until the next autodeploy writes it.
  - P89-1 PASS: `SelfPR.pr_ci_runs` + `pr_ci_verdict` run as `employee` on the VPS with token C: #27 head b53eefe and #29 head 92157f0 each list one `pull_request` run of `.github/workflows/ci.yml`, repository `Lab-Work-Space/Assistant`, head repository `Labworkspace309/Assistant`, `completed/success`, verdict `ok`; the same body with another branch name gives `pending`. No run needed manual approval.
  - A1 PASS by GitHub constraint: `ci.yml` runs `pull_request` only for base `master`, and GitHub allows one open PR per head and base, so a second run matching all six fields can only come from a later PR on the same fork branch after ours closed. It runs the same commit (`head_sha` matches), so it can only repeat our own result.
  - A4 PASS: the bot's `PROJECT_ROOT` (as `employee`) is `/opt/employee/app`, the MainPID cwd; autodeploy checks out in place there, and #15's `tools/self/probewc` was visible at that path after autodeploy (P-SC2).
  - G2T089-06: fixed (`core/code/checks.py` `NATIVE`, test `tests/code/test_grow_paths.py::test_grow_refuses_native_and_pth_files`).
  - Still not executed: the P-SC3b step 2 Founder half (a Founder approval on a bot `core/` PR), a forced `decide` failure on GitHub (unit tests cover it), and removing the event policy (Policy insights shows a second workflow Blocked). These need the owner's acceptance in the §12.7 sign-off.

## Post-release fix PR #33 (2026-12-23)

Scope: merge commit 6a563e6, `core/code/service.py:616` (`CodeService._scan`), `tests/code/test_self_publish.py:175`. Verdict: **PASS** (one Low residual, recorded below).

- Range unchanged. `base` (`service.py:612`) is `log -p -U0 --no-color --no-ext-diff --no-textconv --format= <head_sha> --not --remotes`, so `base[7:]` is `<head_sha> --not --remotes`, the same unpushed range as before. `head_sha` is checked as 40 hex at `service.py:590`, so it cannot be read as an option. Without `-p`, `--no-ext-diff` and `--no-textconv` have no effect; `_argv` still adds `FLAGS` (`diff.external=`, `core.hooksPath=/dev/null`).
- No check lost. Messages, branch, PR title and body still go through `_hit`; messages and branch still go through `mask_pii`; the branch still goes through `phone_in_branch`. Added lines still go through `_hit` (secret forms, PR #32). `test_scan_and_masking_planted_markers` (email, phone, 13-digit ID and secret in the commit message; ID in the goal and branch) still refuses with `secret_found` under the new arguments.
- What changed: PII inside added file content is no longer refused. No gate condition required that check. G1T088-08 (`docs/security/2026-12-20-gate1-task088-self-change.md:112`) requires a secret scan of the diff, and PII masking of the title, body and commit message only. Global security rule 24 (2026-12-23) now says a commit-message PII scan reads messages only. The old refusal happened because `-p` leaked into the `%B` read, and it caught ordinary 13-digit test values (CT-HQ-0006).
- Residual R-PR33-1 [Low]: a self PR can carry PII-shaped data in file content, such as 13-digit IDs, phone numbers, emails or home paths like `/Users/<name>/`. On the auto path, a `tools/self/**` PR is merged by the App with no human review. Mitigations: (a) grow goals come only from gap text masked at intake and render, with `mask_gap` = `mask_pii(mask_ids(mask_secrets(...)))` (`core/growth/gaps.py:122,206-207`, `core/code/selfpr.py:127`), and tainted runs are refused (`core/code/service.py:274-296`); (b) on the human path the Founder writes the goal, and a goal with digits or a phone number is refused through the branch (tested). Whether an email in the goal survives into the branch was not checked. (c) Secrets are still refused, and the classifier, CI and ruleset still apply. `core/**` PRs are classified `self:founder` with no App approval; a Founder-approval run has not been executed yet (see above). Revisit if the worker ever gets unmasked user records as input. Do not bring back blanket `mask_pii` on added lines, because it would reintroduce the false positives. Optional hardening: refuse emails and home paths in added lines, which give few false positives.
- Tests: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/code/test_self_publish.py tests/code/test_code_service.py` gave `54 passed in 26.31s`.
