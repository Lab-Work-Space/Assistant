---
title: "TASK-089 self-grow loop: test report (T89-33, T89-34, T89-35)"
status: Final
date: 2026-12-21
task: TASK-089
---

# TASK-089 test report

## Contents
- 1 Verdict
- 2 Added tests (T89-33)
- 3 Spec section 7 coverage (T89-34)
- 4 Gate 1 coverage
- 5 Existing assertions recheck
- 6 Switch, skip and hidden-test scans
- 7 Mutation proof
- 8 Full regression (T89-35)
- 9 Defects
- 10 Not run

## 1 Verdict
ACCEPTANCE: met on fakes (Linux paths driven with platform patched to linux; macOS host). Real GitHub probe P89-1 (T89-36) is blocked on owner prerequisites G-1 and G-2 and was not run. The switch `growth.self_grow.enabled` must stay off until P89-1 is recorded.
No Critical or High defect found by this stage. One stale test failed once in the first full run (see 8) and was fixed by the main thread mid-run (commit 1baaaf6).

## 2 Added tests (T89-33)
| File | Tests | Covers |
| :--- | :--- | :--- |
| `tests/growth/test_acceptance.py` | `test_a1_two_people_group_clean_row_live_notice_once_per_thread` | A-1: real GapService + real CodeService; two people report near-identical needs (one reports twice in one thread), the grow run groups them, the row is `tainted=0`, the PR marker ends `taint=clean`, no staff example text in the goal; merge + deploy, reconcile makes the group `live`, G1 is posted once per distinct thread (50 and 60), a second reconcile posts nothing |
| | `test_a2_one_non_founder_two_reports_tainted_marker` | A-2: row `tainted=1`, marker `taint=tainted`, no `taint=clean` |
| | `test_a3_pipeline_noise_records_zero_gaps` | A-3: 10 x `tool_error:ConnectError`, 10 x `mcp.server_down`, 10 x `code.start_failed` record zero gaps and zero groups; positive control: 3 x `tasks/task.run_failed` on the same harness records 1 gap |
| | `test_a4_switch_off_no_claim_and_open_grow_pr_loses_marker_not_merged` | A-4: switch off, the real GrowRunner tick claims no day (`grow_runs` empty), the watcher PATCHes the body without the marker and sends no merge (PUT); positive control: switched on the same day the runner claims the day |
| `tests/growth/test_spec_fixes.py` | `test_record_signal_insert_has_signal_key_and_check_passes`, `test_name_logged_equals_the_logged_call_name`, `test_refuse_audits_not_allowed_and_grow_signal_day` | #67 (the three fixes, driven through real code: record_signal, Registry.invoke, CodeService.request) |
| `tests/growth/test_gaps_scans.py` | `test_source_pins`, `test_source_pins_catch_planted_violations` | #65 raw-text pins plus negative controls that plant each violation |

Loop-guard half of #65: `tests/growth/test_selfgrow.py::test_run_once_guards` (T89-28, `run_once` returns `("skipped","paused",None)`) plus the new `test_acceptance.py::test_paused_loop_guard_tick_leaves_paused_row_and_no_engine_call` (real `tick` leaves the `grow_runs` row `skipped/paused`, no engine call, with a control that the pause was the cause).

## 3 Spec section 7 coverage (T89-34)
All 67 numbers and A-1..A-4 have at least one test; none PENDING, skipped or xfail. 272 TASK-089 test functions were scanned with an AST check: all contain an assert or `pytest.raises` except 4 whose assertions live in a helper (`_busy` in `test_grow_request.py`: 3 tests) or are the "row inserts without error" half of a CHECK pair (`test_good_rows`, paired with `test_bad_row_refused`).

| # | Test(s) |
| :--- | :--- |
| 01 | `test_migration_0017.py::test_sql_equals_spec, test_bad_row_refused, test_good_rows, test_fk_enforced, test_uniques, test_0017_on_0016_with_rows, test_0017_not_rerun` |
| 02 | table counts in `test_migration_0008/0011/0014/0015.py` (+9, +9, +7, +5, diff checked) |
| 03 | `test_settings_grow.py::test_keys_and_validation, test_seeds_and_reset`; `test_persona_settings.py:105` |
| 04 | `discord/test_gap_commands.py::test_setting_on_founder_only` |
| 05 | `growth/test_gaps.py::test_initial_offers_override_only_spec, test_specs_override_only_and_initial_offers_only_report`; `test_persona_settings.py` GRANTABLE |
| 06 | `test_gaps.py::test_eligible_report_stores_untainted_and_logs_no_text` |
| 07 | `test_gaps.py::test_ineligible_matrix_tainted, test_check_refuses_untainted_voice_note_row` |
| 08 | `test_gaps.py::test_masking_at_store, test_webhook_and_straddle_masked, test_empty_need_invalid`; `code/test_selfpr_mask.py` |
| 09 | `test_gaps.py::test_once_per_run_and_person_rate, test_gap_rate_overall_200` |
| 10 | `test_gaps_engine.py::test_offered_to_every_persona_and_deny_removes, test_absent_with_tools_override` |
| 11 | `test_gaps_signals.py::test_three_value_errors_one_gap, test_two_none_spread_none_six_one, test_fires_again_after_24h` |
| 12 | `test_gaps_signals.py::test_never_counted` (14 cases) |
| 13 | `test_gaps_signals.py::test_three_counted_errors_one_gap, test_not_counted, test_critical_level_counts` (WARNING none: `test_raising_signal_still_writes_line`) |
| 14 | `test_gaps_signals.py::test_not_counted, test_db_failure_logs_signal_failed_only, test_db_failure_does_not_reenter, test_on_log_reentry_guard_drops_nested_call` |
| 15 | `test_gaps_signals.py::test_worker_thread_schedules_one_record, test_log_worker_thread_one_record, test_raising_signal_still_writes_line` |
| 16 | `test_gaps_signals.py::test_live_group_reopens_and_audits, test_dismissed_parked_unchanged` |
| 17 | `test_gaps.py::test_gap_list_untainted_only_no_person_ids_and_wrapping, test_gap_list_refused_outside_self_grow, test_gap_list_cap_keeps_marker_pairs` |
| 18 | `test_gaps.py::test_gap_group_creates_attaches_audit_bumps, test_gap_group_refusals_all_or_nothing, test_gap_group_refused_outside_self_grow_and_signal_gap` |
| 19 | `test_gaps_engine.py::test_untainted_rules, test_grow_run_stays_untainted_after_three_tool_kinds` |
| 20 | `code/test_grow_request.py::test_tainted_run_with_gap_group_refused` |
| 21 | `test_grow_request.py::test_gap_group_not_founder_in_wrong_contexts, test_repo_task_from_self_grow_not_allowed`; `test_code_tools.py::test_validate` |
| 22 | `test_grow_request.py::test_request_switch_off_tokens`; `test_selfgrow.py::test_run_once_guards` |
| 23 | `test_grow_request.py::test_day_cap_3_counts_self_grow_only_local_midnight` |
| 24 | `test_grow_request.py::test_open_slot_cap_and_founder_slot_3, test_open_slot_rules_failed_and_swept` |
| 25 | `test_gaps.py::test_plan_*` (9 cases incl. N1b x2, notify cap 50, is_owner exception) |
| 26 | `test_gaps.py::test_plan_tokens_and_no_writes` |
| 27 | `test_gaps.py::test_goal_format_and_no_person_ids, test_goal_max_length_six_gap_fixture, test_build_goal_wraps_ungrouped_and_includes_tainted` (protected sentence absent for gap_build) |
| 28 | `test_gaps.py::test_plan_goal_protected_all_gaps` |
| 29 | `test_grow_request.py::test_start_writes_all_rows_in_one_tx, test_lost_race_group_busy_rolls_back_counter` |
| 30 | `test_grow_request.py::test_gap_build_*` (4), `test_grow_ctx_works_where_toolctx_did`, `test_start_grow_not_founder_and_disabled` |
| 31 | `test_grow_request.py::test_request_has_no_grow_param_and_specs_pass_two_args`; scan #65 |
| 32 | `code/test_grow_paths.py::test_grow_path_rule, ..._odd_forms..., test_job_payload_grow_and_locked`; `test_grow_request.py::test_payload_grow_and_locked_only_for_self_grow_rows` |
| 33 | `growth/test_gaps_reconcile.py::test_red_ci_followup_once_then_close_after_24h_then_parked, test_red_close_boundary` |
| 34 | `test_gaps_reconcile.py::test_worker_failed_no_pr_follows_up_worker, test_no_retry_errors_fail_without_followup` |
| 35 | `test_gaps_reconcile.py::test_gap_build_rows_get_no_followup_no_close` |
| 36 | `test_gaps_reconcile.py::test_switches_off_no_followup_fail_and_close` |
| 37 | `code/test_self_ci.py::test_foreign_runs_ignored, test_verdicts, test_grow_ci_*` |
| 38 | `test_gaps_reconcile.py::test_merged_then_deployed_goes_shipped_then_live, test_manual_required_goes_live_only_on_daily_is_live, test_deploy_waiting_stays_shipped`; `test_gaps.py::test_ungroup_moves_gap_and_reopens_failed` |
| 39 | `test_gaps.py::test_live_one_post_per_thread_then_nothing, test_live_bug_posts_g2_missing_channel_skipped` |
| 40 | `growth/test_selfgrow.py` lines 49-134 (9 tests) |
| 41 | `test_selfgrow.py::test_run_once_exact_request, test_run_id_dropped, test_prompt_missing, test_run_once_nothing_no_engine, test_run_once_no_run_id_attr_and_engine_error` |
| 42 | `test_selfgrow.py::test_g3_footer_lists_codes` |
| 43 | `discord/test_gap_commands.py::test_list_*` (5 tests) |
| 44 | `test_gap_commands.py::test_build_two_steps_card_has_no_goal, test_build_confirm_mismatch_malformed_g7, test_build_gap_wrap_access_and_denials` |
| 45 | `test_gap_commands.py::test_dismiss_states_masking_audit_and_ids_cleared, test_dismiss_wraps_loose_gap_and_reason_option_max_length` |
| 46 | `test_gaps.py::test_sweep_retention_fk_integrity_trust_kept` |
| 47 | `growth/test_gaps_ext.py::test_startup_refusals` (14 cases) |
| 48 | `test_gaps_engine.py::test_trigger_self_grow`; `test_gaps_ext.py::test_extension_order`; `code/test_code_ext.py`, `reminders/test_misc.py` |
| 49 | `test_gaps.py::test_no_stop_word_filter_short_tokens_kept, test_stop_word_tail_not_near, test_thai_never_corroborates, test_jaccard_boundary` |
| 50 | `test_gaps.py::test_injection_grouping_unrelated_gap_taints_row, test_injection_on_founder_group_stays_clean` |
| 51 | `test_gaps.py::test_ungroup_*`; `test_gap_commands.py::test_ungroup_*` |
| 52 | `selftools/test_plain_schema.py` (13 tests); `test_discovery.py`, `test_offer.py` |
| 53 | `test_grow_request.py` trust tests (lines 400-480, 641-663); `code/test_grow_scans.py::test_trust_scan` |
| 54 | `test_grow_request.py::test_grow_row_touching_trusted_manifest_protected, test_founder_human_row_may_touch_trusted_folder`; `test_grow_paths.py::test_job_payload_grow_and_locked` |
| 55 | `test_gap_commands.py::test_build_two_steps_card_has_no_goal, test_build_attachment_survives_masking_and_lists_every_shown_gap` |
| 56 | `code/test_grow_watcher.py` (7 tests); `test_grow_request.py::test_stale_locked_snapshot_refused_at_ship` |
| 57 | `test_grow_request.py::test_grow_pr_text_title_and_gap_ids_only, test_grow_pr_text_masks_ids` |
| 58 | `test_gaps_ext.py::test_tool_signals_builtin_only, test_wiring_and_recover`; `test_grow_request.py::test_signal_group_once_per_day` |
| 59 | `test_gaps_scans.py::test_error_inventory`; `test_gaps.py::test_counted_events_not_excluded`; `test_gaps_signals.py::test_flood_one_record, test_fires_again_after_24h` |
| 60 | `test_gaps.py::test_plan_skips_one_offending_gap`; `test_grow_request.py::test_start_writes_all_rows_in_one_tx` |
| 61 | `test_gaps_scans.py::test_protected_tree`; `test_grow_paths.py::test_rename_old_path_checked, test_pytest_config_files_protected` |
| 62 | `test_gap_commands.py::test_list_approver_scope` |
| 63 | `test_grow_request.py::test_group_changed_between_plan_and_tx_busy, test_ungroup_between_plan_and_tx_busy, test_updated_at_changed_busy` |
| 64 | `test_gaps_scans.py::test_settings_write_scan` |
| 65 | `test_gaps_scans.py::test_source_pins` (T89-33, new) + `test_selfgrow.py::test_run_once_guards` |
| 66 | `test_gaps.py::test_live_single_tainted_reporter_notified_via_plan_ids, test_live_gap_build_notifies_every_agent_gap_shown` |
| 67 | `growth/test_spec_fixes.py` (T89-33, new, 3 tests) |
| A-1..A-4 | `growth/test_acceptance.py` (T89-33, new) |

## 4 Gate 1 coverage
| Condition | Tests |
| :--- | :--- |
| G1T089-01 / C-18 tx re-read | #29, #63 (3 tests) |
| G1T089-02 / C-22 `start_grow` unreachable | #31, #65 `test_source_pins` |
| G1T089-03 / C-16, N6 | #32, #61 |
| G1T089-04 / C-13, C-14 | #11-#15, #58, #59 |
| G1T089-05 / C-12 masking | #06, #08, #57 |
| G1T089-06 tainted run refused | #20 |
| G1T089-07 / C-21 only a Founder turns growth on | #04, #64 |
| C-08 corroboration, ungroup | #25, #49, #50, #51 |
| C-09 plain text, trust, locked | #52, #53, #54 |
| C-10 card bytes | #44, #55 |
| C-11 / N5 growth off strip and ship gate | #56 |
| C-15 skip never park | #28, #60 |
| C-17 approver scope | #43, #62 |
| C-19 `human_message` only | #01, #07 |
| C-20 fresh Founder | #25 (`..._lost_founder_tainted`, `..._is_owner_exception...`) |
| C-23 live notices | #39, #66 |
| N1a, N1b, N2, N3, N4 | #49, #25, #53, #08/#45, #52 |
| A4/A5 amendments (RV-1, RV-3, RW-1..RW-4) | `test_followup_*`, `test_refused_*_followup_*`, `test_bump_resets_attempts_only_from_live`, `test_retry_on_covers_fail_call_sites`, `test_founder_followup_on_grow_row_never_lifts_trust`, `test_trust_refused_while_a_group_is_in_flight`, `test_stale_locked_snapshot_refused_at_ship`, `test_pytest_config_files_protected` |
| P89-1 fork PR CI runs | cannot be tested locally: needs a real GitHub fork, tokens and CI (owner prerequisites G-1, G-2). `pr_ci_verdict` filtering is covered on fakes (#37). Probe T89-36 blocked. |

## 5 Existing assertions recheck
Run explicitly: `.venv/bin/python -m pytest -p no:cacheprovider -q tests/test_migration_0008.py tests/test_migration_0011.py tests/test_migration_0014.py tests/test_migration_0015.py tests/test_migration_0017.py tests/code/test_code_tools.py tests/test_overlay_prompt.py tests/test_agent_engine.py tests/test_praw_manage_work.py tests/selftools/test_discovery.py tests/selftools/test_offer.py tests/code/test_self_watcher.py tests/code/test_self_publish.py tests/test_persona_settings.py tests/code/test_code_ext.py tests/reminders/test_misc.py` -> `496 passed in 42.10s`. `git diff 6dcf4a3..HEAD` of the four count files shows exactly the planned edits (+4 to +9, +4 to +9, +2 to +7, +0 to +5).

## 6 Switch, skip and hidden-test scans
- `growth.self_grow.enabled` seeded `off` (`core/settings/service.py:23`, `_GROW_SEEDS`). The only code that writes `settings` rows is `SettingsService.set` (`core/settings/service.py:254`); `set(` call sites are pinned by #64 to `core/discord/commands.py` (1) and `core/growth/personas.py` (3, `approval.*` keys). No migration, script, `deploy/` or `.github/` file sets it. The "on" gate in `setting_set` normalises with `strip().lower()` and the validator only accepts `on`/`off`, so no spelling bypasses it.
- No `skip`, `skipif`, `xfail` or `PENDING` added by TASK-089 (`git diff 6dcf4a3..HEAD -- tests` added lines containing those words are the words "skipped" in assertions only). All 30 skips in the full run are pre-existing: `live_net` (22), Linux-only sandbox or RLIMIT (6), `claude_agent_sdk` missing (1), darwin self tools (1).

## 7 Mutation proof
Scratch copy (not the shared tree); baseline green first. Each mutant must fail at least one test.
| Mutant | Killed by |
| :--- | :--- |
| `row_taint` forced False | `test_a2_...` |
| runner no longer checks `_on()` | `test_a4_...` |
| `signal_key` NULL in signal INSERT | `test_a3_...` (positive control) |
| `on_fail` receives `call.name` | `test_name_logged_equals_the_logged_call_name` |
| `not_allowed` removed from AUDITED / `grow_signal_day` renamed | `test_refuse_audits_not_allowed_and_grow_signal_day` |
| planted `start_grow(` in `core/code/tools.py` | `test_source_pins` |
| live notice posts per gap, not per thread | `test_a1_...` |
| goal shows examples of all gaps | `test_a1_...` |
| Jaccard threshold 0.6 to 0.3 | `test_stop_word_tail_not_near` |
| fresh Founder check removed | `test_plan_one_person_two_reports_and_lost_founder_tainted` |
| `not ctx.tainted` dropped from eligibility | `test_ineligible_matrix_tainted` |
| tx re-read (`updated_at`/members) removed | `test_group_changed_between_plan_and_tx_busy` |
| N5 `grow_disabled` at ship removed | `test_growth_off_while_running_grows_no_pr` |
| RV-1 ship-time trust recheck removed | `test_stale_locked_snapshot_refused_at_ship` |
| card hash changed | `test_build_two_steps_card_has_no_goal` |
| setting_set Founder gate disabled | `test_setting_on_founder_only` |
| approver scope allows Founder-room gaps | `test_list_approver_scope` |
| loop guard `paused` return disabled | `test_paused_loop_guard_tick_leaves_paused_row_and_no_engine_call` |
The paused-guard tick test was also killed by removing the guard. All 18 killed. Not mutated: the other ~250 tests (sampled by guard, not exhaustive).

## 8 Full regression (T89-35)
Run 1 (HEAD 696bc96 plus main-thread commits during the run): `1 failed, 5615 passed, 30 skipped in 956.32s`. The one failure `tests/test_artifact_settings.py::test_job_concurrency_default` is a stale TASK-088-era pin that the main thread fixed in commit 1baaaf6 during the run; it passes alone (`14 passed`). Run 2 on HEAD 8706a50: see the result line below.
Run 2 (HEAD 8706a50, collected before `test_paused_loop_guard_tick_...` was added): `2 failed, 5625 passed, 30 skipped in 956.06s (0:15:56)`. Neither failure is TASK-089 code and both pass when re-run (`.venv/bin/python -m pytest -q -p no:cacheprovider -k "test_neg_ogg_speex or test_invalid_fields" tests` -> `8 passed, 5617 deselected in 12.66s`):
- `tests/acceptance_tools/test_e2e_audio.py::test_neg_ogg_speex`: pytest unraisable-exception ExceptionGroup collected from an earlier test's garbage collection (passed in run 1). Flaky, voice area.
- `tests/test_cards.py::test_invalid_fields[a2-...too_far]`: the parameter `today+731 days` is computed at collection; the run crossed local midnight (2026-12-21 to 2026-12-22), so the date was 730 days away and no longer "too far". Date-dependent test, not a product defect. Suggest freezing `_today()` in that test (owner: whoever owns `tests/test_cards.py`).
The new paused-guard test: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/growth/test_acceptance.py tests/growth/test_spec_fixes.py tests/growth/test_gaps_scans.py` gives `5 passed` for the acceptance file; with the growth, grow-request, grow-paths, grow-watcher, gap-commands and docs-index tests together: `399 passed in 33.30s`.
Linux CI (TASK-088 sandbox cases) is the main thread's Docker run, not part of this report. darwin: the grow and runner `not_configured` cases pass (`test_request_switch_off_tokens`, `test_run_once_guards`).

## 9 Defects
| ID | Sev | Finding |
| :--- | :--- | :--- |
| NOTE-2 | Info | Two non-TASK-089 flakes in the full run (section 8): a midnight-dependent date in `tests/test_cards.py` and an unraisable-exception leak in `test_neg_ogg_speex`. |
| NOTE-1 | Info | `tests/test_migration_0017.py::test_good_rows` has no explicit assert (insert-must-not-raise). Acceptable, paired with `test_bad_row_refused`. |

No product defect found.

## 10 Not run
- P89-1 / T89-36 real fork PR CI probe (owner prerequisites).
- Linux Docker (main thread).
- Mutation of all 272 TASK-089 tests (18 targeted mutants only).
