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

## 1. Verdict
**CONDITIONAL_APPROVE for the code.** Release (merge plus manual deploy of held paths) may proceed with both switches `off`.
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
