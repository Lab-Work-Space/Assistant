---
title: "TASK-083 file library, stage 6 test report"
date: 2026-12-03
verdict: CONDITIONAL_PASS
---

# TASK-083 file library: stage 6 test report

## Contents
- [Verdict](#verdict)
- [Commands and results](#commands-and-results)
- [Acceptance against the original request](#acceptance)
- [Defects](#defects)
- [Anthropic hotfix](#anthropic-hotfix)
- [Not checked](#not-checked)

## Verdict
CONDITIONAL_PASS. No Critical or High defect. Three Medium/Low defects (below) are reproducible by the strict-xfail tests in
`tests/library/test_stage6_task083.py`. Enable only after DEFECT-3 is fixed or accepted by the owner; P-FL0..7 live probes are still open (not run here).

## Commands and results
| Area | Command | Result |
|---|---|---|
| Library + hotfix + migration | `.venv/bin/python -m pytest -q -p no:cacheprovider tests/library tests/test_anthropic_heartbeat.py tests/test_migration_0014.py` | `208 passed, 3 xfailed in 16.95s` |
| New stage 6 file | `... pytest -q tests/library/test_stage6_task083.py` | `13 passed, 3 xfailed` |
| Defects fail for the stated reason | `... --runxfail` | 3 failed: `category_not_found`; `['รายงาน Q1'] != ['รายงาน Q1','Q1']`; `Refuse: template_invalid` |
| Engine + providers | `pytest -q tests/test_agent_engine.py tests/test_providers.py tests/test_provider_adapters_signature.py` | `41 passed in 1.82s` |
| Full suite | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `1 failed, 4422 passed, 26 skipped in 848.17s` (the 1 failure: tests/test_docs_index.py, my report was not yet in docs/test-reports/_index.md; index entry added, then re-run below) |

## Acceptance
Met with the defects below. Evidence is the exploratory tests (T = test name in `test_stage6_task083.py`) plus the backend suite.
| Requested | Evidence |
|---|---|
| Bot saves files by itself into folders, with an index | `test_thai_category_title_tags_search_index_send`: file on disk `public/<slug>/F00001.pdf`, `_index.md` lists it |
| Read it or send it right away | same test: `send` posts exact bytes; analysis tools read by `library=<id>` (`test_pdf_docs_data_read_the_library...`, backend) |
| Split per job, categories do not mix | `test_category_isolation_files_do_not_mix`: lists and indexes separate; same bytes in two categories are two files. DEFECT-2 is the one mixing hole |
| Templates, filled with data to issue documents | `test_word_shape_split_runs_proofing_table_tab_header_field`, `test_xlsx_real_shape...`, `test_end_to_end_template_issue_in_private_room_and_save_output` |
| Only approvers add templates | backend `test_template_save_needs_approver...`; e2e above uses an approver |
| Save only on request; tool-read content cannot trigger saves | `test_recent_save_in_tainted_run_refused`; backend real-engine test `test_engine_path_start_taint_saves_and_a_read_blocks_the_save` |
| Visibility by source room, Founder isolated | `test_scope_leak_matrix` (public, Founder, second private room; info/send/delete/template_*/stage/search/categories/recent), `test_public_thread_of_private_channel_uses_parent_scope`, e2e: a fill output from a private room is stored private and `not_found` from public |
| Two Drive folders | backend `test_private_scope_uses_the_founder_root_only`; live probe not run |
| No size limit, disk floor | backend `test_disk_floor...`, `test_two_concurrent_url_saves_share_the_headroom` |
| Send size fallback | `test_send_exactly_at_limit_posts_and_one_over_falls_back`: at limit posts, 1 byte over gives `too_large_for_discord`; no Drive link unless status `done` |
| Recent-file selection | `test_recent_order_labels_second_attachment_and_cap`: newest first, Bangkok time, `you`/`bot:`/`member`, `.2` index saves the second attachment |
| Thai category names | Thai category, title, tags, search, list, index, send all pass; two Thai categories get distinct hash slugs |
| "When done, enable it" | Not done by design (seeded off, Gate 2 and P-FL0..7 first) |

## Defects
- **DEFECT-1 (Low)** `list`/`search` with `category=` of a PUBLIC category fails `category_not_found` inside a private room, while `categories` lists it there and `search` without category returns its files. Repro: save to category "Invoices" in the public room, then `list category=Invoices` from the Founder room. Cause: `tools/file/library/tool.py:264,271` call `lib.category(scope, ...)` for the room scope only (`core/library/service.py:239`). Test `test_list_and_search_by_public_category_from_a_private_room`. Owner: backend.
- **DEFECT-2 (Medium)** Category isolation hole: `category()` tries the raw argument as a slug first (`core/library/service.py:239`), and a Thai/Latin mixed name slugifies to its Latin part. After a category "รายงาน Q1" (slug `q1`), `save category="Q1" create_category=true` lands in "รายงาน Q1" instead of creating "Q1". Files of two jobs mix. Test `test_latin_argument_does_not_capture_a_thai_mixed_category`. Fix idea: match by name_key first, slug only for a `c-`/exact slug form. Owner: backend.
- **DEFECT-3 (Medium)** False refusal of valid templates: `check_instr` sets `on[0]=True` at the first `w:instrText` and never clears it (`tools/file/library/child.py:79-88`), so every character after the first field (TOC, HYPERLINK, PAGE in the same part) is scanned for `LINK|IMPORT|DDE|...` as a word. Body text such as "Import permit ... the link below" after any field returns `template_invalid`, at template save and at fill. Fails closed, no security impact. Repro in test `test_body_text_after_a_field_is_not_scanned_as_a_field_instruction`. Fix: clear the flag on `instrText` end element. Owner: backend.

Observations, not defects: `attachedTemplate` external relationships (common in Word files made from a company .dotx) and embedded objects/charts are refused by design (G1T083-09/10), so some real office templates need "save as" to strip them. Spec §13 deviations (audit verb `add`, template_fill-save refusing before post, drive_host scope-wide folder match) behave as documented. Stale rows after DB restore are `file_missing`, as documented.

## Anthropic hotfix
`core/provider/anthropic/adapter.py` + `tests/test_anthropic_heartbeat.py`: 4 heartbeat tests pass; engine ignores unknown event kinds (`core/agents/engine.py:243-250` handles only text/tool_call/usage), `StreamEvent.kind` literal was extended, and no other consumer of `adapter.stream` exists. Engine/provider suites 41 passed. Risk: first-event wait is 150 s but `AGENT_RUN_TIMEOUT_S` defaults to 180 s (`core/config.py:40`; not overridden in `.env`/`.env.example`), so a slow think plus tool rounds ends as `run_timeout`. Check the live value before relying on the 150 s.

## Not checked
Live Drive upload, Discord, MCP and P-FL0..7 (forbidden by scope); mutation proof of the backend tests; coverage percentage.
