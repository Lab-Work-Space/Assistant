---
title: "Security Gate 2 — TASK-088 self-change pipeline (code audit, T88-60)"
date: 2026-12-21
status: conditional
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-20-gate1-task088-self-change.md
spec: docs/specs/2026-12-20-self-change-spec.md
plan: docs/plans/2026-12-20-task088-self-change-plan.md (T88-60)
---

# Security Gate 2 — TASK-088 self-change pipeline

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. T88-60 checklist](#3-t88-60-checklist)
- [4. Gate 1 conditions](#4-gate-1-conditions)
- [5. Findings](#5-findings)
- [6. Pending probes](#6-pending-probes)
- [7. Tests run](#7-tests-run)
- [8. Residuals](#8-residuals)
- [9. Scope, missing context and audited files](#9-scope-missing-context-and-audited-files)
- [10. Re-check 1 (commit 6c6e42d)](#10-re-check-1-commit-6c6e42d)
- [11. Re-check 2 (commits eb63d0e, 4578e0e)](#11-re-check-2-commits-eb63d0e-4578e0e)

## 1. Verdict
**CONDITIONAL_APPROVE for the code.** Release (merge plus manual deploy of held paths) may proceed with both switches `off`.
- **Superseded by §11 (Re-check 2), which is the current verdict.** Earlier, superseded in part by §10 (Re-check 1): G2T088-02 is still open there, and 05, 06 and 07 are only partly closed.
- One Medium was fixed in this audit: G2T088-01, email masking in the public PR body.
- One Medium is open: G2T088-02, aggregate memory of one self-tool call. Until it is fixed and P-SC5 passes, `tools.self.enabled` stays `off`.
- `code.self_enabled` stays `off` until every probe in §6 passes and the owner signs setup §12.7. The probes include P-SC3b and P-SC3c (the CODEOWNERS control), P-SC8 with the event policy, and P-SC10 (the three stops).
- The code is approved only on the condition that those probes pass. A failed probe sends the case back to security.
- The open Low findings (03, 05, 06, 07, 08, 09) should be fixed before `code.self_enabled` goes on; 04 (setup text) was fixed in this audit.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Secrets | PASS. `SELF_FORK_TOKEN` and `SELF_PR_TOKEN` are in `config.SECRETS` (repr, min length), `add_exact` (`CodeService.__init__` "runtime masking of both self tokens"), `CORE_REF` and `reuse_set`. The `github_pat_` prefix and three distinct tokens are required (`request` "three distinct github_pat_ tokens"). No hard-coded secret in the diff |
| Token absence | PASS. `code_task` `env_pick` = Anthropic keys only (`core/code/ext.py:27`). MCP children get an env built only from named keys (`core/mcp/host.py` `prepare` `env = {"PATH": path, "HOME"` plus `cfg.literals` and `secret_vals`), and `prepare` refuses any secret equal to a `reuse_set` value, which includes `SELF_*`. No `mcp/*/server.toml` names `SELF_*`. The self-tool env is the constant `runner.ENV`. `tests/test_secret_scrub.py` 8 passed. G2T088-06 (Low) asks for an allowlist guard |
| Injection, prompt injection | PASS. Tool results are `wrap_tool_result` plus taint (engine "not untainted(call.name"). `self_*` is not in `UNTAINTED`. Verdict comments and reviews are parsed by regex and never reach a model. Review text for the worker uses the TRUSTED filter plus `wrap_untrusted`; see G2T088-03 for its source |
| AuthN/AuthZ | PASS. Praw only, `human_message` trigger, `is_owner`, `tainted_run` refusal, Linux only. Author `Labworkspace309` is checked on every PR read and write (`_own`). Verdict trust is App login + `type == "Bot"` + int id |
| GitHub Actions | PASS. `permissions: {}`; `decide` is read only with no secret. `act` has the environment, a base checkout and `persist-credentials: false`, and runs `python3 -I`. No `${{ }}` PR text in `run:`. Action shas checked against the release pages (checkout v7.0.1 `3d3c42e…`, create-github-app-token v3.4.0 `f418cff…`; read through a fetch summariser) |
| Log privacy, public text | Fixed (G2T088-01). Title, body and commit message are scanned. Body and title are PII-masked; the branch gap is G2T088-08. Commits use `TZ=UTC`. Comment markers are neutralised. G2T088-05 is a fail-closed false positive |
| Sandbox (self tools) | PASS for network, env and file reads (bwrap, `hosts=()`, tmpfs HOME and TMPDIR, read only `tool_dir`, `.env` refused). FAIL for aggregate memory: G2T088-02 (by analysis; not executed, darwin; the combined P-SC5 case proves or refutes it) |
| TOCTOU | PASS. The status file is read with `O_NOFOLLOW`, `fstat` must show a regular file owned by root and not writable by group or others, with a 4 KiB cap. The writer uses `O_EXCL|O_NOFOLLOW` plus an atomic rename in a dir under root-owned `/var/lib`. `.git/HEAD` is read with `O_NOFOLLOW`. Discovery uses `lstat` (no symlink, exec bit or extra file) |
| Native memory, containers | N/A. No native code, no image |
| Supply chain | N/A. `bccfb05..HEAD` adds no dependency. The only `pyproject.toml` change is pytest config. The classifier is stdlib only. The Node 24.24.0 bump is `61d59d1` (PR #7), outside this range |

## 3. T88-60 checklist
| Item | Result |
| :--- | :--- |
| Token absence from `env_pick`, gateway env and self-tool env | PASS (§2) |
| CODEOWNERS control (G1T088-04) | Code PASS: `.github/CODEOWNERS` matches Gate 1 R.3 byte for byte, and `test_codeowners_exact` passed. The platform part is **pending probe** P-SC3b and P-SC3c |
| Verdict and watcher trust (plan §8 item 2, G1R2-09) | PASS. `selfpr.trusted_app` checks `login == slug+"[bot]"`, `type == "Bot"` and `id == bot_id`, with `type(bot_id) is int`. `SELF_APP_BOT_ID` is parsed as an int and must be ≥ 1 (`config.py` "invalid:SELF_APP_BOT_ID"). Unset gives `not_configured` |
| OQ-1 field regexes | PASS. `deploy/autodeploy.py` `STATUS_RE` equals `selfpr.STATUS_RE`, and the reasons whitelist matches `[a-z_]{1,40}`. The reader uses `re.fullmatch` and the exact key set, and `sha` must equal `merge_sha`. The reason is used only in S8 |
| setup.md §12.7 text | Fixed (G2T088-04). The three stops are correct and the Actions-approval item is gone |
| S1 HQ tool-description copy | PASS. `_tool_lines` uses `manifest_desc` (size cap, TOML, name check, Cc/Cf stripped, 1..300 characters) and then `prompts.clean` (mentions broken). The sink sends with `AllowedMentions.none()` and `suppress_embeds`. Info: markdown link text still renders |
| `for_channel` accepts HQ (§5.10) | PASS. Startup refuses unless `approval_channel_id` passes `gate.channel_ok` (`client.py` "channel_not_allowlisted"), and `for_channel` checks only `channel_ok`. `for_target` still refuses HQ for agents |

## 4. Gate 1 conditions
Every test named in plan §4 exists (grep loop, 0 missing) and passed (§7).
- **Built as specified:** G1T088-01, 02, 03, 05 (a, c, d), 06, 07 (code), 08 (after the G2T088-01 fix; branch gap G2T088-08), 09, 10, 11, 12, 15, 16 and 17.
- **Built as specified, Re-check 2:** G1R2-01, 02, 03, 05, 06, 07, 08 and 09.
- **Owner or probe items:** G1T088-04, 05b, 13 and 14, and G1R2-04. 05b (setup text) is verified.

Notes:
- G1T088-07 meets its letter (tmpfs 64 MiB, `RLIMIT_AS` 512 MiB) but not its intent. See G2T088-02.
- G1R2-08 claims "never zero", which fails on a Discord send failure. See G2T088-07.
- G1T088-08: `/code show` and the thread text are unchanged by design.

## 5. Findings
| ID | Sev | Evidence | Failure scenario | Remediation / owner |
| :--- | :--- | :--- | :--- | :--- |
| G2T088-01 | Medium, **FIXED** | `core/code/selfpr.py` `_PII` email regex; `core/code/prompts.py` `clean` `.replace("@", "@\u200b")` runs inside `pr_body` before `_self_text` calls `mask_pii` | The Founder's goal "ask alice@corp.co.th" reached the public PR body as `alice@\u200bcorp.co.th`. The same happened for the worker summary and the test tail. `test_body_masked_and_scanned` passed only because the zero-width space broke the substring | Fixed: the regex accepts an optional U+200B after `@`, and the test now asserts `"b.co" not in body` and `"<email>" in body`. Without the fix the test fails; with it, it passes (§7) |
| G2T088-02 | Medium (gates `tools.self.enabled`) | `core/sandbox/linux.py` `build_argv` always passes `nproc={NPROC}` (128), and `as_mb=512` is a per-process limit (`fwd.py` `RLIMIT_AS`). The sandbox shares the bot cgroup (`employee.service` `MemoryMax=2600M`) | An auto-tier tool, with no human review, passes its cases, then for other args forks about 100 children that each touch 400 MB. The demand is far over 2600M, so the OOM killer acts inside the bot unit and can kill the bot. Each limit holds alone, so P-SC5 run as three separate stresses can pass | Bound the call as a whole: either a per-call memory cgroup, or a self-sandbox `nproc` low enough that `2 calls × nproc × AS + 2 × 128 MiB tmpfs + bot baseline < MemoryMax` (for example nproc 4 with AS 256 MiB). Add a combined fork-plus-allocate case to P-SC5. Owner: backend, test-first |
| G2T088-03 | Low | `core/code/service.py` `_prepare` → `_review` calls `self._gw.call_for(persona, "github", "pull_request_read", …, repo=row["repo"])` (token B). `Gateway.call_for` forces `owner = self.access.github_default_owner`. Spec §5.4 "comments" names token C `SelfPR.comments`, which is never called (dead code) | Confirmed by reading: when `ctx.mcp` is None (the self path does not require the gateway, `request` "the gateway is not needed"), every self follow-up on a PR raises AttributeError and fails `internal_error` in `_start`. When the gateway runs, it reads `<github_default_owner>/Assistant` PR #n, not necessarily the upstream, unless gateway policy refuses it (not read). The TRUSTED filter and `wrap_untrusted` still apply | For `target == "self"`, build the review text from `self._selfpr().comments(n)`, with a test where the gateway is `None`. Owner: backend |
| G2T088-04 | Low, **FIXED** (doc) | `docs/helper/setup.md` §12.7 | The text said "Both switches" but named only `code.self_enabled`. It said `install.sh` must create the status dir, but `install.sh` is unchanged; the deployer creates the dir (`write_status` `makedirs`). macOS self tools give `sandbox_unavailable`. The `tools.self.enabled` stop was missing | Fixed in four sentences |
| G2T088-05 | Low | `selfpr._PII` phone regex `(?:\d[ -]?){9,14}\d`; `_scan` refuses when `mask_pii(msgs) != msgs` | A worker commit title "release 2026-12-20 10:30" becomes `<phone>`, so the push is refused with S17 "secret-like value … rotate it now". It fails closed, but the rotation advice is wrong | Use a separate token and string for a PII refusal, and exclude ISO date-time. Owner: backend |
| G2T088-06 | Low | `core/jobs/runner.py` `register_kind` refuses only `{"DATABASE_PATH","DISCORD_BOT_TOKEN"}` | A future kind listing `SELF_PR_TOKEN` or `MCP_*` in `env_pick` would pass it to a sandboxed job. Absence today rests on literals only (global rule 6: use an allowlist) | Allowlist `env_pick`/`env_secrets` to the Anthropic keys, with a test. Owner: backend |
| G2T088-07 | Low | `service.py` `_post` swallows send errors ("code.post_failed"); then `_fast_merge` writes the `decide/tier fastmerge:` audit, and S10, S11, S14 and S18 write their `escalate/*` dedupe rows | A Discord outage during the tick posts zero HQ notices, and the new-tool notice is never retried. This breaks G1R2-08 "never zero" | `_post` returns success, and the dedupe audit is written only on success. Owner: backend |
| Info | Info | `self_classify.py` `_auto` labels `self:auto` before it approves; `_undo` does not remove the label | The label stays after a failed run. The host never trusts labels | Optional |
| G2T088-08 | Low | `selfpr._PII` phone pattern lookbehind `(?<![\w.-])`; the branch is a goal slug (`branch_name`), checked by `_scan` "mask_pii(x) != x for x in (msgs, row["branch"])" | `mask_pii("ai/ct-hq-0001-call-0812345678-now")` returns the input unchanged, so a phone number in the goal is pushed as a public branch name (a 13-digit id is caught by `<id>`) | Check the branch with a digit-run rule that has no `-` lookbehind (for example any 9+ digit run), or drop digits from the slug. Owner: backend |
| G2T088-09 | Low | `_cancel_self` returns the close error (`code_commands._cancel_text` "GitHub cleanup failed"); the row is `cancelled`, and `_watch_row` handles cancelled rows only with `_reopen` | If the close call fails, the PR stays open with a valid marker, and the switch-off marker strip (G1T088-05c) never reaches it, so an auto PR can still merge. S18 alerts after the merge. The user is told to check the PR | Keep a cancelled row whose close failed in the watcher until the close succeeds, or strip the marker before closing. Owner: backend |

## 6. Pending probes
None of these has run. The owner prerequisites O-1 to O-6 are not done and the branch is not pushed. Each one is **pending probe**, not failed:
- **P-SC1:** token C opens a fork PR at write.
- **P-SC2:** end to end.
- **P-SC3:** role, bypass mode, no App bypass.
- **P-SC3b:** six steps.
- **P-SC3c:** token C cannot merge or enable auto-merge.
- **P-SC4:** a PR that edits the workflow is judged by master.
- **P-SC5:** add the combined case from G2T088-02.
- **P-SC6:** fork sync and push.
- **P-SC7:** rate limits.
- **P-SC8:** dismiss and disable, `self-merge` admits `pull_request_target`, `expectedHeadOid`. Event policy G1R2-04 (a) to (c). A forced `decide` failure gives the undo. An `act`-only re-run gives no approval.
- **P-SC9:** CI bwrap is not skipped.
- **P-SC10:** the three stops, `allow_auto_merge` present for the App token, no run without the policy, and a real `CLEAN_STATUS` text fixture (`self_classify.py` `CLEAN_STATUS` is unverified).
- **P-SC11:** a fork `test` check does not count.
- **P-SC12:** a closed PR cannot be reopened after the delete.

## 7. Tests run
Run on darwin, `.venv/bin/python -m pytest -q`:
- **Before the fix,** TASK-088 files (16 files): `393 passed, 3 skipped in 40.42s`.
- **With the regex reverted** (`git stash` of `selfpr.py`), `-k body_masked`: `FAILED tests/code/test_self_publish.py::test_body_masked_and_scanned`.
- **After the fix,** the same 16 files plus `tests/test_secret_scrub.py`: `401 passed, 3 skipped in 43.08s`. The skips are Linux-only sandbox tests. Earlier Linux evidence comes from the brief, not re-run here.
- **Full suite after the fix:** `5052 passed, 29 skipped in 865.14s (0:14:25)` (same count as the brief's darwin run).

## 8. Residuals
- The Gate 1 residuals R-1 to R-3 stand.
- The `Labworkspace309` write residuals W1 to W4 (owner-accepted, spec §3.9) stand.
- Known shortcut: reopen polling is unbounded (`service.py` `shortcut:`). It is accepted at the current load.
- A marker strip racing an already-green auto PR can merge before the undo. The three stops are the real control (P-SC10).

## 9. Scope, missing context and audited files
- **Scope:** `bccfb05..HEAD`. `master..HEAD` also shows `61d59d1`, `1d3b638` and `bccfb05` (TASK-084, 086 and 087, gated separately), because the local `master` is behind.
- **Missing context:** `<PROJECT_ROOT>/CLAUDE.md` and `.claude/rules/`. The Book has no TASK-088 chapter.
- **Files changed in this audit:** `core/code/selfpr.py`, `tests/code/test_self_publish.py` and `docs/helper/setup.md`. Nothing is staged or committed.

md5 at the end of the review:
- 02fce12154d14e5112db89bab0e342e5 .github/workflows/self-classify.yml
- acfbd8a90372fef432bfa46c234668fa .github/scripts/self_classify.py
- 8b93c39c7890b3947d67d7d091cf448b .github/CODEOWNERS
- f1249e8639ccfb5d29badf5abc767eec core/code/selfpr.py
- 0094dad4dde63bab5a66a25b60383c13 core/code/service.py
- d49a5125342e54856c55c74e3f5d128c core/code/git.py
- 7677a5f9b1b6f0389357d29dd28c2351 core/code/checks.py
- bc0e51523d19682d7cbfc90b27c2b300 core/code/prompts.py
- f4d8496bf7b067e5e608b847d7e47f3a core/code/tools.py
- 5b33c4757581d41cb38345386636346b core/jobs/kinds/code_task.py
- 9d8cc459cb09b1788cb934ebdbf3f81d core/selftools/discovery.py
- 18ef99ae7928902cfc19e9a5f94b58a0 core/selftools/offer.py
- d2eb27c472d485500097779f9730d113 core/selftools/runner.py
- 378181dbc3f895e7408d0a0e25fa60c1 core/sandbox/linux.py
- bc40339c85949a5d0a05961597898611 core/sandbox/fwd.py
- daaa4189d281094d85d19804b1e2b90f core/artifacts/toolhost.py
- 49b4755dbcd36d1801760ab0953d45dd core/config.py
- 96826dc8abf8afde61b30165771fa9d5 core/settings/service.py
- 6d393d257eb93367b17d242362669e27 core/discord/code_commands.py
- 4ef871fd68db4cf9240943029daa7ff9 core/agents/engine.py
- 6ee0fa638bfe93bc69a0900e3d3d5aa2 deploy/autodeploy.py
- 9cd4c4aa7b202b5f844b47c858273043 core/migration/versions/0016_self_change.sql
- c66573baa9b49eb5fb5fff4b0a4be4c9 docs/helper/setup.md
- 44baff8f7ffa84d07d138ee59d701d75 tests/code/test_self_publish.py
- 3e0da646fb47d1f1bc94be60d0f57ffd core/code/ext.py
- 0de5dcb133db4861bcfd9153cd874b91 core/jobs/runner.py
- 026f93e92b71de0543bc998b8fbe3068 core/sandbox/__init__.py
- aa75e179d305b7e6d4d3d2b119379135 core/artifacts/checks.py
- a6bf92a0f82fb8c05d79276b2cc30695 core/discord/sinks.py
- 271949b588c275e555481e5869fa446a core/mcp/host.py
- 73aafc068b8a1e0f74e93c7ee1fae4d1 core/mcp/gateway.py
- 44a2b6e10389666ff9b6cf0e67e7867d deploy/employee.service
- 9f4ec29796b703e2cfda807f92c6f4d5 deploy/employee-autodeploy.service

## 10. Re-check 1 (commit 6c6e42d)
Scope: `git show 6c6e42d` (core/code/selfpr.py, core/code/service.py, core/jobs/runner.py, core/sandbox/__init__.py, core/sandbox/linux.py and four test files). Line numbers are at 6c6e42d.

### 10.1 Verdict
**CONDITIONAL_APPROVE for the code, unchanged.** Release with both switches `off` may proceed.
- `tools.self.enabled` stays `off`. G2T088-02 is not closed: the nproc and RLIMIT_AS cap bounds mapped memory only, and the self-tool worst case is not counted in the `MemoryMax` budget. It may go on only after G2T088-02 is fixed and P-SC5, with the new combined cases (setup.md P-SC5 row), passes on the x86_64 VPS.
- `code.self_enabled` stays `off` until all of §6 passes, as before. Before it goes on, fix 07 (the fast-merge retry, which G1R2-08 needs) and the new 05 bypass (a Founder phone can reach the public repo). The 06 allowlist and the 08 false positive should be fixed but do not gate the switch: no job kind names those keys today, and the 08 case fails closed.

### 10.2 Per finding
| ID | Status | Evidence | Remaining work (owner: backend) |
| :--- | :--- | :--- | :--- |
| G2T088-02 | **NOT CLOSED** (Medium, gates `tools.self.enabled`) | The fix is in place: `core/sandbox/linux.py:30-33,71` (`SELF_NPROC=6`, `AS_MB=128`, other tools keep `nproc=128`), and the brief's Docker run (Debian 13 arm64, bwrap 0.12) shows forked 4, all MemoryError. Not re-run here (darwin). Two gaps remain. (b) is shown by the code; (a) is by analysis and not executed. (a) **Unmapped memory:** RLIMIT_AS counts address space only, and there is no seccomp filter (`grep seccomp core/sandbox` finds nothing). A tool can call `os.memfd_create` and `write` (RLIMIT_FSIZE 16 MiB per file, `nofile` 64), which gives about 5 tasks x 64 x 16 MiB, roughly 5 GiB per call, charged to the bot cgroup. The 64 MiB tmpfs size does not apply, because memfd uses the internal shm mount. (b) **Budget:** `core/config.py:191-199` `_check_memory` and `deploy/employee.service:33-34` already give 512 + 2 x 1024 = 2560 MiB of the 2600M to the bot and jobs, so the self-tool 1792 MiB stacks on top. The new test `tests/selftools/test_runner.py` `test_self_sandbox_memory_bound_g2t088_02` checks the arithmetic with the jobs left out. My original formula in §5 also left the jobs out. **OOM preference:** the self path goes through `launch.py` (`core/sandbox/linux.py:303`), which sets `oom_score_adj` 1000 (`core/sandbox/launch.py:17-18`). A tool that overflows by accident is therefore killed before the bot. A hostile tool can write `0` back (precedent G2T075-03, `docs/security/2026-12-01-gate2-linux-sandbox.md:59`, not verified on the VPS), and no RSS watchdog covers the self path. Memfd pages are not RSS in any case | Bound each call with a memory cgroup: `Delegate=yes` on the unit, plus a per-call child cgroup with `memory.max`, which charges memfd, SysV shm and tmpfs pages alike. A seccomp-plus-rlimit formula is not enough, because SysV `shmget` pages are also outside both fd and fsize limits. Then count `2 x memory.max` (or `Semaphore(1)`) in `_check_memory`; on a 4 GB host this likely means a smaller budget rather than a larger `MemoryMax`. Run the P-SC5 combined cases with both job slots busy |
| G2T088-03 | CLOSED | `service.py:356-361` reads through `SelfPR.comments` (token C) with `trusted_comments` (`selfpr.py:171-183`), and the result still goes through `_enqueue`. `test_review_text_via_token_c_without_gateway_g2t088_03` runs with `ctx.mcp = None` | Info only: `_list` (`selfpr.py:281`) does not paginate past 100. With more than 100 comments, the newest review can be missed (fail-safe, functional) |
| G2T088-05 | PARTLY CLOSED (Low) | The ISO date-time false positive is fixed (`selfpr.py:99,112`, tests pass). **New bypass:** `_ISO` does not check the year, month or day, so `mask_pii("0812-34-56 78")` returns the input unchanged, and a phone number written in that shape reaches the public body or commit. S17 (`service.py:44`) still gives rotation advice for a PII refusal; it reads "if it is a real secret", so this is accepted as Info | Exempt a date only when month <= 12 and day <= 31, and the hour <= 23. Better: exempt only when followed by `:\d\d` or when the year starts with `19` or `20` |
| G2T088-06 | PARTLY CLOSED (Low) | `core/jobs/runner.py:61-63` refuses `SELF_*` and `MCP_*`, which fixes the stated impact. It is still a denylist (global security rule 6). `DISCORD_BOT_TOKEN_<PERSONA>` (`core/config.py:54`), `GOOGLE_API_TOKEN`, `GOOGLE_STT_API_KEY` and `SEARXNG_SECRET` would still pass `register_kind` | Allowlist `env_pick` and `env_secrets` against the names the registered kinds use today (`ARTIFACT_WORKER_ANTHROPIC_KEY`, `ANTHROPIC_API_KEY`, plus any test-only names passed explicitly). At minimum, refuse the `DISCORD_BOT_TOKEN` prefix |
| G2T088-07 | PARTLY CLOSED (Low) | S10, S11, S14 and S18 now write their dedupe row only after a send that succeeds (`service.py:671-672,787-788,872-876`). **The fast-merge notice (S1/S19) is still never retried.** When `_hq` fails in `_fast_merge` (`service.py:748-749`), `_merged` (`:758-764`) still closes the row, and the watch query then sends a closed row only to `_deploy` or `_reopen`. Neither calls `_fast_merge`. `test_fast_merge_notice_retried_when_hq_send_fails_g2t088_07` passes only because it resets the row to `open` by SQL. Also, `_post` returns True when `get_channel` returns None (`:578-581`), so a cold cache writes the dedupe row with nothing sent. S10 re-posts the thread message on every 120 s tick while HQ keeps failing | When the HQ send fails, raise from `_fast_merge` (for example `SelfPrError`) before the `UPDATE`, so the row stays open and the next tick retries. The test must not reset the row. Return False for a None channel when `cid` is HQ. End state: after N failed ticks (for example 30, about 1 h), log ERROR, write the dedupe row and close the row, so a deleted HQ channel cannot hold rows open forever. Bound the S10 thread re-post with its own dedupe row |
| G2T088-08 | CLOSED (one fail-closed false positive) | `selfpr.py:103-105` and `service.py:455`, with parametrized tests. A goal that starts with a date is refused: `branch_name("CT-HQ-0001", "2026-12-20 10:30 release")` gives `ai/ct-hq-0001-2026-12-20-10`, so `phone_in_branch` is True and the push is refused as `secret_found` | Optional: drop digit-only words from the slug in `branch_name`. That removes the false positive and the check together |
| G2T088-09 | CLOSED | The `service.py:684-689` strip now runs before the closed or cancelled return, and `test_cancelled_row_marker_stripped_when_close_failed_g2t088_09` covers it. Cancelled rows are read only when `due` (`CHECK_S=600`, `:35,644-647`), so the marker can survive up to 10 minutes after a failed close | Residual, covered by the existing §8 race note and the three stops (P-SC10) |

### 10.3 Docs fixed in this re-check
- `docs/specs/2026-12-20-self-change-spec.md` §3.6 step 4, the Memory line, the §8 sandbox bullet and the G1T088-07 entry now say RLIMIT_AS 128 MiB and nproc 6. The Memory line names the memfd and budget gaps.
- In `docs/helper/setup.md`, the P-SC5 row now has the G2T088-02 combined cases (fork plus allocate, memfd fill, with both job slots busy).
- The Gate 1 report and the plan keep 512 MiB as history; this section supersedes them.
- The spec md5 changed with this re-check. The md5 list in §9 is stale for `selfpr.py`, `service.py`, `runner.py`, `sandbox/__init__.py` and `sandbox/linux.py`.

### 10.4 Tests run
- darwin, `.venv/bin/python -m pytest -q tests/code/test_self_publish.py tests/code/test_self_watcher.py tests/selftools/test_runner.py tests/test_artifact_settings.py tests/test_secret_scrub.py`: `133 passed, 2 skipped in 27.83s`.
- Probes run on darwin: `mask_pii("0812-34-56 78")` returned the input unchanged. `phone_in_branch(branch_name("CT-HQ-0001", "2026-12-20 10:30 release"))` returned True.
- The Linux results (861 passed, 35 skipped; linux_sandbox 3 passed; Docker fork stress) come from the brief and were not re-run here. They are a local substitute for P-SC5, not the VPS run.

## 11. Re-check 2 (commits eb63d0e, 4578e0e)
Scope: `git show eb63d0e` (05, 06, 07) and `git show 4578e0e` (02: `core/sandbox/cgroup.py`, `launch.py` `cg=`, `linux.py` wrap and close, `selftools/runner.py`, `selftools/offer.py`, `core/config.py` `_check_memory`, `deploy/employee.service`). Citations are by content anchor.

### 11.1 Verdict
**CONDITIONAL_APPROVE for the code.** Release with both switches `off` may proceed, but only with the deploy order and budget conditions in 11.3.
- 05, 06 and 07 are closed.
- 02 is **closed in code, pending the VPS probe**. Every real-cgroup run so far was as root in Docker on arm64 (root skips the delegation permission checks; the non-root real-cgroup test was skipped). The production path has never run: uid `employee`, a systemd-delegated subtree, `ProtectControlGroups=private`, the full hardening block, amd64.
- **`tools.self.enabled`** may go on only after P0-CG and P-SC5-CG (11.4) pass on the VPS under the deployed unit.
- **`code.self_enabled`** gate is unchanged: all of §6 must pass and the owner must sign setup §12.7. The fixes 05 and 07 that it waited on are now in.

### 11.2 Per finding
| ID | Status | Evidence | Remaining |
| :--- | :--- | :--- | :--- |
| G2T088-02 (a) unmapped memory | **CLOSED in code, pending probe** | `cgroup.new_leaf` writes `memory.max` 256 MiB, `memory.swap.max` 0, `memory.oom.group` 1 and `pids.max` 16. `launch.py` `main` joins the leaf ("join before anything else") before `prepare` and exec, and fails closed (the `cg=` path must be absolute and free of `..`). Untrusted code therefore never runs outside the leaf; only trusted launcher start-up memory is charged to `main`. `linux.py` `wrap` makes the leaf only when `tmpfs_mb` is set (only `selftools/runner.py` sets it) and removes it on wrap error. `close` uses `cgroup.remove`: `cgroup.kill` reaches any task that called setsid, then rmdir. `runner.py` maps `SandboxUnavailable` to `sandbox_unavailable`. Brief evidence (root, Docker): a 1 GiB memfd is killed, fork plus allocate and tmpfs fill stay bounded, and no `self-*` leaf is left | P0-CG and P-SC5-CG |
| G2T088-02 (b) budget | **Open: owner decision, gates the deploy** | `_check_memory` adds `SELF_CALLS * SELF_CALL_MB` (512 MiB) unconditionally: 512 + 2 x 1024 + 512 = 3072 MiB, held by `MemoryMax=3100M` (28 MiB slack). Re-check 1 advised a smaller budget, not a larger cap. The host now has unit ceilings of 3100M (employee) + 512M (`searxng.service`) + 256M (`employee-backup.service`) = 3868M of 3920 MB RAM, and the host is shared (setup.md, spec §11.20). `install.sh` pins `MemorySwapMax=0` when swap exists, so those ceilings are RAM. The ceilings are not reservations (the bot peak is about 497 MB), but on a full overlap the global OOM killer acts on the host | Owner picks one: (1) keep `MemoryMax=2600M` and set `JOB_MAX_CONCURRENCY=1` in the env (512 + 1024 + 512 = 2048) or `JOB_MEMORY_LIMIT_MB=768` (2560); or (2) accept 3100M after checking `free -m` and the other services' peaks on the VPS. Either way, read the effective `systemctl show -p MemoryMax,MemorySwapMax employee.service`, the drop-ins and the `JOB_*` env before deploying |
| G2T088-02 OOM preference | CLOSED for the self path | A self tool that overflows is killed inside its leaf (`oom.group`) before the unit limit. The leftover risk sits with jobs (unchanged since TASK-050) | none |
| G2T088-05 | CLOSED | `selfpr._ISO` now needs a 19xx or 20xx year, month 01-12, day 01-31 and hour 0-23. Probe (darwin): `mask_pii("0812-34-56 78")` gives `<phone>`; `"2026-13-40 99"` gives `<phone>`; `"2026-12-20 10:30 release"` is unchanged. Residual: a phone written as a valid date and hour passes. Thai numbers start with 0 or +66, so this is accepted | none |
| G2T088-06 | CLOSED | `runner.py` `JOB_ENV_ALLOWED` is a frozenset allowlist, `not names <= JOB_ENV_ALLOWED` gives `kind_invalid`. Grep of `env_pick\|env_secrets`: `artifact_build` and `code_task` name only the two allowed keys; the selftest kinds name none | none |
| G2T088-07 | CLOSED | `_fast_merge` raises `SelfPrError` before `_merged`'s `UPDATE` when `_hq_bounded` fails, so the row stays open. After `HQ_RETRY_MAX` (30) failed ticks it logs ERROR, writes the dedupe row and closes the row. `_post` returns False for a missing HQ channel. S10 posts the thread message once per sha. The test no longer resets the row by SQL. Info: during an HQ outage, closing the row and tracking the deploy wait up to 1 h; the counter lives in memory (marked `shortcut:`) | none |

### 11.3 Brief questions (by analysis, not executed)
- **`ProtectControlGroups=private`** (systemd.exec(5): "a cgroup namespace with a private writable mount of /sys/fs/cgroup/"). It narrows what can be read: the unit no longer sees other units' cgroups, which `yes` showed read-only. It widens what can be written: every process of the unit that is not inside bwrap can now write the cgroup files the bot owns (`main/*`, `self-*/*`). It cannot raise the unit ceiling. The unit's own `memory.max` and `pids.max` stay root-owned (Delegate chowns only `cgroup.procs`, `cgroup.threads` and `cgroup.subtree_control`, plus `memory.oom.group` and `memory.reclaim` on newer systemd). The namespace root also contains any migration. That leaves same-uid DoS (lower a limit, kill a leaf), which equals what same-uid signals already allow. Residual, accepted.
- **Jobs and non-self tools.** Job workers (`worker_entry`) are trusted bot code. Their LLM or tool payloads (`code_task`, `artifact_build`), MCP servers and artifact tools all run under bwrap. bwrap never mounts `/sys`: `_LIN_TREE` and `_LIN_ANCESTOR` refuse `/sys`, and there is no `/sys` bind and no `--unshare-cgroup` in `ALLOWED_OPTS`. The sandbox also runs with `--cap-drop ALL` and `--disable-userns`, so it cannot mount cgroup2. A sandboxed job or tool therefore cannot reach any cgroup file. The leaf limit rests on that absence, because the leaf files are owned by `employee`. P-SC5-CG step 3 checks it.
- **`setup()` moving every pid.** It runs once at start (`offer.init`, after `Config.load`, so `_check_memory` still reads the unit's `memory.max`). If a child is forked in the window, it stays in `<svc>`, `+memory` gets EBUSY, and setup returns False, so self calls are refused (fail closed). Info: run outside the unit, as root or in a delegated user scope (a dev desktop terminal), `setup()` moves every process of that cgroup into `main`. This is not a security issue.
- **Leaf versus join race.** None: the leaf exists before the launcher starts, and the launcher joins before exec.
- **Crash or restart.** Default `KillMode=control-group` kills the whole delegated subtree. `setup()` removes empty `self-*` leaves, and a leaf that is still busy keeps its own limits. Not executed: whether systemd trims `<svc>` on restart. If `<svc>` kept `+memory` in `subtree_control`, systemd could not place the new main pid there and the unit would fail to start. Optional hardening: `DelegateSubgroup=main` (systemd 254 or later) places the main pid in `<svc>/main` itself, and `setup()` already handles a `main` basename. Any new directive needs the full-block probe (global rule 19).
- **Deploy order.** `core/config.py` autodeploys only together with the held `deploy/employee.service`, because the held hit makes the whole delta `manual_required`. A manual deploy that pulls the code but keeps the old 2600M unit (or a 1G shared-host cap) refuses to start with `bounds:MEMORY_MAX`. That is not fail-safe for the bot. The manual deploy must install the unit, run daemon-reload, and restart. On failure it must roll back the code and the unit together.

### 11.4 Conditions and probes
1. **Before the unit deploy:** settle 02 (b) (11.2). Then run **P0-CG** on the VPS or an amd64 Debian 13 systemd VM with the exact full new `[Service]` block (global rule 19), as `employee`, with `reset-failed` between starts. Pass means:
   - the unit starts, there is no `cgroup.setup_failed` in the log, and `/proc/<bot>/cgroup` is `0::/main`;
   - a non-self bwrap tool and a `code_task` job still run;
   - the startup `_check_memory` read the unit cap. Test it by setting `JOB_MEMORY_LIMIT_MB` too high once: start must fail with `bounds:MEMORY_MAX`;
   - from the bot uid, writing the unit's own `memory.max` fails;
   - both `systemctl restart` twice and a `kill -9` during a self call leave setup working, with no `self-*` left.
2. **Before `tools.self.enabled`:** run **P-SC5-CG** under the deployed unit, as `employee`, with both job slots busy:
   - (1) echo returns;
   - (2) memfd fill of 1 GiB, fork plus allocate, and tmpfs fill are each killed or bounded in the leaf, the bot stays up, and `memory.events` of the unit shows no `oom_kill`;
   - (3) inside a self tool, `/sys/fs/cgroup` is absent and `/proc/self/mountinfo` has no `cgroup2`;
   - (4) no `self-*` leaf is left.
   - The rest of P-SC5 still applies.
3. A failed probe returns the case to security.

### 11.5 Docs fixed in this re-check
- `docs/specs/2026-12-20-self-change-spec.md`: §3.6 step 4, the Memory line, the §8 sandbox bullet and G1T088-07 now name the cgroup leaf.
- `docs/helper/setup.md`: the memory cap line now says 3100M and that a shared host needs at least `1536M`. The P-SC5 row points to 11.4.

### 11.6 Tests run
- darwin: `.venv/bin/python -m pytest -q tests/sandbox/test_cgroup.py tests/selftools tests/test_self_tools.py tests/code/test_self_publish.py tests/code/test_self_watcher.py tests/test_artifact_settings.py tests/test_config.py` gave `218 passed, 4 skipped in 25.91s`.
- The `mask_pii` probes are in 11.2.
- The Linux and Docker results come from the brief and were not re-run here.

md5 at the end of Re-check 2:
- 2bf9394f3ce94e06459e4b9c3c107b4e core/sandbox/cgroup.py
- b8946ecb165a4d7031db04d534b4e383 core/sandbox/launch.py
- 03b6b9c1ed4445af077587117fe3bd77 core/sandbox/linux.py
- 2e62cf38f46bc580ed4cc0b07bedec28 core/selftools/runner.py
- 09f0dbae56f3537814fd2168d3e44c3f core/selftools/offer.py
- e3faa118a2ce5968493f678e30b02ffb core/config.py
- e2d293199df6d6a56b74b42881c649d0 deploy/employee.service
- 3c610a077d2de90af905740b9d11815a core/code/selfpr.py
- e0b43c2bd5bfa945f3273462f70420dc core/code/service.py
- 3bbfaf13184791026c773be50adfd852 core/jobs/runner.py
- a9492a8e00e54b809319d1df010bc9dc tests/sandbox/test_cgroup.py
- f08dac72da658742ed3caf9a768d11a0 tests/selftools/test_runner.py
- 2c4fb8aebe3364b0cc879eb042b06001 tests/code/test_self_watcher.py
- b7ae3494f286e0f0af4fd75523355829 docs/specs/2026-12-20-self-change-spec.md
- 370644da7d45c5d3ab948ae0699b7223 docs/helper/setup.md

### 11.9 Owner decision on G2T088-02 (b) (2026-12-21)

The owner chose "one job at a time". `JOB_MAX_CONCURRENCY` now defaults to 1 (`core/config.py`), `deploy/employee.service` keeps `MemoryMax=2600M`, and `_check_memory` needs 512 + 1 x 1024 + 2 x 256 = 2048 MiB. A host env that sets `JOB_MAX_CONCURRENCY=2` fails start with `bounds:MEMORY_MAX` (tested in `tests/test_config.py::test_memory_max_check`). G2T088-02 (b) is **closed**. The deploy-order condition in §11 still applies to the `Delegate=` and `ProtectControlGroups=private` lines: deploy and roll back the unit and the code together.

Gate 2 verdict stays **CONDITIONAL_APPROVE**: code approved; release with both switches off; `tools.self.enabled` after P0-CG and P-SC5-CG pass on the VPS; `code.self_enabled` after all §6 probes pass and the owner signs setup.md §12.7.
