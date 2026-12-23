---
title: "Self-change pipeline — spec (TASK-088)"
date: 2026-12-20
status: "Gate 1 CONDITIONAL_APPROVE (G1T088-01..17 in §6.1); owner decisions 2026-12-20"
task: TASK-088
design: docs/specs/2026-12-20-self-change-design.md
---

# Self-change pipeline — spec (TASK-088)

## Contents
- 0 Trace · 1 Module · 2 Actors and boundaries · 3 Logic · 4 Diagrams · 5 Contracts · 6 Security notes and Gate 1 · 7 Tests · 8 Open questions · 9 Files per agent · 10 Book

## 0 Trace (each design decision and the section that implements it)
- D1 tokens A/B/C → §3.2, §5.3, §6
- D2 ruleset, App, admin bypass → §3.9 owner prerequisites, §5.6 workflow, §5.6b CODEOWNERS, P-SC2/3/3b/3c/8
- D3 tiers → §5.7 classifier algorithm
- D4 self-tool zone → §3.6, §5.8, §5.9
- D5 flow, marker, taint → §3.1–3.5, §4, §5.4, §5.5
- D6 classifier → §5.6, §5.7
- D7 kill switches and limits → §3.1, §3.7, §5.1
- Gate 1 G1T088-01..17 (each condition, its owner decision and its test) → §6.1; probes → §6.2
- Owner decisions 2026-12-20 (design doc "Owner decisions") → §3.9, §5.6, §6.1, §8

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
- `.github/CODEOWNERS` and the ruleset setting `require_code_owner_review` (Gate 1 control for G1T088-04, §5.6b; no workflow, no script)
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
- Classifier (GitHub Actions, base checkout only, App token in `act` only)
- CODEOWNERS (`.github/CODEOWNERS`, read from base by the platform) and the ruleset's `require_code_owner_review` (platform-enforced at merge, no workflow)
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
2. `code.enabled` on, else `code_disabled`. `code.self_enabled` on, else `self_disabled`. `sys.platform == "darwin"` gives `not_configured` (G1T088-02, owner accepted: self target is Linux only).
3. Backend, worker venv and pin checks as today (`service.py:141-147`).
4. Self precheck, which replaces the gateway check at `service.py:148-151`:
   - `SELF_FORK_TOKEN` and `SELF_PR_TOKEN` each at least 12 characters and each starting with `github_pat_` (G1T088-10)
   - `MCP_GITHUB_TOKEN` starts with `github_pat_` whenever `code.self_enabled` is on (G1T088-10)
   - the tokens differ from each other and from `MCP_GITHUB_TOKEN`
   - `code_commit_email` set and `git_ok`
   - else `not_configured`. The gateway is not needed.
5. `validate_args`, else `invalid_args`.
6. `ctx.trigger == "human_message"` (`core/interfaces.py:11` Trigger) AND `await is_owner(self.ctx.config, self.ctx.approver_policy, ctx.human_actor)`, else `not_founder` (audited). A CLI actor is refused because `is_owner` returns False for `kind != discord` (`service.py:27-28`).
6a. `ctx.tainted` is false (for a new task or a follow-up), else `tainted_run` (audited). No row is created or updated and nothing is published (G1T088-01, owner accepted; narrows D5). The taint source is §3.4.
7. Inside `db.transaction()`, use only `tx` (backend rule 2):
   - New task:
     - limits (§3.7)
     - counter code `CT-HQ-NNNN` (praw maps to HQ, `core/approvals/depts.py`)
     - `INSERT ... owner='Lab-Work-Space', repo='Assistant', base='master', target='self', fork_owner='Labworkspace309', tainted=int(ctx.tainted)`
   - Follow-up: the existing UPDATE (`service.py:173-177`) plus `tainted = max(tainted, ?)` with `int(ctx.tainted)`. The row must have `target='self'` and the caller must pass step 6.
   - Audit row: `('code', code, 'request', 'self', NULL, 'Lab-Work-Space/Assistant', 'agent:praw')`. Repo rows keep field `'repo'` (`service.py:193`).

Non-self request guard: a request whose `repo` casefolds to `assistant` under default owner `Lab-Work-Space` is refused with `use_target_self`. This check comes before the scope check, so the bot account cannot reach the repo by the old path, even though token B also excludes it.

`refuse()` (`service.py:131-135`) audits these tokens: `not_allowed`, `scope_denied`, `not_founder`, `tainted_run`, `self_limit_open`, `self_limit_day`.

### 3.2 Token and route table (self rows only; repo rows are unchanged)

| Operation | Remote | Credential |
|---|---|---|
| ls_remote_head, ref_exists(base), first clone | upstream | token A (public read, assumed, P-SC6) |
| ref_exists(branch), clone with branch=, fetch_branch, push, merge-upstream (§3.2), delete branch (§5.4) | `row.get("fork_owner") or row["owner"]` | token A |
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
  - Owner decision OQ-2 (a): a human clicks "Sync fork" when S12 asks. Token A never gets the Workflows permission, so a master change to `.github/` leaves the fork behind until the human sync. Nothing else changes.
  - Fork hygiene (G1T088-13): the fork has Actions disabled, no collaborators and no deploy keys (§3.9).

### 3.3 Ship (`service.py:366-397`), self rows
1. `code.self_enabled` off makes the task fail with `self_disabled` before the push.
2. Path check (G1T088-11): for self rows, `path_rule` returns `ci_change_refused` for any changed path under `.github/` (all of it, including `.github/scripts/`). Refused before the push. `pyproject.toml` and any `conftest.py` stay founder tier (outside the zone).
3. Publication masking and PR body (G1T088-08, -16), built before the scan so that the scan sees the final text:
   - for self rows, mask email, phone and 13-digit national IDs, and scrub home paths (`/Users/<name>/`, `/home/<name>/`), in the title, body and commit message. The commit env for self rows sets `TZ=UTC` (`git.py:24-27`). The commit title is taken from the cleaned goal
   - `prompts.pr_body(..., footer=SELF_FOOTER)`; the new optional kwarg defaults to today's footer at `prompts.py:53-54`
   - replace every `employee-self` with `employee_self` (case-insensitive)
   - neutralise `<!--` and `-->` in worker text by inserting a space (`< !--`, `-- >`), so no text can hide content from reviewers
   - append `"\n\n" + marker` (§5.5) after the 12000 cap, with `head` = the `head_sha` the push sends (equal to `pushed_sha` after the push)
4. Scan (`_scan`; it covers the `SELF_*` values, §5.3). For self rows the scan also covers the commit messages (`--format=%B`, not `--format=`), the branch, the PR title and the PR body, against the reuse_set forms. A hit refuses the push with `secret_found` and posts S17 (G1T088-08).
5. Push (§3.2). Then `UPDATE ... pushed_sha=head_sha, tier=NULL`. Audit `push`.
6. No PR yet: find (`GET pulls?head=Labworkspace309:{branch}&state=open`), else create (§5.4). Any found PR whose `user.login != "Labworkspace309"` gives `self_pr_foreign`, and nothing is PATCHed (G1T088-06). Verify `head.sha == pushed_sha` (else `self_head_moved`) and the URL regex.
7. PR already exists (follow-up): `PATCH /pulls/{n} {"body": ...}`, after the same author check as step 6. This always happens after the push, so the classifier's `edited` run sees the new head.
8. Status `open`, then the thread message (`prompts.thread_text`, unchanged). Request reply: S16 (§5.10) tells the Founder that the goal and code become public.

`SELF_FOOTER`: "---\nSelf-change task {code} requested by {name} (AI); branch {branch} from master. The self-classify workflow decides the tier: auto tier is approved and merged by the classifier App after CI passes; founder tier needs a Founder's approval. The AI cannot merge."

### 3.4 Taint
- Source: `ToolContext.tainted` (`core/interfaces.py:155`). The engine sets it at the start from `req.start_tainted or bool(req.link_previews)` (`core/agents/engine.py:113-117`), and after every tool result not in `UNTAINTED` (`engine.py:188-189`).
- Because calls in a round run one after another (`engine.py:185-189`), a taint from an earlier call in the same round is visible to `code_task`.
- Stored in `code_tasks.tainted`. It only ever rises, through `max()`, and has no reverse by design (D5).
- The worker's own reads do not taint (D5).
- A tainted run cannot start or continue a self task (`tainted_run`, §3.1 step 6a; G1T088-01). `code_tasks.tainted` and the PR marker (§5.5) are a second layer.

Taint carry-over (G1T088-12, global rule 7): every store a tainted run can write, and that a later untainted Praw run reads.

| Store | Carry-over rule | Test |
|---|---|---|
| Reminders | One tainted create is allowed (`core/reminders/service.py:194`); it fires as a scheduled trigger, which step 6 refuses for self | T-TC1 |
| Tasks | Refused for a tainted run (`core/agent_tools/task.py:31`) | T-TC2 |
| Memory, knowledge, file library | Reads from these stores taint the run that reads them | T-TC3 |
| Lessons | Human approval only | T-TC4 |
| Self-tool descriptions | The 2048-byte cap on `input_schema` (§3.6, §5.7) and the description limit (§6) | T-TC5 |

### 3.5 Watcher (new CodeService loop, every 120 s; also run once at start after `recover`)

Rows: `target='self' AND pr_number IS NOT NULL AND (status IN ('open','failed','swept') OR (status='closed' AND deploy='waiting'))`.

For each row, `GET /pulls/{n}` (token C). If `user.login != "Labworkspace309"`, give `self_pr_foreign` and do nothing else (G1T088-06).

Stop switch (G1T088-05c): when `code.self_enabled` is off, every open self PR gets a body PATCH (token C, the §5.4 update call) with every line containing `employee-self` removed. The `edited` run then gives `marker_missing`, which means founder plus undo. This needs no draft API and no new trigger.

a. Merged (`merged` is true and `merge_commit_sha` is 40-hex):
   - Set `status='closed', error=NULL, merge_sha, merged_at=now`.
   - Set `deploy`:
     - `manual_required` if any file from `GET /pulls/{n}/files` matches `held()` (`deploy/autodeploy.py:50-53`), loaded through importlib from `PROJECT_ROOT/deploy/autodeploy.py`; its `__main__` guard (`deploy/autodeploy.py:578`) makes the import safe
     - `manual_required` also if `PROJECT_ROOT/.git/HEAD`, read with `O_NOFOLLOW`, is not 40-hex (this host does not auto-deploy; autodeploy does `checkout --detach`, `autodeploy.py:409-447`)
     - else `waiting`
   - Audit `('code', CT, 'activate', 'merge', NULL, merge_sha, 'cli:system')`.
   - Post S4, S5 or S5b. Remove the workspace (`W.rm`).
   - Fast merge (G1R-03, rules from Re-check 2 G1R2-08): if `tier IS NULL` (the merge ran before the classifier comment, §5.6 step order, or a human merged a zone-only PR, the §5.6b residual) and a merged file matches `tools/self/<name>/`, post the HQ new-tool notice for each distinct `<name>` (taken from the zone regex group, never from file text):
     - Tier: set `tier='auto'` only if a non-dismissed APPROVED review by the classifier App (same login and `SELF_APP_BOT_ID` check as (c)) has `commit_id == pushed_sha`; otherwise leave `tier` NULL. In the second case the HQ copy says "merged without classifier verdict", not "auto tier".
     - Description: the manifest at `merge_sha` (token C contents read), through `prompts.clean` and the 300-char bound, as in the normal S1 path (G1T088-12). If the read or parse fails (non-200, over 65536 bytes, TOML error, `name` mismatch, description invalid), post the notice anyway with the fixed text `(manifest unreadable)` and log WARNING `code.self_watch_failed`. A whole-tool deletion (all three files `removed`) posts no notice.
     - Order and dedupe (at-least-once): this fast-merge step runs before the `status='closed'` write at the top of (a). Look for audit `('code', CT, 'decide', 'tier', ..., new_value = 'fastmerge:' + merge_sha)`; if present, skip. Otherwise post, write that audit row, and only then commit the status update, so a crash re-posts rather than loses the notice. No reader parses `decide/tier` values as `<verdict>:<reasons>`.
b. Closed and not merged: `status='closed', error='pr_closed'`. Post S9. Then delete the fork branch with token A (§5.4 `delete branch`), so a closed PR cannot be reopened (G1T088-15).
c. Open and `tier IS NULL`: read the issue comments (§5.6 comment format). Only trust comments where `user.login == "{APP_SLUG}[bot]"` (the classifier App, `SELF_APP_SLUG`), `user.id == SELF_APP_BOT_ID` (numeric, because a slug follows App renames; an int-to-int compare, since `SELF_APP_BOT_ID` is parsed as a positive int at load, §5.3; a comment with the right login and a wrong or string id is not trusted, G1R2-09), `user.type == "Bot"`, and the second line matches the verdict regex. The comment is written by the App token in `act`, so the author is the App, not `github-actions[bot]`.
   - If the comment's head equals `pushed_sha` and the verdict is `auto` or `founder`:
     - for `auto`, an APPROVED review by the classifier App (login `{APP_SLUG}[bot]` and `user.id == SELF_APP_BOT_ID`, the App slug taken from new config value `SELF_APP_SLUG`, name to be confirmed at build; not dismissed) with `commit_id == pushed_sha` must exist. If not, treat the verdict as `founder` and post S3 (G1T088-17e). The classifier posts the auto comment last (§5.6), so this check does not race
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
- Else, more than 2 h since `merged_at`: set `not_live`, post S8. If the deployer status file (OQ-1) is present with `sha == M`, its fixed `reason` is shown in S8; otherwise the reason is `unknown`. The bot never reads `deploy.jsonl`. The reader is tested in `tests/code/test_self_watcher.py::test_status_file_reader` (O_NOFOLLOW, 4 KiB cap, field regexes, `sha` match).
- Each outcome writes audit `activate/deploy` with `new_value = outcome`, and is posted to the thread and HQ for S7 and S8.
- Because autodeploy restarts the service after a deploy, the new process reads the new R.

Reopen check, every 10 min (G1T088-15): for rows with `status IN ('closed','cancelled') AND pr_number IS NOT NULL AND merge_sha IS NULL`, `GET /pulls/{n}` (token C). If `merged` is true, post S18 to HQ and audit `escalate/merge` (`new_value = pushed_sha`, deduped; field `merge` is in the §5.2 audit list).

Stop switch check, every tick: read `code.self_enabled` and, when off, run the body PATCH above only for PRs whose body still has `employee-self` (so it runs once per PR) (G1T088-05c). The other two stops are in §5.6 (auto-merge check, classifier) and §3.8 (workflow and App).

The existing sweep (`service.py:472-482`) adds `AND target='repo'` to both selects. The watcher owns self rows, so self rows are never swept.

### 3.6 Self-tool zone (new `core/selftools/`, a thin sibling of ToolHost)

Why a sibling: ToolHost is bound to the artifact Store, tree-sha verification and gateway policies (`toolhost.py:135-150`).

Shared code to reuse:
- Extract `spawn_once(backend, spec, py, argv, env, cwd, stdin_line, timeout) -> bytes` from `toolhost.py:151-182` into `core/artifacts/toolhost.py` and use it from both hosts. Its behaviour is unchanged: one JSON line on stdin, readline with timeout, killpg in finally.
- Reuse `ToolHost._shape` (`toolhost.py:184-200`: `STDOUT_CAP`, `mask_secrets`, `OUTPUT_CAP`), `base_python`, `PYRUN`, `runtime_reads`.

Discovery, once at start; there is no hot reload:
- On `sys.platform == "darwin"` discovery registers nothing (G1T088-02).
- Look at `PROJECT_ROOT/tools/self/*`.
- Each dir is processed inside its own try/except. Discovery never raises, so a broken tool cannot fail the health check or pause auto-deploy (G1T088-17d).
  - not a symlink; name fullmatches `NAME_RE` (`core/artifacts/manifest.py:11`); no `re.IGNORECASE` on any name or path regex (G1T088-17c)
  - exactly the entries `manifest.toml`, `tool.py`, `cases.json`
  - each a regular file by lstat, with `mode & 0o111 == 0` and size ≤ 65536
- `M.load(dir, "tool")` (`manifest.py:165-215`) must pass.
- Auto rules must hold:
  - `class == "read"`
  - `hosts == []` and `secrets == []`
  - `allow is None or []`
  - `timeout_s ≤ 30`
  - `name == dir name`
  - the `input_schema` JSON is at most 2048 bytes (G1T088-12)
- `self_<name>` must not already be in the registry.
- Any failure: skip, and log `self_tool.skipped` with reason one of `bad_name`, `bad_shape`, `symlink`, `exec_bit`, `too_large`, `manifest_invalid`, `needs_grants`, `schema_too_large`, `name_taken`. A founder-merged manifest that needs hosts or secrets is skipped (`needs_grants`), because self tools never get network or secrets.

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
1. Re-check enabled, backend and allowed. Failures give `tool_disabled`, `sandbox_unavailable` (also on darwin) or `tool_not_allowed`.
2. Global `asyncio.Semaphore(2)`.
3. No host directory is created. On Linux, HOME and TMPDIR are bwrap `--tmpfs` mounts of 64 MiB each (both options already in `ALLOWED_OPTS`, `core/sandbox/linux.py`). This replaces the host bind under the data dir, so one tool cannot fill the SQLite disk (G1T088-07). The build wires the SandboxSpec to this; if it needs a new field, the builder names it in the report.
4. Sandbox spec: `SandboxSpec(label=f"self.{name}", read=(tool_dir, pyrun, *runtime_reads(py)), write=(), hosts=(), cpu_s=timeout_s+5, fsize_mb=16, nofile=64, tmpfs_mb=64)`, plus RLIMIT_AS 128 MiB and RLIMIT_NPROC 6 set by `fwd.py` (G1T088-07; limits lowered by G2T088-02). The hard self-tool limit is a per-call cgroup v2 leaf (`core/sandbox/cgroup.py`: memory.max 256 MiB, swap 0, pids.max 16, oom.group); `MemoryMax` on the unit stays the whole-bot cap.
5. argv `["-I","-S","-B", pyrun, tool_dir, "tool.py"]`.
6. env is only `PATH=/usr/bin:/bin`, `HOME` and `TMPDIR` (the tmpfs mounts of step 3), `LANG=C.UTF-8`, `PYTHONDONTWRITEBYTECODE=1`. There is no `SSL_CERT_FILE`, unlike `toolhost.py:128-129`.
7. Protocol: stdin `{"args": {...}}\n`; stdout one line `{"ok":true,"content":str}` or `{"ok":false,"error":"[a-z0-9_]{1,64}"}`.
8. HostError maps to error `self_tool_error`, or `tool_timeout`.

No network:
- Linux bwrap always runs `--unshare-net` (`core/sandbox/linux.py:47`); the proxy is only used when hosts are set (`linux.py:270`).
- Self tools are not run on macOS at all (G1T088-02), so the macOS sandbox is not part of this design.

Read-only code: on the VPS the tree is root-owned and go-w (`deploy/install.sh:45`), and the sandbox write list is empty (`write=()`, §3.6 step 4).

The result taints the run, because `self_*` is not in `UNTAINTED` (`engine.py:25-36`). The engine wraps it with `wrap_tool_result(..., mask_secrets(raw))` (`engine.py:192`).

Memory: each call runs in its own cgroup v2 leaf below the delegated unit cgroup (memory.max 256 MiB, swap 0, pids.max 16, oom.group), which charges memfd, shm and tmpfs pages that RLIMIT_AS (128 MiB, nproc 6) misses (G2T088-02). Without a working delegated cgroup every self call is refused with `sandbox_unavailable`. `core/config.py` `_check_memory` counts 2 calls x 256 MiB in the unit `MemoryMax` budget whether or not the switch is on. See Gate 2 Re-check 2 in `docs/security/2026-12-21-gate2-task088-self-change.md`.

Worker prompt: the payload gains `"self_target": true`. `core/jobs/kinds/code_task.py:60` uses `prompts.SYSTEM_PROMPT + "\n" + prompts.SELF_NOTE` when it is set. For `self_target` the SandboxSpec has `hosts=()`, so the worker has only the API forward and no registry egress (G1T088-03; `PY_HOSTS + NPM_HOSTS` is not given). `SYSTEM_PROMPT` itself is unchanged; `tests/code/test_code_prompts.py:11-13` pins it. SELF_NOTE text:

"This repository is the bot itself. Low-risk changes are new or edited tools under tools/self/<name>/ with exactly manifest.toml, tool.py and cases.json; a change anywhere else waits for a Founder. Never change any file under .github/. A self tool reads one JSON line {"args": {...}} on stdin and prints one JSON line {"ok": true, "content": "..."} or {"ok": false, "error": "<token>"}; it has no network, no secrets and only the Python standard library. Never write test_*.py or conftest.py files."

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
| Open self PR | `/code cancel CT-HQ-n` closes the PR with token C and deletes the fork branch with token A (G1T088-15). Closing is terminal; a new task is the only way back | T-R4 |
| Self-change switch (`code.self_enabled`) | `/setting set code.self_enabled off`. The watcher strips the marker from every open self PR (G1T088-05c), so each PR gets `marker_missing` and founder plus undo | T-R8 |
| Emergency stop, three stops (D7 as amended by the owner) | (1) `allow_auto_merge` off on the repo; (2) disable the `self-classify` workflow; (3) suspend the App installation. The classifier reads `allow_auto_merge` before approving (§5.6), so every open PR waits. The Actions approval setting is not a stop, because it does not govern App approvals | P-SC10 |
| Event policy for `pull_request_target` on `self-classify.yml` (G1R2-04, §3.9) | Remove the policy entry for that file (Founder, repo Actions settings); re-add it to restore. It is not a fourth stop: with the policy removed no run fires, so the undo does not fire either, and a PR that is already approved with auto-merge on still merges. Use the three stops above to block those PRs | P-SC8 (a), P-SC10 |
| Classifier auto (label + App approval + auto-merge) | The next run with founder or pending removes `self:auto`, disables auto-merge and dismisses the App's APPROVED reviews | T-R5 (decide/undo plan) |
| Merged self tool | A whole-tool deletion PR (all three files removed) is auto tier; after deploy and restart the registration is gone | T-R6 (classifier) + T-R7 (discovery) |
| Tokens A and C | Owner revokes them on GitHub. Effect: `self_pr_auth` / `push_failed`, plus the HQ message S15 | P-SC3 |
| Admin bypass (G1T088-14) | Remove the bypass actor from the ruleset (Founder). Admins then have no bypass and the PR gate applies to them too | P-SC3 ruleset read-back |
| `Labworkspace309` role (G1T088-04) | Restore the previous role (Founder, repo collaborator settings). Before any reduction, `code.self_enabled` must be off | P-SC3 |
| CODEOWNERS and `require_code_owner_review` (G1T088-04, R.3) | Revert `.github/CODEOWNERS` or the ruleset setting through a Founder PR. This returns to the pre-gate state, where a `Labworkspace309` approval counts on every PR, so `code.self_enabled` must be off first | P-SC3b (1) |
| Published content (G1T088-08) | None. A PR ref cannot be deleted, so a leaked secret needs rotation | n/a (accepted residual, §6) |
| Taint | None, by design (D5) | n/a |

### 3.9 Owner prerequisites (added to the design list)
- Token C is created by the `Labworkspace309` account, so the PR author is the bot (D3 row 1).
- Environment `self-merge`: deployment branches master only; holds secrets `SELF_APP_CLIENT_ID` and `SELF_APP_PRIVATE_KEY`; used by job `act` of the classifier only (§5.6).
- Labels `self:auto` and `self:founder` exist.
- Owner checklist (G1T088-10, before the switch goes on):
  - every token is a fine-grained `github_pat_` token; the classic PAT gives 401 on both the dev Mac and the VPS (the VPS token was never checked)
  - list and remove `Labworkspace309` SSH keys, other PATs, OAuth or App authorisations, and `gh` CLI logins on every host
- Account and CODEOWNERS (G1T088-04, owner decision 2026-12-20: option (ii); `Labworkspace309` keeps write, option (iv) declined): `Labworkspace309` stays at write, not admin. The control is platform-enforced: `.github/CODEOWNERS` (§5.6b) is owned by both Founders, and the ruleset `master-protection` sets `require_code_owner_review: true`. Residual of write, not detected: an approval by the account counts only on a PR whose changed files are all ownerless zone files (`tools/self/*/{manifest.toml,tool.py,cases.json}`); the account can still merge PRs whose rules pass, enable auto-merge, and push non-master branches (R.2 W1-W4). Gate 2 must verify P-SC3b.
- Ruleset (G1T088-13): the required check `test` is pinned to the GitHub Actions integration. The fork has Actions disabled, no collaborators and no deploy keys.
- Admin bypass (G1T088-14, Q1=b): the bypass actor uses `bypass_mode: pull_request`, so admins cannot push to master, force-push or delete it. Apply it only after P-SC3 shows `Labworkspace309` is no longer an effective admin.
- Order: P-SC3 must show `Labworkspace309` is write (not admin, not maintain) before the bypass is added (design, Constraints).
- Event policy (G1R2-04, owner prerequisite before the switch): the repo is public, and GitHub blocks `pull_request_target` by default in public repos unless an Actions event policy allows it (changelog 2026-11-02 and 2026-09-17; read by a fetch summariser, so treated as a probe). The policy allows `pull_request_target` only for the file `.github/workflows/self-classify.yml` (workflow-file targeting). No actor allowlist: it would drop a Founder's `edited` run and its undo. Without the policy the classifier never runs (S10 at 30 min). The workflow `branches: [master]` and the `self-merge` environment branch rule both need `master` to be the default branch (`pull_request_target` evaluates environment rules against the default branch, changelog 2025-11-07). Read-back: P-SC8 (a).
- App scope (G1R2-06): the App is not a ruleset bypass actor and is installed on `Assistant` only. Read-back: P-SC3.

Edge cases:

| Case | Behaviour |
|---|---|
| PR closed by a human | Watcher (b) sets the row closed with `pr_closed` and posts S9. A follow-up then gives `task_closed` |
| Fork branch deleted | Follow-up `fetch_branch` returns None, so the row is closed (`service.py:262-269`, existing). If the PR is still open, the watcher sees it closed by GitHub and does (b) |
| Classifier failure or silence | Workflow red, no verdict, S10 at 30 min. Auto-merge cannot happen without the App approval |
| CI fails on the PR | No merge. Auto tier gives S11 at 2 h. A Founder can ask for a follow-up |
| Deploy rollback or pause | The running sha never contains M, so `not_live` at 2 h with S8. The deployer status file (OQ-1) adds the fixed reason to S8 once the held-path change is deployed |
| Token expiry | Every token C response's `github-authentication-token-expiration` header is parsed. At ≤ 14 days: WARNING `code.self_token_expiring` and S14 to HQ once per day (dedupe by audit `escalate/token`, `new_value` = date). On expiry: 401 gives `self_pr_auth` plus S15. Token A expiry shows as `push_failed` |
| Stale approval after push | The ruleset dismisses it (D2). The classifier on `synchronize` sees a stale marker, gives `pending`, disables auto-merge. After the host PATCHes the body, the `edited` run re-approves with `commit_id` equal to the new head |
| Tool name collision | Dir names are unique on disk. A `self_<name>` already registered is skipped with `name_taken`. The `self_` prefix keeps them apart from built-in and MCP names |
| Concurrent classifier runs | `concurrency` with cancel-in-progress; the latest event wins and re-derives the state from scratch |
| PR already mergeable when auto-merge is enabled | GraphQL "clean status" or "unstable status" error (unstable: a non-required check, such as the `act` job itself, is pending; texts recorded by P-SC10): fall back to `PUT /pulls/{n}/merge {"sha":H,"merge_method":"squash"}` with the App token |
| Host restart during ship | Existing `recover` (`service.py:507-515`) re-runs `_ship`. The find-before-create step stops duplicate PRs |
| `Labworkspace309` approves a PR (G1T088-04 residual) | Counts only if every changed file is an ownerless zone file (§5.6b). Any other PR needs a Founder code-owner approval. Not detected (G1R-02); P-SC3b (3) documents the zone-only case |
| Foreign PR on the bot's branch name (G1T088-06) | `self_pr_foreign`, nothing PATCHed; the task fails and the owner is told in the thread |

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
        CL->>UP: label self:auto
        CL->>UP: App approve commit_id H
        CL->>UP: App enable auto-merge expectedHeadOid H
        CL->>UP: upsert verdict comment last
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
- Gate 1 (2026-12-20): no condition needs a new column or CHECK. G1T088-01 uses the existing `tainted`, and G1T088-15 uses the existing `status` and `merge_sha`. The SQL above is unchanged.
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

Token shape (G1T088-10): each of `SELF_FORK_TOKEN`, `SELF_PR_TOKEN`, and `MCP_GITHUB_TOKEN` (when `code.self_enabled` is on) must start with `github_pat_`; otherwise `not_configured` (§3.1 step 4). The App slug for the classifier and watcher is the new config value `SELF_APP_SLUG` (name to be confirmed at build), and the numeric App bot id is `SELF_APP_BOT_ID` (G1R check 2a; not secret, not in SECRETS). Its value is the `id` from `GET /users/<slug>%5Bbot%5D` (not the App id, client id or installation id). It is parsed as a positive int at load. When unset or invalid and `code.self_enabled` is on, the result is `not_configured` (§3.1 step 4). Never fall back to login-only (G1R2-09). Setup §12 and plan O-2 state the source. The App key `SELF_APP_PRIVATE_KEY` and client id `SELF_APP_CLIENT_ID` are GitHub environment secrets (§3.9).

Masking and scrubbing:
- `config.SECRETS` (`core/config.py:17`) gains both names. `core_secret_names()` (`core/artifacts/checks.py:40-43`) then feeds `reuse_set` (artifact secret-reuse refusal). The ship scan uses `service._secret_values` (`config.SECRETS`, `MCP_*`, `DISCORD_BOT_TOKEN*`, 8+ chars), so both names are scanned there too.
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
| delete branch | DELETE /repos/Labworkspace309/Assistant/git/refs/heads/{branch}, **token A** (fork, not the upstream base), `branch` fullmatches `BRANCH_RE` (`git.py:35`) | 204 | cancel, watcher (b) (G1T088-15). REST because `push_argv` refuses delete refspecs |

Author check (G1T088-06): find, create, update, close, read and the watcher require `user.login == "Labworkspace309"` on the PR. Otherwise the result is `self_pr_foreign`, and nothing is PATCHed or closed.

Error mapping, written to `row.error`; every token matches `_TOKEN` `[a-z_]{1,40}` (`service.py:206-207`):

| Response | Token |
|---|---|
| author is not `Labworkspace309` | self_pr_foreign |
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
- Host side: worker and goal text in the body has `employee-self` replaced with `employee_self` (case-insensitive), and `<!--` and `-->` neutralised as in §3.3 step 3 (G1T088-16), before the marker is appended.
- The watcher's stop-switch PATCH (§3.5) removes every line containing `employee-self`, so no marker remains.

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
permissions: {}
concurrency:
  group: self-classify-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  decide:
    if: github.event.pull_request.head.repo.full_name == 'Labworkspace309/Assistant' || github.event.pull_request.user.login == 'Labworkspace309'
    permissions:
      contents: read
      pull-requests: read
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    outputs:
      verdict: ${{ steps.decide.outputs.verdict }}
      head: ${{ steps.decide.outputs.head }}
      reasons: ${{ steps.decide.outputs.reasons }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
          sparse-checkout: .github/scripts
      - id: decide
        env:
          GH_TOKEN: ${{ github.token }}
          PR_NUMBER: ${{ github.event.pull_request.number }}
          REPO: ${{ github.repository }}
        run: python3 -I .github/scripts/self_classify.py decide
  act:
    needs: decide
    if: ${{ !cancelled() && needs.decide.result != 'skipped' }}
    permissions:
      contents: read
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
      - name: act
        env:
          APP_TOKEN: ${{ steps.app.outputs.token }}
          APP_SLUG: ${{ steps.app.outputs.app-slug }}
          DECIDE_RESULT: ${{ needs.decide.result }}  # G1R2-01: GitHub-controlled enum
          VERDICT: ${{ needs.decide.outputs.verdict }}
          HEAD: ${{ needs.decide.outputs.head }}
          REASONS: ${{ needs.decide.outputs.reasons }}
          PR_NUMBER: ${{ github.event.pull_request.number }}
          REPO: ${{ github.repository }}
        run: python3 -I .github/scripts/self_classify.py act
```

Workflow rules:
- Two jobs (G1R-04). Job `decide` has no environment, `GITHUB_TOKEN` read only, and a checkout of base. It writes exactly three outputs, each checked against its regex before it is written: `verdict` `^(auto|founder|pending)$`, `head` `^[0-9a-f]{40}$`, `reasons` `^[a-z_]+(,[a-z_]+)*$` (or `none`). Job `act` has `needs: decide` and `environment: self-merge`, so the App key is exposed only to `act`, and only after `decide` has finished. It has its own fresh sparse base checkout (no shared workspace with `decide`), re-checks the three values against the same regexes, and only then acts on them. Both jobs check with `fullmatch`, never `re.match` (G1R2-07a; `$` accepts a trailing `\n`). If `needs.decide.result != 'success'`, or any of the three values fails its re-check (an empty, `auto\n` or `AUTO` value included), `act` runs the undo only and exits 1 (G1R2-01). Its `if:` runs `act` whenever `decide` did not skip, so a failed `decide` still reaches the undo.
- Undo only (G1R2-01, G1R2-02): disable auto-merge, dismiss each APPROVED review by `{APP_SLUG}[bot]`, no label, no approval, no comment, then exit 1. The undo pages through every review (`per_page=100` until empty) and every auto-merge state read (G1R2-07b).
- Attempt (G1R2-02): `act` reads the default runner variable `GITHUB_RUN_ATTEMPT`. When it is not `1`, `act` runs the undo only. There is no fourth output, so "exactly three outputs" still holds. Recovery is a fresh PR event (for example the host body PATCH), never a re-run.
- Permissions (G1R2-06): the workflow sets `permissions: {}`. Job `decide` has `contents: read, pull-requests: read`; job `act` has `contents: read`. The app-token step sets no `owner:` or `repositories:` input, so the token is scoped to the current repo. The App is not a ruleset bypass actor (§3.9).
- The checkout has no `ref:`, so `pull_request_target` checks out the base (master). PR code is never checked out or run, in either job.
- No title, body or ref is interpolated into `run:`. Outputs are passed through `env:` only.
- `act` reads only ids, logins and states from the API. The script never prints PR-derived strings (titles, bodies, file names, branch names) in either job; it prints tokens and counts only. A file name with `\n::stop-commands::x` changes no output (test in §7). This is a limit on what is printed, not a claim that `act` never parses API data.
- `skip-token-revoke` is not set (default: the App token is revoked after the job).
- The checkout pin is the same sha as `ci.yml`.
- The v3.4.0 sha and the `client-id` input (added in v3.1.0) were read from the release page by a fetch summariser, so Gate 2 re-verifies both. Action shas are re-verified at Gate 2.
- Both jobs are skipped for human PRs (`decide` `if:`; `act` follows through `needs`), because human PRs use the admin bypass (Q1=b).
- Labels, comments, approvals, dismissals and auto-merge are done in `act` by the App token, not by `GITHUB_TOKEN`. P-SC8 is amended to match.

Labels: `self:auto` and `self:founder`.

Comment, upserted by the App token (one per PR, found by first line and author `{APP_SLUG}[bot]`), body exactly:
```text
<!-- self-classify v1 -->
verdict=<auto|founder|pending> head=<40hex> reasons=<comma list of [a-z_]+ tokens|none>
```
The bot accepts the second line with `^verdict=(auto|founder|pending) head=([0-9a-f]{40}) reasons=([a-z_]+(,[a-z_]+)*|none)$`.

Auto-merge pre-check in `act` only (G1T088-05a, G1T088-05d; G1R2-03, closes G1R-07). `decide` does not call `GET /repos`. It passes `True` as `auto_merge_allowed` to the pure `decide()`, so the §5.7 rules and their tests stay as built. On an `auto` verdict, `act` reads `GET /repos/{repo}` with the App token after step 1 and before step 2. If `allow_auto_merge` is not exactly `true` (a missing key counts as off), `act` switches to `pending`, adds `auto_merge_off` to the reasons in the comment, and runs the undo. Probe P-SC10 asserts the field is present in the App token's response.

Actions per verdict (all in `act`):
- auto, in order:
  1. Re-GET the PR. Abort as pending if `head.sha != H`.
  2. Label `self:auto` and remove `self:founder`.
  3. App `POST /pulls/{n}/reviews {"commit_id":H,"event":"APPROVE","body":"self-classify: auto tier"}`. Skip it if a non-dismissed APPROVED review by `{APP_SLUG}[bot]` already has commit_id H.
  4. App GraphQL `mutation($id:ID!,$oid:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:SQUASH,expectedHeadOid:$oid}){clientMutationId}}` with the PR `node_id` and H. On the "clean status" or "unstable status" error only (pinned strings `CLEAN_STATUS` and `UNSTABLE_STATUS`; real texts `Pull request Pull request is in clean status` and `... is in unstable status`, P-SC10), App `PUT /pulls/{n}/merge {"sha":H,"merge_method":"squash"}`. Any other error means the undo and exit 1 (G1R2-03).
  5. Upsert the comment last. The watcher trusts an `auto` comment only when the approval from step 3 exists (G1T088-17e), so the comment must come after it.
- founder: label `self:founder` and remove `self:auto`, then App `disablePullRequestAutoMerge` (only if `auto_merge` is non-null), then dismiss each APPROVED review by `{APP_SLUG}[bot]` with `PUT /pulls/{n}/reviews/{id}/dismissals {"message":"self-classify: not auto","event":"DISMISS"}`, then upsert the comment.
- pending: the same as founder, but no `self:founder` label. This is the path for `marker_stale` and `auto_merge_off` (G1T088-05a).
- Any API failure: best-effort undo (disable auto-merge and dismiss App approvals; see Undo only in the workflow rules), then exit 1. Fail-closed: any error leaves no approval or auto-merge.

Stop (G1T088-05b, D7 as amended): with `allow_auto_merge` off, auto step 4 is not reached, so every PR waits. The owner stops are listed in §3.8.

### 5.6b Required code-owner review (`.github/CODEOWNERS`, held path, Gate 1 control for G1T088-04)
Owner decision 2026-12-20: option (ii). The platform enforces it at merge; no workflow runs PR-triggered code (the review-guard workflow of the earlier draft is withdrawn, G1R-01). `.github/CODEOWNERS` is read from the base branch and is committed to master through a Founder PR, with exactly these lines (later lines win; an ownerless line leaves the path unowned):
```text
* @Pakawat-Tan @bhubadinn
/tools/self/*/manifest.toml
/tools/self/*/tool.py
/tools/self/*/cases.json
```
Ruleset `master-protection` (owner configuration): `require_code_owner_review: true`; required approvals stay at 1.

Rules:
- The zone files of a self tool have no owner, so an approval by `Labworkspace309` or by the classifier App counts on them. Every other path needs a Founder approval. A PR that edits `.github/CODEOWNERS` needs a Founder approval.
- Residual (R.2 option (ii), not detected): a PR whose every changed file is an ownerless zone file is mergeable with a `Labworkspace309` approval. Such a PR, from any author, still needs the required check `test`, the classifier rules and a write holder to merge.
- Rename (P-SC3b 5): a rename from `core/a.py` to `tools/self/x/tool.py` with a `Labworkspace309` approval must stay blocked. If ownership followed only the new path, a rename of a `tests/` file into the zone would delete that test on an approval that counts, and CI would still pass.
- Test `tests/test_self_workflows.py::test_codeowners_exact` (global rule 5) asserts: the file has exactly the four lines above; each zone pattern matches the fixture paths `tools/self/echo/{manifest.toml,tool.py,cases.json}`; `tools/self/README.md` and `tools/self/x/conftest.py` stay owned.
- Probes: P-SC3b (CODEOWNERS and ruleset behaviour on GitHub) and P-SC3c (token C cannot merge or enable auto-merge).

### 5.7 Tier algorithm
Pure `decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed) -> (verdict, reasons)` in `.github/scripts/self_classify.py`; stdlib only, python3 ≥ 3.11 for `tomllib`, else exit 1. The `decide` job runs the fetches below and calls it; the `act` job is the only one with the App token.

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
- `files_mismatch`: `len(files) != changed_files` (G1T088-17a)
- `auto_merge_off`: `allow_auto_merge` is not exactly `true`, or missing (G1T088-05a, 05d). Verdict pending, not founder (§5.6)
- `outside_zone`: any filename or previous_filename that does not fullmatch `^tools/self/([a-z][a-z0-9]{1,15})/(manifest\.toml|tool\.py|cases\.json)$`
- `multi_tool`: more than one distinct `<name>`
- `rename`: any status `renamed` or `copied`
- `partial_delete`: some `removed` but the `<name>` tree still exists at H
- `mixed_delete`: `removed` together with added or modified in the same tool
- `missing_file` / `extra_file`: the `<name>` tree at H does not have exactly the three entries
- `mode`: any entry with mode != `100644` or type != `blob` (this covers symlink 120000, exec 100755 and submodule 160000)
- `tree_mode`: the `tools` and `self` tree entries at H are not mode `040000` and type `tree` (G1T088-17b)
- `too_large`: any entry size > 65536
- `manifest_keys`: keys not a subset of {name, description, language, class, timeout_s, hosts, secrets, allow, input_schema}
- `manifest_name`: name is not a str, does not match `NAME_RE`, or differs from `<name>`
- `manifest_desc`: description is not a str of 1..300
- `manifest_language`: language != "python"
- `manifest_class`: class != "read"
- `manifest_timeout`: timeout_s present and not an int (bool excluded) in 1..30
- `manifest_grants`: hosts, secrets or allow present and not []
- `manifest_schema`: input_schema is not a table with `type == "object"` and `additionalProperties == false`
- `manifest_schema_size`: the `input_schema` JSON is more than 2048 bytes (G1T088-12)
- `manifest_parse`: TOML error
- `cases_invalid`: not valid JSON, or `cases` is not a list of 1..20 objects

Whole-tool deletion: all three files `removed` and no `<name>` tree at H. The manifest rules are skipped, so it is auto (reverse op §3.8).

Verdict: any reason other than `marker_stale` and `auto_merge_off` gives founder. Else `marker_stale` or `auto_merge_off` gives pending. Else auto.

Regexes in this script (path, name, and the zone regex) are written without `re.IGNORECASE`. Tests use `ſ` (U+017F) and `K` (U+212A) (G1T088-17c).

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
3. With no sandbox: fail if `os.environ.get("CI") == "true"` and at least one tool exists; skip locally. On darwin self tools are not registered (G1T088-02), so the sandbox run is skipped there; check 1 (zone guard) still runs on every platform.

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
| S3 | HQ embed. Title `Self-change needs review / งานแก้โค้ดตัวเองรอรีวิว`. Fields: Task `{code}`, PR `{url}`, Reasons `{reasons}`, Taint `clean / tainted`, Changed paths (up to 15 lines, ≤ 900 chars, then `+{k} more`). Each path is shown in a code span with the backticks removed, Cc and Cf characters removed, and markdown escaped (G1T088-16). Footer `Approve on GitHub; the bot cannot approve. / อนุมัติบน GitHub เท่านั้น บอทอนุมัติเองไม่ได้` |
| S16 | Request reply for a self task, added to the normal reply: `Note: the goal and the code of this task become public on GitHub (Lab-Work-Space/Assistant). Do not put private data in the request. / หมายเหตุ: goal และโค้ดของงานนี้จะเป็นสาธารณะบน GitHub ห้ามใส่ข้อมูลส่วนตัวในคำสั่ง` (G1T088-08) |
| S17 | Scan hit on a self push (`secret_found`): `{code}: the self-change push was refused: a secret-like value was found in the change. If it is a real secret, rotate it now. / งานแก้โค้ดตัวเองถูกปฏิเสธ พบค่าที่เหมือนความลับในการเปลี่ยนแปลง ถ้าเป็นความลับจริงให้เปลี่ยนค่าทันที` (G1T088-08) |
| S18 | HQ alert: a row in `closed` or `cancelled` whose PR shows merged without a recorded merge: `{code}: PR #{n} shows merged, but the task was closed or cancelled. Check GitHub and the fork branch. / PR #{n} แสดงว่า merge แล้ว แต่งานถูกปิดหรือยกเลิก ตรวจ GitHub และ fork branch` (G1T088-15) |

S1 also goes to HQ, with the self tool name and the `description` read from the manifest blob at H (the §5.7 fetch, which is data, not text to run) after `prompts.clean` (G1T088-12). Each new `self_<name>` tool is then visible to the Founder, because its description enters every Praw run's tool list.
| S4 | `{code}: PR #{n} merged ({sha7}). Waiting for auto-deploy. / PR #{n} merge แล้ว รอ auto-deploy` |
| S5 | `{code}: PR #{n} merged ({sha7}). It touches held paths; a human must deploy it. / PR #{n} merge แล้ว แต่แตะไฟล์ที่ต้อง deploy เอง ต้องให้คน deploy` |
| S5b | `{code}: PR #{n} merged ({sha7}). This host does not auto-deploy; deploy it by hand. / PR #{n} merge แล้ว เครื่องนี้ไม่ auto-deploy ต้อง deploy เอง` |
| S6 | `{code}: deployed and live ({sha7}). / deploy แล้ว ใช้งานได้ ({sha7})` |
| S7 | `{code}: CI failed on master for {sha7}; not deployed. / CI บน master ไม่ผ่านสำหรับ {sha7} ยังไม่ได้ deploy` |
| S8 | `{code}: {sha7} is not live 2 hours after merge (deploy failed, rolled back or paused). Reason: {reason}. Check the deploy log. / ผ่านไป 2 ชั่วโมงหลัง merge ยังไม่ขึ้นระบบ (deploy ล้มเหลว ถูก rollback หรือหยุดไว้) สาเหตุ: {reason} ตรวจ deploy log`. `{reason}` is the fixed token from the OQ-1 status file, or `unknown` when the file is absent or does not match `sha` (OQ-1) |
| S9 | `{code}: PR #{n} was closed without merge; the task is closed. / PR #{n} ถูกปิดโดยไม่ merge งานปิดแล้ว` |
| S10 | `{code}: no tier verdict for PR #{n} after 30 minutes; check the self-classify workflow. / ผ่านไป 30 นาทียังไม่มีผลจัดระดับ PR #{n} ตรวจ workflow self-classify` |
| S11 | `{code}: auto-tier PR #{n} is not merged after 2 hours (CI or merge is blocked). / PR #{n} ระดับ auto ยังไม่ merge หลัง 2 ชั่วโมง (CI หรือการ merge ติดอยู่)` |
| S12 | `{code}: the bot's fork is behind master and cannot sync by itself. Click "Sync fork" on github.com/Labworkspace309/Assistant, then ask again. / fork ของบอทตามหลัง master และ sync เองไม่ได้ ให้กด "Sync fork" แล้วสั่งใหม่` |
| S13 | `/code cancel` result `ok_pr_open`: `Cancelled, but the pull request is still open; close it on GitHub. / ยกเลิกแล้ว แต่ PR ยังเปิดอยู่ ให้ปิดบน GitHub` |
| S14 | `Self-change token {name} expires in {d} days; renew it. / token {name} จะหมดอายุใน {d} วัน ให้ต่ออายุ` |
| S15 | `{code}: GitHub refused the self-change token ({token}); check SELF_PR_TOKEN. / GitHub ปฏิเสธ token ของงานแก้โค้ดตัวเอง ({token}) ตรวจ SELF_PR_TOKEN` |
| S19 | Fast-merge HQ notice (§3.5a) when tier is NULL: the S1 HQ copy with `merged without classifier verdict / merge แล้วโดยไม่มีผลจัดระดับจากบอท` in place of `auto tier` (G1R2-08; Thai drafted, Gate 2 reviews it) |
| S20 | Fast-merge description placeholder (§3.5a) when the manifest read or parse fails: `(manifest unreadable) / (อ่าน manifest ไม่ได้)` in place of the description (G1R2-08; Thai drafted, Gate 2 reviews it) |

`/code show` (`_detail`, `code_commands.py:24-26`, and `show_row`, `service.py:441-444`) adds the lines `Target`, `Tier`, `Deploy`, `Taint`.

### 5.11 Error codes
| Token | Where | Meaning |
|---|---|---|
| not_allowed | request | not Praw for self (audited) |
| code_disabled / self_disabled | request, ship | switch off |
| not_configured | request | token A or C missing, short, duplicate or not `github_pat_`; MCP token not `github_pat_` while self is on; no commit email; git not ok; self target on darwin (G1T088-02, -10) |
| invalid_args | request | schema or combination |
| not_founder | request | not a human_message trigger, or is_owner False (audited) |
| tainted_run | request | ctx.tainted; no row, no publish (§3.1 6a, audited) |
| self_pr_foreign | ship, watcher | PR author is not `Labworkspace309`; nothing PATCHed (§5.4) |
| ci_change_refused | ship | a changed path is under `.github/` for a self row (§3.3 step 2) |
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

## 6 Security & privacy notes (Gate 1 CONDITIONAL_APPROVE; conditions in §6.1)
- Tokens: §5.3. Gate 1 checks:
  - A and C are absent from job `env_pick`, gateway env and self-tool env
  - `add_exact` is called and `SECRETS` includes both names
  - no log field carries a token
  - the credential file is per call (`git.py:89-101`)
- Model reach: token B excludes Assistant (D1). The model can only pass `target:"self"` and a goal. Every GitHub write on Assistant uses host-built requests, with the host-written marker as the last line and worker text neutralised (§5.5).
- Founder gate: `human_message` trigger plus `is_owner` with a fresh role check (`approvals/service.py:25-36`); brainstorm and scheduled runs are refused. A tainted run is refused too (`tainted_run`, G1T088-01, owner accepted).
- Platform: self tasks and self tools run on Linux only (G1T088-02, owner accepted). On macOS the procargs read of same-uid env (R-0) is open, so the feature returns `not_configured` / `sandbox_unavailable`.
- Accepted risk (owner decision 2026-12-20, option (ii)): `Labworkspace309` keeps write. Control: CODEOWNERS and `require_code_owner_review` (§5.6b, P-SC3b). Residuals of write, not detected: an approval counts on zone-only PRs (W1, limited); the account can still merge PRs whose rules pass and enable auto-merge (W2); it can edit, close or reopen any PR, including PATCH of foreign bodies (W3); it can push non-master branches (W4). Gate 2 must verify P-SC3b and P-SC3c.
- Classifier: `pull_request_target` from base only, `persist-credentials: false`, sparse checkout of `.github/scripts`, no PR expressions in `run:`, minimal `permissions`, App key in a master-only environment, approve and auto-merge bound to sha H (`commit_id`, `expectedHeadOid`, merge `sha`).
- Classifier is fail-closed: any error leaves no approval or auto-merge.
- Ruleset backstops: stale-dismiss and last-push approval.
- Self tools:
  - no network, no secrets, `-I -S -B`, fixed env
  - HOME and TMPDIR are 64 MiB tmpfs mounts; RLIMIT_AS 128 MiB and nproc 6, plus a per-call cgroup leaf of 256 MiB (G2T088-02); cpu, fsize and nofile caps; no host write path (G1T088-07)
  - Semaphore(2)
  - results tainted and wrapped
  - descriptions prefixed `[self-written tool]` and limited to 300 characters with no Cf/Cc (`manifest.py:32-35`); `input_schema` at most 2048 bytes in auto tier (G1T088-12)
  - remaining risk: bot-written description text enters the tool list after an auto merge. It is bounded by its length, by human review being possible at any time, and by `tools.self.enabled`
- CI runs bot tool code inside the sandbox in the PR's `pull_request` CI run, which has a read-only token and no secrets. Local `pytest` runs it only through the sandbox, never by import (§5.9).
- Public repo (G1T088-08): the PR title, body, commit messages and branch are scanned against the reuse_set forms; email, phone and 13-digit national IDs and home paths are masked; commits use `TZ=UTC`; the Founder is told in S16 that goal and code become public. A scan hit refuses the push (S17). PR refs (`refs/pull/N/head`) cannot be deleted, so a pushed PR is treated as published.
- Workers: the self-target worker has no registry egress (`hosts=()`, G1T088-03) and may not touch `.github/` (G1T088-11).
- Fields to mask in logs: token values, Authorization headers and response bodies are never logged. Discord IDs follow the existing code-task logging.

### 6.1 Gate 1 conditions (CONDITIONAL_APPROVE, 2026-12-20)
Source: `docs/security/2026-12-20-gate1-task088-self-change.md` §3. Each condition is numbered as in that report. "Owner" gives the owner decision of 2026-12-20 where there is one. Every condition has a test (unit or probe). The build is test-first, and feature switches stay off until every owner item is signed and every probe in §6.2 passes.

- **G1T088-01 (High, owner: accepted, narrows D5).** A tainted run cannot start or continue a self task. `code_task` with `target:"self"` returns `tainted_run` when `ctx.tainted`, creates no row, publishes nothing, and is audited (§3.1 step 6a). `code_tasks.tainted` and the marker remain a second layer. Test: `tests/code/test_self_request.py::test_tainted_run_refused` (new task and follow-up).
- **G1T088-02 (High, owner: accepted).** Self tools and the self-target worker run on Linux only. On darwin, discovery registers nothing, the handler returns `sandbox_unavailable`, and `target:"self"` gives `not_configured`. Test: `tests/code/test_self_request.py::test_darwin_not_configured`, `tests/selftools/test_discovery.py::test_darwin_registers_nothing`. Probe: P-SC5 canary on Linux. No signed-acceptance exception setting is built: the Gate 1 report's route to override this on macOS is not implemented, so macOS stays refused.
- **G1T088-03 (High).** For `self_target` the SandboxSpec has `hosts=()` and SELF_NOTE says "no network" (§3.6). Test: `tests/code/test_code_task_spec.py::test_self_spec_has_no_hosts`.
- **G1T088-04 (High, owner decision 2026-12-20: option (ii) CODEOWNERS; `Labworkspace309` keeps write; option (iv) read role declined).** The account keeps write. Control, enforced by the platform at merge: `.github/CODEOWNERS` owned by both Founders with ownerless zone-file lines, and ruleset `require_code_owner_review: true` (§5.6b). Residual (not detected, G1R-02): an approval by the account counts on zone-only PRs; a foreign PR body PATCH by token C is not refused by this control. Gate 2 verifies the control. Tests: P-SC3 (write), P-SC3b (six steps), P-SC3c, `tests/test_self_workflows.py::test_codeowners_exact`.
- **G1T088-05 (High, owner: D7 text replaced).** Emergency stops stop merges. (a) The classifier reads `allow_auto_merge` before approving; not `true` or missing gives `pending` with `auto_merge_off`, then the undo (§5.6, §5.7). Test: `tests/test_self_classify.py::test_auto_merge_off_is_pending`. (b) Three stops: `allow_auto_merge` off, disable the self-classify workflow, suspend the App (§3.8, setup §12). The Actions approval item is removed. Test: docs check at Gate 2 (setup §12 text). (c) When `code.self_enabled` is off, the watcher strips the marker from each open self PR (§3.5). Test: `tests/code/test_self_watcher.py::test_switch_off_strips_marker`. (d) Missing `allow_auto_merge` means off. Test: `tests/test_self_classify.py::test_auto_merge_missing_is_off`. Probe: P-SC10. Re-check 2 (G1R2-01..04, -07): `act` runs the undo only when `decide` did not succeed or a value fails `fullmatch` (G1R2-01, G1R2-07a), and when `GITHUB_RUN_ATTEMPT` is not `1` (G1R2-02); `allow_auto_merge` is read in `act` with the App token, and `PUT /merge` is only for the clean-status error (G1R2-03); the event policy is an owner prerequisite (§3.9, G1R2-04). Tests: `tests/test_self_classify.py::test_act_invalid_input_undo_only`, `::test_act_rerun_attempt_mismatch_undo_only`, `::test_act_auto_merge_off_at_act_time`, `::test_act_auto_merge_missing_is_off`, `::test_put_merge_only_on_clean_status`, `::test_undo_paginates_reviews` (G1R2-07b). Probes: P-SC8 (a)-(c) and the attempt re-run, P-SC10.
- **G1T088-06 (Medium).** Find, create, update, close, read and the watcher require `user.login == "Labworkspace309"`; otherwise `self_pr_foreign`, nothing PATCHed (§5.4). Test: `tests/code/test_selfpr.py::test_foreign_pr_refused`.
- **G1T088-07 (Medium).** Self-tool memory and disk bounded: HOME and TMPDIR are 64 MiB bwrap tmpfs; no host write path; RLIMIT_AS 128 MiB and nproc 6; per-call cgroup leaf memory.max 256 MiB (§3.6, G2T088-02, `tests/sandbox/test_cgroup.py`). Test: `tests/selftools/test_runner.py::test_tmpfs_and_rlimit_in_spec`. Probe: P-SC5 stress.
- **G1T088-08 (Medium).** Internal data kept out of the public repo for self rows: scan of commit messages, branch, PR title and body; masking of email, phone, 13-digit IDs and home paths; `TZ=UTC`; S16 in the request reply; S17 and refusal on a scan hit (§3.3 steps 3 and 4). Test: `tests/code/test_self_publish.py::test_scan_and_masking_planted_markers`, `::test_commit_tz_utc`, `::test_s16_reply`.
- **G1T088-09 (Medium).** The App token is not present in job `decide`, which handles PR file names and bodies. Job `decide` has no environment and runs with `GITHUB_TOKEN` read only; it writes only the validated `verdict`, `head` and `reasons`. Job `act` (environment `self-merge`, `needs: decide`, fresh sparse base checkout) mints the App token and re-checks the values; it reads only ids, logins and states from the API; no PR-derived string is printed in either job; `skip-token-revoke` is not set (§5.6). Gate 2 re-verifies the action shas. Test: `tests/test_self_classify.py::test_stop_commands_filename_changes_no_output`; `tests/test_self_workflows.py::test_classify_yaml_matches_5_6` (asserts permissions and job order). Re-check 2: the same test asserts the `act` `if:`, the per-job permissions and no `owner:` or `repositories:` input (G1R2-01, G1R2-06); `tests/test_self_classify.py::test_mode_exception_prints_no_api_text` and `::test_act_order_and_sha_binding` (G1R2-05). The App is not a bypass actor (P-SC3 read-back, G1R2-06).
- **G1T088-10 (Medium, owner checklist).** `SELF_FORK_TOKEN`, `SELF_PR_TOKEN` and `MCP_GITHUB_TOKEN` (when self is on) start with `github_pat_`, else `not_configured` (§3.1 step 4). Owner checklist before the switch: classic PAT gives 401 on both hosts; remove `Labworkspace309` SSH keys, other PATs, OAuth or App authorisations and `gh` logins on each host (§3.9). Test: `tests/code/test_self_request.py::test_github_pat_prefix`.
- **G1T088-11 (Medium).** For self rows, any changed path under `.github/` gives `ci_change_refused` before the push (§3.3 step 2). `pyproject.toml` and `conftest.py` stay founder tier. Test: `tests/code/test_self_ship.py::test_github_path_refused`.
- **G1T088-12 (Medium).** Tool-list text bounded: `input_schema` at most 2048 bytes in auto tier (`manifest_schema_size`, `schema_too_large`); S1 copies the tool name and description to HQ; the taint carry-over table (§3.4) with a test per store. Tests: `tests/test_self_classify.py::test_schema_over_2048_is_founder`, `tests/selftools/test_discovery.py::test_schema_too_large`, `tests/code/test_taint_carryover.py` (T-TC1..T-TC5).
- **G1T088-13 (Low, owner).** Required check `test` pinned to the GitHub Actions integration; fork has Actions disabled, no collaborators, no deploy keys (§3.9). Probe: P-SC11.
- **G1T088-14 (Low, owner, Q1=b detail).** Bypass actor uses `bypass_mode: pull_request`; applied only after P-SC3 shows `Labworkspace309` is not an effective admin (§3.9). Test: P-SC3 and the owner's ruleset read-back.
- **G1T088-15 (Low).** Cancel and watcher (b) delete the fork branch with token A (`DELETE .../git/refs/heads/{branch}`, §5.4). The watcher alerts HQ (S18) when a `closed` or `cancelled` row shows merged without `merge_sha` (§3.5). Tests: `tests/code/test_self_watcher.py::test_closed_deletes_branch`, `::test_reopen_alert`, `tests/discord/test_code_cancel_self.py::test_cancel_deletes_branch`. Probe: P-SC12.
- **G1T088-16 (Low).** S3 paths: Cc/Cf removed, markdown escaped, code spans; `<!--` and `-->` in worker text neutralised in the PR body (§3.3 step 3, §5.10). Test: `tests/code/test_self_publish.py::test_s3_paths_escaped`, `::test_comment_markers_neutralised`.
- **G1T088-17 (Low).** Classifier and discovery robustness: (a) `files_mismatch`; (b) `tools` and `self` trees mode `040000` type `tree` (`tree_mode`); (c) no `re.IGNORECASE`, tested with `ſ` and `K`; (d) discovery never raises (bad TOML, 16 KiB nesting); (e) watcher trusts an `auto` comment only with an App APPROVED review on `pushed_sha`, else founder plus S3 (§3.5). Tests: `tests/test_self_classify.py::test_files_mismatch`, `::test_tree_mode`, `::test_ignorecase_unicode`; `tests/selftools/test_discovery.py::test_never_raises`; `tests/code/test_self_watcher.py::test_auto_comment_needs_approval`. Re-check 2 (G1R2-08, -09): the fast-merge notice (§3.5a) is tested by `tests/code/test_self_watcher.py::test_fast_merge_notice_once`, `::test_fast_merge_manifest_unreadable_posts_placeholder`, `::test_fast_merge_without_app_approval_tier_null`, `::test_fast_merge_whole_delete_no_notice`; the bot id compare (§5.3, §3.5c) by `::test_bot_id_int_compare` and a config test that an unset or invalid `SELF_APP_BOT_ID` gives `not_configured`.

### 6.2 Probes (all to run before Gate 2)
- **P-SC1 (run first).** Token C (Pull requests RW, Contents R) opens a PR whose head is `Labworkspace309:<branch>`, with the final role of `Labworkspace309` (write). It needs only O-1, so run it as early as possible: community reports say fine-grained PATs may fail to open fork-to-upstream PRs. No fallback is pre-approved; the owner declined option (iv), so a failure stops the feature and goes to sa and security.
- **P-SC2 and P-SC4:** as written in the design. P-SC2 is re-run after P-SC3b, to show an App approval still satisfies the rule on a bot auto PR.
- **P-SC3 (amended for owner decision 2026-12-20 and G1T088-14).** `GET /repos/Lab-Work-Space/Assistant/collaborators/Labworkspace309/permission` returns `write` (not `admin`, not `maintain`); the org membership role is `member`; no team grants maintain or admin. Only then is the admin bypass applied. Read-back (G1T088-14): `GET` of the ruleset shows the bypass actor with `bypass_mode: pull_request`. G1R2-06: the ruleset bypass list has no App. The earlier expected value `read` is withdrawn by the owner decision.
- **P-SC3b (CODEOWNERS, G1T088-04, R.3).** Steps:
  1. `GET /repos/Lab-Work-Space/Assistant/codeowners/errors` returns `[]`.
  2. A fork PR from a test account touching `core/`, approved by `Labworkspace309`, stays BLOCKED. A Founder approval then unblocks it.
  3. The same PR touching only `tools/self/x/tool.py` is mergeable. This documents the residual.
  4. P-SC2 re-run: an App approval still satisfies the rule on a bot auto PR.
  5. A rename from `core/a.py` to `tools/self/x/tool.py` with a `Labworkspace309` approval stays BLOCKED.
  6. A PR that edits `.github/CODEOWNERS` needs a Founder approval.
  If 1, 2, 4, 5 or 6 fails, the control is not in place and `code.self_enabled` stays off.
- **P-SC3c (G1T088-04).** Token C gets 403 on `PUT /pulls/{n}/merge`, and `enablePullRequestAutoMerge` fails for token C. If either succeeds, the case returns to security.
- **P-SC5 (amended by G1T088-02 and -07).** A procargs canary on Linux (a planted env value is not read by the self tool; on darwin the probe asserts the refusal instead). Stress: allocate 3 GB, write 100 × 16 MB, fork-loop; the bot stays healthy and the data disk is unchanged.
- **P-SC10.** Each stop in §3.8 (`allow_auto_merge` off; self-classify workflow disabled; App suspended), applied with a clean auto PR waiting, leaves the PR unmerged. Includes the case where `allow_auto_merge` is missing from the `GET /repos` response. G1R-07 and G1R2-03: the probe also asserts that the field is present in the `GET /repos` response for the App token read in job `act`. G1R2-04: with the event policy removed (§3.9), a clean auto PR that is not yet approved gets no run and stays unmerged. G1R2-03: record the exact clean-status error text as the fixture for `test_put_merge_only_on_clean_status`.
- **P-SC11 (G1T088-13).** A `test` check run or status created in the fork for head H does not satisfy the upstream ruleset.
- **P-SC12 (G1T088-15).** After the fork branch delete, the closed PR cannot be reopened.
- **P-SC6, P-SC7, P-SC9 as listed below.** Each labelled assumed until run:
  - P-SC6: token A can read the public upstream (ls-remote and clone); a push of a depth-1 branch to an unsynced fork either works or fails cleanly; `merge-upstream` with token A succeeds when master changed no workflow and fails cleanly when it did.
  - P-SC7: from the VPS, the unauthenticated runs API works and token C `compare` works, within rate limits.
  - P-SC9: the CI sandbox (bwrap) is available, so the core test fails rather than skips there.
- **P-SC8 (amended).** The App can dismiss its own review and disable auto-merge; labels, comments and approvals are done with the App token in `act`, not `GITHUB_TOKEN`, so `GITHUB_TOKEN` need not have `pull-requests: write`; the `self-merge` environment's branch policy allows `pull_request_target`; fork-PR `ci.yml` runs without manual approval; `enablePullRequestAutoMerge` accepts `expectedHeadOid`. Re-check 2 additions:
  - (a) G1R2-04: the event-policy read-back shows only `.github/workflows/self-classify.yml`; (b) a bot PR gets a `self-classify` run; (c) a second test workflow on `pull_request_target` is blocked.
  - G1R2-01: force `decide` to exit 1 on a test PR that holds an App approval; the approval is dismissed.
  - G1R2-02: on a test PR, re-run `act` alone after the marker strip; no approval appears.

## 7 Tests

### Acceptance criteria
1. With both switches at seed `off`, self requests are refused `self_disabled` and no self tool is offered.
2. A non-Praw persona, a brainstorm or task trigger, or a non-Founder human gets `not_allowed` / `not_founder`, and each is audited.
3. A self task pushes only to `Labworkspace309/Assistant` with token A, and opens the PR with token C. The `push_argv` guards refuse every other combination.
4. The PR body's last line is the marker; the worker text cannot add a second one.
5. The classifier labels, approves and enables auto-merge (in that order, then the comment) only for D3 auto PRs, bound to the head sha. With `allow_auto_merge` off the verdict is pending. A later push resets the PR to pending or founder until it is re-judged.
6. The bot posts the tier, merge and deploy outcomes once each; a founder verdict creates exactly one HQ card per push.
7. A merged auto self tool is registered as `self_<name>` after deploy and runs sandboxed with no network.
8. The 3-open and 10-per-day limits hold.
9. Every reverse operation in §3.8 passes its test.
10. Repo-target code tasks are unchanged, and the full suite passes.
11. Migration 0016 equals §5.2 verbatim.
12. Each Gate 1 condition G1T088-01..17 (§6.1) has its named test passing.
13. A tainted run gets `tainted_run` and no row (§6.1 G1T088-01); on darwin, self requests give `not_configured` and no self tool is registered (G1T088-02).
14. Probes P-SC1..P-SC12 (§6.2), including P-SC3b and P-SC3c, pass before Gate 2. Feature switches stay off until the owner checklist (§3.9) is signed.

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
  - verdict parse that only trusts the App login `{APP_SLUG}[bot]` (the App that writes the comment)
  - stale head ignored
  - 30 min and 2 h escalations deduped
  - deploy outcomes
  - sweep skips self rows
- `tests/test_self_classify.py` (importlib of `.github/scripts/self_classify.py`): `decide()` for every reason, whole-tool delete is auto, marker cases, pending path, verdict precedence
- `tests/selftools/test_discovery.py`: every skip reason; registration name, override_only and description prefix
- `tests/selftools/test_runner.py`: protocol, timeout, caps, env contents, no host temp dir (HOME and TMPDIR are tmpfs), no network (backend-gated), taint after a call
- `tests/selftools/test_offer.py`: the three classes plus the T-R3a/b/c deny reverse, the switch off, a disabled persona
- `tests/test_self_tools.py`: the core test (§5.9)
- `tests/test_settings_self.py`: seeds, validate, T-R1/T-R2
- `tests/discord/test_code_cancel_self.py`: closes the PR; `ok_pr_open`; deletes the fork branch (G1T088-15)

Gate 1 additions (each is named in §6.1; written test-first):
- `tests/code/test_self_request.py` (extended): `test_tainted_run_refused`, `test_darwin_not_configured`, `test_github_pat_prefix`
- `tests/code/test_code_task_spec.py`: `test_self_spec_has_no_hosts` (G1T088-03)
- `tests/code/test_self_ship.py`: `test_github_path_refused` (G1T088-11)
- `tests/code/test_self_publish.py`: scan and masking with planted markers (`test_scan_and_masking_planted_markers`), `test_commit_tz_utc`, `test_s16_reply`, `test_s3_paths_escaped`, `test_comment_markers_neutralised` (G1T088-08, -16)
- `tests/code/test_taint_carryover.py`: T-TC1..T-TC5, one per store in §3.4 (G1T088-12)
- `tests/code/test_selfpr.py` (extended): `test_foreign_pr_refused` (G1T088-06)
- `tests/code/test_self_watcher.py` (extended): `test_switch_off_strips_marker`, `test_closed_deletes_branch`, `test_reopen_alert`, `test_auto_comment_needs_approval`, `test_status_file_reader` (G1T088-05c, -15, -17e; OQ-1); Re-check 2: `test_fast_merge_notice_once`, `test_fast_merge_manifest_unreadable_posts_placeholder`, `test_fast_merge_without_app_approval_tier_null`, `test_fast_merge_whole_delete_no_notice` (G1R2-08), `test_bot_id_int_compare` (G1R2-09), plus a config test that an unset or invalid `SELF_APP_BOT_ID` gives `not_configured` (G1R2-09)
- `tests/test_self_classify.py` (extended): `test_auto_merge_off_is_pending`, `test_auto_merge_missing_is_off`, `test_stop_commands_filename_changes_no_output` (G1T088-09), `test_schema_over_2048_is_founder`, `test_files_mismatch`, `test_tree_mode`, `test_ignorecase_unicode` (G1T088-05, -09, -12, -17); Re-check 2: `test_act_invalid_input_undo_only` (G1R2-01, -07a), `test_act_rerun_attempt_mismatch_undo_only` (G1R2-02), `test_put_merge_only_on_clean_status`, `test_act_auto_merge_off_at_act_time`, `test_act_auto_merge_missing_is_off` (G1R2-03), `test_mode_exception_prints_no_api_text`, `test_act_order_and_sha_binding` (G1R2-05), `test_undo_paginates_reviews` (G1R2-07b)
- `tests/test_self_workflows.py`: `test_classify_yaml_matches_5_6` (two jobs: `decide` without environment and read-only; `act` with `needs: decide`, environment `self-merge` and the `if:` of §5.6; no PR expression in `run:`; per-job permissions and no `owner:` or `repositories:` input) (G1T088-09; G1R2-01, -06), and `test_codeowners_exact` (§5.6b, G1T088-04)
- `tests/selftools/test_discovery.py` (extended): `test_darwin_registers_nothing`, `test_schema_too_large`, `test_never_raises` (bad TOML, 16 KiB nesting) (G1T088-02, -12, -17d)
- `tests/selftools/test_runner.py` (extended): `test_tmpfs_and_rlimit_in_spec` (G1T088-07)
- `tests/test_settings_self.py` (extended): T-R8, the switch-off reverse (§3.8)

### Existing assertions touched (rule 4)
- None break if the spec is followed. Re-run these as checks:
  - `tests/code/test_git.py:94-105` (ROW without target; needs `.get`)
  - `tests/test_migration_0007.py:50,75` and `tests/test_migration_0008.py:49-53` (table count unchanged by the rebuild)
  - `tests/code/test_code_prompts.py:11-13,33-45` (SYSTEM_PROMPT and the default footer unchanged)
  - the `_TOOL_SEEDS` count tests listed in §5.1
  - `tests/test_settings.py:101` (adapts automatically)
  - `tests/test_persona_settings.py:105` (self tools are override_only, so they are exempt)

## 8 Open questions (owner)
- OQ-1 (DECIDED 2026-12-20): the bot never reads `/var/log/employee-deploy/deploy.jsonl` (root-owned, 0750; pip tails go there). The deployer writes a short status file of fixed tokens, `{sha, outcome, reason, ts}`, mode 0644. The bot reads it with `O_NOFOLLOW`, a 4 KiB cap and a regex per field, and never passes it to a model. Not specified here, to be set in the deployer change: the file path and the per-field regexes (Gate 2 checks them). Scope: a held-path change to `deploy/autodeploy.py` and the install, with a manual deploy. Until the file exists, S8 `not_live` after 2 h stays the only outcome (§3.5).
- OQ-2 (DECIDED 2026-12-20): option (a). A human clicks "Sync fork" when S12 asks. Token A never gets the Workflows permission, so D1 is unchanged. P-SC6 still runs to show the failure is clean.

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
- Gate 1 additions (2026-12-20):
  - backend: `core/code/checks.py` (`.github/` path rule, G1T088-11), `core/code/selfpr.py` (author check, branch delete, G1T088-06, -15), `core/code/git.py` (`TZ=UTC` for self rows), `core/jobs/kinds/code_task.py` (`hosts=()`, G1T088-03), `core/selftools/` (darwin, tmpfs, RLIMIT_AS, schema cap), `core/discord/code_commands.py` (S16, S18 wiring, cancel branch delete)
  - devops: `.github/CODEOWNERS` (§5.6b, the four lines, Founder PR) and the ruleset setting `require_code_owner_review` (owner); `.github/workflows/self-classify.yml` split into jobs `decide` and `act` (§5.6); `deploy/autodeploy.py` and install for the OQ-1 status file (held path, manual deploy); the owner checklist in `docs/helper/setup.md` §12 (three stops, `github_pat_`, account hygiene)
- devops and backend (not owner): the sandbox tmpfs wiring in `core/sandbox/linux.py` if the SandboxSpec needs a new field (named in the build report)
- tester: §7 tests and the probes
- document: the spec file, the Owner decisions section of `docs/security/2026-12-20-gate1-task088-self-change.md`, `tools/self/README.md`

## 10 Book
Chapters affected (the Book is updated in a later stage, not by this spec):
- `/Users/pakawat.tan/.claude/team/knowledge/employee/00-INDEX.md` (status table; add a code-task self-target and self-tool chapter after the build)
- The code-tasks chapter linked from the index (it gains the self target and the watcher)
- `docs/helper/setup.md` §12 (owner prerequisites)
