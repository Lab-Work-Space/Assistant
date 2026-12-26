---
title: "Security Gate 2 — TASK-098 Part B, QA lenses, and the hq_reason fix"
date: 2026-12-26
status: passed
verdict: PASSED
spec: docs/specs/2026-12-26-head-staff-and-qa-spec.md (sections 4, 11, 12, 18)
base: docs/security/2026-12-26-gate1-task098-staff-qa.md
tree: commit 011a94a against 8d2d93b, plus the changes of section 4 (md5 list in section 11)
---

# Security Gate 2 — TASK-098 Part B, QA lenses, and the hq_reason fix

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. Findings](#3-findings)
- [4. Fixed in this audit](#4-fixed-in-this-audit)
- [5. M-1: what a lens can read or write](#5-m-1-what-a-lens-can-read-or-write)
- [6. Addresses](#6-addresses)
- [7. Buttons and races](#7-buttons-and-races)
- [8. Migration 0019](#8-migration-0019)
- [9. The hq_reason fix](#9-the-hq_reason-fix)
- [10. Checked, residuals, not checked](#10-checked-residuals-not-checked)
- [11. Audited files](#11-audited-files)

## 1. Verdict
**PASSED.** The three Part B conditions of Gate 1 hold, and each has a test that fails without the protection. No Critical, High or Medium finding. Three Low findings: 01 is fixed here, 02 and 03 may stay open for PR 1.

One task for a person, on the live server: read the stored lessons of section 9 once.

## 2. Gate 1 conditions
Each protection was removed in a scratch copy, one at a time, and the tests were run.

| Condition | Protection removed | Test that fails |
| :--- | :--- | :--- |
| G1T098-01 | `open_urls` for every lens; addresses of all tasks; addresses of a check run; no limit of 20 | `test_open_urls_facts_only_from_this_task_and_its_needs` |
| 01 | `_seen` without the allowed set of the run | `test_step_records_only_addresses_the_run_could_open`, `test_a_hostile_result_gives_the_reviewer_no_new_power` |
| 01 | `seen` sent by the model is kept | `test_step_records_only_addresses_the_run_could_open` (extended here; before, nothing failed). The schema refusal is `test_seen_in_the_arguments_is_refused` |
| 01 | the engine ignores `open_urls`; learned lessons reach a lens | `test_engine_host_model_no_lessons_and_open_urls` |
| 01 | a second place sets `open_urls` | `test_only_the_lens_builder_sets_the_model_or_the_addresses` |
| G1T098-02 | the personal-data pattern | `test_personal_data_picks_security` |
| G1T098-03 | `hidden()`, or `clean_text` | `test_findings_stored_once_and_hidden_characters_dropped` |
| 03 | escaping in `findings.md` | `test_g1t098_03_a_masked_link_in_problem_shows_its_address` |
| M-1 | the url-only rule of `analysis_pdf` | `test_a_lens_run_reads_a_pdf_by_url_only`, `test_a_hostile_result_gives_the_reviewer_no_new_power` |

## 3. Findings

**G2T098-01 [Low, fixed] A key in a meeting topic goes unmasked into the project's files and Drive folder (`core/projects/report.py:35` `meeting_closed`, `core/projects/render.py:51` `esc`).**
- `meeting_closed` copied the topic without masking. It then went raw into the Drive folder name (`docs.py:19`), the report file and the prompts of the report, round and closing runs. Cards, status and `/project` lists were masked by `esc_card`.
- The result file was masked, but too late. `esc` puts a backslash before `_`, and a key with a backslash in it matches no pattern. So `mask_secrets(esc(x))` returned GitHub, Anthropic, Google and OAuth client key shapes whole. This was run.
- Not reachable through results, titles, plan fields or findings. `_txt`, `plan._clean` and `project_findings` mask them on entry. This was run for ten key shapes, and also with a hidden character inside the key.
- `esc_model` leaves `_` alone, but an exact secret value holding `[`, `&`, `<` or `\` was missed in the text of the closing run.
- The code is from TASK-094, not from this change.
- Why Low: a topic comes from a person or from a persona that starts a meeting, and it is already shown in the thread title. The new places are the company's own Drive and the model provider. No path to a public place was found.
- Projects created before the fix keep their stored topic and folder name.

**G2T098-02 [Low, fixed by main after the audit] A checker's note can appear as an objection of the reviewers (`core/discord/project_cards.py:178`, `found.startswith("Reviewers found ")`).**
- Case: at the round limit the first check returns the task with the note `Reviewers found nothing wrong. Press Skip.` The stuck card prints that under "Still open". It needs no earlier pass, so it also happens with the switch off. After an earlier pass the card may attach that pass's findings.
- This was run. The text stays escaped, pings nobody and changes no button. The Founder may only believe the wrong source.
- Fix (backend): decide by a host value, for example `found == digest(rows)`, not by the first words.

**G2T098-03 [Low, open] The test that pins the writers of `model` and `open_urls` can be passed by (`tests/projects/test_lens_run.py:297` `host_field_writers`).**
- Not seen by the scan: `setattr(req, 'open_urls', u)`, `partial(AgentRequest, model=...)`, `replace(r, **d)`, an alias of `AgentRequest`. The scan reads `core/` and `tools/` only.
- No such code exists today. Every file that names `AgentRequest` was listed.
- Fix (backend, with T98-22, which adds the second allowed caller): refuse these forms in files that name `AgentRequest`.

## 4. Fixed in this audit
| File | Change |
| :--- | :--- |
| `core/projects/render.py` | `esc` and `esc_model` mask first, then escape. All callers get it, as `esc_card` already did |
| `core/projects/report.py` | the topic is masked when the project is created |
| `tests/projects/test_report.py` | `test_a_key_in_the_meeting_topic_is_stored_masked_and_not_in_the_folder_name`; fails without the fix |
| `tests/projects/test_render.py` | `test_a_key_in_a_topic_or_model_text_is_masked_before_the_escaping`, `test_an_exact_secret_with_a_bracket_is_masked_in_model_text`; both fail without the fix |
| `tests/projects/test_lens_run.py` | `seen` from the model is dropped when the run could open nothing |
| `tests/projects/test_lenses_flow.py` | `test_as5_a_card_of_another_pass_changes_nothing`; the check in `_unchecked` had no test |

## 5. M-1: what a lens can read or write
| Tool | Sources | Result |
| :--- | :--- | :--- |
| `web_search` | a query, 5 for each run | reads no internal content. Queries with secrets, email, phone or ID numbers are refused in `project_task` |
| `calc` | numbers | nothing |
| `analysis_link` | `url`, `attachment` | a lens has no attachments. Links inside a page stay closed (`test_link_page_links_join_only_for_people`) |
| `analysis_pdf` | `url`, `attachment`, `library`, `workspace` | the last three give `invalid_source`, with and without `ocr` |
| `project_findings` | none | the only write: the step of its own run row, once |

- **Forced calls.** The registry accepts only a tool from the list of the run. All other known tools are refused (`test_lens_run_is_offered_only_its_tools_and_a_forced_call_is_refused`).
- **`last_tool`.** The last round offers `project_findings` alone and calls through the same list. If it is blocked, nothing is called and the try counts as failed.
- **Human trigger.** None of the five tools needs one, and the run has no human id, so a tool that needs one would refuse.
- **`tools_builtin` missing.** `facts` cannot run and ends on the "not checked" card. The other lenses run with `project_findings` only, as spec 4.3 says.
- **Projects module missing.** The PDF rule is then off, but no lens can run either: only that module starts one and writes its run row. If reading the row raises, the tool fails.

## 6. Addresses
`check_url` and `urls_in` were run on 26 forms.

| Form | Result |
| :--- | :--- |
| upper case, final dot, full-width letters or dots, `:443`, `#fragment` | same address as the plain one, so the same host |
| Cyrillic letter in the host | another address (`xn--...`), not in the set |
| `%61` for `a`, `/a/../a`, changed query, `http` for `https`, hidden character in the path | another address, not in the set |
| user name part, backslash before `@`, other port | refused |
| IP numbers in any notation, `localhost`, `.internal` | refused |
| a public name that resolves to an internal IP | passes `check_url`. The fetch proxy decides, as before this task |

- **Redirects.** A recorded address may redirect somewhere new. The reviewer's request holds nothing from the project, so nothing leaves.
- **Carrying text out.** The maker cannot add an address: `seen` is the overlap with the addresses its searches, redirects and the approved text gave. A steered lens can still put words of the result in a search query, as a round can today.

## 7. Buttons and races
"Proven" means that the test failed when the protection was removed.

| Case | Test | Proven |
| :--- | :--- | :--- |
| Founder only, both buttons | `test_unchecked_buttons_are_founder_only`, `test_the_two_buttons_of_the_not_checked_card_and_what_the_result_report_says` (real SQL) | yes |
| second press, old card | `test_as5_try_again`, `test_as5_accept_unchecked`, `test_as5_orphan` | yes |
| card of another pass | `test_as5_a_card_of_another_pass_changes_nothing` | yes |
| late lens result, other pass | `test_as3_orphan` | yes |
| new version during a pass | `test_a_new_plan_version_in_the_middle_of_a_pass` | passes; no protection removed for it |

- A press at the same moment as a cancel, and as the approval of a new version: both orders, both buttons, run as scratch tests with the real repository. The old task ends `cancelled`, no run starts and nothing is reported done.
- `repo.again` and `repo.waive` have no caller but the card handler.
- The compare of `lens_pass` in `LensFlow._close` has no test of its own. The `closing` guard and the state compare cover the same case, and no way to reach it was found.

## 8. Migration 0019
- The file equals the spec block (`test_sql_equals_spec`).
- The tables of 0018 and 0019 were compared. `project_runs`, `project_cards` and `project_tasks` differ only in the new kinds, columns and lens rules. No index was lost, no trigger exists, and no table refers to the two rebuilt ones, so dropping them deletes nothing else.
- Upgrade with live rows (a running check with a saved step, an open card): `test_upgrade_from_0018_keeps_old_rows`, `test_live_rows_upgrade_and_recover_settles_the_run`, `test_a_0018_database_with_a_task_under_review_is_upgraded_and_runs_to_done`.
- Rollback with a live lens row, a lens run and an open "not checked" card: the task goes back to `reviewing` and the member is `fired` (`test_rollback_on_copy`).
- **Part A can use this schema as it is.** Conditions 04 to 12 of Gate 1 need code only.

## 9. The hq_reason fix
- Old and new code were compared over all Thai keywords and 41037 lines of the repository. Only `ชำระ` and `คำสั่งระบบ` change, always from "department head" to "HQ".
- Tests: `test_every_thai_keyword_matches`, `test_sara_am_gate1_sentences`. Both fail without the fix.
- `hq_reason` runs once, when a lesson is proposed. **Stored lessons do not move.** An approved one stays in the prompts, and a pending one stays with the department head.
- What to do: after the deploy, run this read-only query once. It was tested on a scratch database with both spellings of `ำ`.

```sql
SELECT code, status, scope_kind, scope_id, body FROM lessons
WHERE status IN ('pending','approved') AND g1_hit IS NULL
  AND (instr(replace(body, char(3661,3634), char(3635)), 'ชำระ') > 0
    OR instr(replace(body, char(3661,3634), char(3635)), 'คำสั่งระบบ') > 0);
```

A person reads each row, then removes or rejects what HQ would not have approved. No rows means nothing to do. This does not hold PR 1.

## 10. Checked, residuals, not checked
**Checked, no finding**
- **Findings that steer the maker.** They reach the round only inside `<untrusted>` blocks. A round still cannot write outside without a Founder's click.
- **Text on cards.** Line breaks inside a finding are joined, and links, mentions and spoilers are escaped (run with a forged list line).
- **Logs.** `test_no_project_or_finding_text_in_any_log`.
- **Public repository.** The added lines were searched for email addresses, phone numbers, IP addresses, long ids, key shapes, home paths and the owner's name. Only invented examples were found.

**Residuals**
- R-1: a hostile result can talk a reviewer into accepting (Gate 1 R-3). One reviewer that obeys cannot finish a task while another objects. All of them obeying is possible.
- R-2: an approver who is not a Founder can turn `qa.lenses` off. Spec section 7 allows it, and the change is in the audit log.
- R-3: R-4 and R-5 of Gate 1 stay as they are.

**Run**
- `tests/projects`: `802 passed in 126.88s`.
- `tests/discord`: `73 passed in 9.24s`.
- Before the last change in `report.py`: lens cards, PDF tool, `test_growth_g1.py`, `test_migration_0019.py`, `test_qa_prompts.py`, `test_settings_projects.py`: `309 passed in 31.05s`.

**Not checked**
- The full test suite after the change in section 4, and CI.
- Any real model: how often a reviewer follows a hostile result is unknown.
- Real Discord and Drive, the live server, its lessons and its settings.
- The fetch proxy and sandbox: not part of this change.
- `tests/test_docs_index.py` fails until this file is in `docs/security/_index.md` (T98-12).
- Supply chain, base image, native memory: not applicable. No dependency, image or native code changed.
- Missing context: the project has no `CLAUDE.md` and no `.claude/rules`.

## 11. Audited files
| md5 | File |
| :--- | :--- |
| c2275dbee918683c680984f58df4931f | core/agent_tools/project.py |
| 50d83bae512e3f036d0952f36c560f56 | core/agents/engine.py |
| b7eb895c600ce0583b6a2b96b3b56398 | core/discord/commands.py |
| ad8c3dd8abc3f6e96b4ab4a92ee60bdd | core/discord/project_cards.py |
| a627d6e978d908358d131833afeb608c | core/growth/g1.py |
| 14d0a7bd34063b7ac84ea9d5341001d6 | core/interfaces.py |
| 5027808ea5357881933fa6f806414d20 | core/migration/versions/0019_staff_qa.sql |
| ce5b20fb8e276327e74a62409bf09407 | core/projects/closing.py |
| a25509dcfdd3a2cc728683829752d670 | core/projects/cost.py |
| 9d7b641789ade14b2d816c908fa41fdc | core/projects/ext.py |
| e4aac4d7a33894d5718e8fddb09a4d7a | core/projects/lenses.py |
| e632f1bf81076f6fa2fb3308d3cc688c | core/projects/lensflow.py |
| 6dd903590627a7f803ed97ca282f471f | core/projects/render.py |
| 2499082a081f4a7a6f74634f19985783 | core/projects/repo.py |
| 0d3bcb534ec37e42206dba88077c69ef | core/projects/report.py |
| 8a5b05612d654796391259c5f19b6818 | core/projects/rounds.py |
| 52d65758077f558ae6c93bfc87b95f65 | core/projects/runner.py |
| f3db8571250a8374a2a8bc776822cb5d | core/settings/service.py |
| 2d8ab58a705b1ec2818510e08131504a | prompts/_system/project-lens.md |
| 73e1ddb3c769bb8eeca130a358cd1a8a | prompts/_system/qa-facts.md |
| 873fe6d292aa872e2749857e306c29a0 | prompts/_system/qa-figures.md |
| 9ba2a6cae282ac4d42a33693cff6f727 | prompts/_system/qa-security.md |
| fd92f4518d4968fffa2f5172eaf356a9 | prompts/_system/qa-user.md |
| b5a81a522fc5302be7b406c9c4a7a0e0 | tools/analysis/PDF/tool.py |
| d84ed32569b980b555eebd1b00bec170 | tests/projects/test_render.py |
| 10f2bcad495148ddac39531e2b2cadda | tests/projects/test_report.py |
| a2b68cab8dc29b6ee91e0373c833c59c | tests/projects/test_lens_run.py |
| 404403ab50a0eba49126b7fc471e5ef6 | tests/projects/test_lenses_flow.py |
| 5d8b6b8c3775880651a86227cd4374f1 | tests/projects/test_acceptance_lenses.py |
| baa68c1f429f49a4a94ea937dc4c756a | tests/discord/test_lens_cards.py |
| 4219fb89c3e401a96058e32c9cbdc9fb | tests/test_migration_0019.py |
| 7be4acd679c3ef35e0534ed102c016ca | tests/test_growth_g1.py |
