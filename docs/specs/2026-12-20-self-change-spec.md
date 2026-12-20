---
title: "Self-change pipeline — spec (TASK-088)"
date: 2026-12-20
status: "requires Security Gate 1"
task: TASK-088
design: docs/specs/2026-12-20-self-change-design.md
---

# Self-change pipeline — spec (TASK-088)

## Contents
- 0 Trace · 1 Module · 2 Actors and boundaries · 3 Logic · 4 Diagrams · 5 Contracts · 6 Security notes and Gate 1 · 7 Tests · 8 Open questions · 9 Files per agent · 10 Book

## 0 Trace (each design decision and the section that implements it)
- D1 tokens A/B/C → §3.2, §5.3, §6
- D2 ruleset, App, admin bypass → §3.9 owner prerequisites, §5.6 workflow, P-SC2/3/8
- D3 tiers → §5.7 classifier algorithm
- D4 self-tool zone → §3.6, §5.8, §5.9
- D5 flow, marker, taint → §3.1–3.5, §4, §5.4, §5.5
- D6 classifier → §5.6, §5.7
- D7 kill switches and limits → §3.1, §3.7, §5.1

"Left to the sa spec", each resolved:
- Marker format and verification: §5.5
- Taint source: §3.1 step 7 and §3.4
- ToolHost or a sibling runner: a thin sibling (§3.6)
- Schema: §5.2
- Strings: §5.10
- Reverse operations: §3.8

## 1 Module
TASK-088 self-change pipeline. It covers:
- `core/code` (self target)
- new `core/code/selfpr.py` (constants, REST client, watcher helpers)
- new `core/selftools/` (self-tool zone)
- `.github/workflows/self-classify.yml` and `.github/scripts/self_classify.py`
- migration 0016

Code tasks of today (target `repo`) must behave exactly as before.

## 2 Actors and boundaries

Actors:
- Founder (Discord; `is_owner`, `core/approvals/service.py:25-36`)
- Praw (agent run)
- CodeService (host process, trusted, holds tokens A and C)
- Worker (sandbox, untrusted, no tokens)
- Bot fork `Labworkspace309/Assistant`
- Upstream `Lab-Work-Space/Assistant` (public)
- Classifier (GitHub Actions, base checkout only, App token)
- CI `ci.yml` job `test`
- autodeploy (VPS, root)
- Self tools (sandbox, untrusted, no network, no secrets)

Trust boundaries:
1. Model and worker to host: only tool args and worker result JSON cross it, and both are validated.
2. Host to GitHub: token A reaches the fork only; token C reaches upstream PR endpoints only.
3. PR content to classifier: the classifier treats it as data and never executes it.
4. Self tool to engine: the result is untrusted and wrapped.

Tokens A, B and C and the App key never reach the gateway, the worker, a self tool or a model.

## 3 Logic

### 3.0 Constants (new `core/code/selfpr.py`)
`UPSTREAM = ("Lab-Work-Space", "Assistant")`, `FORK_OWNER = BOT = "Labworkspace309"`, `BASE = "master"`, `API = "https://api.github.com"`.

### 3.1 Request (`CodeService.request`, `core/code/service.py:127-200`)

Schema change in `core/code/tools.py`:
- `CODE_TASK_SCHEMA` (`tools.py:6-10`) gains `"target": {"type":"string","enum":["self"]}`.
- `validate_args` (`tools.py:15-28`) gains these rules:
  - if `target` is present: `repo` and `base` are forbidden, `task` is forbidden, and `goal` is required
  - `task` with `target` is invalid
  - the existing rules are unchanged
- `DESCRIPTION` gains one sentence: "Use target "self" (Praw only, on a Founder's request) to change this bot's own repository."

Order of checks for `target=self` (new task) and for a follow-up whose row has `target='self'`:
1. Persona must be `praw`, else `not_allowed` (audited).
2. `code.enabled` on, else `code_disabled`. `code.self_enabled` on, else `self_disabled`.
3. Backend, worker venv and pin checks as today (`service.py:141-147`).
4. Self precheck, which replaces the gateway check at `service.py:148-151`:
   - `SELF_FORK_TOKEN` and `SELF_PR_TOKEN` each at least 12 characters
   - the two tokens differ from each other and from `MCP_GITHUB_TOKEN`
   - `code_commit_email` set and `git_ok`
   - else `not_configured`. The gateway is not needed.
5. `validate_args`, else `invalid_args`.
6. `ctx.trigger == "human_message"` (`core/interfaces.py:11` Trigger) AND `await is_owner(self.ctx.config, self.ctx.approver_policy, ctx.human_actor)`, else `not_founder` (audited). A CLI actor is refused because `is_owner` returns False for `kind != discord` (`service.py:27-28`).
7. Inside `db.transaction()`, use only `tx` (backend rule 2):
   - New task:
     - limits (§3.7)
     - counter code `CT-HQ-NNNN` (praw maps to HQ, `core/approvals/depts.py`)
     - `INSERT ... owner='Lab-Work-Space', repo='Assistant', base='master', target='self', fork_owner='Labworkspace309', tainted=int(ctx.tainted)`
   - Follow-up: the existing UPDATE (`service.py:173-177`) plus `tainted = max(tainted, ?)` with `int(ctx.tainted)`. The row must have `target='self'` and the caller must pass step 6.
   - Audit row: `('code', code, 'request', 'self', NULL, 'Lab-Work-Space/Assistant', 'agent:praw')`. Repo rows keep field `'repo'` (`service.py:193`).

Non-self request guard: a request whose `repo` casefolds to `assistant` under default owner `Lab-Work-Space` is refused with `use_target_self`. This check comes before the scope check, so the bot account cannot reach the repo by the old path, even though token B also excludes it.

`refuse()` (`service.py:131-135`) audits these tokens: `not_allowed`, `scope_denied`, `not_founder`, `self_limit_open`, `self_limit_day`.

### 3.2 Token and route table (self rows only; repo rows are unchanged)

| Operation | Remote | Credential |
|---|---|---|
| ls_remote_head, ref_exists(base), first clone | upstream | token A (public read, assumed, P-SC6) |
| ref_exists(branch), clone with branch=, fetch_branch, push | `row.get("fork_owner") or row["owner"]` | token A |
| PR find/create/patch/read/close, comments, files, compare | upstream REST | token C |
| CI run status | upstream REST | unauthenticated (as `deploy/autodeploy.py:114-121`) |

Code changes:
- `_token` (`service.py:95-96`) becomes `_tok(row)`: `SELF_FORK_TOKEN` for self rows, `MCP_GITHUB_TOKEN` otherwise.
- `_prepare` (`service.py:239-274`): calls that name `base` use `owner`; calls that name `branch` use `dst`.
- `push_argv` (`core/code/git.py:294-300`):
  - if `row.get("target") == "self"`: require `fork_owner == FORK_OWNER` and `(owner, repo) == UPSTREAM`, and use `url(fork_owner, repo)`
  - else: refuse when `(owner.casefold(), repo.casefold()) == ("lab-work-space","assistant")`
  - both refusals raise GitError `push_refused`
  - use `.get` because `tests/code/test_git.py:12` ROW has no `target` or `fork_owner`
- Fork sync on demand, in `_ship` and only when `pushed_sha IS NULL`:
  1. Push.
  2. If the push fails with `push_rejected` or `push_failed`, call `POST /repos/Labworkspace309/Assistant/merge-upstream {"branch":"master"}` with token A (200 means ok).
  3. Retry the push once.
  4. If the sync returns non-200, or the retry fails, the error is `fork_behind`. Post string S12 to the thread and to HQ.
  - Reason: a `--depth=1` clone (`git.py:234`) may not push to a fork that lacks master's tip, and token A has no Workflows permission (assumed, P-SC6).

### 3.3 Ship (`service.py:366-397`), self rows
1. `code.self_enabled` off makes the task fail with `self_disabled` before the push.
2. Scan (unchanged; it now covers the `SELF_*` values, §5.3).
3. Push (§3.2). Then `UPDATE ... pushed_sha=head_sha, tier=NULL`. Audit `push`.
4. Build the PR body:
   - `prompts.pr_body(..., footer=SELF_FOOTER)`; the new optional kwarg defaults to today's footer at `prompts.py:53-54`
   - replace every `employee-self` with `employee_self` (case-insensitive)
   - append `"\n\n" + marker` (§5.5) after the 12000 cap
5. No PR yet: find (`GET pulls?head=Labworkspace309:{branch}&state=open`), else create (§5.4). Verify `head.sha == pushed_sha` (else `self_head_moved`) and the URL regex.
6. PR already exists (follow-up): `PATCH /pulls/{n} {"body": ...}`. This always happens after the push, so the classifier's `edited` run sees the new head.
7. Status `open`, then the thread message (`prompts.thread_text`, unchanged).

`SELF_FOOTER`: "---\nSelf-change task {code} requested by {name} (AI); branch {branch} from master. The self-classify workflow decides the tier: auto tier is approved and merged by the classifier App after CI passes; founder tier needs a Founder's approval. The AI cannot merge."

### 3.4 Taint
- Source: `ToolContext.tainted` (`core/interfaces.py:155`). The engine sets it at the start from `req.start_tainted or bool(req.link_previews)` (`core/agents/engine.py:113-117`), and after every tool result not in `UNTAINTED` (`engine.py:188-189`).
- Because calls in a round run one after another (`engine.py:185-189`), a taint from an earlier call in the same round is visible to `code_task`.
- Stored in `code_tasks.tainted`. It only ever rises, through `max()`, and has no reverse by design (D5).
- The worker's own reads do not taint (D5).

### 3.5 Watcher (new CodeService loop, every 120 s; also run once at start after `recover`)

Rows: `target='self' AND pr_number IS NOT NULL AND (status IN ('open','failed','swept') OR (status='closed' AND deploy='waiting'))`.

For each row, `GET /pulls/{n}` (token C):

a. Merged (`merged` is true and `merge_commit_sha` is 40-hex):
   - Set `status='closed', error=NULL, merge_sha, merged_at=now`.
   - Set `deploy`:
     - `manual_required` if any file from `GET /pulls/{n}/files` matches `held()` (`deploy/autodeploy.py:50-53`), loaded through importlib from `PROJECT_ROOT/deploy/autodeploy.py`; its `__main__` guard (`deploy/autodeploy.py:578`) makes the import safe
     - `manual_required` also if `PROJECT_ROOT/.git/HEAD`, read with `O_NOFOLLOW`, is not 40-hex (this host does not auto-deploy; autodeploy does `checkout --detach`, `autodeploy.py:409-447`)
     - else `waiting`
   - Audit `('code', CT, 'activate', 'merge', NULL, merge_sha, 'cli:system')`.
   - Post S4, S5 or S5b. Remove the workspace (`W.rm`).
b. Closed and not merged: `status='closed', error='pr_closed'`. Post S9.
c. Open and `tier IS NULL`: read the issue comments (§5.6 comment format). Only trust comments where `user.login == "github-actions[bot]"` and `user.type == "Bot"` and the second line matches the verdict regex.
   - If the comment's head equals `pushed_sha` and the verdict is `auto` or `founder`:
     - set `tier`
     - audit `('code', CT, 'decide', 'tier', NULL, '<verdict>:<reasons>', 'cli:system')`
     - auto: post S1
     - founder: post S2 and the HQ card S3
   - `pending` is ignored.
d. Open, `tier IS NULL`, more than 30 min since the push, and no audit `escalate/classifier` row with `new_value = pushed_sha`: post S10 to the thread and HQ, and audit it (dedupe).
e. Open, `tier='auto'`, more than 2 h since the push: post S11 once (audit `escalate/stuck`, `new_value = pushed_sha`).

Deploy check, every 10 min, for `deploy='waiting'`:
- R = the running sha, read once at process start from `.git/HEAD`.
- `GET /repos/Lab-Work-Space/Assistant/compare/{merge_sha}...{R}` (token C) with `status` in (`ahead`,`identical`): set `deployed`, post S6.
- Else `ci_verdict(body, merge_sha)` (`autodeploy.py:80-101`) on `{API}/actions/workflows/ci.yml/runs?head_sha={M}&event=push&branch=master&per_page=20` (the same URL as `autodeploy.py:293`) returns `failed`: set `ci_failed`, post S7.
- Else, more than 2 h since `merged_at`: set `not_live`, post S8.
- Each outcome writes audit `activate/deploy` with `new_value = outcome`, and is posted to the thread and HQ for S7 and S8.
- Because autodeploy restarts the service after a deploy, the new process reads the new R.

The existing sweep (`service.py:472-482`) adds `AND target='repo'` to both selects. The watcher owns self rows, so self rows are never swept.

### 3.6 Self-tool zone (new `core/selftools/`, a thin sibling of ToolHost)

Why a sibling: ToolHost is bound to the artifact Store, tree-sha verification and gateway policies (`toolhost.py:135-150`).

Shared code to reuse:
- Extract `spawn_once(backend, spec, py, argv, env, cwd, stdin_line, timeout) -> bytes` from `toolhost.py:151-182` into `core/artifacts/toolhost.py` and use it from both hosts. Its behaviour is unchanged: one JSON line on stdin, readline with timeout, killpg in finally.
- Reuse `ToolHost._shape` (`toolhost.py:184-200`: `STDOUT_CAP`, `mask_secrets`, `OUTPUT_CAP`), `base_python`, `PYRUN`, `runtime_reads`.

Discovery, once at start; there is no hot reload:
- Look at `PROJECT_ROOT/tools/self/*`.
- Each dir:
  - not a symlink; name fullmatches `NAME_RE` (`core/artifacts/manifest.py:11`)
  - exactly the entries `manifest.toml`, `tool.py`, `cases.json`
  - each a regular file by lstat, with `mode & 0o111 == 0` and size ≤ 65536
- `M.load(dir, "tool")` (`manifest.py:165-215`) must pass.
- Auto rules must hold:
  - `class == "read"`
  - `hosts == []` and `secrets == []`
  - `allow is None or []`
  - `timeout_s ≤ 30`
  - `name == dir name`
- `self_<name>` must not already be in the registry.
- Any failure: skip, and log `self_tool.skipped` with reason one of `bad_name`, `bad_shape`, `symlink`, `exec_bit`, `too_large`, `manifest_invalid`, `needs_grants`, `name_taken`. A founder-merged manifest that needs hosts or secrets is skipped (`needs_grants`), because self tools never get network or secrets.

Registration: `ToolSpec("self_"+name, "[self-written tool] "+description, input_schema, handler, timeout_s+5, override_only=True)`. `Registry.register` enforces `additionalProperties: false` (`core/agent_tools/registry.py:43-44`).

Offer, through `initial(persona, text)`, which `engine.py` wires after reminders (`engine.py:159-160`) via new `AppContext.selftools`. All of these must hold:
- `tools.self.enabled` is on
- `get_backend()` is not None
- `not settings.is_disabled(persona.id)`
- and one of:
  - `persona.id == "praw"`
  - `"self_*" in persona.tools`
  - `"self_"+name in persona.tools`

Bare `*` does not count for a non-Praw persona. The engine's deny filter (`engine.py:161-163`) applies afterwards.

Handler steps:
1. Re-check enabled, backend and allowed. Failures give `tool_disabled`, `sandbox_unavailable` or `tool_not_allowed`.
2. Global `asyncio.Semaphore(2)`.
3. Make `run = mkdtemp(dir=<data_dir>/selftools)` with mode 0700, plus `home/` and `tmp/`. Remove it with rmtree in finally.
4. Sandbox spec: `SandboxSpec(label=f"self.{name}", read=(tool_dir, pyrun, *runtime_reads(py)), write=(run,), hosts=(), cpu_s=timeout_s+5, fsize_mb=16, nofile=64)`.
5. argv `["-I","-S","-B", pyrun, tool_dir, "tool.py"]`.
6. env is only `PATH=/usr/bin:/bin`, `HOME`, `TMPDIR`, `LANG=C.UTF-8`, `PYTHONDONTWRITEBYTECODE=1`. There is no `SSL_CERT_FILE`, unlike `toolhost.py:128-129`.
7. Protocol: stdin `{"args": {...}}\n`; stdout one line `{"ok":true,"content":str}` or `{"ok":false,"error":"[a-z0-9_]{1,64}"}`.
8. HostError maps to error `self_tool_error`, or `tool_timeout`.

No network:
- Linux bwrap always runs `--unshare-net` (`core/sandbox/linux.py:47`); the proxy is only used when hosts are set (`linux.py:270`).
- macOS runs `(deny default)` (`core/sandbox/macos.py:72`) with no proxy when hosts are empty (`macos.py:337`).

Read-only code: on the VPS the tree is root-owned and go-w (`deploy/install.sh:45`), and the sandbox write list holds only `run`.

The result taints the run, because `self_*` is not in `UNTAINTED` (`engine.py:25-36`). The engine wraps it with `wrap_tool_result(..., mask_secrets(raw))` (`engine.py:192`).

There is no memory cap inside the sandbox; the systemd unit's `MemoryMax` applies (assumed; the unit file was not re-read).

Worker prompt: the payload gains `"self_target": true`. `core/jobs/kinds/code_task.py:60` uses `prompts.SYSTEM_PROMPT + "\n" + prompts.SELF_NOTE` when it is set. `SYSTEM_PROMPT` itself is unchanged; `tests/code/test_code_prompts.py:11-13` pins it. SELF_NOTE text:

"This repository is the bot itself. Low-risk changes are new or edited tools under tools/self/<name>/ with exactly manifest.toml, tool.py and cases.json; a change anywhere else waits for a Founder. A self tool reads one JSON line {"args": {...}} on stdin and prints one JSON line {"ok": true, "content": "..."} or {"ok": false, "error": "<token>"}; it has no network, no secrets and only the Python standard library. Never write test_*.py or conftest.py files."

`tools/self/README.md`: human-written (Founder tier). It documents the protocol and `cases.json`.

### 3.7 Limits and budget
Checked inside the request transaction with `tx`:
- Open: `SELECT count(*) FROM code_tasks WHERE target='self' AND (status IN ('cloning','running','shipping','open') OR (status IN ('failed','swept') AND pr_number IS NOT NULL))`. If ≥ 3, refuse new tasks with `self_limit_open`.
- Day: `SELECT count(*) FROM code_tasks WHERE target='self' AND created_at >= strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')`. If ≥ 10, refuse with `self_limit_day`. This counts new tasks, as D7 says; follow-ups are bounded by the budget guard and the loop breaker.

Budget: no new code.
- Worker usage is already recorded (`service.py:327-328`, purpose `code_task`, ref code).
- The TASK-067 loop guard (`loop.spend_10min_cents`) and the usage-only budget guard apply.
- Self-tool calls cost no model tokens.

### 3.8 Reverse operations (sa rule 19), one test for each class

| Grant | Reverse | Test |
|---|---|---|
| `code.self_enabled` on | `/setting set code.self_enabled off`, or reset to seed `off`. Effect: new tasks and follow-ups refused `self_disabled`; a row reaching ship fails `self_disabled` | T-R1 |
| `tools.self.enabled` on | set off or reset. Effect: not offered on the next run; a handler already in flight refuses `tool_disabled` | T-R2 |
| Self tool offer, class Praw (implicit) | `/persona praw tools -self_x` (deny); `+self_x` removes it from deny (`core/growth/personas.py:570-605`) | T-R3a |
| Self tool offer, class `self_*` in the persona file | `-self_x` / `+self_x` as above | T-R3b |
| Self tool offer, class exact `self_x` in the persona file | `-self_x` / `+self_x`. `+self_x` with no prior deny gives `tool_not_persona` (override_only) | T-R3c |
| Open self PR | `/code cancel CT-HQ-n` closes the PR with token C. Closing is terminal; a new task is the only way back | T-R4 |
| Classifier auto (label + App approval + auto-merge) | The next run with founder or pending removes `self:auto`, disables auto-merge and dismisses the App's APPROVED reviews | T-R5 (decide/undo plan) |
| Merged self tool | A whole-tool deletion PR (all three files removed) is auto tier; after deploy and restart the registration is gone | T-R6 (classifier) + T-R7 (discovery) |
| Tokens A and C | Owner revokes them on GitHub. Effect: `self_pr_auth` / `push_failed`, plus the HQ message S15 | P-SC3 |
| Auto-merge as a whole | Owner sets `allow_auto_merge` off (D7). Effect: every PR waits | P-SC2 note |
| Taint | None, by design (D5) | n/a |

### 3.9 Owner prerequisites (added to the design list)
- Token C is created by the `Labworkspace309` account, so the PR author is the bot (D3 row 1).
- Environment `self-merge`: deployment branches master only; holds secrets `SELF_APP_CLIENT_ID` and `SELF_APP_PRIVATE_KEY`.
- Labels `self:auto` and `self:founder` exist.
- Order: lower `Labworkspace309` to write before adding the admin bypass (design, Constraints).

Edge cases:

| Case | Behaviour |
|---|---|
| PR closed by a human | Watcher (b) sets the row closed with `pr_closed` and posts S9. A follow-up then gives `task_closed` |
| Fork branch deleted | Follow-up `fetch_branch` returns None, so the row is closed (`service.py:262-269`, existing). If the PR is still open, the watcher sees it closed by GitHub and does (b) |
| Classifier failure or silence | Workflow red, no verdict, S10 at 30 min. Auto-merge cannot happen without the App approval |
| CI fails on the PR | No merge. Auto tier gives S11 at 2 h. A Founder can ask for a follow-up |
| Deploy rollback or pause | The running sha never contains M, so `not_live` at 2 h with S8 (OQ-1 would allow exact reasons) |
| Token expiry | Every token C response's `github-authentication-token-expiration` header is parsed. At ≤ 14 days: WARNING `code.self_token_expiring` and S14 to HQ once per day (dedupe by audit `escalate/token`, `new_value` = date). On expiry: 401 gives `self_pr_auth` plus S15. Token A expiry shows as `push_failed` |
| Stale approval after push | The ruleset dismisses it (D2). The classifier on `synchronize` sees a stale marker, gives `pending`, disables auto-merge. After the host PATCHes the body, the `edited` run re-approves with `commit_id` equal to the new head |
| Tool name collision | Dir names are unique on disk. A `self_<name>` already registered is skipped with `name_taken`. The `self_` prefix keeps them apart from built-in and MCP names |
| Concurrent classifier runs | `concurrency` with cancel-in-progress; the latest event wins and re-derives the state from scratch |
| PR already mergeable when auto-merge is enabled | GraphQL "clean status" error: fall back to `PUT /pulls/{n}/merge {"sha":H,"merge_method":"squash"}` with the App token |
| Host restart during ship | Existing `recover` (`service.py:507-515`) re-runs `_ship`. The find-before-create step stops duplicate PRs |

## 4 Diagrams
```mermaid
sequenceDiagram
    participant F as Founder
    participant P as Praw run
    participant CS as CodeService host
    participant W as Worker sandbox
    participant FK as Fork Labworkspace309
    participant UP as Upstream Assistant
    participant CL as self-classify Action
    participant CI as ci.yml test
    participant AD as autodeploy VPS
    participant HQ as Discord HQ
    F->>P: message asking for a self change
    P->>CS: code_task target self, goal
    CS->>CS: gates: praw, code.enabled, code.self_enabled,<br/>tokens, human_message, is_owner, limits
    CS-->>P: ok CT-HQ-n, or code_refused token
    CS->>UP: ls-remote and clone master with token A
    CS->>W: job code_task with self_target
    W-->>CS: committed head_sha, summary
    CS->>CS: secret scan of added lines
    CS->>FK: push ai branch with token A
    CS->>UP: REST find or create PR with token C<br/>body ends with employee-self marker
    UP->>CL: pull_request_target opened
    UP->>CI: pull_request run test
    CL->>UP: read PR, files, trees, manifest blob
    alt verdict auto
        CL->>UP: label self:auto and comment
        CL->>UP: App approve commit_id H
        CL->>UP: App enable auto-merge expectedHeadOid H
        CI-->>UP: test passed
        UP->>UP: squash merge by App
        UP->>CI: push run on master
        AD->>UP: poll CI verdict for merge sha
        AD->>AD: deploy, health check, restart
    else verdict founder or pending
        CL->>UP: label self:founder, disable auto-merge,<br/>dismiss App approvals
        CS->>HQ: HQ card with PR link and reasons
        F->>UP: review and approve on GitHub
    end
    CS->>UP: watcher GET pull and comments with token C
    CS->>P: thread message tier, merged, deploy outcome
    CS->>UP: compare merge sha with running sha
    CS->>HQ: failures only: ci_failed, not_live, silent, stuck
```

## 5 Contracts

### 5.1 Settings
`core/settings/service.py`:
- New `_SELF_SEEDS = {"code.self_enabled": "off", "tools.self.enabled": "off"}`.
- Add to `KEYS` (`service.py:37`) as `*_SELF_SEEDS`.
- Add a `seed()` branch `if key in _SELF_SEEDS: return _SELF_SEEDS[key]` before the dept fall-through (`service.py:83-96`).
- Add to the on/off validate tuple (`service.py:170`).
- Helper `async def self_enabled(self, key)` returning `get(key) == "on"`.
- Keep the new keys out of `_TOOL_SEEDS`: `tests/acceptance_tools/test_stage6_task065.py:31`, `tests/tools_builtin/test_tb_framework.py:119` and `tests/tools_builtin/test_task063_stage6.py:522-528` pin its count at 21 and match it to `MODULES`.

Rule 18 for the `settings` table (`0002_approvals_routing.sql:60-64`): the keys pass `length(key) BETWEEN 3 AND 64 AND key NOT GLOB '*[^a-z0-9_.]*'`; the values `on`/`off` pass `length(value) BETWEEN 1 AND 256`; `updated_by` is the existing `discord:`/`cli:` actor.

Who may set: `/setting set` is gated by `_setting_gate` (`core/discord/commands.py:166-202`, Founder gate).

### 5.2 Migration 0016
File: `core/migration/versions/0016_self_change.sql`. PASTE VERBATIM:

```sql
-- migrate: foreign_keys=off
CREATE TABLE code_tasks_new (
  code              TEXT NOT NULL PRIMARY KEY CHECK (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  dept              TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  requested_by      TEXT NOT NULL CHECK (length(requested_by) BETWEEN 2 AND 32 AND requested_by NOT GLOB '*[^a-z0-9_-]*'),
  last_requested_by TEXT NOT NULL CHECK (length(last_requested_by) BETWEEN 2 AND 32 AND last_requested_by NOT GLOB '*[^a-z0-9_-]*'),
  owner             TEXT NOT NULL CHECK (length(owner) BETWEEN 1 AND 39),
  repo              TEXT NOT NULL CHECK (length(repo) BETWEEN 1 AND 100),
  base              TEXT NOT NULL CHECK (length(base) BETWEEN 1 AND 100),
  default_branch    TEXT CHECK (default_branch IS NULL OR length(default_branch) BETWEEN 1 AND 255),
  branch            TEXT NOT NULL UNIQUE CHECK (branch GLOB 'ai/ct-*' AND length(branch) <= 80),
  goal              TEXT NOT NULL CHECK (length(goal) BETWEEN 10 AND 4000),
  status            TEXT NOT NULL DEFAULT 'cloning' CHECK (status IN ('cloning','running','shipping','open','failed','cancelled','closed','swept')),
  error             TEXT CHECK (error IS NULL OR length(error) <= 200),
  runs              INTEGER NOT NULL DEFAULT 1 CHECK (runs >= 1),
  job_id            TEXT CHECK (job_id IS NULL OR length(job_id) = 36),
  head_sha          TEXT CHECK (head_sha IS NULL OR (length(head_sha) = 40 AND head_sha NOT GLOB '*[^0-9a-f]*')),
  pushed_sha        TEXT CHECK (pushed_sha IS NULL OR (length(pushed_sha) = 40 AND pushed_sha NOT GLOB '*[^0-9a-f]*')),
  pr_number         INTEGER CHECK (pr_number IS NULL OR pr_number >= 1),
  pr_url            TEXT CHECK (pr_url IS NULL OR (pr_url GLOB 'https://github.com/*' AND length(pr_url) <= 300)),
  cost_micro_usd    INTEGER NOT NULL DEFAULT 0 CHECK (cost_micro_usd >= 0),
  origin            TEXT NOT NULL CHECK (origin IN ('discord','cli')),
  human_user_id     INTEGER,
  origin_channel_id INTEGER NOT NULL,
  origin_thread_id  INTEGER,
  created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  activity_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (activity_at = strftime('%Y-%m-%dT%H:%M:%fZ', activity_at)),
  target            TEXT NOT NULL DEFAULT 'repo' CHECK (target IN ('repo','self')),
  fork_owner        TEXT CHECK (fork_owner IS NULL OR (length(fork_owner) BETWEEN 1 AND 39 AND fork_owner NOT GLOB '*[^A-Za-z0-9-]*')),
  tainted           INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0,1)),
  tier              TEXT CHECK (tier IS NULL OR tier IN ('auto','founder')),
  merge_sha         TEXT CHECK (merge_sha IS NULL OR (length(merge_sha) = 40 AND merge_sha NOT GLOB '*[^0-9a-f]*')),
  merged_at         TEXT CHECK (merged_at IS NULL OR merged_at = strftime('%Y-%m-%dT%H:%M:%fZ', merged_at)),
  deploy            TEXT CHECK (deploy IS NULL OR deploy IN ('waiting','deployed','manual_required','ci_failed','not_live')),
  CHECK ((target = 'self') = (fork_owner IS NOT NULL)),
  CHECK (target = 'self' OR (tier IS NULL AND merge_sha IS NULL AND merged_at IS NULL AND deploy IS NULL)),
  CHECK ((merge_sha IS NULL) = (merged_at IS NULL)),
  CHECK (deploy IS NULL OR merge_sha IS NOT NULL)
) STRICT;
INSERT INTO code_tasks_new (code, dept, requested_by, last_requested_by, owner, repo, base, default_branch, branch, goal, status, error, runs, job_id, head_sha, pushed_sha, pr_number, pr_url, cost_micro_usd, origin, human_user_id, origin_channel_id, origin_thread_id, created_at, updated_at, activity_at)
SELECT code, dept, requested_by, last_requested_by, owner, repo, base, default_branch, branch, goal, status, error, runs, job_id, head_sha, pushed_sha, pr_number, pr_url, cost_micro_usd, origin, human_user_id, origin_channel_id, origin_thread_id, created_at, updated_at, activity_at FROM code_tasks;
DROP TABLE code_tasks;
ALTER TABLE code_tasks_new RENAME TO code_tasks;
CREATE INDEX code_tasks_dept_idx ON code_tasks (dept, created_at);
CREATE INDEX code_tasks_status_idx ON code_tasks (status);
CREATE INDEX code_tasks_target_idx ON code_tasks (target, status);
```

Notes on the migration:
- The existing columns are verbatim from `0007_code_tasks.sql:47-76`. Nothing references `code_tasks` by foreign key.
- Same rebuild pattern as `0015_persona_settings.sql`.
- Held path (`deploy/autodeploy.py:41`), so it needs a manual deploy.
- Rollback: forward-only runner, so rollback means restoring the pre-deploy DB backup.

Rule 18, a self row checked against every CHECK. Example values: code `CT-HQ-0001` (GLOB ok, ≤24), dept `HQ` (2-4, A-Z), requested_by `praw`, owner `Lab-Work-Space` (14 ≤ 39), repo `Assistant`, base `master`, branch `ai/ct-hq-0001-<slug>` (`BRANCH_RE` at `core/code/git.py:35` accepts `[a-z]{2,4}`, GLOB `ai/ct-*`, ≤80), status within the existing set (no new value), pr_url `https://github.com/Lab-Work-Space/Assistant/pull/N`, origin `discord`, target `self` with fork_owner `Labworkspace309` (table CHECK 1). Rows from `tests/test_migration_0007.py:50` insert without the new columns and get target='repo', fork_owner NULL, tainted 0, which pass all four table CHECKs.

Rule 18 for audit rows (latest audit_log DDL `0008_builtin_tools.sql:2-18`; no later change):
- scope `code`; action in {request, refuse, push, decide, activate, escalate, cancel, delete, build}, all already allowed
- field in {self, tier, merge, deploy, classifier, stuck, token, request}, each ≤ 64
- ref `CT-HQ-n` or `-` (1..64)
- new_value ≤ 4000
- actor `agent:praw` / `cli:system` / `discord:*`
- No new scope or action value, so audit_log is not rebuilt.

### 5.3 Tokens

Names: `SELF_FORK_TOKEN` (token A) and `SELF_PR_TOKEN` (token C). They live in `.env.local` (dev) or `/etc/employee/employee.env` (VPS), and `load_env_file` (`core/config.py:99-114`) loads them into `os.environ`. CodeService reads them from `self.environ`.

Masking and scrubbing:
- `config.SECRETS` (`core/config.py:17`) gains both names. `core_secret_names()` (`core/artifacts/checks.py:40-43`) then feeds `reuse_set`, which covers the ship scan (`service.py:359-364`) and artifact secret-reuse refusal.
- `CORE_REF` (`checks.py:24-25`) gains `|SELF_FORK_TOKEN|SELF_PR_TOKEN`.
- `masking.add_exact(value)` runs for both in `CodeService.__init__` when the length is ≥ 12 (`MIN_SECRET_LEN`). The `github_pat_` regex in `core/functions/logs/masking.py` is a second layer.

Never reached:
- The gateway: `host.py` only passes `^MCP_{NAME}_` sources (`core/mcp/host.py:135-146`).
- The worker: job `env_pick` is only the Anthropic keys (`core/code/ext.py:27`).
- Self tools: explicit env.
- git: the explicit ENV (`git.py:24`) plus a per-call credential file (`git.py:89-101`).

The tokens are never put in log fields or audit values. Requests and responses are logged only as status code and endpoint label.

### 5.4 Host REST client (`core/code/selfpr.py`)
Transport:
- urllib, following the pattern in `core/mcp/scope.py:24-63`: `_NoRedirect`, `add_unredirected_header("Authorization", "Bearer "+tokC)`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: employee-selfpr`.
- Timeout 20 s, read cap 1 MiB, run in `asyncio.to_thread`.
- Base `https://api.github.com/repos/Lab-Work-Space/Assistant`.

| Call | Request | Success | Used for |
|---|---|---|---|
| find | GET /pulls?head=Labworkspace309:{branch}&state=open&per_page=5 | 200 list | before create |
| create | POST /pulls {"title":"[AI] "+clean(title,72),"head":"Labworkspace309:{branch}","base":"master","body":body,"draft":false,"maintainer_can_modify":false} | 201; check `html_url` fullmatches `^https://github\.com/Lab-Work-Space/Assistant/pull/([1-9][0-9]{0,9})$`, `head.sha==pushed_sha`, `head.repo.full_name=="Labworkspace309/Assistant"` | ship |
| update body | PATCH /pulls/{n} {"body":body} | 200 | follow-up |
| close | PATCH /pulls/{n} {"state":"closed"} | 200 | /code cancel |
| read | GET /pulls/{n} | 200 | watcher |
| comments | GET /issues/{n}/comments?per_page=100 and /pulls/{n}/comments?per_page=100 | 200 | review text (TRUSTED filter as `service.py:291`, cap REVIEW_CAP; skip bodies that start `<!-- self-classify`), verdict |
| files | GET /pulls/{n}/files?per_page=100 | 200 | held() check |
| compare | GET /compare/{M}...{R} | 200 `status` | deploy |

Error mapping, written to `row.error`; every token matches `_TOKEN` `[a-z_]{1,40}` (`service.py:206-207`):

| Response | Token |
|---|---|
| 401 | self_pr_auth |
| 403 with `x-ratelimit-remaining: 0` | self_pr_rate |
| other 403 | self_pr_forbidden |
| 404 | self_pr_not_found |
| 422 | self_pr_invalid (on create, run find once more before failing) |
| 3xx, 5xx, timeout, oversize, bad JSON | self_pr_unavailable |
| head check fails after create | self_head_moved |

In the watcher, errors are logged as WARNING `code.self_watch_failed` and retried on the next tick. Two consecutive `self_pr_auth` results post S15 to HQ once.

### 5.5 PR-body marker
- Format: the last line of the body, written only by the host:
  `<!-- employee-self v1 code=CT-HQ-0007 run=3 taint=clean head=<40 lowercase hex> -->`
- Regex: `^<!-- employee-self v1 code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=([1-9][0-9]{0,5}) taint=(clean|tainted) head=([0-9a-f]{40}) -->$`
- run = `row.runs`; taint = `tainted` if `row.tainted` else `clean`; head = `pushed_sha`.
- Host side: worker and goal text in the body has `employee-self` replaced with `employee_self` (case-insensitive) before the marker is appended.

Classifier checks, in order:
1. `body.count("employee-self")`: 0 gives `marker_missing`; more than 1 gives `marker_dup`.
2. The last line of `body.rstrip()` must fullmatch the regex, else `marker_invalid`.
3. `pr.head.ref` must start with `ai/ct-{dept.lower()}-{num}-`, where dept and num come from code, else `marker_branch`.
4. `taint=tainted` gives `tainted`.
5. A marker head different from `pr.head.sha` gives `marker_stale`.

Only the host writes the body: token C never enters the gateway, and token B excludes Assistant (D1).

### 5.6 Classifier workflow (`.github/workflows/self-classify.yml`, held path, human-merged)
```yaml
name: self-classify
on:
  pull_request_target:
    types: [opened, synchronize, reopened, edited, ready_for_review]
    branches: [master]
permissions:
  contents: read
  pull-requests: write
concurrency:
  group: self-classify-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  classify:
    if: github.event.pull_request.head.repo.full_name == 'Labworkspace309/Assistant' || github.event.pull_request.user.login == 'Labworkspace309'
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    environment: self-merge
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
          sparse-checkout: .github/scripts
      - id: app
        uses: actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0
        with:
          client-id: ${{ secrets.SELF_APP_CLIENT_ID }}
          private-key: ${{ secrets.SELF_APP_PRIVATE_KEY }}
          permission-contents: write
          permission-pull-requests: write
      - name: classify
        env:
          GH_TOKEN: ${{ github.token }}
          APP_TOKEN: ${{ steps.app.outputs.token }}
          APP_SLUG: ${{ steps.app.outputs.app-slug }}
          PR_NUMBER: ${{ github.event.pull_request.number }}
          REPO: ${{ github.repository }}
        run: python3 -I .github/scripts/self_classify.py
```

Workflow rules:
- The checkout has no `ref:`, so `pull_request_target` checks out the base (master). PR code is never checked out or run.
- No title, body or ref is interpolated into `run:`.
- The checkout pin is the same sha as `ci.yml`.
- The v3.4.0 sha and the `client-id` input (added in v3.1.0) were read from the release page by a fetch summariser, so Gate 2 re-verifies both.
- The job is skipped for human PRs, which use the admin bypass (Q1=b).

Labels: `self:auto` and `self:founder`.

Comment, upserted (one per PR, found by first line and author `github-actions[bot]`), body exactly:
```text
<!-- self-classify v1 -->
verdict=<auto|founder|pending> head=<40hex> reasons=<comma list of [a-z_]+ tokens|none>
```
The bot accepts the second line with `^verdict=(auto|founder|pending) head=([0-9a-f]{40}) reasons=([a-z_]+(,[a-z_]+)*|none)$`.

Actions per verdict:
- auto, in order:
  1. Re-GET the PR. Abort as pending if `head.sha != H`.
  2. Label `self:auto` and remove `self:founder` (GH_TOKEN).
  3. Upsert the comment.
  4. App `POST /pulls/{n}/reviews {"commit_id":H,"event":"APPROVE","body":"self-classify: auto tier"}`. Skip it if a non-dismissed APPROVED review by `{APP_SLUG}[bot]` already has commit_id H.
  5. App GraphQL `mutation($id:ID!,$oid:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:SQUASH,expectedHeadOid:$oid}){clientMutationId}}` with the PR `node_id` and H. On a "clean status" error, App `PUT /pulls/{n}/merge {"sha":H,"merge_method":"squash"}`.
- founder: label `self:founder` and remove `self:auto`, upsert the comment, then App `disablePullRequestAutoMerge` (only if `auto_merge` is non-null), then dismiss each APPROVED review by `{APP_SLUG}[bot]` with `PUT /pulls/{n}/reviews/{id}/dismissals {"message":"self-classify: not auto","event":"DISMISS"}`.
- pending: the same as founder, but no `self:founder` label.
- Any API failure: best-effort undo (disable auto-merge and dismiss App approvals), then exit 1.

### 5.7 Tier algorithm
Pure `decide(pr, files, zone_tree, manifest_text, cases_text) -> (verdict, reasons)` in `.github/scripts/self_classify.py`; stdlib only, python3 ≥ 3.11 for `tomllib`, else exit 1.

Data the script fetches:
- `GET /pulls/{n}`
- `GET /pulls/{n}/files?per_page=100`, only when `changed_files ≤ 20`
- the git trees walk at H, needed because the files API has no mode or size:
  - `GET /git/trees/{H}`
  - then the sha of the `tools` entry, then `self`, then `<name>`, each non-recursive
- the manifest and cases.json read by blob sha (`GET /git/blobs/{sha}`, base64), parsed as data

Founder reasons; all of them are collected, then the verdict is taken:
- `not_bot_fork`: `user.login != "Labworkspace309"` or `head.repo.full_name != "Labworkspace309/Assistant"`
- `draft`: `draft` true
- `base_not_master`: `base.ref != "master"`
- `marker_missing` / `marker_invalid` / `marker_dup` / `marker_branch` / `tainted` (§5.5)
- `too_many_files`: `changed_files > 20`
- `outside_zone`: any filename or previous_filename that does not fullmatch `^tools/self/([a-z][a-z0-9]{1,15})/(manifest\.toml|tool\.py|cases\.json)$`
- `multi_tool`: more than one distinct `<name>`
- `rename`: any status `renamed` or `copied`
- `partial_delete`: some `removed` but the `<name>` tree still exists at H
- `mixed_delete`: `removed` together with added or modified in the same tool
- `missing_file` / `extra_file`: the `<name>` tree at H does not have exactly the three entries
- `mode`: any entry with mode != `100644` or type != `blob` (this covers symlink 120000, exec 100755 and submodule 160000)
- `too_large`: any entry size > 65536
- `manifest_keys`: keys not a subset of {name, description, language, class, timeout_s, hosts, secrets, allow, input_schema}
- `manifest_name`: name is not a str, does not match `NAME_RE`, or differs from `<name>`
- `manifest_desc`: description is not a str of 1..300
- `manifest_language`: language != "python"
- `manifest_class`: class != "read"
- `manifest_timeout`: timeout_s present and not an int (bool excluded) in 1..30
- `manifest_grants`: hosts, secrets or allow present and not []
- `manifest_schema`: input_schema is not a table with `type == "object"` and `additionalProperties == false`
- `manifest_parse`: TOML error
- `cases_invalid`: not valid JSON, or `cases` is not a list of 1..20 objects

Whole-tool deletion: all three files `removed` and no `<name>` tree at H. The manifest rules are skipped, so it is auto (reverse op §3.8).

Verdict: any reason other than `marker_stale` gives founder. Else `marker_stale` gives pending. Else auto.

Deep manifest validation is left to the host: an invalid manifest fails the core test (§5.9), so CI blocks the merge.

### 5.8 cases.json schema (JSON Schema 2020-12; enforced by the core test)
```json
{"type":"object","additionalProperties":false,"required":["cases"],
 "properties":{"cases":{"type":"array","minItems":1,"maxItems":20,"items":{
  "type":"object","additionalProperties":false,"required":["args","expect"],
  "properties":{"args":{"type":"object"},
   "expect":{"oneOf":[
    {"type":"object","additionalProperties":false,"required":["ok","content"],"properties":{"ok":{"const":true},"content":{"type":"string","maxLength":4000}}},
    {"type":"object","additionalProperties":false,"required":["ok","contains"],"properties":{"ok":{"const":true},"contains":{"type":"string","minLength":1,"maxLength":400}}},
    {"type":"object","additionalProperties":false,"required":["ok","error"],"properties":{"ok":{"const":false},"error":{"type":"string","pattern":"^[a-z0-9_]{1,64}$"}}}]}}}}}}
```
Each `args` must also validate against the tool's `input_schema`. Outputs are compared after `_shape` (masking and cap).

### 5.9 Core test and pytest isolation
- `pyproject.toml` `[tool.pytest.ini_options]` (`pyproject.toml:24`) gains `testpaths = ["tests", "core/migration/tests"]` and `addopts = "--ignore=tools/self"`.
- Today no testpaths are set, so pytest also walks the `mcp/*/.venv` site-packages tests locally.
- `ci.yml` runs plain `pytest -q -rs -p no:cacheprovider`, so it picks up testpaths.

New `tests/test_self_tools.py`:
1. Zone guard: every dir under `tools/self` has exactly the three files (`README.md` allowed at the root only). No `test_*.py` or `conftest.py` anywhere under `tools/`.
2. For each tool:
   - check `M.load` plus the auto rules (§3.6)
   - copy the tool dir and `pyrun.py` to `tmp_path`, because Linux refuses reads under /home (`core/sandbox/linux.py:38` `_LIN_TREE`) and the CI checkout is under `/home/runner`
   - run every case through the production runner function with a `pyrun` argument, using the backend from the acceptance_tools `sbx` pattern
3. With no sandbox: fail if `os.environ.get("CI") == "true"` and at least one tool exists; skip locally.

Also a fixture tool at `tests/fixtures/selftools/echo/`, so the runner is exercised even with no real tools.

### 5.10 Strings (house style "English. / Thai", as `core/discord/code_commands.py:14-15`)
Posting:
- Thread messages go through `_post` (`service.py:418-434`) as Praw.
- HQ messages go to `sinks.for_channel(cfg.approval_channel_id, praw)`; the card uses `send_embed` (`core/discord/sinks.py:100-103`), mentions are off, and every PR-derived text goes through `prompts.clean`.
- That `for_channel` accepts the HQ channel is assumed (`embeds.py:152` posts there through intake); Gate 2 checks it.

| Id | Text |
|---|---|
| S1 | `{code}: PR #{n} is low-risk (auto tier). It merges by itself after CI passes. / PR #{n} ความเสี่ยงต่ำ (auto) จะ merge เองเมื่อ CI ผ่าน` |
| S2 | `{code}: PR #{n} needs a Founder review on GitHub ({reasons}). / PR #{n} ต้องให้ Founder รีวิวบน GitHub ({reasons})` |
| S3 | HQ embed. Title `Self-change needs review / งานแก้โค้ดตัวเองรอรีวิว`. Fields: Task `{code}`, PR `{url}`, Reasons `{reasons}`, Taint `clean / tainted`, Changed paths (up to 15 lines, ≤ 900 chars, then `+{k} more`). Footer `Approve on GitHub; the bot cannot approve. / อนุมัติบน GitHub เท่านั้น บอทอนุมัติเองไม่ได้` |
| S4 | `{code}: PR #{n} merged ({sha7}). Waiting for auto-deploy. / PR #{n} merge แล้ว รอ auto-deploy` |
| S5 | `{code}: PR #{n} merged ({sha7}). It touches held paths; a human must deploy it. / PR #{n} merge แล้ว แต่แตะไฟล์ที่ต้อง deploy เอง ต้องให้คน deploy` |
| S5b | `{code}: PR #{n} merged ({sha7}). This host does not auto-deploy; deploy it by hand. / PR #{n} merge แล้ว เครื่องนี้ไม่ auto-deploy ต้อง deploy เอง` |
| S6 | `{code}: deployed and live ({sha7}). / deploy แล้ว ใช้งานได้ ({sha7})` |
| S7 | `{code}: CI failed on master for {sha7}; not deployed. / CI บน master ไม่ผ่านสำหรับ {sha7} ยังไม่ได้ deploy` |
| S8 | `{code}: {sha7} is not live 2 hours after merge (deploy failed, rolled back or paused). Check the deploy log. / ผ่านไป 2 ชั่วโมงหลัง merge ยังไม่ขึ้นระบบ (deploy ล้มเหลว ถูก rollback หรือหยุดไว้) ตรวจ deploy log` |
| S9 | `{code}: PR #{n} was closed without merge; the task is closed. / PR #{n} ถูกปิดโดยไม่ merge งานปิดแล้ว` |
| S10 | `{code}: no tier verdict for PR #{n} after 30 minutes; check the self-classify workflow. / ผ่านไป 30 นาทียังไม่มีผลจัดระดับ PR #{n} ตรวจ workflow self-classify` |
| S11 | `{code}: auto-tier PR #{n} is not merged after 2 hours (CI or merge is blocked). / PR #{n} ระดับ auto ยังไม่ merge หลัง 2 ชั่วโมง (CI หรือการ merge ติดอยู่)` |
| S12 | `{code}: the bot's fork is behind master and cannot sync by itself. Click "Sync fork" on github.com/Labworkspace309/Assistant, then ask again. / fork ของบอทตามหลัง master และ sync เองไม่ได้ ให้กด "Sync fork" แล้วสั่งใหม่` |
| S13 | `/code cancel` result `ok_pr_open`: `Cancelled, but the pull request is still open; close it on GitHub. / ยกเลิกแล้ว แต่ PR ยังเปิดอยู่ ให้ปิดบน GitHub` |
| S14 | `Self-change token {name} expires in {d} days; renew it. / token {name} จะหมดอายุใน {d} วัน ให้ต่ออายุ` |
| S15 | `{code}: GitHub refused the self-change token ({token}); check SELF_PR_TOKEN. / GitHub ปฏิเสธ token ของงานแก้โค้ดตัวเอง ({token}) ตรวจ SELF_PR_TOKEN` |

`/code show` (`_detail`, `code_commands.py:24-26`, and `show_row`, `service.py:441-444`) adds the lines `Target`, `Tier`, `Deploy`, `Taint`.

### 5.11 Error codes
| Token | Where | Meaning |
|---|---|---|
| not_allowed | request | not Praw for self (audited) |
| code_disabled / self_disabled | request, ship | switch off |
| not_configured | request | token A or C missing, short or duplicate; no commit email; git not ok |
| invalid_args | request | schema or combination |
| not_founder | request | not a human_message trigger, or is_owner False (audited) |
| use_target_self | request | repo request aimed at Assistant |
| self_limit_open / self_limit_day | request | §3.7 (audited) |
| task_not_found / task_busy / task_closed | request | existing |
| push_refused | ship | push_argv guard |
| fork_behind | ship | §3.2 |
| push_rejected / push_failed / secret_found / pr_failed | ship | existing |
| self_pr_auth / self_pr_rate / self_pr_forbidden / self_pr_not_found / self_pr_invalid / self_pr_unavailable / self_head_moved | ship, watcher | §5.4 |
| pr_closed | watcher | closed without merge |
| tool_disabled / sandbox_unavailable / tool_not_allowed / tool_timeout / self_tool_error / tool's own `[a-z0-9_]{1,64}` | self tool result | §3.6 |
| self_tool.skipped reasons | log | §3.6 |
| classifier reasons | PR comment | §5.7 |

## 6 Security & privacy notes (requires security gate)
- Tokens: §5.3. Gate 1 checks:
  - A and C are absent from job `env_pick`, gateway env and self-tool env
  - `add_exact` is called and `SECRETS` includes both names
  - no log field carries a token
  - the credential file is per call (`git.py:89-101`)
- Model reach: token B excludes Assistant (D1). The model can only pass `target:"self"` and a goal. Every GitHub write on Assistant uses host-built requests, with the host-written marker as the last line and worker text neutralised (§5.5).
- Founder gate: `human_message` trigger plus `is_owner` with a fresh role check (`approvals/service.py:25-36`); brainstorm and scheduled runs are refused.
- Classifier: `pull_request_target` from base only, `persist-credentials: false`, sparse checkout of `.github/scripts`, no PR expressions in `run:`, minimal `permissions`, App key in a master-only environment, approve and auto-merge bound to sha H (`commit_id`, `expectedHeadOid`, merge `sha`).
- Classifier is fail-closed: any error leaves no approval or auto-merge.
- Ruleset backstops: stale-dismiss and last-push approval.
- Self tools:
  - no network, no secrets, `-I -S -B`, fixed env
  - write only to a fresh 0700 temp dir; cpu, fsize and nofile caps
  - Semaphore(2)
  - results tainted and wrapped
  - descriptions prefixed `[self-written tool]` and limited to 300 characters with no Cf/Cc (`manifest.py:32-35`)
  - remaining risk: bot-written description text enters the tool list after an auto merge. It is bounded by its length, by human review being possible at any time, and by `tools.self.enabled`
- CI runs bot tool code inside the sandbox in the PR's `pull_request` CI run, which has a read-only token and no secrets. Local `pytest` runs it only through the sandbox, never by import (§5.9).
- Public repo: the PR body contains the goal (requester text, masked) and the worker summary (masked); no internal IDs beyond the task code.
- Fields to mask in logs: token values, Authorization headers and response bodies are never logged. Discord IDs follow the existing code-task logging.

### 6.1 Gate 1 conditions (proposed)
(1) The token checks in §6. (2) The workflow is reviewed against the §5.6 YAML exactly. (3) The `decide()` unit tests cover every reason. (4) P-SC1..P-SC9 pass before Gate 2.

### 6.2 Probes (all to run before Gate 2)
- P-SC1 to P-SC5 are kept exactly as written in the design.
- New probes (each labelled assumed until run):
  - P-SC6: token A can read the public upstream (ls-remote and clone); a push of a depth-1 branch to an unsynced fork either works or fails cleanly; `merge-upstream` with token A succeeds when master changed no workflow and fails cleanly when it did.
  - P-SC7: from the VPS, the unauthenticated runs API works and token C `compare` works, within rate limits.
  - P-SC8: the App can dismiss its own review and disable auto-merge; labels can be added with GITHUB_TOKEN `pull-requests: write`; the `self-merge` environment's branch policy allows `pull_request_target`; fork-PR `ci.yml` runs without manual approval; `enablePullRequestAutoMerge` accepts `expectedHeadOid`.
  - P-SC9: the CI sandbox (bwrap) is available, so the core test fails rather than skips there.

## 7 Tests

### Acceptance criteria
1. With both switches at seed `off`, self requests are refused `self_disabled` and no self tool is offered.
2. A non-Praw persona, a brainstorm or task trigger, or a non-Founder human gets `not_allowed` / `not_founder`, and each is audited.
3. A self task pushes only to `Labworkspace309/Assistant` with token A, and opens the PR with token C. The `push_argv` guards refuse every other combination.
4. The PR body's last line is the marker; the worker text cannot add a second one.
5. The classifier labels, comments and then approves plus enables auto-merge only for D3 auto PRs, bound to the head sha. A later push resets the PR to pending or founder until it is re-judged.
6. The bot posts the tier, merge and deploy outcomes once each; a founder verdict creates exactly one HQ card per push.
7. A merged auto self tool is registered as `self_<name>` after deploy and runs sandboxed with no network.
8. The 3-open and 10-per-day limits hold.
9. Every reverse operation in §3.8 passes its test.
10. Repo-target code tasks are unchanged, and the full suite passes.
11. Migration 0016 equals §5.2 verbatim.

### Test list (new)
- `tests/test_migration_0016.py`:
  - SQL equals §5.2
  - old rows kept with defaults
  - each of the 4 table CHECKs refuses a bad row
  - a self row example passes
  - indexes and integrity
- `tests/code/test_self_request.py`:
  - every gate token in §5.11, request rows
  - `use_target_self`
  - taint stored and only rising (`max`)
  - limits counting
  - audit rows
- `tests/code/test_self_git.py`: `push_argv` self and fork guards; `_tok` routing
- `tests/code/test_selfpr.py`:
  - REST status map (fake opener), with no redirect followed and the oversize cap
  - marker build and neutralisation
  - create verification
  - expiry header warning
- `tests/code/test_self_watcher.py`:
  - merged, held, non-detached, closed
  - verdict parse that only trusts `github-actions[bot]`
  - stale head ignored
  - 30 min and 2 h escalations deduped
  - deploy outcomes
  - sweep skips self rows
- `tests/test_self_classify.py` (importlib of `.github/scripts/self_classify.py`): `decide()` for every reason, whole-tool delete is auto, marker cases, pending path, verdict precedence
- `tests/selftools/test_discovery.py`: every skip reason; registration name, override_only and description prefix
- `tests/selftools/test_runner.py`: protocol, timeout, caps, env contents, temp dir removed, no network (backend-gated), taint after a call
- `tests/selftools/test_offer.py`: the three classes plus the T-R3a/b/c deny reverse, the switch off, a disabled persona
- `tests/test_self_tools.py`: the core test (§5.9)
- `tests/test_settings_self.py`: seeds, validate, T-R1/T-R2
- `tests/discord/test_code_cancel_self.py`: closes the PR; `ok_pr_open`

### Existing assertions touched (rule 4)
- None break if the spec is followed. Re-run these as checks:
  - `tests/code/test_git.py:94-105` (ROW without target; needs `.get`)
  - `tests/test_migration_0007.py:50,75` and `tests/test_migration_0008.py:49-53` (table count unchanged by the rebuild)
  - `tests/code/test_code_prompts.py:11-13,33-45` (SYSTEM_PROMPT and the default footer unchanged)
  - the `_TOOL_SEEDS` count tests listed in §5.1
  - `tests/test_settings.py:101` (adapts automatically)
  - `tests/test_persona_settings.py:105` (self tools are override_only, so they are exempt)

## 8 Open questions (owner)
- OQ-1: Grant the `employee` user read access to `/var/log/employee-deploy/deploy.jsonl` (`autodeploy.py:172-186`; directory mode 0750). This is an install change on a held path. It would let the bot report exact rollback or pause reasons. Default until answered: S8 `not_live` after 2 h.
- OQ-2 (only if P-SC6 shows pushes need a synced fork AND sync fails after workflow changes): choose (a) a human clicks "Sync fork" each time (default; keeps D1), or (b) give token A the Workflows permission on the fork only (changes D1).

## 9 Files per agent
- backend:
  - `core/code/{service,tools,git,prompts,selfpr}.py`
  - `core/jobs/kinds/code_task.py`
  - `core/selftools/`
  - `core/artifacts/{toolhost,checks}.py`
  - `core/config.py`, `core/settings/service.py`
  - `core/agents/engine.py`, `core/extensions.py`, AppContext
  - `core/discord/code_commands.py`
  - migration 0016
  - `pyproject.toml`
- devops: `.github/workflows/self-classify.yml`, `.github/scripts/self_classify.py`, the §3.9 prerequisites in `docs/helper/setup.md` §12
- tester: §7 tests and the probes
- document: the spec file, `tools/self/README.md`

## 10 Book
Chapters affected (the Book is updated in a later stage, not by this spec):
- `/Users/pakawat.tan/.claude/team/knowledge/employee/00-INDEX.md` (status table; add a code-task self-target and self-tool chapter after the build)
- The code-tasks chapter linked from the index (it gains the self target and the watcher)
- `docs/helper/setup.md` §12 (owner prerequisites)
