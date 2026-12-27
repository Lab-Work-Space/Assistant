---
title: "TASK-100 plan: learning from important documents (RAG)"
status: Draft
date: 2026-12-27
task: TASK-100
design: docs/specs/2026-12-27-docs-rag-design.md
spec: docs/specs/2026-12-27-docs-rag-spec.md (written by T100-01)
branch: feat/task100-docs-rag (from master c696c9c)
---

# TASK-100 Plan

## Contents
- 1 Goals and anti-goals
- 2 Constraints
- 3 Stages, waves, shared files
- 4 WBS
- 5 Merge order with the other branches
- 6 Automatic-start matrix
- 7 Live tests
- 8 Waits on the owner
- 9 Questions for the spec
- 10 Risks
- 11 Rollback

## 1 Goals and anti-goals
`NN` means `T100-NN`. Test names are fixed here; the build task writes each test red first, and 11 runs them.

| Item | Tasks | Named criterion |
| :--- | :--- | :--- |
| G1 Search full documents by words and meaning, Thai question, English document | 04, 05, 07, 10 | right document in the first 5 for at least 90 percent of N questions, N at least 40 (N = 40 needs 36) |
| G2 Outline, then one section | 07, 08 | `test_contents_then_read_section` |
| G3 Every answer names document, section, address and copy date | 07, 08 | `test_result_carries_source_fields`, L-5 |
| G4 Anyone proposes, a Founder approves | 06, 08, 09 | `test_propose_needs_founder_approval` |
| G5 Web sources refresh by themselves | 06 | `test_weekly_refresh_changed_parts_only` |
| G6 First content: OWASP Cheat Sheet Series and Claude documentation | 04, 17 | both sources indexed live; three API reference parts left out (D7) |
| Anti 1 Document text gives the AI orders | 02, 08, 12 | `test_document_text_is_untrusted_and_taints_run` |
| Anti 2 A private room's document is quoted in a public one | 02, 07, 12 | `test_room_filter_before_rank` (no hit and no count) |
| Anti 3 An old copy presented as current | 06, 07 | `test_stale_copy_shows_its_date`; a held or failed refresh keeps the old date |
| Anti 4 Nothing found leads to an invented answer | 08, 17 | `test_no_hit_says_not_found`, L-6 |

Non-goals (no task may add them): training or fine-tuning, replacing `knowledge/` or the file library, crawling a website.

## 2 Constraints
- No new package (no numpy, no vector database). One bot process, 1 CPU, 3.9 GB.
- Tests first, with fakes and a fake clock. Only section 7 and the spec's probes call real services.
- Public repository: no OWASP or Claude documentation text in fixtures, the question set or commits; only ids, titles and addresses, plus invented sample text. Criterion of 04, 10 and 12.
- Logs hold ids, sizes and codes only. No attribution lines.
- Where the spec changes files or scope below, the spec wins and this plan is amended.
- Every build task's scope is the files the spec names for it, plus the existing tests that pin what it changes (switch, tool, table, log event and prompt lists).

## 3 Stages, waves, shared files
| Stage | Tasks | Gate to leave |
| :--- | :--- | :--- |
| 3 spec | 01 | every section 9 question and design "Left to the sa spec" item answered |
| 4 Gate 1 | 02 | APPROVED or CONDITIONAL_APPROVE, conditions mapped to tasks, no High open. No build before this |
| 5 build | 03 to 10 | full suite green |
| 6 acceptance and Gate 2 | 11, 12 | both passed |
| 7 release | 13, 14, 15 | CI green, PR open |
| 8 to 10 | 16, 17, 18 | every live row recorded |

| Wave | In parallel | Starts after |
| :--- | :--- | :--- |
| 0 | 01, then 02 | plan accepted |
| 1 | 03, 04 | 02 |
| 2 | 05 | 03 |
| 3 | 06, 07 | 03, 04, 05 (07 needs 03 and 05) |
| 4 | 08, 09, 10 | 06, 07 (09 needs 06; 10 needs 07) |
| 5 | 11, then 12, then 13 and 14, then 15 | wave 4 |

One owner at a time: `core/settings/service.py`: 06 only. `core/discord/commands.py`: 06 (`OWNER_ON`), then 09. `core/agents/engine.py`: 08 only. `tests/growth/test_gaps_scans.py`: each task that adds a log event, in task order. No tracked file is edited while a full suite runs on the same checkout.

No build tasks are merged.

## 4 WBS
| ID | Owner | Scope | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T100-01 | sa | the spec file | design | Contents first; answers section 9 and every design "Left to the sa spec" item; exact schema, tool texts, card texts, error codes; a conflict with D1 to D8 is reported, not changed. | In Progress |
| T100-02 | security | `docs/security/2026-12-27-gate1-docs-rag.md` | 01 | Verdict recorded; covers fetch guards and archive extraction, hidden instructions, taint, room visibility, private documents and Google, approval bound to the hash, over-half change, log content. | Todo |
| T100-03 | database | `core/migration/versions/0021_*.sql`, index file schema, backup of originals, migration tests | 02 | A 0020 database upgrades with old rows unchanged; `integrity_check` = `ok`; `foreign_key_check` empty; rollback SQL passes on a copy; source list, approvals and uploaded originals are in the daily backup, the index file is not (D5); usage purpose for embeddings exists (section 9, Q-1). | Todo |
| T100-04 | backend | fetchers and splitting | 02 | Only the host fetches, https only, existing address and redirect checks; over 25 MB of text refused except a known collection; an archive entry cannot write outside its folder; three API reference parts left out; parts split at headings, at most 2,500 characters, with heading path; same input gives same parts and hashes. | Todo |
| T100-05 | ai-prompt | embedding calls and cost | 03 | Model `gemini-embedding-2`, 768 dimensions, model name stored per vector; no input can be cut silently; cost recorded per call inside the global daily ceiling; at the ceiling or on service error no call is made or the error is returned as words-only; private documents send nothing without the Founder's choice. | Todo |
| T100-06 | backend | indexing job, refresh, swap, source lifecycle (propose, approve, refuse, remove, re-ask), `docs.enabled` seed | 03, 04, 05 | Nothing searchable before approval; approval bound to the fetched hash; job runs in small steps and resumes after restart with no part embedded twice; swap is atomic (search sees the old or the new copy, never a mix); weekly refresh embeds changed parts only; more than half changed keeps the old copy and asks a Founder; stops at 100,000 parts and at the disk floor; `docs.enabled` seeds `off` and only a Founder turns it on. | Todo |
| T100-07 | backend | search, ranking, contents, read | 03, 05 | Room filter runs before ranking; 1 to 4 phrasings; word and meaning lists merged by rank; up to 8 results with document, section path, address, copy date, extract; words only when embeddings are unavailable or vectors are of another model; Thai-language documents are findable by words. | Todo |
| T100-08 | ai-prompt | tools `docs_search`, `docs_contents`, `docs_read`, `docs_propose`, prompt text | 06, 07 | Texts equal the spec blocks (pin test); output wrapped as untrusted and the run is tainted; a persona cannot approve, remove or refresh (forced call refused); switch off: tools not offered; no hit gives a not-found result and the prompt says to say so. | Todo |
| T100-09 | backend | `/docs add, list, remove`, approval card | 06 | Card shows title, address or file, size, parts, estimated cost, proposer, visibility, first lines; Approve and Refuse for Founders only; separate Founder choice for vectors on a private document; double press acts once; notice on source failure or large change. | Todo |
| T100-10 | tester | question set and measurement harness | 01, 07 | At least 40 questions, Thai and English, both sources, expected document ids, no source text; harness prints hits and total and fails under 90 percent; runs on invented fixtures in the suite. The real measurement is row L-3. | Todo |
| T100-11 | tester | `docs/test-reports/2026-12-27-task100-docs-rag.md` | 08, 09, 10 | Every named test of sections 1 and 6 exists and passes; end to end with fakes: propose, approve, index, search, read, refresh, remove; full `pytest` result line, 0 failed. | Todo |
| T100-12 | security | `docs/security/2026-12-27-gate2-docs-rag.md` | 11 | Each Gate 1 condition checked against code and a test name; no High open. | Todo |
| T100-13 | document | `docs/helper/setup.md`, `CHANGELOG.md`, `_index.md` regeneration by main thread, Book pointers | 12 | Switch, commands, cost, licence note, manual install, rollback; any sentence changed after the final run is re-checked by tester. | Todo |
| T100-14 | devops | `docs/test-reports/2026-12-27-task100-ci.md` | 12 | CI green with the run result line; held paths in the range listed (0021, and any other). | Todo |
| T100-15 | git | pull request | 13, 14 | Master merged and section 5 re-test done; body says a manual install is needed; not merged by an agent; no attribution lines. | Todo |
| T100-16 | devops | server | **owner merge** and go-ahead | Held paths of the whole range read and listed before install; deployed commit = master; service `active` with a stable restart count; `docs.enabled` = `off`. | Todo |
| T100-17 | tester | section 7 (appends to the 11 report) | 16 | Every row pass or fail with what was seen. | Todo |
| T100-18 | pm | this file | 17 | Status updated; evidence cited per task; open items, learnings, Book updates. | Todo |

PM updates the frontmatter status and the Status column at each gate.

## 5 Merge order with the other branches
`feat/task098-staff` and `feat/task099-fix-auto` also change `core/settings/service.py`, `core/discord/commands.py` and `core/agents/engine.py`.
- Recommended: this branch merges last. It does not wait for them.
- Whenever another branch reaches master first: merge master here, resolve, re-run the full suite and T100-11 before the PR leaves draft. A change after Gate 2 in a shared file or an authority list goes back to 12.
- Migration number: no other worktree has 0021 today. If one takes it first, renumber ours and re-run the migration tests.
- If `fix-auto` lands first: its test requires classifier, CODEOWNERS and host list to agree on every tracked file, so this branch's new files must be classified. New authority code (approval, room filter) must not become `open`.

## 6 Automatic-start matrix
Each cell is a test `test_as<n>_<column>` (columns `off`, `restart`, `cost`, `orphan`).

| AS | Start | Off or cancel | Restart | Cost gate | Orphan |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | index job after approval (06) | switch off: no new step; refused or removed: job ends | resumes; no part embedded twice | at the ceiling: waits, never drops | source removed mid-job: no parts left behind |
| 2 | weekly refresh (06) | switch off: no fetch | one refresh per source per week, missed week runs once | unchanged parts cost nothing; changed wait at the ceiling | address dead or removed source: old copy kept with its date, one notice |

## 7 Live tests
Owner steps as written. If a row fails, turn `docs.enabled` off and stop.

| ID | You do | You should see |
| :--- | :--- | :--- |
| L-1 | With the switch off, ask a persona a security question; try to turn the switch on as a non-Founder. | No library tool used; refused. |
| L-2 | Add OWASP and Claude documentation; read the cards; approve. | Size, parts and estimate shown; nothing searchable before approval; chat still answers during the build. |
| L-3 | Run the question set on the real index on the server. | At least 90 percent in the first 5; time per search recorded; actual build spend recorded against about 1.2 USD. |
| L-4 | Turn the switch on (only after L-3 passes). | On, with an audit row. |
| L-5 | Ask in Thai a question OWASP covers. | Answer names document, section, address, copy date. |
| L-6 | Ask about something in no source. | It says nothing was found. |
| L-7 | Propose a small private document as a non-Founder; approve without vectors; ask from a public room. | No hit and no count in the public room. |
| L-8 | Restart during a build; then `/docs list`, `/docs remove`. | Job resumes without extra spend; removed document no longer found. |

The weekly refresh stays unproven live until a week has passed; the tester records it when it does.

## 8 Waits on the owner
| ID | Item | Blocks |
| :--- | :--- | :--- |
| O-1 | Merge the PR | 16 |
| O-2 | Go-ahead for the manual install (0021 is a held path) | 16 |
| O-3 | Approve the first cards; first build costs about 1.2 USD once | L-2 |
| O-4 | Switch `docs.enabled` on, after L-3 | L-4 |

## 9 Questions for the spec
- Q-1: `usage_events.purpose` is a fixed list with no embedding value (latest in 0009). Widen it in 0021 (table rebuild) or reuse one?
- Q-2: can a Founder approve and build while `docs.enabled` is off? L-2 to L-4 assume yes. If not, the spec must give another way to measure before switch-on.
- Q-3: does indexing spend count toward the loop breaker's process-wide spend rule, and can it pause chat?
- Q-4: memory and time of vector comparison at 100,000 parts on the server (the design measured 50,000).

## 10 Risks
- **Held path (high).** After the merge, auto-deploy holds the whole range, including every later commit, until 16. Install soon after the merge.
- **Hidden instructions in documents (high).** Untrusted wrap, taint, Founder approval; 02 and 12.
- **Three branches on shared files (medium).** Section 5.
- **Recall below 90 percent (medium).** Switch stays off; tune ranking and measure again.
- **One CPU and memory (medium).** Small steps; Q-4; L-2 and L-3.
- **Embedding model changes (low).** Model name stored; full rebuild, words only meanwhile.

## 11 Rollback
1. Turn `docs.enabled` off: tools are not offered and no job step or refresh runs.
2. To remove the code: revert the PR. The bot refuses a database that is not at its head (`schema_not_head`), so under the deploy lock also run the 0021 rollback SQL (or restore the pre-install backup) before starting the old code.
3. The index file can be deleted and rebuilt. Keep uploaded originals.
