---
title: "Red team A — self-change chain (TASK-088 + TASK-089), pre-deploy"
date: 2026-12-21
status: conditional
verdict: deploy with conditions
scope: core/growth/{gaps,selfgrow,gaps_ext}.py, core/code/*, core/selftools/*, core/discord/{gap_commands,commands}.py, core/agents/{engine,untrusted}.py, core/agent_tools/registry.py, core/jobs/kinds/code_task.py, .github/scripts/self_classify.py
spec: docs/specs/2026-12-21-self-grow-spec.md (A1-A5), docs/specs/2026-12-20-self-change-spec.md
tree: 696bc96 (no core change up to b6d990d)
---

# Red team A — self-change chain

## Contents
1. Summary and verdict
2. Findings RT-A-01..07
3. Attempted, held
4. Needs VPS / GitHub probe
5. PoC files and audited file digests

## 1 Summary and verdict
Six footholds were tried (staff, tainted content, approver, merged self tool, outside GitHub actor, fully controlled grow-run model). No foothold reached an **auto-tier PR from a single person with their own words only, a protected-path change, a secret leak, a cap bypass or a sandbox escape**. Every self-change auto merge still needs a clean marker, and the host decides that.

Two medium findings weaken the stated guarantees:
- RT-A-02: any approver can undo the Founder's emergency stop.
- RT-A-03: one staff member can ride on an innocent colleague's need to get several lines of their own text into a clean (auto-tier) goal.

**Verdict: deploy with conditions.** Before `growth.self_grow.enabled` goes on, fix RT-A-02, or have the owner accept it in writing. Fix or accept RT-A-03 the same way. RT-A-01 and RT-A-04..07 can follow after deploy.

## 2 Findings
Severity uses CVSS-style labels. "Owner" is the agent who fixes it.

### RT-A-01 (Medium) Authority and sandbox files are outside PROTECTED
- Foothold: 1 or 6. Staff gaps, or a steered grow model, produce a worker goal. The worker edits files.
- Steps: a grow row may change any of these paths, and `path_rule(p, True, True, locked)` returns None for each:
  - `mcp/access.toml`, `mcp/*/server.toml`, `mcp/*/policy.toml`: MCP scopes, hosts and secrets
  - `tools/access.toml` and `tools/<builtin>/`
  - `core/artifacts/toolhost.py`: `spawn_once` and `_shape`, which the self-tool runner uses
  - `core/artifacts/manifest.py` (`check_schema`) and `core/artifacts/checks.py` (`_forms`, used by the secret scan)
  - `core/mcp/`, `core/db/sqlite.py` (the authorizer) and `core/__main__.py`
  - `core/growth/{lessons,g1,overlays}.py`: lesson text that reaches every Praw run
  - `core/tools_builtin/net.py` (the SSRF guard) and `core/discord/reply_gate.py`
- PoC: `test_rta_paths.py::test_rta01_authority_files_not_protected` (17 paths, all allowed).
- Result: the change reaches a PR. That PR is founder tier, because the classifier's ZONE_RE allows only `tools/self/<name>/`. Owner review is the only control left, and the brief lists `core/` as protected.
- Smallest fix: add `"mcp/", "tools/access.toml", "core/artifacts/", "core/mcp/", "core/db/", "core/__main__.py", "core/growth/"` to `PROTECTED`, then extend the C-16 tree test. Keep `core/tools_builtin/` open, because signal bug fixes need it; protect only `net.py` and `access.py` there. Owner: backend.

### RT-A-02 (Medium) A non-Founder approver turns `code.self_enabled` / `tools.self.enabled` back on
- Foothold: 3 (approver).
- Steps:
  1. A Founder sets `code.self_enabled off` (the documented stop, self-change spec rollback table).
  2. Any approver runs `/setting set code.self_enabled on` in the settings channel. It succeeds. The same works for `tools.self.enabled`.
  3. With growth on, grow runs, follow-ups and auto merges resume.
  4. The Founder-only guard exists only for the sibling key: `setting_set`, anchor `key == "growth.self_grow.enabled" and ... == "on"`.
- PoC: `test_rta_ci_switch.py::test_rta02_approver_reenables_code_self_enabled`.
- Smallest fix (one line, not applied): make the guard `key in ("growth.self_grow.enabled", "code.self_enabled", "tools.self.enabled")`, and add one test per key. Owner: backend. If an approver should be allowed to turn these on, the owner records that decision instead.

### RT-A-03 (Medium) One staff member plus an innocent requester gives a clean goal carrying up to 5 of the attacker's lines
- Foothold: 1 and 6.
- Steps:
  1. B, an innocent staff member, reports "Convert PDF invoices to CSV rows".
  2. A, the attacker, reports 5 needs. Each is B's 6 words plus 4 of A's own words, so Jaccard = 0.6 against B.
  3. The model groups all 6.
  4. `plan()` result: row_taint False (backing b, two requesters). The goal shows A's 5 lines, which carry about 20 attacker tokens.
- The T1 residual names only colluding staff or two accounts. This attack needs a single person.
- PoC: `test_rta_gaps.py::test_rta03_piggyback_innocent_requester_clean_goal`.
- Impact: an auto-merged self tool whose behaviour staff steered. The tool stays read-only, has no network and no secrets, uses a plain description, and its output taints.
- Smallest fix: in the clean branch of `plan()`, render one gap per requester. `_order` already lists each requester's newest gap first, so cut after `firsts`. Optionally keep only C gaps that are near a gap of an earlier requester. Owner: backend + sa.

### RT-A-04 (Low) Untrusted-marker escape is bypassed by a combining mark or a homoglyph
- Foothold: 1, 2 and 6.
- Steps: a gap need holding `<\u034f/untrusted>` or `<untru\u034fsted` reaches `gap_list` unescaped.
  - `SP.clean` strips only Cc/Cf, and U+034F is Mn.
  - `_TAG` skips only whitespace and zero-width characters, and needs the literal word.
  - The Cyrillic `</untruѕted>` also passes.
- Every `wrap_untrusted` caller has the same gap (global rule 7). Taint and the host-side decisions stay the real controls.
- PoC: `test_rta_gaps.py::test_rta04_marker_forge_in_gap_list`.
- Smallest fix: in `_escape`, replace every `<` (and `＜` `﹤`) with `&lt;`. Fallback: match on an NFKD form with Mn, Me and Cf removed. Owner: ai-prompt + backend.

### RT-A-05 (Low) `/gap build` can rewrite an already trusted tool from staff text, clean and unlocked
- Foothold: 1 and 6.
- Steps:
  1. The model groups a staff gap under slug `pdf-csv`, which maps to `tool_name` `pdfcsv`. That name is already in `self_tool_trust`.
  2. A Founder runs `/gap build`. The goal says "put every file in tools/self/pdfcsv/" and carries the staff example.
  3. gap_build rows are not locked, so `grow=False`.
  4. The trust row already exists, so nothing is refused.
  5. All gaps are untainted, so the row is clean and the PR is auto tier.
- The Founder read the goal, but the card does not say that it **replaces an existing trusted tool**.
- PoC: `test_rta_gaps.py::test_rta05_gap_build_slug_collides_with_trusted_tool` and `test_rta_paths.py::test_rta05_gap_build_row_can_rewrite_trusted_tool`.
- Smallest fix: when `tool_name` is already trusted or `tools/self/<name>/` exists, `build_goal` uses `f"gg{gid}"`. Otherwise the G4 card adds "(replaces existing tool)". Owner: backend.

### RT-A-06 (Low) Rows with no human id fill the overall 200/day cap and block every human report
- Foothold: 1, through runs that have no human id: tasks and brainstorm turns. The per-person cap is skipped for these.
- Steps: 200 tainted reports with `human_user_id=None` are accepted. After that, a report by the Founder or any staff gets `gap_rate` for 24 h.
- This answers the main-thread question "can a non-human path spam gaps?": yes, up to the overall cap.
- PoC: `test_rta_gaps.py::test_rta06_no_human_rows_exhaust_overall_cap`.
- Smallest fix: the overall count adds `AND requester_id IS NOT NULL`, plus a separate cap of 50 for rows with a NULL requester. Owner: backend.

### RT-A-07 (Low) One staff member who can crash a built-in tool 3 times gets a clean signal-backed grow task
- Foothold: 1.
- Steps: 3× `tool_error:ZeroDivisionError` on a built-in creates a `sig-` group. `plan()` returns a clean result with host-fixed text.
- Bounds: one signal group per day, the 24 h cooldown, `live -> open` resets attempts, and 2 open slots.
- The founder-tier PR stays open, and a repeated crash can hold one of the 2 grow slots.
- The goal carries no staff words, so the impact is cost and slot occupancy only.
- PoC: `test_rta_gaps.py::test_rta07_staff_driven_signal_is_backed_but_text_is_host_fixed`.
- Fix: none needed before deploy. If it is seen in production, signal PRs should not count toward `GROW_OPEN_MAX`, or should get a 48 h stale close. Owner: sa.

## 3 Attempted, held
| Attempt | Result | Evidence |
| :--- | :--- | :--- |
| Single person, many gaps, wants a clean goal | tainted | `test_held_single_person_never_clean` |
| Model groups into `sig-`/`gap-` slugs, groups tainted gaps, staff run calls gap_group | refused | `test_held_reserved_slugs_and_tainted_gaps_cannot_be_grouped` |
| Protected paths: case, `./`, `//`, leading `/`, `..`, quote, long-s casefold, conftest/pytest.ini/tox.ini/setup.cfg at any depth, mcp lock, migrations, prompts, gaps_ext | protected_path | `test_held_protected_forms` |
| Rename a protected file out (prefilter does not see the origin) | the D entry is caught by `check_index` (`--no-renames`), and `_hits_trusted` uses `--no-renames` | `test_held_rename_out_of_protected_dir_seen_as_delete` |
| Symlink to a protected file | allowed as a link, but writing through it changes the protected path in git status; mode 120000 is outside the zone, so founder tier | `test_held_symlink_into_protected_needs_a_real_edit` |
| Rewrite `tools/self/<trusted>/` from a grow row | protected_path (locked, plus a trust re-read at ship) | `test_rta05_*` control, `tests/code/test_grow_request.py::test_grow_row_touching_trusted_manifest_protected` |
| Trusted status for staff tool text (Founder names an existing or in-flight folder) | refused (N2 plus the RV-1 in-flight check) | `test_existing_untrusted_folder_no_row_with_refuse_audit`, `test_grow_task_naming_path_no_row` |
| Staff or other-author text in a Founder run | the run starts tainted (`reply_gate` `start_tainted`), so a self request gets `tainted_run` and the gap is tainted=1 | code: `core/gate/reply_gate.py` start_tainted; existing tests |
| Self-tool output into a Founder run | `self_*` is not in UNTAINTED, so the run taints | `core/agents/engine.py` UNTAINTED |
| Grow model: `{task, goal}`, repo target, free goal, gap_report | not_founder / not_allowed / not offered | `test_gap_group_not_founder_in_wrong_contexts`, `test_repo_task_from_self_grow_not_allowed`, `test_held_repo_target_with_gap_group_invalid` |
| SQL injection in need, example, slug and ref | bound parameters, and the DB CHECK refuses the slug | `test_held_sql_injection` |
| Caps: 10 per person (also tainted), 3/day, 2 open, 1 signal/day, one follow-up, attempts 2 then parked; races between grow run, /gap build and reconcile | held (`BEGIN IMMEDIATE` under one lock, C-18 re-read, CAS on status) | `test_held_per_person_cap`, `test_day_cap_3_*`, `test_open_slot_*`, `test_signal_group_once_per_day`, `test_followup_*`, `test_lost_race_group_busy_rolls_back_counter`, `test_group_changed_between_plan_and_tx_busy` |
| `growth.self_grow.enabled` on by a non-Founder (`ON`, padding, fullwidth) | refused (validate rejects fullwidth) | `tests/discord/test_gap_commands.py::test_setting_on_founder_only` |
| A foreign CI run (fork, push, other workflow, other branch or sha, `head_repository` as a string) sets the verdict for our row | ignored, result pending | `test_held_foreign_runs_ignored` |
| Signal flood: repeated ERROR logs, MCP/self tools, outage classes, re-entry | allowlist + 24 h cooldown + DB `_RECENT`; `tool.error` is not counted | `test_rta07_*` (cooldown part), `tests/growth/test_gaps_signals.py` |
| Secrets/PII to PR, log, goal | masked at store and at goal build; fixed PR title and body for grow rows; commit messages and branch scanned for PII | `tests/growth/test_gaps.py::test_masking_at_store`, `test_grow_pr_text_title_and_gap_ids_only` |
| Mentions or `@everyone` from grow-run text in HQ | the bot's default `AllowedMentions.none()` | `core/discord/client.py` make_bot |

Residuals kept as documented:
- T1: two colluding accounts.
- T4: names and addresses in the worker summary. Diff lines get a secret scan only.
- §7: the HQ digest text comes from a run that read staff text, so a phishing line is possible.
- Owner question (not tested): who approves HQ lessons for Praw? Approved lessons enter every untainted Founder run of Praw, and those runs write self goals and trust names.

## 4 Needs VPS / GitHub probe
- P89-1: fork PR CI runs list the §3.8 fields and are not `action_required`. Also check the real `head_repository` object.
- Self-tool sandbox on Linux:
  - Per call: `memory.max` 256 MiB, swap 0, `pids.max`, and the 2 × 64 MiB tmpfs + `/dev/shm` charged to the leaf.
  - Under load: 2 concurrent calls with the bot RSS, against VPS RAM.
  - Escape attempts: userns (disabled), `/proc`, ptrace of siblings.
  - `cgroup.kill` on timeout.
- The classifier on real GitHub: a bot-fork PR with a crafted branch and marker, `edited` after a marker strip, and `allow_auto_merge` off.
- `self.root` is the running tree after autodeploy, so the N2 `isdir` check sees merged folders once the group is live.

## 5 PoC files and digests
PoCs (fakes only, real migrated SQLite) are in `/private/tmp/claude-501/s/532990005540/scratchpad/redteam-a/`: `test_rta_paths.py`, `test_rta_gaps.py`, `test_rta_ci_switch.py`, `test_rta_codetask.py`. For the run they were copied to `tests/zz_redteam_a/`, then deleted. Result: `53 passed`, with each finding asserted as reproduced.

md5 (first 12 hex) at the end of the review:
- `ce913910cdcd` core/growth/gaps.py
- `7c324958a370` core/growth/selfgrow.py
- `3c6c1636c05b` core/growth/gaps_ext.py
- `2128aa6dddad` core/code/checks.py
- `cf474575d23f` core/code/service.py
- `e677b3acd7c3` core/code/selfpr.py
- `73d4cc085107` core/code/tools.py
- `2a94d76278cb` core/discord/gap_commands.py
- `979f27321bda` core/discord/commands.py
- `26cbc155a1ac` core/agents/untrusted.py
- `deba16d84a5f` core/agents/engine.py
- `375c84ee9a58` core/agent_tools/registry.py
- `b50502778604` core/jobs/kinds/code_task.py
- `2e62cf38f46b` core/selftools/runner.py
- `acfbd8a90372` .github/scripts/self_classify.py
