---
title: "Security Gate 1 — TASK-088 self-change pipeline (fork PRs, classifier, self-tool zone)"
date: 2026-12-20
status: conditional
verdict: CONDITIONAL_APPROVE
spec_brief: sa brief TASK-088 (scratchpad); target spec docs/specs/2026-12-20-self-change-spec.md (section numbers checked, same as the brief)
design: docs/specs/2026-12-20-self-change-design.md
---

# Security Gate 1 — TASK-088 self-change pipeline

## Contents
- [1. Verdict](#1-verdict)
- [2. Focus items](#2-focus-items)
- [3. Conditions G1T088-01..17](#3-conditions)
- [4. Open questions OQ-1, OQ-2](#4-open-questions)
- [5. Reverse operations (spec 3.8)](#5-reverse-operations)
- [6. Checked, no finding](#6-checked-no-finding)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)
- [Owner decisions (2026-12-20)](#owner-decisions-2026-12-20) (appended after the owner's answers; the spec carries them in §6.1)
- [Re-check (2026-12-20)](#re-check-2026-12-20)
- [Re-check 2 (2026-12-20): §5.6 workflow and G1R-03](#re-check-2-2026-12-20-56-workflow-and-g1r-03)

## 1. Verdict
**CONDITIONAL_APPROVE.** The build can start once G1T088-01..17 are in spec §6.1 and built test-first. Feature switches stay `off` until every owner item (01, 02, 04, 05, 10, 13, 14) is signed and every probe passes: P-SC1..P-SC9 from the spec, plus P-SC3b and P-SC10..P-SC12 from this report.

There are five High findings:
- 01: a tainted run still publishes to a public repo.
- 02: on macOS, self tools inherit R-0.
- 03: the worker keeps registry egress.
- 04: write role plus token C can approve other people's PRs.
- 05: the emergency stops do not stop merges.

Owner decisions D1–D7 and Q1=b are not reopened. Four findings ask the owner to narrow them (01, 02, 04, 14).

The design gets these right:
- Fork flow plus `pull_request_target` from base. No PR checkout, the classifier judges itself from master, and approve and merge are bound to sha H.
- Token C never enters the gateway.
- Token B excludes `Assistant`.
- The host writes the marker.
- A self tool never runs in-process.
- Every spawn in `core/` already passes `env=`, so SELF_* values loaded by `load_env_file` ("environ.update(vals)") never reach a child exec env. `tests/test_secret_scrub.py` `test_every_spawn_in_core_passes_env_explicitly` scans `core/`, `tools/analysis` and `tools/CMD`, with a 2-entry `_ALLOW` for the launch/fwd re-exec. It therefore also covers the new `core/selftools/` and `core/code/selfpr.py`. Of the other in-process tool dirs, only `tools/screen/capture/tool.py` `_grab` spawns, and it passes an explicit `env=`.

GitHub platform behaviour below is stated as a probe to run, not as fact. No network check was made (USER_CONFIRMED_REMOTE: no).

## 2. Focus items
| Focus | Verdict | Ref |
|---|---|---|
| Bot credentials (A, B, C) or a model path that merges, approves, pushes master, or edits the classifier or ruleset | FAIL until 04, 06, 10 | Token C plus the write role can approve non-bot PRs |
| `pull_request_target` safety (no PR code, pinned actions, App key, injection) | PASS with 09 | |
| Marker forgery and taint downgrade | FAIL until 01, 06, 12 | |
| Tier bypass (renames, symlinks, modes, submodules, .gitattributes, LFS, binaries, paths, Unicode, case, counts) | PASS with 17 | §6 |
| Fork sync and the workflow-permission edge | PASS with 11; OQ-2 (a) | §4 |
| Self-tool sandbox, Linux bwrap | PASS for network, secrets, `/etc/employee` and writes; FAIL for resource exhaustion until 07 | |
| Self-tool sandbox, macOS | FAIL until 02 | R-0 |
| Prompt injection via tool output | PASS (wrap plus taint); tool-list text: 12 | |
| Public-repo leakage (PR body, branch, commit) | FAIL until 08 | |
| Token scrubbing and masking of SELF_* | PASS with 10 (shape check) | |
| Auto-deploy (held paths, rollback) | PASS with 17(d) | |
| OQ-1, OQ-2 | Recommendations in §4 | |
| Reverse operations table 3.8 | FAIL until 05, 15 | §5 |

## 3. Conditions
Each condition has a severity, evidence and a test or probe that proves it.

**G1T088-01 [High, owner: narrows D5] A tainted run must not publish.**
- Problem: spec 3.3 pushes to the public fork and opens the public PR before any human sees it. A tainted task only changes the tier. A Praw run steered by a web page can put internal text (Discord context, persona or overlay text) into `goal` and the code, and GitHub publishes it at once. The ship scan only matches exact secret forms (`core/code/service.py` `_scan` "reuse_set ... _forms(v)").
- Condition: `code_task` with `target:"self"` (new task or follow-up) returns `tainted_run` when `ctx.tainted`. This is the same pattern as `core/agent_tools/task.py:31` "an assignee never starts from tainted text" and `core/agent_tools/brainstorm.py:22`. Keep `code_tasks.tainted` and the marker as a second layer.
- Test: a tainted run gets `tainted_run`, no row is created, and the refusal is audited.

**G1T088-02 [High, owner] Self tools and the self-target worker run on Linux only.**
- Problem: on macOS, a sandboxed process reads the exec env of every same-uid process through `KERN_PROCARGS2`, and no SBPL change closes it (`docs/security/2026-11-29-gate1-task060.md:28`, `2026-11-29-gate1-task062.md:52` P5, `2026-11-29-gate2-task061.md:57`). That env holds MCP children's tokens, token B among them (R-0).
- Why the existing acceptance does not cover this: R-0 was accepted for human-approved artifacts and for code tasks aimed at org repos. An auto-tier self tool has no human review, and the self target publishes to a public repo. Masking can be beaten by encoding the value.
- Condition: on `sys.platform == "darwin"`, the self-tool handler and discovery return `sandbox_unavailable`, and `target:"self"` is refused `not_configured`. The only exception is a signed owner acceptance recorded in setup.md §12, read as a separate setting.
- Probe: P-SC5 adds a procargs canary on Linux (expect not read). On macOS it asserts the refusal instead of a sandbox run.
- The VPS stays a valid host: `constraints/artifact-worker.toml:10` `linux_x86_64` is pinned, so the pin check in `service.py` "worker_pin_mismatch" passes on Linux.

**G1T088-03 [High] The self-target worker has no registry egress.**
- Problem: `core/jobs/kinds/code_task.py:56` gives the worker `hosts=PY_HOSTS + NPM_HOSTS`, and `core/code/prompts.py:14` tells it to use them. Package content and install scripts are untrusted input that spec 3.4 never counts as taint ("worker reads do not taint"). That breaks anti-goal 4 by way of the auto tier.
- Condition: for `self_target`, the SandboxSpec has `hosts=()` (only the API forward), and SELF_NOTE says "no network".
- Test: assert the spec built for a self job.

**G1T088-04 [High, owner: narrows D2 "write"] Lower `Labworkspace309` to read, not write.**
- Problem: token C has Pull requests RW. With a write role it can APPROVE PRs the bot did not author, and that approval counts toward the 1 required approval. It can also PATCH bodies of foreign PRs, and any other credential of the account can push upstream branches. This contradicts D1 "no token the bot holds can ... approve" and anti-goal 1.
- Why read is enough: opening a PR from a fork into a public repo needs no write role, and approvals from read users do not count.
- Condition: owner prerequisite 4 lowers the account to read (triage only if P-SC1 fails on read). P-SC1 runs with the final role.
- New probe P-SC3b: token C APPROVE on a PR by another account does not satisfy the ruleset. Token C PATCH on a foreign PR is refused.
- Also P-SC3: `GET /repos/Lab-Work-Space/Assistant/collaborators/Labworkspace309/permission` returns read, the org membership role is `member`, and no team grants maintain or admin.

**G1T088-05 [High, owner for the D7 text] Emergency stops must stop merges.**
- Problem 1: D7 says "turn off the Actions approval setting". That setting only governs `GITHUB_TOKEN`, and the App approves, so it stops nothing.
- Problem 2: the fallback in spec 5.6 step 5, `PUT /pulls/{n}/merge`, does not depend on `allow_auto_merge`.
- Problem 3: `code.self_enabled off` does not halt a PR that is already approved.
- Conditions:
  - (a) Before approving, the classifier reads `GET /repos/{repo}` `allow_auto_merge`. If it is false, the verdict is `pending` with reason `auto_merge_off`, followed by the undo.
  - (b) The D7 and setup text lists three stops: `allow_auto_merge` off, disable the self-classify workflow, suspend the App installation. Remove the Actions-approval item.
  - (c) When `code.self_enabled` turns off, the watcher PATCHes every open self PR's body without the marker (token C, the existing update call in spec 5.4). The `edited` run then gives `marker_missing`, which means founder plus undo. This needs no draft API and no new trigger type.
  - (d) If `allow_auto_merge` is missing from the `GET /repos` response, treat it as off (fail closed).
- Probe P-SC10: each stop, applied with a clean auto PR waiting, leaves the PR unmerged. This includes the case where `allow_auto_merge` is missing from the response.

**G1T088-06 [Medium] Never adopt a PR the bot did not open.**
- Problem: spec 5.4 find/create checks the head repo but not the PR author. Branch names are predictable and the fork is public, so anyone can open `head=Labworkspace309:ai/...` first. The host would then adopt that PR and PATCH a marker into it.
- Condition: find, create, update, close and the watcher require `user.login == "Labworkspace309"`. Otherwise the task fails with `self_pr_foreign` and nothing is PATCHed.
- Test: a fake find result authored by someone else.

**G1T088-07 [Medium] Bound self-tool memory and disk.**
- Problem: SandboxSpec has no memory field (`core/sandbox/__init__.py` SandboxSpec), and `launch.py` sets only CPU, FSIZE, NOFILE and CORE. The unit's `MemoryMax=2600M` (`deploy/employee.service:34`) covers the whole bot, so one tool can OOM the bot. `run` is a host bind under the data dir, and `fsize_mb=16` limits each file, not the total, so the tool can fill the SQLite disk.
- Condition (Linux): HOME and TMPDIR are a bwrap `--size 64MiB --tmpfs` (both options are already in `ALLOWED_OPTS`, `core/sandbox/linux.py`) instead of a host bind. RLIMIT_AS is 512 MiB, set in the runner or `fwd.py`.
- Probe P-SC5: allocate 3 GB, write 100 × 16 MB, fork-loop. The bot stays healthy and the data disk is unchanged.

**G1T088-08 [Medium] Keep internal data out of the public repo.**
- What is public today, in `prompts.pr_body`, `clean()` = `mask_secrets` only (`core/code/prompts.py:33-35`): the goal, the summary and a test tail of up to 2500 characters. The tail can hold local paths such as `/Users/<name>/`.
- The commit title comes from the goal (`code_task.py` "title = summary["title"] or K.clean_title(v.goal...)") and is never scanned: `_scan` uses `--format=`.
- git `ENV` sets no `TZ` (`core/code/git.py:24-27`), so commit dates show the host's offset (global rule 18).
- PR refs (`refs/pull/N/head`) cannot be deleted.
- Conditions, for self rows:
  - scan the commit messages (`--format=%B`), the branch, the PR title and the PR body against the reuse_set forms
  - mask email, phone and 13-digit national IDs, and scrub home paths, in title, body and commit message
  - commit with `TZ=UTC`
  - the request reply (new string) tells the Founder that the goal and code become public
  - a scan hit refuses the push, and S-text advises rotation
- Test: each with a planted marker.

**G1T088-09 [Medium] Keep the App token away from parsing, and stop workflow-command injection.**
- Problem: in spec 5.6 the App token, which can merge any approved PR, sits in the same step that parses attacker data. Git file names can contain newlines, so a script that prints them can emit `::` workflow commands.
- Conditions:
  - Step 1 classifies with `GITHUB_TOKEN` (read) only. It writes outputs `verdict` (`^(auto|founder|pending)$`), `head` (`^[0-9a-f]{40}$`) and `reasons` (`^[a-z_,]+$`), and step 2 re-checks each against its regex.
  - Step 2 mints the App token after step 1 and acts on that output.
  - The script never prints PR-derived strings, only tokens and counts.
  - `skip-token-revoke` is not set.
  - Action shas are re-verified at Gate 2 (the brief already notes this).
- Test: a filename containing `\n::stop-commands::x` changes no output.

**G1T088-10 [Medium, owner checklist] Token shape and account hygiene.**
- Problem: the spec 3.1 step 4 precheck (length ≥ 12, distinct) accepts a classic PAT.
- Condition: SELF_FORK_TOKEN and SELF_PR_TOKEN must start with `github_pat_`, and MCP_GITHUB_TOKEN must too whenever `code.self_enabled` is on. Otherwise `not_configured`.
- Owner checklist before the switch goes on:
  - the classic PAT gives 401 on both the dev Mac and the VPS (the VPS token was never checked)
  - list and remove `Labworkspace309` SSH keys, other PATs, OAuth or App authorisations, and `gh` CLI logins on hosts
- Test: the prefix check.

**G1T088-11 [Medium] For self rows, the worker may not touch `.github/` at all.**
- Problem: `core/code/checks.py:12` `_CI` covers `.github/workflows` and `.github/actions` but not `.github/scripts/`, where the classifier code lives. Token A's missing Workflows permission does not cover it either. The design non-goal says the bot never changes workflows in any tier.
- Condition: for self target, `path_rule` returns `ci_change_refused` for any `.github/` path. `pyproject.toml` and any `conftest.py` stay founder tier because they are outside the zone.
- Test.

**G1T088-12 [Medium] Bound tool-list text and list every taint carry-over.**
- Problem: spec §6 says self-tool text is "limited to 300 characters". `input_schema` strings may each be 200 characters, up to 16 KiB in total (`core/artifacts/manifest.py:17-18`, `check_schema`). That text enters every Praw run's tool list without tainting it.
- Conditions:
  - Auto tier (classifier and discovery) caps the `input_schema` JSON at 2048 bytes.
  - S1 posts the tool name and description to HQ.
  - Spec 3.4 adds a table of every store a tainted run can write that a later untainted Praw run reads (global rule 7): reminders (1 tainted create allowed, `core/reminders/service.py:194`; fires as a scheduled trigger, refused by step 6), tasks (refused, `task.py:31`), memory, knowledge and file library (reads taint), lessons (human approval), self-tool descriptions (this cap). Each entry has a test reference.

**G1T088-13 [Low, owner] Required check source and fork hygiene.**
- Owner settings:
  - the ruleset's required check `test` is pinned to the GitHub Actions integration
  - the fork has Actions disabled, no collaborators and no deploy keys
- Probe P-SC11: a `test` check run or status created in the fork for head H does not satisfy the upstream rule.

**G1T088-14 [Low, owner: Q1=b detail] Admin bypass is PR-only.**
- Condition: the bypass actor entry uses `bypass_mode: pull_request`, so admins cannot push directly to master, force-push or delete it. Apply it only after P-SC3 shows `Labworkspace309` is no longer an effective admin.

**G1T088-15 [Low] Reverse gaps.**
- Problem: `/code cancel` and watcher (b) close the PR but leave the fork branch public. A closed PR can then be reopened, which re-runs the classifier and allows an untracked auto merge.
- Conditions:
  - Cancel, and watcher (b), delete the fork branch with token A through the host REST client: `DELETE /repos/Labworkspace309/Assistant/git/refs/heads/{branch}`, with `branch` fullmatching `BRANCH_RE`. Use REST, because `push_argv` refuses delete refspecs.
- Probe P-SC12: after the delete, the closed PR cannot be reopened.
  - The watcher alerts HQ if a row in `closed` or `cancelled` shows `merged`.
  - Add the rows in §5.

**G1T088-16 [Low] Display text.**
- Problem: S3 renders the changed paths, which are PR filenames (any characters, Cf bidi, markdown links), through `prompts.clean`, which strips neither.
- Conditions:
  - Remove Cc/Cf characters and escape markdown on S3 paths, or show them as code spans with backticks removed.
  - Neutralise `<!--` and `-->` in worker text in the PR body, so it cannot hide content from reviewers.

**G1T088-17 [Low] Classifier and discovery robustness.**
- (a) `len(files) == changed_files`, else founder (`files_mismatch`).
- (b) The `tools` and `self` tree entries at H are mode `040000`, type `tree`.
- (c) No `re.IGNORECASE` on path or name regexes. Test with `ſ` (U+017F) and `K` (U+212A).
- (d) Discovery never raises: each dir is wrapped, tested with bad TOML and with 16 KiB of deep nesting. A broken tool then cannot fail the health check and pause auto-deploy.
- (e) The watcher accepts an `auto` comment only if the PR has a non-dismissed App APPROVED review on `pushed_sha`; otherwise it treats the verdict as founder and still posts S3.

## 4. Open questions
- **OQ-1 (deploy log read): do not grant read access to `deploy.jsonl`.** Pip output tails go there (`deploy/autodeploy.py` "venv_fail(t, "pip", tail=out...")"), and it is a root-owned 0750 directory. If exact reasons are wanted:
  - autodeploy (held path, manual deploy) writes a status file of fixed tokens, `{sha, outcome, reason, ts}`, mode 0644
  - the bot reads it with O_NOFOLLOW and a 4 KiB cap, checks each field against a regex, and never passes it to a model
  - default: S8 `not_live`
- **OQ-2 (fork sync): choose (a), a human clicks Sync fork.** Option (b) is acceptable only with all of these: G1T088-11 in place, the fork's Actions disabled (13), and token A still fork-only with ≤ 90 days expiry.
  - Reorder the prerequisites: merge and deploy the classifier (prereq 5) before forking (prereq 2). Otherwise the fork is behind on a workflow file on day one and every first push needs a manual sync.

## 5. Reverse operations
Global rule 3. Spec 3.8 is sound for the switches, persona deny, PR close and the classifier undo, and none of them grants more than the state before. Add these rows:
- **Fork branch:** delete on cancel or close (15).
- **Open auto PR when the switch goes off:** convert to draft (05c).
- **App:** suspend the installation (05b).
- **Admin bypass:** remove the bypass actor.
- **Role change:** restore the previous role (owner).
- **Published content:** no reverse. A PR ref is permanent, so a leaked secret means rotation.

There is no per-tool kill without a deploy; `tools.self.enabled` is global. This is accepted (Low).

## 6. Checked, no finding
- **Linux self-tool sandbox:**
  - `--unshare-pid`, `--unshare-net`, a fresh `/proc`
  - `/etc` only through `ETC_RO`
  - `/etc/employee`, `/home` and `/proc` refused by `_LIN_TREE`
  - `NPROC` 128 (`core/sandbox/linux.py`)
  - So no network, no reads from `/etc/employee` and no access to host procargs.
- **macOS file reads:** limited to the allowlist (`core/sandbox/macos.py` `_TEMPLATE`). The open issue is procargs only (02).
- **Tier paths:** `fullmatch` on `^tools/self/<name>/(manifest.toml|tool.py|cases.json)$`, with `previous_filename` checked too. Each case has a reason:
  - renames: `rename`
  - symlinks, exec bit and submodules: mode `100644` from the trees API
  - `.gitattributes` and LFS: outside the zone
  - more than 20 files: `too_many_files`
  - files over 64 KiB: `too_large`
  - deletions: `partial_delete` and `mixed_delete`
  - binary files: blobs ≤ 64 KiB, parsed as data or run sandboxed
- **Merge drift:** without strict up-to-date branches, the merged tree can differ from the judged tree. The difference stays inside the zone, and a manifest that gains grants is skipped (`needs_grants`).
- **Marker:** the host appends it last, `employee-self` is neutralised case-insensitively, the classifier counts exact ASCII, and the head sha is bound.
- **Masking:** `github_pat_` and `gh[pousr]_` regexes (`core/functions/logs/masking.py`) plus `add_exact`. git uses a per-call 0600 credential file (`core/code/git.py` `_cred`).
- **Browser tool:** no persistent GitHub login; it launches an ephemeral Playwright profile (`tools/browser/chrome/child.py` `launch`).
- **Auto-deploy:**
  - an auto-tier change never touches a held path (`deploy/autodeploy.py` `HELD`, `held()`)
  - root runs no tree code; the venv and checks run as `employee`
  - a failed health check rolls back
- **CI on fork PRs:** a read-only token and no secrets, so tool code run by the core test is contained even if the sandbox is escaped.

## 7. Residuals
- **R-1:** the marker is unauthenticated. Its integrity rests on every `Labworkspace309` credential (04, 10), including the human web session used for Sync fork.
- **R-2:** auto-merged master content under `tools/self/` is bot-written and not human-reviewed, so "master content is reviewed" in D5 is true only outside the zone.
- **R-3:** each auto merge restarts the production bot (at most 10 per day).

## 8. Missing context and audited files
- Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/`.
- Brief rule 31 is now global rule 3 after the 2026-12-19 consolidation.
- Book index stale: it lists PRs #7–#9 as open, but they are merged (`bccfb05`).
- Read: the design, the sa brief, spec headings, `core/config.py`, `core/agents/engine.py`, `core/discord/threads.py`, `core/discord/client.py`, `core/gate/reply_gate.py`, `core/agent_tools/task.py`, `core/reminders/service.py`, `core/sandbox/{__init__,linux,macos,launch,pyrun}.py`, `core/artifacts/{manifest,checks}.py`, `core/code/{service,git,checks,prompts}.py`, `core/jobs/kinds/code_task.py`, `core/functions/logs/masking.py`, `deploy/autodeploy.py`, `deploy/employee.service`, `.github/workflows/ci.yml`, `mcp/github/server.toml`, `tests/test_secret_scrub.py`, and prior gates 060, 061, 062 and 085.

## Owner decisions (2026-12-20)
Recorded by the owner after this gate. Source: the design doc "Owner decisions" section and the spec status line. The spec now carries them in §6.1 and §6.2 (`docs/specs/2026-12-20-self-change-spec.md`).
- **01 accepted:** a tainted run is refused (`tainted_run`), with no row and no PR. Narrows D5.
- **02 accepted:** self tasks and self tools run on Linux only. macOS gives `not_configured` / `sandbox_unavailable`.
- **04 NOT accepted:** `Labworkspace309` keeps the **write** role. This is an owner-accepted risk. Compensating control: a `pull_request_review` workflow (no PR code checkout) in which the App dismisses every review submitted by `Labworkspace309` on any PR. Probe P-SC3b is changed to: "a Labworkspace309 approval is dismissed before it can satisfy the ruleset; token C PATCH on a foreign PR is refused or detected." **Gate 2 must verify this control**, including that the workflow receives the App secret for a fork-PR review and that the environment branch policy admits it (see spec §5.6b). Doubt to check first: a `pull_request_review` run may take the workflow file from the PR's merge ref, which would let a PR alter the guard; the control holds only if the base-branch copy runs.
- **OQ-1 decided:** the deployer writes a short status file of fixed tokens; the bot never reads `deploy.jsonl`. Held-path change to `deploy/autodeploy.py` and install; manual deploy.
- **OQ-2 decided:** option (a). A human clicks "Sync fork"; token A never gets Workflows.
- **05 decided:** three stops: `allow_auto_merge` off, disable the self-classify workflow, suspend the App. The classifier checks `allow_auto_merge` (missing = off) and returns `pending` with `auto_merge_off`. The Actions approval item is removed from D7.
- **10, 13, 14:** owner checklist items as this gate states them (`github_pat_` prefix; classic PAT revoked and 401 on Mac and VPS; account hygiene; required check `test` pinned to the Actions integration; fork with Actions disabled, no collaborators, no deploy keys; admin bypass in `pull_request` mode, applied only after `Labworkspace309` is no longer admin).
- Not decided by the owner in this step: none of the 17 conditions is left open. Condition G1T088-04 is accepted as a risk with the control above, not as a fix.

## Re-check (2026-12-20)
Narrow re-check of the spec delta `89f79d4..c23b28d` (`docs/specs/2026-12-20-self-change-spec.md`) and plan `docs/plans/2026-12-20-task088-self-change-plan.md`. Verdict unchanged: **CONDITIONAL_APPROVE**, with G1T088-04 reopened. Build may start, except T88-32 (`self-review-guard.yml`), which is withdrawn. The frontmatter is left as it was because this re-check may only append. The main thread should keep `status: conditional`.

**Owner decision (2026-12-20):** option (ii) chosen (CODEOWNERS plus `require_code_owner_review`, R.3); `Labworkspace309` keeps write; option (iv) declined. This supersedes the 04 control in "Owner decisions" above, which the re-check had already reopened.

### R.1 Findings
| ID | Sev | Evidence | Problem | Remediation |
|---|---|---|---|---|
| G1R-01 | High | spec §5.6b (YAML `on: pull_request_review`, `environment: self-merge`) | In the attack case, a fork PR approved by `Labworkspace309`, the run gets no secrets and only a read-only `GITHUB_TOKEN`. The `self-merge` branch rule is matched against `GITHUB_REF=refs/pull/N/merge`, so the job is refused. Both of these facts are documented. Which copy of the workflow file runs is undocumented; assume the worst case, the merge commit, which the PR controls. Even a working dismissal runs after the approval, and a scripted approve-then-merge, or auto-merge already enabled, beats it. Owner decision 04 therefore has no compensating control. | Replace it with the platform rule in R.3. Delete §5.6b and T88-32. |
| G1R-02 | Low | spec §6.2 P-SC3b "token C PATCH on a foreign PR is refused or detected" | The condition is weaker than the original. With write access the PATCH succeeds, and nothing in the spec detects it. | State it as a residual of write (R.2 W3). Do not claim detection. |
| G1R-03 | Low | spec §5.6 auto steps 4 then 5; §3.5 (a) vs (c) | The `PUT /merge` fallback, or a fast auto-merge, can merge the PR before step 5 writes the comment. Watcher (a) then closes the row with `tier` NULL, and S1 is never posted, so the G1T088-12 HQ notice of a new self tool is lost. | Keep the order. In watcher (a), when `tier IS NULL` and a merged file matches `tools/self/`, post S1 from the manifest at `merge_sha`. (Moving the comment before auto-merge would leave a stale `auto` comment whenever step 4 fails.) |
| G1R-04 | Low | spec §5.6 YAML: one job `classify` with steps | G1T088-09 is met as written, but the steps share a runner and a workspace, and runner users have sudo. `act` runs the script from the workspace that `decide` used, and the job-level environment exposes the key to the whole job. `act` also parses API data (reviews, comments), so "never parses attacker data" overclaims. | Use two jobs. `decide` has no environment and reads with `GITHUB_TOKEN`. `act` has `needs: decide`, `environment: self-merge`, a fresh sparse base checkout, and re-runs the regex checks. `act` reads only ids, logins and states from the API and never prints them. |
| G1R-05 | Low | spec has `### 6.2 Probes` twice (second at "P-SC1 to P-SC5 are kept exactly as written") | The second block contradicts the amended P-SC3, P-SC3b and P-SC5. | Merge the two blocks into one §6.2. |
| G1R-06 | Low | spec §3.8 | The G1T088-15 "add the rows" item is only partly done. Three rows are missing: admin bypass removal, role restore, and "published content: no reverse" (that text is only in §6). The new R.3 control also needs a row. | Add the rows, including the R.3 row below. |
| G1R-07 | Low, probe | spec §5.6 "Pre-check in `decide`" | It is unverified that `GET /repos` returns `allow_auto_merge` to a read-only `GITHUB_TOKEN`. If the field is missing the check fails closed (safe), but auto tier would never fire. | In P-SC10, assert the field is present for the `decide` token. Otherwise read it in `act`. |

Check 1, condition text in §6.1 against §3:
- G1T088-01, 03, 05, 06, 07, 08, 10, 11, 13, 14, 15 (rows aside, G1R-06), 16 and 17 keep their meaning.
- G1T088-02 is stricter: the macOS exception was dropped.
- G1T088-09 is stricter in its `reasons` regex.
- G1T088-05c uses the marker strip. That matches the condition text; my §5 row "convert to draft" is superseded.
- G1T088-12 is at risk through G1R-03.
- G1T088-04 is reopened (G1R-01, G1R-02).
- I read every line the delta removed (`git diff 89f79d4 c23b28d`, lines starting `-`). Each one is either kept elsewhere in the spec or replaced by a stricter rule:
  - the token-distinct check, `refuse` tokens, route table and self-tool env are at §3.1, §3.2 and §3.6 step 6
  - the `github-actions[bot]` trust is replaced (check 2a)
  - the verdict rule is at §5.7
- One stale line remains: §3.6 "the sandbox write list holds only `run`" now has `write=()`. Doc nit.

Check 2:
- (a) **App login as the trust key: accepted, and better than `github-actions[bot]`.** With write, any credential of `Labworkspace309` that can write contents can push a branch carrying a workflow whose `GITHUB_TOKEN` posts as `github-actions[bot]`. Only holders of the environment-protected key can post as the App. One addition: also compare `user.id` with a configured numeric bot id (`SELF_APP_BOT_ID`), because a slug follows App renames.
- (b) **Decide/act split:** see G1R-04.
- (c) **Comment last:** sound for the G1T088-17e race, but see G1R-03.
- The classifier itself is unaffected by G1R-01. `pull_request_target` runs with `GITHUB_REF` set to the base branch, so `self-merge` (master only) admits it.

### R.2 Review-guard options
W lists what `Labworkspace309` with write can still do under every option except (iv). The token C items rely on the PR RW permission; whether token C (Contents R) can merge or enable auto-merge is probe P-SC3c.
- **W1.** Approve any PR it did not author (token C).
- **W2.** Merge any PR whose rules pass, and enable auto-merge on any PR (any credential that can write contents, such as the web session).
- **W3.** Edit, close or reopen any PR (token C).
- **W4.** Push non-master upstream branches, including workflow files (web session). Push-triggered runs get repository-level secrets and the default `GITHUB_TOKEN`. `self-merge` secrets stay out because of the master-only branch policy.

| Option | Holds for fork PR | Race | Residual |
|---|---|---|---|
| (i) unprivileged `pull_request_review` plus privileged `workflow_run` (base file, secrets, `GITHUB_REF` is the default branch, no checkout, re-read via API) | Unverified | Yes | Three points are undocumented; assume the worst case for each. The trigger file may be read from the PR merge commit, so the PR could delete or rename it and no `workflow_run` would fire. A first-time fork contributor's run may wait for approval. `workflow_run.pull_requests` may be empty for fork PRs. Even if all three work out, the dismissal lands after the approval, so the option is out on the race alone. W1-W4. |
| (ii) ruleset `require_code_owner_review` plus `.github/CODEOWNERS` owned by both Founders, with ownerless zone-file patterns | Yes. The platform enforces it at merge, and CODEOWNERS is read from the base branch. | No | The approval counts only on a PR whose every changed file is an ownerless zone file. Such a PR, from any author, skips the classifier but still needs: required check `test` (§5.9 zone guard, auto rules, sandbox run), discovery's auto rules (§3.6), and a write holder to merge. Its blast radius is the auto tier's, without the marker, taint check or S1. Rename handling is probe (5). W1 is limited to zone-only PRs; W2-W4 remain. Bonus: a fooled classifier cannot merge a non-zone PR. |
| (iii) scheduled sweep with App dismissal | Yes | Yes. Cron runs at most every 5 min and can be delayed or dropped. | Detection only. W1-W4. |
| (iv) read role (original G1T088-04) | Yes (platform: approvals from read users do not count) | No | Not W1 (the approval does not count), not W2, not W4, not W3 on others' PRs. Blocker: unverified whether a fine-grained PAT of a read collaborator can open a fork-to-upstream PR. Community reports describe fine-grained PATs failing at this even with write, which is already P-SC1's risk. Probe: run P-SC1 at read. Fallback: triage, whose approvals also do not count. The owner rejected this option. |

### R.3 Recommendation: (ii); keep (iv) on offer
This replaces §5.6b. No workflow and no code; it is owner configuration plus a test (global rule 22: use the platform's own enforcement).

Replacement text for G1T088-04 (High, owner: keeps write; compensating control is platform-enforced):
1. Commit `.github/CODEOWNERS` to master, through a Founder PR, with exactly these lines. Later lines win, and an ownerless line leaves the path unowned.
   ```text
   * @Pakawat-Tan @bhubadinn
   /tools/self/*/manifest.toml
   /tools/self/*/tool.py
   /tools/self/*/cases.json
   ```
2. In ruleset `master-protection`, set `require_code_owner_review: true` and keep required approvals at 1.
3. Test `tests/test_self_workflows.py::test_codeowners_exact` (global rule 5) asserts:
   - the file has exactly these lines
   - each zone pattern matches the fixture paths `tools/self/echo/{manifest.toml,tool.py,cases.json}`
   - `tools/self/README.md` and `tools/self/x/conftest.py` stay owned
4. Reverse row for §3.8: revert CODEOWNERS or the rule through a Founder PR. This returns to the pre-gate state, where a `Labworkspace309` approval counts everywhere, so `code.self_enabled` must be off first. Test: P-SC3b (1).

Replacement probes:
- **P-SC3:** unchanged (write, not admin or maintain).
- **P-SC3b:**
  1. `GET /repos/Lab-Work-Space/Assistant/codeowners/errors` returns `[]`.
  2. A fork PR from a test account touching `core/`, approved by `Labworkspace309`, stays BLOCKED. A Founder approval then unblocks it.
  3. The same PR touching only `tools/self/x/tool.py` is mergeable. This documents the residual.
  4. P-SC2 re-run: an App approval still satisfies the rule on a bot auto PR.
  5. A rename from `core/a.py` to `tools/self/x/tool.py` with a `Labworkspace309` approval stays BLOCKED.
  6. A PR that edits `.github/CODEOWNERS` needs a Founder approval.
  - Why 5 matters: if ownership follows only the new path, a rename of a `tests/` file into the zone would delete that test on a `Labworkspace309` approval, and CI would still pass.
  - If 1, 2, 4, 5 or 6 fails, the control is not in place and `code.self_enabled` stays off.
- **P-SC3c:** token C gets 403 on `PUT /pulls/{n}/merge` and fails on `enablePullRequestAutoMerge`. If either succeeds, the case returns to security.

Edits for the document agent:
- spec: §1 and §2 (remove the review guard), §3.8 (rows, G1R-06), §3.9 (account line, edge-case row), §5.6 (G1R-03, G1R-04), §5.6b (replace with the text above), §6.1 G1T088-04, §6.2 (G1R-05, P-SC3b, P-SC3c).
- plan: §4 row 04, T88-32 (becomes owner config plus `test_codeowners_exact`), §5 held list, §6 O-3, §8.1, §9.

## Re-check 2 (2026-12-20): §5.6 workflow and G1R-03
Scope: spec §5.6 YAML and rules (two jobs `decide`/`act`, written by the document agent from G1R-04), the G1R-03 open items in §3.5a, and `SELF_APP_BOT_ID` (§3.5c, §5.3). Read: `.github/scripts/self_classify.py` (pure `decide()` and `emit()` only; `__main__` exits 1) and `.github/CODEOWNERS` on branch `self-change-design`. Spec line numbers are after the §3.5a edit below; each one also has a quoted anchor. Platform behaviour is listed as a probe, not as fact.

**Verdict: CONDITIONAL_APPROVE.** None of the gaps lets a PR that was never `auto` at head H get an approval. They let state left over from an earlier `auto` (an approval or auto-merge) outlive a stop, or let a stop be bypassed. **G1R2-01..04 block the T88-31 build**, because the YAML and the act contract freeze once they are human-merged (plan, "freeze the contract before T88-31"). G1R2-05..09 can be fixed in the same pass.

### R2.1 Findings
| ID | Sev | Spec line (anchor) | Problem | Required change | Test / probe |
|---|---|---|---|---|---|
| G1R2-01 | Medium | 576 `needs: decide`; 605 "re-checks the three values against the same regexes, and only then acts"; 635 "Any API failure: best-effort undo" | If `decide` fails or times out (API error, `decide_error` exit), `act` is skipped. Approvals and auto-merge from an earlier `auto` run at the same head then survive the event that should have undone them. Example: the stop-switch body PATCH (§3.5) runs once per PR and is never retried. The spec also does not say what `act` does when its regex re-check fails. | `act` gets `if: ${{ !cancelled() && needs.decide.result != 'skipped' }}`. Rule: if `needs.decide.result != 'success'`, or any of the three values fails its re-check, `act` runs the undo only (disable auto-merge, dismiss App approvals, no label, approve or comment) and exits 1. | `tests/test_self_classify.py::test_act_invalid_input_undo_only` (fake API; an empty, `auto\n` or `AUTO` value calls dismiss and disable and never approve). `test_classify_yaml_matches_5_6` asserts the `act` `if:`. Probe: force `decide` to exit 1 on a test PR that holds an App approval; the approval is dismissed. |
| G1R2-02 | Medium | 628 "1. Re-GET the PR. Abort as pending if `head.sha != H`." | A write holder, including the `Labworkspace309` web session (R.2 W-class), can re-run only `act` of an old run. GitHub then appears to reuse the earlier `decide` outputs (probe). The only freshness check is the head sha, so an old `auto` re-approves and re-enables auto-merge after a change that keeps the head: the stop-switch marker strip (05c), a base change, or `allow_auto_merge` turned off. | One rule: `act` reads the default runner variable `GITHUB_RUN_ATTEMPT`. When it is not `1`, `act` runs the undo only. No YAML change and no fourth output, so "exactly three outputs" (605) stays. Recovery is a fresh PR event (for example the host body PATCH), never a re-run. | `test_act_rerun_attempt_mismatch_undo_only`. Probe (P-SC8 add): on a test PR, re-run `act` alone after the marker strip; no approval appears. |
| G1R2-03 | Medium | 631 step 4 "On a \"clean status\" error, App `PUT /pulls/{n}/merge`"; 624 "Pre-check in `decide`" | Stop (1), `allow_auto_merge` off, is read only in `decide`. Turning it off sends no PR event. If the GraphQL error mapping is loose, a "not allowed" error in step 4 reaches `PUT /merge`, which merges at once and bypasses the stop. G1R-07 is also still open, and "the read moves to `act`" would change the contract after the freeze. | Decide it now: **`act` is the only reader.** The `decide` job does not call `GET /repos`; it passes `True` as `auto_merge_allowed`, so the pure `decide()` and its 05a/05d tests stay as built. On an `auto` verdict, `act` reads `GET /repos` with the App token before step 2. If the value is not exactly `true` (missing counts as off), `act` switches to `pending`, adds `auto_merge_off` to the reasons in the comment, and runs the undo. `PUT /merge` is allowed only for the one clean-status error, matched by a pinned string or type in one constant. Any other error means undo and exit 1. This closes G1R-07: P-SC10 asserts the field for the App token. Spec 624 "Pre-check in `decide`" is rewritten to match. | `test_put_merge_only_on_clean_status` (another error string gives no PUT); `test_act_auto_merge_off_at_act_time` and `test_act_auto_merge_missing_is_off` (no approve, no PUT, comment says pending with `auto_merge_off`); G1T088-05 in §6.1 names these. P-SC10: record the exact clean-status error text as the fixture. |
| G1R2-04 | Medium (blocks operation; fails closed) | 311 "Environment `self-merge`: deployment branches master only"; 299 "Emergency stop, three stops"; 854 P-SC8 | `Lab-Work-Space/Assistant` is public. Since 2026-12-02, GitHub blocks `pull_request_target` by default in public repos unless an Actions event policy allows it (changelog 2026-11-02 and the 2026-09-17 workflow execution protections GA; read by a fetch summariser, so treat it as a probe). With no policy the classifier never runs (S10 at 30 min). The likely quick fix, allowing the trigger for every workflow, would re-open it to any future workflow. | §3.9: an owner prerequisite for an event policy that allows `pull_request_target` only for the file `.github/workflows/self-classify.yml` (workflow-file targeting). No actor allowlist: it would drop a Founder's `edited` run and its undo. §3.8: a reverse row for the policy (remove it, then re-add it). It is not a fourth stop: with the policy removed no run fires, so the undo does not fire either, and a PR that is already approved with auto-merge on still merges. The owner's three stops stay as they are. The workflow `branches: [master]` and the environment branch rule both need master to be the default branch (2025-11-07 change: `pull_request_target` evaluates environment rules against the default branch). | P-SC8 add: (a) the policy read-back shows only that file; (b) a bot PR gets a `self-classify` run; (c) a second test workflow on `pull_request_target` is blocked. P-SC10 add: with the policy removed, a clean auto PR that is not yet approved gets no run and stays unmerged. |
| G1R2-05 | Low | 605 "The script never prints PR-derived strings"; plan T88-31 test list | The no-print guarantee and `test_stop_commands_filename_changes_no_output` cover only the pure `decide()`. The fetch layer and the `act` layer do not exist yet. An unhandled exception prints a traceback that can carry API strings, such as a file name holding `::` commands. The plan's "order, `commit_id`, fallback" checks cannot come from parsed YAML. | The `decide` and `act` modes wrap `main` in a catch-all that prints only a fixed token or the exception type and exits 1, with no traceback (global rule 14). T88-31 adds a fake-API test of the script modes. | `test_mode_exception_prints_no_api_text` (a fake API returns a file name with `\n::stop-commands::x` and raises; stdout and stderr contain neither). `test_act_order_and_sha_binding` (fake API records the call order and asserts `commit_id`, `expectedHeadOid` and the merge `sha` equal H). |
| G1R2-06 | Low | 549 `permissions:` (workflow level); 586-591 `create-github-app-token` | Both jobs inherit `pull-requests: read`, which `act` does not need. The App token gets `contents: write` (needed for merge). It is safe only if the App is not a ruleset bypass actor and the token stays repo-scoped. | Workflow `permissions: {}`. `decide`: `contents: read, pull-requests: read`. `act`: `contents: read`. The app-token step sets no `owner:` or `repositories:` input (the default is the current repo). §3.9: the App is not a bypass actor and is installed on `Assistant` only. | `test_classify_yaml_matches_5_6` asserts per-job permissions and no `owner`/`repositories` input. P-SC3 read-back: the ruleset bypass list has no App. |
| G1R2-07 | Low | 605 regexes written `^(auto\|founder\|pending)$` etc.; 633 "dismiss each APPROVED review" | (a) With Python `re.match`, `$` accepts a trailing `\n`. The script's `emit()` uses `fullmatch`, but the spec does not require `fullmatch` in `act`. (b) The undo reads reviews. Without pagination, an App approval on page 2 survives. | (a) Say "fullmatch" for both jobs. (b) The undo pages through every review (`per_page=100` until empty) and every auto-merge state read. | `test_act_invalid_input_undo_only` covers `auto\n`. `test_undo_paginates_reviews` (App approval on page 2 is dismissed). |
| G1R2-08 | Low | 183 (was "Open items, not specified by Gate 1") | G1R-03 gaps: no dedupe record, no failure path, no tier rule. A merge with `tier` NULL is also the mark of the §5.6b zone-only residual (a human-merged PR), so an "auto tier" S1 would be false there. | **Edited in the spec by this re-check** (§3.5a fast-merge bullet). Tier is `auto` only when the App approval on `pushed_sha` exists, else NULL with "merged without classifier verdict". The name comes from the regex path. A failed read still posts, with `(manifest unreadable)`. A whole-tool delete posts nothing. Dedupe uses an existing audit action and field (`decide`/`tier`, `new_value='fastmerge:'+merge_sha`, rule 18 lines 460-466). It is at-least-once: the fast-merge step runs before the status write in (a), and it posts, then audits, then commits. No reader may parse `decide/tier` values as `<verdict>:<reasons>`; T88-11 is not built yet, and there is none today. | `tests/code/test_self_watcher.py::test_fast_merge_notice_once` (two ticks give one post; a crash before the commit gives a re-post, never zero), `test_fast_merge_manifest_unreadable_posts_placeholder`, `test_fast_merge_without_app_approval_tier_null`, `test_fast_merge_whole_delete_no_notice`. Plan T88-11 item 11 takes these names. |
| G1R2-09 | Low | 475 "the numeric App bot id is `SELF_APP_BOT_ID`"; 188 "`user.id == SELF_APP_BOT_ID`" | Accepted as the trust key together with login and `type`. Gaps: (a) the source is not stated, and the App id, client id or installation id differ from the bot user id, so a wrong value silently makes every PR founder; (b) the type of the comparison is not stated (a config string never equals a JSON int). | §5.3: the value is the `id` from `GET /users/<slug>%5Bbot%5D`, and it is parsed as a positive int at load. When unset or invalid and `code.self_enabled` is on, the result is `not_configured` (§3.1 step 4). Never fall back to login-only. Setup §12 and plan O-2 state the source. | `tests/code/test_self_watcher.py::test_bot_id_int_compare` (a comment with the right login and the wrong or string id is not trusted); a config test for an unset or invalid value giving `not_configured`. |

### R2.2 Checked, no finding
- **No PR code runs.** There is no `ref:` on either checkout, so `pull_request_target` checks out the base. `persist-credentials: false`. The checkout sha is the same as `ci.yml:19`. `python3 -I` ignores the cwd and `PYTHON*`. Sparse cone checkout of base root files is trusted content.
- **No `${{ }}` with PR text in `run:`.** Only `number`, `repository`, `token` and job outputs, all through `env:`.
- **GITHUB_OUTPUT injection.** `emit()` writes three values validated with `fullmatch`. `head` comes from the API sha, not the body.
- **Secrets.** Only `act` has `environment: self-merge`. `decide` has no secret beyond its read `GITHUB_TOKEN`. `skip-token-revoke` is absent.
- **Concurrency.** `cancel-in-progress` per PR, and every run re-derives its state from the live API. A cancelled `act` can leave only a subset of an `auto` state, which the next run's undo clears. The files list is read after `GET /pulls` and is not pinned to H. A head move in between is caught by the step 1 re-check or by the newer run. If a mixed read slips through, CODEOWNERS bounds it: an App approval counts only on zone-only PRs. Inside the zone, the leftover risk is an unchecked second tool, and the core test (§5.9) catches that.
- **Forks.** The `decide` `if:` with `||` only widens which PRs get judged. `decide()` repeats both checks as `not_bot_fork`. Human PRs skip both jobs.
- **CODEOWNERS** on the branch matches §5.6b byte for byte. An App approval counts only on zone-only PRs (P-SC3b 4).

### R2.3 Edits for the document agent
- spec §5.6 YAML and rules: G1R2-01 (`act` `if:`), G1R2-02 (attempt), G1R2-03 (read in `act`, exact fallback; close G1R-07), G1R2-06 (permissions), G1R2-07 (fullmatch, pagination).
- spec §3.8 and §3.9, and §6.2 P-SC8 and P-SC10: G1R2-04 and G1R2-06.
- spec §5.3: G1R2-09.
- spec §5.10: two HQ texts added by the §3.5a edit, "merged without classifier verdict" and `(manifest unreadable)` (house style English / Thai). §7 test list: the four G1R2-08 tests.
- §6.1 G1T088-05 and G1T088-09: add the tests above.
- plan: T88-31 test list (G1R2-01..03, 05..07), T88-11 item 11 (G1R2-08 names), O-2 (bot id source, event policy).

Sources (fetched 2026-12-20):
- https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2
- https://github.blog/changelog/2026-09-17-workflow-execution-protections-in-github-actions-generally-available/
- https://github.blog/changelog/2025-11-07-actions-pull_request_target-and-environment-branch-protections-changes/
