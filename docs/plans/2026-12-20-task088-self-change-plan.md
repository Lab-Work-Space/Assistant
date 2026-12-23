---
title: "TASK-088 plan: self-change pipeline and self tools"
status: Completed with exceptions
date: 2026-12-20
task: TASK-088
spec: docs/specs/2026-12-20-self-change-spec.md
design: docs/specs/2026-12-20-self-change-design.md
gate1: docs/security/2026-12-20-gate1-task088-self-change.md
---

# TASK-088 Plan

## Contents
- 1 Rules
- 2 Waves
- 3 WBS (3.1 foundations, 3.2 request and ship, 3.3 watcher, 3.4 self tools, 3.5 classifier and workflows, 3.6 deployer status file, 3.7 verification, 3.8 probes, 3.9 Gate 2 and release)
- 4 Gate 1 condition map (G1T088-01..17)
- 5 Held paths and manual deploy
- 6 Owner prerequisites mapped to probes
- 7 Critical path
- 8 Open items resolved or assigned
- 9 Risks
- Sign-off (2026-12-23): open exceptions and accepted not-run items

## 1 Rules
- `§` is the spec. Tests are written first (red), then code. Each task names the red test file(s) it turns green.
- Linux only for self target and self tools (G1T088-02). Every task that touches request or self-tool code also tests darwin (`not_configured` / `sandbox_unavailable` / registers nothing). Tests monkeypatch `sys.platform`; the real sandbox cases are skipped locally and fail in CI (`CI=true`).
- Repo-target code tasks stay unchanged (rule 4). Re-run the §7 "Existing assertions touched" list in T88-42.
- Both switches `code.self_enabled` and `tools.self.enabled` stay seeded `off`. Nothing in this plan turns them on; that is the owner, after probes and Gate 2.
- Code tasks (waves 1-6) do not need real GitHub or tokens. Only the probe phase (wave 8) does; the one exception the spec makes is the P-SC9 CI sandbox check.
- Secrets by name only. No agent reads or prints token values.
- Task size: S under 1 h, M 1-3 h, L 3-6 h of agent work. No task is above L.

## 2 Waves
| Wave | Tasks | Parallel |
| :--- | :--- | :--- |
| 1 foundations | 01, 02, 03, 04 | all parallel |
| 2 request and worker | 05, 06, 07, 08 | 05, 06 first; 07 after 01,02,04,05; 08 parallel with 07 |
| 3 ship | 09, 10 | 09 after 03,04,07,08; 10 after 09 |
| 4 watcher | 11, 12, 13 | 11 after 10; 12 after 11 and 34; 13 after 03,07 |
| 5 self tools | 20, 21, 22, 23 | 20 parallel with wave 2; 21 after 20; 22 after 20,21; 23 after 22 |
| 6 classifier and workflows | 30, 31, 32, 33, 34 | 30, 32, 34 start with wave 1 (no code dependency); 31 after 30; 33 after 31,32 |
| 7 verification | 40, 41, 42 | after waves 1-6 |
| 8 probes (blocked on owner) | P-SC1..P-SC12 via 50-53 | blocked on owner prerequisites (section 6) |
| 9 Gate 2, docs, release | 60-63 | sequential |

## 3 WBS
Status (2026-12-23): all rows Done. The probe rows (3.8) are Done; the two owner-accepted not-run items are noted under 3.8. See Sign-off (2026-12-23) at the end.
IDs are `T88-NN`.

### 3.1 Foundations (wave 1)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria (testable) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-01 | database | Migration 0016, SQL pasted verbatim from §5.2 | `core/migration/versions/0016_self_change.sql` (held), `tests/test_migration_0016.py` | none | S | Test first. (1) SQL text equals the §5.2 block. (2) Old 0007 rows survive with `target='repo'`, `fork_owner` NULL, `tainted` 0. (3) Each of the 4 table CHECKs refuses a bad row. (4) A self row (CT-HQ-0001 example) inserts. (5) Indexes exist and `PRAGMA integrity_check` ok. (6) `test_migration_0007/0008` table-count asserts still pass. |
| T88-02 | backend | Settings seeds, config secrets, masking | `core/settings/service.py`, `core/config.py`, `core/artifacts/checks.py`, `tests/test_settings_self.py` | none | M | Test first. (1) `code.self_enabled` and `tools.self.enabled` seed `off`, validate on/off, `self_enabled(key)` helper works, not in `_TOOL_SEEDS` (count 21 tests unchanged). (2) T-R1, T-R2, T-R8 settings part: set off, reset to seed. (3) `config.SECRETS` includes `SELF_FORK_TOKEN`, `SELF_PR_TOKEN`; `CORE_REF` includes both; `reuse_set` contains a planted value. (4) `add_exact` called in `CodeService.__init__` when length >= 12 (asserted by a masking test: planted token is masked in a log line). (5) Config values `SELF_APP_SLUG` and `SELF_APP_BOT_ID` (numeric, not secret) are added (see section 8, items 2 and 3). |
| T88-03 | backend | `selfpr.py` constants, pure helpers, host REST client | `core/code/selfpr.py`, `tests/code/test_selfpr.py` | none | L | Test first, fake opener. (1) Constants per §3.0. (2) Status to error-token map per §5.4 table incl. 403 rate vs forbidden, 3xx not followed, oversize 1 MiB cap, bad JSON. (3) Marker build and regex per §5.5; worker `employee-self` replaced case-insensitively; `<!--` and `-->` neutralised (`< !--`, `-- >`) so only the host marker remains. (4) Create verification: URL regex, `head.sha==pushed_sha`, `head.repo.full_name`, else `self_head_moved`. (5) `test_foreign_pr_refused` (G1T088-06): find, create, update, close, read each return `self_pr_foreign` and send no PATCH when `user.login != "Labworkspace309"`. (6) Token expiry header parse at <= 14 days. (7) `delete_branch` uses token A against the fork URL, branch fullmatches `BRANCH_RE`, 204 ok. (8) No token or response body in any log record (caplog test). |
| T88-04 | backend | Git routing: `_tok`, push and fork guards, `TZ=UTC` | `core/code/git.py`, `core/code/service.py` (`_token` to `_tok`, `_prepare` owner/dst only), `tests/code/test_self_git.py` | none | M | Test first. (1) `push_argv` for self rows requires `fork_owner==FORK_OWNER` and `(owner,repo)==UPSTREAM` and uses the fork URL. (2) Non-self rows refuse `("lab-work-space","assistant")` casefolded with `push_refused`. (3) Rows without `target`/`fork_owner` keys work (`.get`; `tests/code/test_git.py:94-105` unchanged). (4) `_tok` returns `SELF_FORK_TOKEN` for self rows, `MCP_GITHUB_TOKEN` else. (5) Self commit env has `TZ=UTC`. (6) Credential file stays per call. |

### 3.2 Request and worker (wave 2)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-05 | ai-prompt | Prompt and tool-description text | `core/code/prompts.py` (`SELF_NOTE`, `SELF_FOOTER`, `pr_body(..., footer=)` kwarg default unchanged), DESCRIPTION sentence text for `core/code/tools.py` (handed to T88-06), `tests/code/test_code_prompts.py` additions | none | S | Test first. (1) `SELF_NOTE` and `SELF_FOOTER` equal the §3.6 and §3.3 text verbatim (asserted). (2) `SELF_NOTE` says no network, never touch `.github/`, never write `test_*.py` or `conftest.py`. (3) `SYSTEM_PROMPT` and default footer unchanged (`tests/code/test_code_prompts.py:11-13,33-45` pass). (4) Description sentence for `target:"self"` present, under the description length limit. |
| T88-06 | backend | `code_task` schema and `validate_args` | `core/code/tools.py`, `tests/code/test_code_tools.py` (extend) | T88-05 | S | Test first. (1) `target` enum `["self"]`. (2) With `target`: `repo`, `base`, `task` forbidden, `goal` required, else `invalid_args`. (3) Without `target` all existing cases unchanged. |
| T88-07 | backend | `CodeService.request` self path | `core/code/service.py`, `tests/code/test_self_request.py`, `tests/code/test_taint_carryover.py` (T-TC1, T-TC2 stubs verified here) | T88-01, T88-02, T88-04, T88-06 | L | Test first. Order of checks per §3.1: persona `not_allowed`; `code_disabled`/`self_disabled`; `not_configured` on darwin (`test_darwin_not_configured`); token precheck (min 12, `github_pat_` prefix on A, C and MCP token when self on, all three differ; `test_github_pat_prefix`); `invalid_args`; `not_founder` (trigger and `is_owner`, CLI refused); `test_tainted_run_refused` for new task and follow-up (no row, no publish, audited `tainted_run`). Row insert has `target='self'`, `fork_owner`, `tainted`; follow-up uses `max(tainted)`. Limits: 3 open, 10 per day (`self_limit_open`, `self_limit_day`, audited). `use_target_self` for repo requests aimed at Assistant. Audit tuple per §3.1 (field `self`). Every use of `db` is `tx` inside the transaction. Repo-target request tests unchanged. |
| T88-08 | backend | Worker spec and `.github/` path rule | `core/jobs/kinds/code_task.py`, `core/code/checks.py`, `tests/code/test_code_task_spec.py`, `tests/code/test_self_ship.py` (path part) | T88-05 | S | Test first. (1) `test_self_spec_has_no_hosts` (G1T088-03): `self_target` payload gives `hosts=()` and `SYSTEM_PROMPT + "\n" + SELF_NOTE`; repo target still has `PY_HOSTS + NPM_HOSTS`. (2) `test_github_path_refused` (G1T088-11): any path under `.github/` (incl. `.github/scripts/`) gives `ci_change_refused` for self rows; `pyproject.toml` and `conftest.py` stay founder tier (not refused); repo rows unaffected. |

### 3.3 Ship (wave 3)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-09 | backend | Ship: masking, scan, push, fork sync | `core/code/service.py` (`_ship`), `core/code/selfpr.py` (masking helpers), `tests/code/test_self_publish.py` | T88-03, T88-04, T88-07, T88-08 | L | Test first. (1) `self_enabled` off at ship gives `self_disabled` before push. (2) `test_scan_and_masking_planted_markers`: planted email, phone, 13-digit ID, home path, reuse_set value in title, body, commit message (`--format=%B`) and branch are masked or refuse the push with `secret_found` and S17. (3) `test_commit_tz_utc`. (4) `test_s3_paths_escaped` and `test_comment_markers_neutralised` (Cc/Cf stripped, markdown escaped, code spans; `<!--`, `-->` neutralised). (5) Marker is the last line after the 12000 cap, `head == pushed_sha`; worker text cannot add a second marker. (6) Fork sync per §3.2: push fails then `merge-upstream` then retry once; non-200 or retry fail gives `fork_behind` and S12 to thread and HQ (fake opener, no real call). (7) Push then `UPDATE pushed_sha=head_sha, tier=NULL` and audit `push`. |
| T88-10 | backend | Ship: PR find, create, patch, status, S16 | `core/code/service.py`, `core/discord/code_commands.py` (S16, `/code show` lines Target, Tier, Deploy, Taint), `tests/code/test_self_publish.py` (`test_s16_reply`), `tests/code/test_self_ship.py` | T88-09 | M | Test first. (1) Find-before-create stops duplicates after a host restart (`recover`). (2) Foreign PR on the bot branch: `self_pr_foreign`, nothing PATCHed, task failed with a thread message. (3) Follow-up PATCHes the body after the push. (4) `test_s16_reply`: request reply carries S16. (5) PR error tokens land in `row.error` and each matches `[a-z_]{1,40}`. (6) `/code show` for a self row prints the four lines. |

### 3.4 Watcher (wave 4)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-11 | backend | Watcher core: rows, merged, closed, verdict, escalations, stop switch | `core/code/service.py` (new 120 s loop, runs once after `recover`), `core/code/selfpr.py`, `tests/code/test_self_watcher.py` | T88-10 | L | Test first. (1) Merged branch sets `status=closed`, `merge_sha`, `merged_at`, `deploy` = `manual_required` if any file matches `held()` loaded by importlib from `deploy/autodeploy.py`, or if `.git/HEAD` (read with `O_NOFOLLOW`) is not 40-hex; else `waiting`; audit `activate/merge`; S4/S5/S5b; workspace removed. (2) Closed unmerged: `pr_closed`, S9, fork branch deleted with token A (`test_closed_deletes_branch`). (3) Verdict parse trusts only comments by `{SELF_APP_SLUG}[bot]` with `user.id == SELF_APP_BOT_ID` (int compare, `test_bot_id_int_compare`, G1R2-09), `type=="Bot"` and valid second-line regex; stale head ignored; `pending` ignored. (4) `test_auto_comment_needs_approval`: auto without an App APPROVED review on `pushed_sha` becomes founder plus S3. (5) Tier set and audited; S1 (with tool name and cleaned description to HQ), S2, S3 once per push. (6) 30 min S10 and 2 h S11 deduped by audit rows. (7) `test_switch_off_strips_marker` (G1T088-05c): with the switch off, open self PRs get a body PATCH removing every `employee-self` line, once per PR. (8) Foreign author skipped with `self_pr_foreign`. (9) The sweep selects add `AND target='repo'`; a self row is never swept. (10) `self_pr_auth` twice posts S15 once. (11) Fast merge (G1R-03, G1R2-08, spec §3.5a): when `tier IS NULL` and a merged file matches `tools/self/<name>/`, the HQ new-tool notice (S19 or S1 copy, S20 placeholder) is posted once per distinct `<name>`. `tier='auto'` only with an App APPROVED review on `pushed_sha`, else NULL. Dedupe by audit `decide/tier`, `fastmerge:<merge_sha>`, at-least-once. Tests: `test_fast_merge_notice_once`, `test_fast_merge_manifest_unreadable_posts_placeholder`, `test_fast_merge_without_app_approval_tier_null`, `test_fast_merge_whole_delete_no_notice`. Watch errors logged as WARNING and retried. |
| T88-12 | backend | Deploy check, reopen check, token expiry, status-file reader | `core/code/service.py`, `core/code/selfpr.py`, `tests/code/test_self_watcher.py` | T88-11, T88-34 (status file contract) | M | Test first. (1) Deploy check every 10 min: compare status `ahead`/`identical` gives `deployed` S6; `ci_verdict` failed gives `ci_failed` S7; over 2 h gives `not_live` S8; each audits `activate/deploy`. (2) `test_reopen_alert`: closed or cancelled row with PR merged and no `merge_sha` posts S18 once (audit `escalate/merge`). (3) `test_status_file_reader`: `O_NOFOLLOW`, 4 KiB cap, regex per field from the T88-34 contract, `sha` must match, mode and symlink refused, never passed to a model, never reads `deploy.jsonl`; absent file gives reason `unknown`. (4) Token expiry S14 once per day (audit `escalate/token`). Dependency note: T88-34 owns the path and regex; this task imports them from one constant in `selfpr.py`. |
| T88-13 | backend | Cancel path: close PR, delete fork branch | `core/discord/code_commands.py`, `core/code/service.py` (cancel), `tests/discord/test_code_cancel_self.py` | T88-03, T88-07 | S | Test first. (1) `/code cancel` on a self row closes the PR with token C and deletes the fork branch with token A (`test_cancel_deletes_branch`). (2) PR still open after the close gives `ok_pr_open` and S13. (3) T-R4: a new task is the only way back (follow-up gives `task_closed`). |

### 3.5 Self-tool zone (wave 5)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-20 | backend | Extract `spawn_once`, sandbox tmpfs and rlimit wiring | `core/artifacts/toolhost.py`, `core/sandbox/linux.py` (+ `core/sandbox/spec` module that defines `SandboxSpec`), `core/sandbox/fwd.py` if RLIMIT_AS lives there, `tests/artifacts/test_toolhost*.py`, `tests/selftools/test_runner.py` (spec part) | none | M | Test first. (1) `spawn_once(backend, spec, py, argv, env, cwd, stdin_line, timeout) -> bytes` extracted with behaviour unchanged; all existing toolhost tests pass untouched. (2) `SandboxSpec` gains the field named `tmpfs_mb: int = 0` (G1T088-07 wiring; 0 means no change); on Linux with `tmpfs_mb=64` the bwrap argv has `--tmpfs` for both HOME and TMPDIR of 64 MiB, and no host bind. Existing specs get identical argv (snapshot test). (3) RLIMIT_AS 512 MiB applied in the runner or `fwd.py` and visible in the spec or argv. If the existing `ALLOWED_OPTS` blocks the option, the builder reports it. (4) `test_tmpfs_and_rlimit_in_spec`. |
| T88-21 | backend | Discovery | `core/selftools/__init__.py`, `core/selftools/discovery.py`, `tests/selftools/test_discovery.py` | T88-20 | M | Test first. (1) Every skip reason in §3.6 has a test (`bad_name`, `bad_shape`, `symlink`, `exec_bit`, `too_large`, `manifest_invalid`, `needs_grants`, `schema_too_large`, `name_taken`). (2) `test_darwin_registers_nothing`. (3) `test_schema_too_large`: `input_schema` over 2048 bytes. (4) `test_never_raises`: bad TOML and 16 KiB nesting skip without raising. (5) No `re.IGNORECASE` on name or path regex (grep test plus `ſ`, `K` names rejected). (6) Registration is `self_<name>`, `override_only=True`, description prefix `[self-written tool] `, at most 300 chars, no Cf/Cc. (7) Founder-merged manifest needing hosts or secrets is skipped `needs_grants`. |
| T88-22 | backend | Runner and handler | `core/selftools/runner.py`, `tests/selftools/test_runner.py`, `tests/fixtures/selftools/echo/` | T88-20, T88-21 | M | Test first. (1) Protocol: stdin `{"args":...}\n`, stdout one JSON line `ok/content` or `error` token `[a-z0-9_]{1,64}`. (2) Env is exactly `PATH`, `HOME`, `TMPDIR`, `LANG`, `PYTHONDONTWRITEBYTECODE` (no `SSL_CERT_FILE`, no token). (3) `Semaphore(2)`. (4) Spec: `hosts=()`, `write=()`, `fsize_mb=16`, `nofile=64`, `cpu_s=timeout_s+5`, `tmpfs_mb=64`; no host directory is created. (5) Timeout gives `tool_timeout`; HostError gives `self_tool_error`. (6) darwin handler gives `sandbox_unavailable`. (7) Real no-network and taint-after-call cases run when a backend exists (skipped locally, failing in CI). |
| T88-23 | backend | Offer and engine wiring | `core/selftools/offer.py` (or in `__init__`), `core/agents/engine.py`, `core/extensions.py`, AppContext, `tests/selftools/test_offer.py` | T88-22 | M | Test first. Offer classes Praw implicit, `self_*`, exact `self_x`; bare `*` does not count for non-Praw; switch off, no backend, disabled persona, darwin: not offered. T-R3a/b/c deny and `+self_x` reverse (`tool_not_persona` when no prior deny). Handler recheck: `tool_disabled`, `sandbox_unavailable`, `tool_not_allowed`. `self_*` result taints the run (not in `UNTAINTED`) and is wrapped. T-R2 in-flight refuse. `tests/test_persona_settings.py:105` and `_TOOL_SEEDS` counts unchanged. |

### 3.6 Classifier and workflows (wave 6; no code dependency, runs in parallel with waves 1-5)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-30 | devops | `decide()` classifier logic | `.github/scripts/self_classify.py` (held), `tests/test_self_classify.py` (importlib) | none | L | Test first. §5.7 algorithm: every reason, whole-tool delete is auto, marker cases (`marker_missing`, `marker_dup`, `marker_invalid`, `marker_branch`, `tainted`, `marker_stale`), pending path, verdict precedence. G1T088-05: `test_auto_merge_off_is_pending`, `test_auto_merge_missing_is_off` (missing key means off, undo plan). G1T088-12: `test_schema_over_2048_is_founder`. G1T088-17: `test_files_mismatch`, `test_tree_mode` (`tools` and `self` trees need mode `040000` type `tree`), `test_ignorecase_unicode` (no `re.IGNORECASE`, `ſ` and `K`). G1T088-09: `test_stop_commands_filename_changes_no_output` (no `::` workflow commands or PR-derived text on stdout). T-R5 decide/undo plan. Pure function, no network in tests. |
| T88-31 | devops | `self-classify.yml` split into jobs `decide` and `act` (G1R-04) | `.github/workflows/self-classify.yml` (held, human-merged), `tests/test_self_workflows.py` | T88-30 | M | Test first, YAML parsed. Re-check 2 (G1R2-01..03, 05..07) named tests: `test_act_invalid_input_undo_only`, `test_act_rerun_attempt_mismatch_undo_only`, `test_put_merge_only_on_clean_status`, `test_act_auto_merge_off_at_act_time`, `test_act_auto_merge_missing_is_off`, `test_mode_exception_prints_no_api_text`, `test_act_order_and_sha_binding`, `test_undo_paginates_reviews` (in `tests/test_self_classify.py`, shared with T88-30); YAML: workflow `permissions: {}`, per-job permissions (`decide` read, `act` `contents: read`), `act` `if:` as spec §5.6, no `owner:` or `repositories:` input on the app-token step. `test_classify_yaml_matches_5_6`: trigger `pull_request_target` from base only, `persist-credentials: false`, sparse checkout of `.github/scripts` only; job `decide` has no environment and `GITHUB_TOKEN` read-only and writes only `verdict`, `head`, `reasons`; job `act` has `needs: decide`, `environment: self-merge`, its own fresh sparse checkout, mints the App token and re-validates the three values; no `${{ ... }}` PR expression inside any `run:`; `skip-token-revoke` absent; env `self-merge`; concurrency cancel-in-progress; order label, approve, auto-merge, comment last; `commit_id`, `expectedHeadOid`, merge `sha` are H; GraphQL clean-status falls back to `PUT merge` with `sha`. |
| T88-32 | devops | Owner config plus `.github/CODEOWNERS` (G1R-01, R.3) | `.github/CODEOWNERS` (held, Founder PR), `tests/test_self_workflows.py` | none | S | Test first (`test_codeowners_exact`, spec §5.6b). The file has exactly the four lines of §5.6b (`* @Pakawat-Tan @bhubadinn`; three ownerless zone lines `/tools/self/*/{manifest.toml,tool.py,cases.json}`). The test asserts the exact lines, that each zone pattern matches `tools/self/echo/{manifest.toml,tool.py,cases.json}`, and that `tools/self/README.md` and `tools/self/x/conftest.py` stay owned. Owner config (not built): ruleset `master-protection` `require_code_owner_review: true`. No workflow file. |
| T88-33 | devops | CI check, ruleset pin text, setup.md section 12 | `docs/helper/setup.md` section 12, `.github/workflows/ci.yml` only if P-SC9 fails (held) | T88-31, T88-32 | S | Docs check: section 12 lists the three stops (`allow_auto_merge` off, disable self-classify, suspend App), `github_pat_` check, classic PAT 401, account hygiene (SSH keys, PATs, OAuth or App authorisations, `gh` logins on each host), ruleset pin of `test` to the GitHub Actions integration, ruleset `require_code_owner_review: true` and `.github/CODEOWNERS` on master (G1T088-04), fork with Actions disabled and no collaborators or deploy keys, labels `self:auto` `self:founder`, environment `self-merge` (master only, `SELF_APP_CLIENT_ID`, `SELF_APP_PRIVATE_KEY`), bypass `bypass_mode: pull_request` only after P-SC3. The "Actions approval" stop is absent (G1T088-05b). |
| T88-34 | devops | Deployer status file (OQ-1) | `deploy/autodeploy.py`, `deploy/install.sh` (both held), `tests/deploy/test_autodeploy_status.py` | none | M | Test first. The task settles and documents (in the setup.md section 12 and in a constant block at the top of `autodeploy.py`) the file path and per-field regexes. Proposed: `/var/lib/employee/deploy-status.json`, mode 0644, fields `sha` `^[0-9a-f]{40}$`, `outcome` `^(deployed\|rolled_back\|paused\|failed)$`, `reason` `^[a-z_]{1,40}$`, `ts` ISO-8601 UTC with `Z`; written atomically (temp plus rename), fixed tokens only, no free text. Test asserts each outcome writes a valid file and that no free text can reach it. Autodeploy behaviour otherwise unchanged (existing deploy tests pass). T88-12 imports this contract. |

### 3.7 Verification (wave 7)

| ID | Owner | Task | Files | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T88-40 | tester | Core test, pytest isolation, taint carry-over, regression | `pyproject.toml` (`testpaths = ["tests","core/migration/tests"]`, `addopts = "--ignore=tools/self"`), `tests/test_self_tools.py`, `tests/code/test_taint_carryover.py` (T-TC1..T-TC5), `tools/self/README.md` | T88-21, T88-22 | M | (1) Zone guard test: every dir under `tools/self` has exactly the three files; no `test_*.py` or `conftest.py` under `tools/`; README at root only. (2) Per-tool: `M.load`, auto rules, cases run through the production runner from a `tmp_path` copy; no sandbox fails when `CI=true` and a tool exists, skips locally; darwin skips the sandbox run, zone guard still runs. (3) Fixture tool `tests/fixtures/selftools/echo/` exercised. (4) T-TC1..T-TC5 one test per store; a store with no existing enforcement is reported to backend as a defect (not silently fixed by tester). (5) `pytest` locally no longer walks `mcp/*/.venv`. (6) README documents protocol and `cases.json`. |
| T88-41 | tester | Gate 1 coverage audit | none (report only) | T88-01..T88-34, T88-40 | S | Each G1T088-01..17 test named in section 4 exists, passes, and the report gives the pytest output line. Missing or skipped test is a DoD miss. |
| T88-42 | tester | Full regression and rule-4 re-run | none (report only) | T88-41 | S | Full `pytest` green (counts reported); the §7 "Existing assertions touched" list re-run explicitly; repo-target code-task tests unchanged. Linux backend run (CI) shows the sandbox cases executed, not skipped. |

### 3.8 Probes (wave 8, blocked on owner prerequisites)

Probes need real GitHub, the VPS or tokens. They are not code dependencies of waves 1-7. Workflows and the migration must be merged to master and deployed (manually, section 5) before probes that need them. Status (2026-12-23): Done for T88-50..53 (owner prerequisites O-1..O-6 met; probe evidence in `docs/test-reports/2026-12-23-task088-089-live-probes.md`).

| ID | Owner | Probes | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T88-50 | tester | P-SC1, P-SC6, P-SC7, P-SC12 | owner O-1 (tokens A, C, fork) and VPS access; P-SC1 has no code dependency and runs first (not after T88-42) | M | P-SC1: token C opens a PR with head `Labworkspace309:<branch>` (final role write). P-SC6: token A reads public upstream, depth-1 push to an unsynced fork works or fails cleanly, `merge-upstream` works or fails cleanly. P-SC7: unauthenticated runs API and token C compare from the VPS within rate limits. P-SC12: after the fork branch delete the closed PR cannot be reopened. Each result is recorded with raw status codes, no token values. |
| T88-51 | tester | P-SC3 (amended), P-SC3b (six steps), P-SC3c, P-SC4 | T88-31, T88-32 merged to master; owner O-3 (account role, CODEOWNERS on master, ruleset `require_code_owner_review`); O-2 for P-SC4 only | M | P-SC3: `collaborators/Labworkspace309/permission` is `write`, org role `member`, no team grants maintain or admin; only then bypass applied; ruleset read-back shows `bypass_mode: pull_request`; tokens A, B, C each cannot merge, approve, push master or edit the ruleset; B gets 404 on Assistant writes. P-SC3b steps 1-6 as in spec §6.2 (codeowners errors empty; `core/` fork PR approved by the account stays BLOCKED until a Founder approves; zone-only PR mergeable, documented residual; P-SC2 re-run; rename `core/a.py` to `tools/self/x/tool.py` stays BLOCKED; a PR editing `.github/CODEOWNERS` needs a Founder). P-SC3c: token C gets 403 on merge and fails auto-merge enable. If steps 1, 2, 4, 5 or 6 fail, the control is absent and the feature stays off. P-SC4: a PR editing `self-classify.yml` is judged by master's file and gets `self:founder`. |
| T88-52 | tester | P-SC8, P-SC9, P-SC10, P-SC11, P-SC2 | T88-51; owner O-2, O-4 (allow_auto_merge, ruleset pin, labels) | L | P-SC8: App dismisses its own review and disables auto-merge; labels, comments, approvals via App token; `self-merge` branch policy admits `pull_request_target`; fork-PR `ci.yml` runs without manual approval; `enablePullRequestAutoMerge` accepts `expectedHeadOid`. P-SC9: CI bwrap available, core test fails rather than skips. P-SC10: each of the three stops (allow_auto_merge off or missing, workflow disabled, App suspended) leaves a clean auto PR unmerged; also asserts `allow_auto_merge` is present in `GET /repos` for the App token read in `act` (G1R-07, G1R2-03). P-SC8 (Re-check 2): event-policy read-back shows only `self-classify.yml`, a bot PR gets a run, a second `pull_request_target` workflow is blocked (G1R2-04); forced `decide` failure dismisses an App approval (G1R2-01); `act` re-run alone adds no approval (G1R2-02). P-SC10: no run without the policy (G1R2-04); record the clean-status error text as fixture (G1R2-03). P-SC11: a `test` check created in the fork does not satisfy the ruleset. P-SC2: end to end on a throwaway self tool: App approval counts, auto-merge after `test`, push run on master, auto-deploy ships it. |
| T88-53 | tester | P-SC5 | T88-23; Linux host (VPS or Linux CI) with bwrap | S | Procargs canary: planted env value not read by a self tool; stress: allocate 3 GB, write 100 x 16 MB, fork loop; the bot stays healthy, data disk unchanged. On darwin the probe asserts the refusal. |

Probe tasks that find a defect go back to the owner agent per PM rule 4.2. Probe T88-50..53 results are the evidence for Gate 2.

Owner-accepted, not run (2026-12-23; the rows above stay Done with this exception):
- T88-51: P-SC3b step 2, Founder half (a Founder approval that unblocks a bot `core/` PR). Accepted by owner 2026-12-23.
- T88-52: P-SC8 forced `decide` failure on GitHub (unit-tested). Accepted by owner 2026-12-23.
- T88-52: P-SC10 removal of the event policy. Accepted by owner 2026-12-23.

### 3.9 Gate 2, docs, release (wave 9)

| ID | Owner | Task | Depends | Size | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T88-60 | security (main thread dispatch) | Gate 2 code audit | T88-42, T88-50..53 | M | Verifies: token absence from env_pick, gateway env, self-tool env; CODEOWNERS control (G1T088-04) with P-SC3b and P-SC3c evidence; verdict and watcher trust uses the App login and bot id (section 8 item 2); OQ-1 field regexes; setup section 12 text; S1 HQ tool-description copy; `for_channel` accepts HQ (§5.10 assumption). Written report, Approved before release. |
| T88-61 | document | Book, spec and changelog updates | T88-60 | S | Book chapter for the self target and self tools; `docs/CHANGELOG.md`; index entries. Done by the main thread after Gate 2. |
| T88-62 | git, devops | Release: merge order and manual VPS deploy | T88-60 | M | Merge in order: workflows and migration PR (human-merged, held paths) first, then code. Manual VPS deploy of held paths (section 5). Feature switches stay off until the owner signs the section 12 checklist. |
| T88-63 | pm | DoD sign-off | T88-61, T88-62 | S | Evidence cited for every task; every G1T088 condition shows a passing test or probe line. |

## 4 Gate 1 condition map
| Condition | Task(s) | Test or probe |
| :--- | :--- | :--- |
| G1T088-01 tainted run | T88-07 | `test_self_request.py::test_tainted_run_refused` |
| G1T088-02 Linux only | T88-07, T88-21, T88-22, T88-23 | `test_darwin_not_configured`, `test_darwin_registers_nothing`, runner darwin case; P-SC5 (T88-53) |
| G1T088-03 worker no hosts | T88-08 | `test_code_task_spec.py::test_self_spec_has_no_hosts` |
| G1T088-04 CODEOWNERS (option ii) | T88-32, T88-51 | `test_codeowners_exact`; P-SC3, P-SC3b, P-SC3c |
| G1T088-05 emergency stops | T88-30, T88-11, T88-33, T88-52 | `test_auto_merge_off_is_pending`, `test_auto_merge_missing_is_off`, `test_switch_off_strips_marker`; docs check; P-SC10 |
| G1T088-06 author check | T88-03, T88-10, T88-11 | `test_selfpr.py::test_foreign_pr_refused` (plus ship and watcher cases) |
| G1T088-07 memory and disk | T88-20, T88-22, T88-53 | `test_tmpfs_and_rlimit_in_spec`; P-SC5 stress |
| G1T088-08 public repo hygiene | T88-09, T88-10 | `test_scan_and_masking_planted_markers`, `test_commit_tz_utc`, `test_s16_reply` |
| G1T088-09 App token isolation | T88-30, T88-31 | `test_stop_commands_filename_changes_no_output`, `test_classify_yaml_matches_5_6` |
| G1T088-10 `github_pat_` | T88-07, T88-33 | `test_github_pat_prefix`; owner checklist (O-1), setup section 12 |
| G1T088-11 `.github/` refused | T88-08 | `test_self_ship.py::test_github_path_refused` |
| G1T088-12 tool-list text bounds | T88-21, T88-30, T88-11, T88-40 | `test_schema_too_large`, `test_schema_over_2048_is_founder`, S1 HQ copy test in watcher, `test_taint_carryover.py` T-TC1..T-TC5 |
| G1T088-13 pinned check, fork hygiene | T88-33, T88-52 | setup docs check; P-SC11 |
| G1T088-14 bypass mode | T88-33, T88-51 | P-SC3 ruleset read-back |
| G1T088-15 branch delete, reopen alert | T88-03, T88-11, T88-12, T88-13, T88-50 | `test_closed_deletes_branch`, `test_reopen_alert`, `test_cancel_deletes_branch`; P-SC12 |
| G1T088-16 S3 paths and comment markers | T88-09 | `test_s3_paths_escaped`, `test_comment_markers_neutralised` |
| G1T088-17 robustness | T88-30, T88-21, T88-11 | `test_files_mismatch`, `test_tree_mode`, `test_ignorecase_unicode`, `test_never_raises`, `test_auto_comment_needs_approval` |
| G1R2-01 `act` undo on failed `decide` | T88-30, T88-31 | `test_act_invalid_input_undo_only`; `test_classify_yaml_matches_5_6` (`act` `if:`); P-SC8 (forced `decide` failure) |
| G1R2-02 rerun attempt | T88-30, T88-31 | `test_act_rerun_attempt_mismatch_undo_only`; P-SC8 (`act` re-run alone) |
| G1R2-03 auto-merge read in `act`, exact `PUT` fallback | T88-30, T88-31 | `test_put_merge_only_on_clean_status`, `test_act_auto_merge_off_at_act_time`, `test_act_auto_merge_missing_is_off`; P-SC10 (App token field, fixture text) |
| G1R2-04 event policy for `pull_request_target` | O-2, T88-52 | Owner prerequisite (spec §3.9); P-SC8 (a)-(c); P-SC10 (no run without policy) |
| G1R2-05 no PR text on error | T88-30, T88-31 | `test_mode_exception_prints_no_api_text`, `test_act_order_and_sha_binding` |
| G1R2-06 permissions, App not a bypass actor | T88-31, T88-51 | `test_classify_yaml_matches_5_6` (per-job permissions, no `owner:`/`repositories:`); P-SC3 read-back |
| G1R2-07 `fullmatch`, undo pagination | T88-30, T88-31 | `test_act_invalid_input_undo_only` (`auto\n`); `test_undo_paginates_reviews` |
| G1R2-08 fast-merge notice | T88-11 | `test_fast_merge_notice_once`, `test_fast_merge_manifest_unreadable_posts_placeholder`, `test_fast_merge_without_app_approval_tier_null`, `test_fast_merge_whole_delete_no_notice` |
| G1R2-09 bot id source and int compare | O-2, T88-02, T88-11 | `test_bot_id_int_compare`; config test (unset or invalid id gives `not_configured`) |

Spec acceptance 11 (migration verbatim) maps to T88-01; acceptance 8 (limits) to T88-07; acceptance 9 (reverse ops T-R1..T-R8) to T88-02, T88-11, T88-13, T88-23, T88-30, T88-21.

## 5 Held paths and manual VPS deploy
Autodeploy holds `deploy/`, `.github/`, `core/migration/versions/`, `mcp/**`. These tasks touch held paths and need a human merge plus manual VPS deploy (the watcher reports `manual_required` for the same reason):
- T88-01 `core/migration/versions/0016_self_change.sql` (restart runs the migration; rollback is the pre-deploy DB backup).
- T88-30 `.github/scripts/self_classify.py`, T88-31 `.github/workflows/self-classify.yml`, T88-32 `.github/CODEOWNERS` (Founder PR), T88-33 `.github/workflows/ci.yml` (only if P-SC9 fails).
- T88-34 `deploy/autodeploy.py`, `deploy/install.sh`.
- `mcp/**`: none touched.

Not held (auto-deploy would ship them once on master): everything under `core/`, `tools/`, `tests/`, `docs/`, `pyproject.toml`. Recommended release order: ship all held-path changes in the first PR and deploy by hand, then the code PR, so the new code never runs against the old schema. `docs/helper/setup.md` is docs only.

## 6 Owner prerequisites mapped to probes
| ID | Owner prerequisite (§3.9) | Blocks probes / tasks |
| :--- | :--- | :--- |
| O-1 | Fork `Labworkspace309/Assistant` (Actions disabled, no collaborators, no deploy keys); token A (fork contents write, no Workflows), token C (created by the bot account, PR RW, Contents R), token B `MCP_GITHUB_TOKEN` all fine-grained `github_pat_`; classic PAT 401 on dev Mac and VPS; account hygiene | P-SC1, P-SC3 (token part), P-SC6, P-SC7, P-SC12, T88-50; also any live smoke |
| O-2 | GitHub App installed on upstream (slug set as `SELF_APP_SLUG`, numeric id as `SELF_APP_BOT_ID`, from `GET /users/<slug>%5Bbot%5D` (G1R2-09)), environment `self-merge` (master only; used by job `act` only; `SELF_APP_CLIENT_ID`, `SELF_APP_PRIVATE_KEY`); App not a bypass actor and installed on `Assistant` only (G1R2-06); Actions event policy allowing `pull_request_target` only for `.github/workflows/self-classify.yml`, no actor allowlist, `master` as default branch (G1R2-04, spec §3.9); T88-31 merged to master | P-SC4, P-SC8, P-SC10 (App suspend), P-SC2, T88-52 |
| O-3 | `Labworkspace309` is write, not admin or maintain (member role); ruleset with 1 required approval, stale-dismiss, last-push approval, `require_code_owner_review: true`; T88-32 (`.github/CODEOWNERS`, Founder PR) on master; bypass actor `bypass_mode: pull_request` only after P-SC3 passes | P-SC3, P-SC3b, P-SC3c, P-SC2, P-SC11, T88-51 |
| O-4 | Repo setting `allow_auto_merge` on; labels `self:auto` and `self:founder`; required check `test` pinned to the GitHub Actions integration; the event policy of O-2 (G1R2-04) is needed before P-SC8 and P-SC10 run | P-SC8, P-SC10, P-SC11, P-SC2, T88-52 |
| O-5 | Linux host with bwrap (VPS or Linux CI runner); T88-23 deployed | P-SC5, P-SC9, T88-53 |
| O-6 | VPS manual deploy of held paths (section 5) before probes that use the new workflows or schema | P-SC2, P-SC10 and the watcher live smoke |

None of O-1..O-6 blocks T88-01..T88-42; code tasks run on a dev Mac plus Linux CI.

## 7 Critical path
Code: T88-01/02/04 -> T88-07 -> T88-09 -> T88-10 -> T88-11 -> T88-12 -> T88-41 -> T88-42. T88-12 also needs T88-34 (parallel, short).
Probe: T88-31 and T88-32 reviewed and merged (human, held paths) -> O-2 and O-3 -> T88-51 -> T88-52 -> T88-60 Gate 2. P-SC1 (T88-50) starts before these, as soon as O-1 is in place. Owner prerequisites O-1..O-4 are likely the longest wall-clock wait, so request them right away; they cost nothing until probes start.
Parallel lanes: classifier lane (30, 31, 32, 33, 34) and self-tool lane (20-23) start with wave 1 and join at T88-40.

## 8 Open items resolved or assigned
1. Review guard withdrawn (G1R-01). G1T088-04 is controlled by CODEOWNERS plus ruleset `require_code_owner_review` (owner option ii, spec §5.6b, T88-32). Its platform behaviour is assigned to P-SC3b (T88-51, six steps). If any of steps 1, 2, 4, 5, 6 fails, the control is absent and the feature stays off, and the fix returns to devops and security.
2. Verdict comment and watcher trust use the App login and numeric bot id (`SELF_APP_BOT_ID`), not `github-actions[bot]` (§3.5c; check 2a of the re-check accepted this). Implemented that way in T88-11; flagged as a confirm-at-Gate-2 item in T88-60. If security objects, T88-11 and T88-30 change the trusted login and id in one constant.
3. `SELF_APP_SLUG` placeholder: settled in T88-02 (config value in `core/config.py`, not in SECRETS because it is not secret, not required on macOS). T88-11 reads it from there; the name is final unless Gate 2 objects.
4. OQ-1 status file path and field regexes: settled in T88-34 (proposed values listed in its row); T88-12 consumes the contract.
5. Sandbox tmpfs wiring for G1T088-07: T88-20 adds `SandboxSpec.tmpfs_mb` (name given in the task) and reports it; if the existing spec module forbids a new field, the builder reports the alternative in its handoff.

## 9 Risks
- P-SC1 (fine-grained PAT may not open a fork-to-upstream PR; community reports, not verified) has no pre-approved fallback (design, P-SC1). Run it first, as early as O-1 allows. The read role (option iv) is declined by the owner, so it is not a fallback. A failure stops the feature and goes to sa and security.
- P-SC3b failure has no pre-approved fallback; a failure stops the feature and goes to sa and security.
- T88-12 depends on T88-34 for the status contract; if T88-34 slips, T88-12 ships the reader with the proposed regexes and Gate 2 re-checks.
- Taint carry-over (T-TC3, T-TC4) may reveal stores with no enforcement; fix goes to backend, not the tester.
- T88-30 is the largest security-sensitive logic task; recommended an extra security read of its tests before wave 7.
- Wave 6 files are held and human-merged; classifier changes after merge need a human PR each time, so freeze the contract before T88-31.

## Sign-off (2026-12-23)
Status: **Completed with exceptions.** Released on master (`0805b02` at the end of 2026-12-23); the self switches are on. Evidence: `docs/test-reports/2026-12-23-task088-089-live-probes.md`; Gate 2 record: `docs/security/2026-12-22-gate2-task089-self-grow.md`.

Open exceptions (owner list, 2026-12-23):
- Low RT-A-07 (Gate 2 §4: deploy, fix if seen in production).
- RT-B-05..09 as listed by the owner. Gate 2 §1 and §3 record RT-B-05 as Fixed (moot); open Lows are RT-B-06, RT-B-07, RT-B-08 and RT-B-09 (Gate 2 §4). Also open: RT-B-03 residual (Gate 2 §4).
- B6: plan an off-host backup (the `stat` checks on the env file, DB and backup dir are done; the backup itself is due after deploy, per the Gate 2 record).
- B9: bot peak RSS check with every MCP server up, and the largest read result (Gate 2 record, RT-B §5.9, RT-B-10).
- Revoke the old classic PAT "For Assistant" (open; needs the owner's yes).
- P0-CG open item: the record marks P0-CG done (Gate 2 §5 and the VPS log); the open sub-item was not identified in the record. Owner to name it. Untested residual: many files under 16 MiB that together exceed 256 MiB (P-SC5-CG).
- R-PR33-1 (Low, see `docs/security/2026-12-22-gate2-task089-self-grow.md`, section "Post-release fix PR #33"): PII-shaped data in added file content of a self PR is not refused on the auto path.

Accepted not run (owner, 2026-12-23; recorded in `docs/helper/setup.md` §12.7): P-SC3b step 2 Founder half; P-SC8 forced `decide` failure; P-SC10 event-policy removal.

Owner acceptance of residual G-4 (two colluding staff or one person with two accounts can corroborate a gap) is recorded in `docs/plans/2026-12-21-task089-self-grow-plan.md` §9.
