---
title: "Security Gate 2 — TASK-100 document library"
date: 2026-12-28
status: approved
verdict: APPROVED
task: TASK-100 (T100-12)
scope: "origin/master...cb25ce8 on feat/task100-docs-rag; re-checks b47081b..fabc386 and fabc386..595acab on feat/task100-gate2 (section 11); re-check of e48b111 (section 12); 8973102..8efabb1 on fix/private-marks and the fixes of this gate on top (section 13)"
gate1: docs/security/2026-12-27-gate1-task100.md
spec: docs/specs/2026-12-27-docs-rag-spec.md
---

# Security Gate 2 — TASK-100 document library

## Contents
- [1. Verdict](#1-verdict)
- [2. Before the switch goes on](#2-before-the-switch-goes-on)
- [3. High findings](#3-high-findings)
- [4. Low findings](#4-low-findings)
- [5. Gate 1 conditions](#5-gate-1-conditions)
- [6. Answers to the questions of the brief](#6-answers-to-the-questions-of-the-brief)
- [7. What was run](#7-what-was-run)
- [8. Not checked](#8-not-checked)
- [9. Residual risks](#9-residual-risks)
- [10. Audited files](#10-audited-files)
- [11. Re-check of the fixes](#11-re-check-of-the-fixes)
- [12. Third re-check: are G2T100-01 to 07 closed?](#12-third-re-check-are-g2t100-01-to-07-closed)
- [13. Fourth re-check: private documents](#13-fourth-re-check-private-documents) (**the verdict that counts now**)

## 1. Verdict
**Now (2026-12-28, [section 13](#13-fourth-re-check-private-documents)): APPROVED.** All findings from G2T100-01 to 19 are closed. Two Low ones stay open, 20 and 21; they stop nothing.

| Question | Answer |
| :--- | :--- |
| `docs.enabled` on, public documents | **Yes** |
| Private documents | **Yes, when the code of section 13 runs in production**, and after the one check in 13.1. Not before |

The first verdict, at `cb25ce8`, for the record:

| Question | Answer |
| :--- | :--- |
| Merge | **Yes**, with `docs.enabled` off. Off, only a Founder can start a fetch or a build, and no persona gets the tools. A Founder's own `/docs add` still runs the unfixed splitter, so add nothing before G2T100-01 is fixed. The migration is a held path: auto-deploy stops, and the install is by hand |
| Turn `docs.enabled` on | **No**, until section 2 is done |

There are 2 High findings and 5 Low ones. Ten of the 14 Gate 1 conditions are met in full. G1T100-01 is met inside one run only (G2T100-02), G1T100-07 for normal text only (G2T100-01), and the help texts of G1T100-03 and 14 are missing (G2T100-07).

## 2. Before the switch goes on
1. G2T100-01 is fixed, with its tests.
2. G2T100-02 is fixed, with its test. Without it, private documents must not be proposed, and nothing in the code prevents that.
3. The texts of G2T100-07 are in `docs/helper/setup.md`.
4. `spend.daily_ceiling_cents` is above 0. The seed is 3000. At 0 the 80 percent rule for builds has no effect, and only the cap per version remains.
5. The paid Google tier is confirmed (`gemini_paid_tier_confirmed`). Otherwise search runs on words only.
6. After step 1, a Founder builds the two collections with the switch still off, and `/docs test full` on that index gives PASS. The measured result, 40 of 44, has no margin.
7. G2T100-08 to 11 of the re-check are fixed ([section 11](#11-re-check-of-the-fixes)). **Done, as are points 1 to 3. Points 4 to 6 remain, for a Founder.**

## 3. High findings

### G2T100-01 (High) A small file can use up the memory of the bot
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_long_heading_uses_no_memory`, `test_many_parts_stop_early`, `test_built_text_is_bounded`, `test_measure_bounds_all_pages_together`, `test_ordinary_documents_split_as_before`, `test_check_is_not_due_again_after_a_kill`, `test_busy_check_stays_due`, `test_a_heading_is_cut_before_it_is_joined`.

**Where:** `core/docs/split.py` `_sections` and `split_page` (`head = " > ".join(path) or title`, `seen[head]`); `core/docs/service.py` `_parts`, `_measure`.

**Cause.** A heading has no length limit until after the path is joined, hashed and stored as a key. Each section under a long H1 therefore keeps its own full copy. The number of parts is checked only after all parts of the page are in memory.

**Proof** (Mac, scratch copy, the real service with a fake network, proposer is not a Founder):

| Input | Result |
| :--- | :--- |
| 0.96 MB: one H1 of 1,000,000 characters, 600 short H2 | process memory 448 to 1,027 MB; proposal accepted |
| 1.72 MB: `# a`, `b`, 300,000 times | 450 to 627 MB, then `too_many_parts`; the event loop stood still for 0.32 s |
| 0.97 MB: the same long H1, 4,000 times `## b` | 3.7 s of CPU for one part |

Growth is heading length times number of sections. By that sum about 3 MB of text passes the unit's `MemoryMax=2600M` (no swap), and a 25 MB file of the third kind would need hours in a thread that cannot be stopped and holds the only split slot.

**Impact.** Any member can stop the bot with one `/docs add` or one request to a persona; no approval is needed. Worse, an approved page that changes this way is read again by the weekly check. `next_check` is written only after the split, so after a kill the source is still due (shown in a test). The first tick after the restart does it again: a restart loop.

**Smallest fix.** Tried in the scratch copy; the 60 tests of `test_split.py`, `test_service.py` and `test_limits.py` pass with it.
```python
# _sections: cut the heading before one_line
one_line(re.sub(r"\s#+\s*$", "", m.group(2)[:300]))
# split_page: cut the path before it is a key, and stop early
head = _cut(" > ".join(path) or title, 300, 700)
if max(len(seen), len(out)) > 100_000:
    raise ToolErr("too_many_parts")
```
The later `_cut(head, 300, 700)` goes away. With this the first input takes 7 MB more instead of 579, and two hostile 23 to 25 MB files end after 11 and 16 s with a peak of 446 and 660 MB for the whole process.

The section refs of headings longer than 300 characters change. That is harmless before the first build.

Two additions, not tried: `_measure` raises `too_many_parts` as soon as `len(sizes) > PARTS_CAP`, because the limit above is per page; and `_check` moves `next_check` one day ahead before it fetches, so that no kill can make a loop.

**Tests to add:** `test_long_heading_uses_no_memory`, `test_many_parts_stop_early`, `test_check_is_not_due_again_after_a_kill`. **Owner:** backend.

### G2T100-02 (High) The next message carries a private document out of its room
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_private_mark_lasts_for_the_next_message`, `test_private_mark_follows_the_answer_and_then_ends`, `test_mark_is_read_before_every_call_and_stays_in_its_room`, `test_dm_answer_is_not_context_of_the_dm`, `test_words_only_read_blocks_provider_questions`, `test_hint_tells_the_truth`, `test_mark_counts_from_when_the_context_was_taken`, `test_mark_is_seen_while_the_reading_run_still_goes`, `test_the_last_tool_round_reads_the_mark_too`.

**Where:** `core/docs/tools.py` `looked` sets `private_read` and `words_only_read` on one `ToolContext`; `core/gate/reply_gate.py` `dispatch` gives the next run the persona's answer as context, with the taint bit but without the two marks.

**Proof.** Real gate, engine, registry, tools and knowledge store, scripted model, two messages in one private room, a words-only document:

| Message | Call | Result |
| :--- | :--- | :--- |
| "what does D1 say?" | `docs_read` | ok, both marks set |
| "remember that" | `knowledge_write`, area `memory` | **ok**, both marks false; the file has `visibility: "public"` and the sentence of the document |
| the same run | `docs_search` with that sentence | **the sentence was sent to the embedding call for Google** |

This is the example of G1T100-01 in two messages instead of one. `respond` to another channel, `image_generate`, `reminder` and `pull_user` are open in the same way. `task_create` and `brainstorm_start` stay closed, because the gate does carry the taint bit. The refusal text itself says "a person can start this in a new message". Gate 1 named the search part as a residual risk; it did not see the write part.

The gate keeps 20 messages per room for 30 minutes, each cut at 500 characters. So the persona's answer can leave, not the whole document.

A person has to ask, but that person is not told that `memory` can be read from every room, and an order hidden in the document can also wait for the next message.

**Smallest fix** (not tried). Keep the marks per room in `DocsService`, in memory:
- `looked` stores `(private, words_only, until)` under `tctx.thread_id or tctx.channel_id`, with `until` = now + `CONTEXT_BUFFER_TTL_S` (30 minutes, the life of the gate's context).
- The engine sets both fields from it when it builds the `ToolContext`. This covers the gate, task threads and approval wake-ups in one place.
- `PRIVATE_HINT` says "in another room, or later" instead of "in a new message".

**Decision for the owner:** with this fix, reminders, images and public notes are off for everybody in that room for up to 30 minutes after a private read. The other choice is to accept the path and to say on the card that answers can be carried on by later messages.

**Test to add:** `test_private_mark_lasts_for_the_next_message`, through the gate and the engine: public knowledge, another target, the query vector. **Owner:** backend.

## 4. Low findings

### G2T100-03 (Low) Undecided proposals stop refreshes
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_open_cards_do_not_stop_a_refresh`, `test_open_cards_do_not_stop_a_restore`.

`_room_for` counts proposals that nobody approved. In a test with a limit of 10 parts, an open card of a member made the weekly refresh of an approved page fail with `too_many_parts`. Two undecided uploads of 20 MB also fill the 40 MiB for originals. The old copy stays in use, and a Founder can refuse the card.
**Fix:** for a refresh, do not count versions with status `proposed`.

### G2T100-04 (Low) The first heading of a private document appears in the approval channel
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_private_title_stays_out_of_the_approval_channel`.

Without a given title, the title is the first heading. A private file that begins `# Salary cut of ... in May` puts this line on the card and in the notices `HQ_FAILS`, `HQ_INDEX` and `HQ_EMBED`, for everybody who can read that channel. Gate 1 removed the preview for this reason.
**Fix:** for a private source, show `D{id}, private document` in the approval channel. The Read button gives the rest.

### G2T100-05 (Low) Calls that time out are repeated without end, record or notice
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_timeouts_are_recorded_and_the_cap_ends_them`.

In a simulation, 26 hours of timeouts gave 2,304 calls for a document of 4 parts, 0 cost rows and 0 notices. The real waits between tries make it fewer, about 1,800 a day. Whether Google charges for them is not known; if so, about 0.3 USD a day that no ceiling sees (assumed 800 tokens a call).
**Fix:** record a timeout with its estimated tokens, and count that cost in `spent_micro`; the cap per version then ends it with a notice.

### G2T100-06 (Low) One package line can grow about 26 times in memory
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): `test_line_with_lists_is_not_parsed`, `test_large_honest_line_is_read`. A check of the line's shape, not of its length: an honest line can be 25 MiB.

`json.loads` of a 6 MiB line of empty lists took 158 MB; 64 MiB are allowed. Only a parser child that was taken over can write such a line, so this is a second layer.
**Fix:** write each of the four fields as its own line and accept only a JSON string or `null`; or accept the risk.

### G2T100-07 (Low) Help texts are missing
**Fixed** (2026-12-28, in `tests/docs/test_gate2.py`): text only, no test: `docs/helper/setup.md` 13.r and `PRIVACY.md`.

`docs/helper/setup.md` has nothing about the library. Needed:
- search questions, also those of private rooms, go to Google (G1T100-03, point 4);
- the restore steps (G1T100-14, point 3);
- the rollback of spec 2.2. The version before **does not start** on a database at 21 (`schema_ahead`), so the SQL must run first.

`PRIVACY.md` should name the embedding calls.

## 5. Gate 1 conditions
All named tests exist and pass. "Removed" means: I took the guard out in the scratch copy and a test failed.

| Condition | Result | Evidence |
| :--- | :--- | :--- |
| G1T100-01 private read blocks public writes | **Met in one run, open across messages** | `registry._invoke`, `knowledge.write`, `respond.handler`; `test_private_read_blocks_public_knowledge`, `test_private_read_blocks_other_targets`, `test_private_read_blocks_tool_in_engine`, `test_every_tool_is_judged_for_a_private_read`, `test_public_read_changes_nothing`, `test_public_read_blocks_nothing`. Removed: 4 of 4 caught. See G2T100-02 |
| G1T100-02 Founder can read what is indexed | Met | `docs_cards.make_docs_handler`, `service.read_text`; `test_read_button_founder_only_and_ephemeral`, `test_read_shows_hidden_html_text`, `test_read_on_held_copy_shows_only_changes`, `test_card_shows_final_address`, `test_private_card_has_no_document_text`. The title: G2T100-04 |
| G1T100-03 text about Google, query vectors | Code met, **help text open** | `PRIV`, `embed.query_vectors`, `search.search`; `test_priv_text_equals_spec`, `test_no_query_vector_after_words_only_part`, `test_no_query_vector_without_visible_vectors`, `test_query_is_masked_before_embedding`. Removed: 3 of 3 caught. Next message: G2T100-02 |
| G1T100-04 unknown room refuses | Met | `service._propose`; `test_propose_without_room_is_refused`, `test_collection_is_always_public`. Collection rule removed: caught |
| G1T100-05 changes add up, no redirect | Met | `service._compare`, `_check`; `test_small_changes_add_up_and_ask`, `test_approval_restarts_the_sum`, `test_refresh_refuses_same_host_redirect`. Removed: 2 of 2 caught |
| G1T100-06 bounds on package and child | Met | `fetch._parse_package`, `child.Capped`; `test_package_bomb_stops_early`, `test_package_link_refused`, `test_docs_child_limits_are_passed`, `test_archive_counts_header_bytes`. See G2T100-06 |
| G1T100-07 no long work on the event loop | **Met for normal text** | `service._parts`; `test_split_does_not_block_the_loop`. One page is split in one thread call, not in steps of 200 parts; the sums on the loop take 0.07 s for 100,000 parts. Hostile text: G2T100-01 |
| G1T100-08 no forged source | Met | `split.one_line`, `search._label`, `RESERVED_TITLES`; `test_extract_cannot_forge_a_result`, `test_title_and_heading_are_one_line`, `test_collection_title_is_reserved`. Quote mark removed: caught |
| G1T100-09 damage by code, empty query | Met | `index.is_damage`, `index._load`, `search._word_list`; `test_missing_content_row_is_damage`, `test_query_without_words`, `test_query_operators_are_plain_words` |
| G1T100-10 guarded paths | Met | `checks.PROTECTED`; `test_docs_paths_are_protected`, `test_protected_tree` |
| G1T100-11 limits on failures and build spend | Met | `service._propose`, `embed.gate`; `test_failed_proposals_are_limited`, `test_build_leaves_budget_for_chat`. 80 percent rule removed: caught |
| G1T100-12 room checked before a notice | Met | `service._posts`; `test_room_notice_dropped_when_room_opened`. Removed: caught |
| G1T100-13 addresses not openable | Met | no write to `tctx.urls` in `core/docs/`; `test_document_addresses_are_not_openable` |
| G1T100-14 masking, signed links, restore | Code met, **restore text open** | `split.clean`, `fetch.check_address`; `test_secret_across_a_cut_is_masked`, `test_signed_link_refused`. See G2T100-07 |

## 6. Answers to the questions of the brief
| Question | Answer |
| :--- | :--- |
| Scopes, contents, counts | Sound. Every read passes `_live`, which filters by scope before ranking. The number of documents "still being prepared" counts visible ones only. A private thread and a direct message see public documents only. A thread takes the scope of its channel |
| Lists and logs | `/docs list` in a public room does not show a private title. No log row held a title or text in my test |
| Tools after a private read | The list is right for one run; I read the send, fetch and network calls of each tool judged safe. Addresses must come from the chat (`url_ok`), also for `analysis_security`; `security_site` takes only the owner's domains. `browser_chrome`, `compression`, `doc_create` and `file_send` post into the same room. `self_` has no network; `mcp_` writes are refused in a tainted run; self-built `art_` tools are blocked by name. What goes out: section 9 |
| Brainstorms and projects | They run with their own tool list and never get the library tools |
| Approved document that changes | More than half asks again, small steps add up, a redirect is refused, a replaced card is dead even when the version number is used again |
| Same content at another address | A separate source with its own card; it takes no approval over |
| Files of the library | `/docs add library:` takes the room's scope first (`library.stage`), so a public room cannot propose a file of a private one |
| Fetching | https only at every hop, the checks of `net.check_url` and the proxy as before, size counted after decompression, no archive path reaches the disk |
| Buttons | Four presses at once (approve, refuse, approve, vectors) gave one decision and three times "old". The router binds a click to the stored message; the service asks again for the Founder |
| Text read and text indexed | The hash is checked at Read, at approval and before indexing. A lost package with other text asks again |
| Money | Cap per version, 80 percent of the day for builds, loop pause. A refresh pays only for missing parts. Searches and `/docs test` pay at most four short calls per question. Gap: G2T100-05 |
| Masking pattern | Same result as before: 0 differences between old and new in 60,000 random texts (also for `printable`), in all 16,953 text constants of the tests, in the 208 documents of the repo (4.7 MB, same digest) and in four large shapes of 150,000 to 360,000 characters. The worst of these went from 5.47 s to 0.02 s |
| Rollback | Old version on a database at 21: `schema_ahead`. After the SQL of spec 2.2 it starts, and the new version can migrate again |

## 7. What was run
All in a scratch copy, macOS, Python 3.14, no live call.
- 394 tests of the library, its cards and commands, migration 0021 and masking: passed. Four scans failed there only because the copy has no git folder; in the worktree that file passes (6 of 6).
- 17 guards taken out one at a time: 17 caught.
- 12 attack tests (memory, restart loop, second message, double press, replaced card, private title, notices, held private copy, library limit, timeouts, JSON growth) and separate scripts for masking, slow patterns and rollback.
- About 40 hostile patterns through `clean`: the worst, `postgres://` repeated, takes 0.09 s per 16 KB, so about 150 s for 25 MB. It ends, and chat only slows.

## 8. Not checked
- The server, Discord, Google, and the Linux sandbox itself.
- Real redirects, name lookups and the proxy: read, not attacked. `pypdf` with hostile files.
- A dependency scan: the branch adds no package.
- The full test suite, and `tests/docs/test_acceptance.py`, which the tester was writing.
- The fix of G2T100-02 and the two additions of G2T100-01 are proposals that nobody ran.
- Memory and time figures are from a loaded Mac.
- A change to `core/__main__.py` that appeared in the working tree, uncommitted, at the end of this audit. This verdict covers commit `cb25ce8` only.

**Missing context:** `CLAUDE.md` and `.claude/rules/` do not exist in the worktree.

## 9. Residual risks
- **Words from a private document can still leave** through `web_search` (200 characters, five times a run, to Google), the company search service, and the question of an image, video or browser tool (500 characters, to Anthropic or Google). For a words-only document this is more than the card says: it names only the persona's own provider. The owner accepts it, or these tools are refused while `words_only_read` is set.
- **An approval request** shows its text to the approvers of the department (accepted at Gate 1).
- **A changed page** may bring in a harmful paragraph, or double its size, without a question (decision D6). The wrapper, the taint rules and G1T100-01 are what remains.
- **Text after the first 8 MiB** is indexed but not in the Read file; the file says so.
- **An assignee that read a private document** cannot close its task (`task_update` is blocked); a person has to.
- The other residual risks of Gate 1, section 8, stay as they are.

## 10. Audited files
md5 at the end of the review, at commit `cb25ce8`:
```text
067373166d5562a6de23f0f1015436fc core/agent_tools/knowledge.py
0cc6fce335f303c62963cf347ae3d109 core/agent_tools/registry.py
1ff664c3bd90332d08d6dc6c8c312ac4 core/agent_tools/respond.py
c3412e7eb3f50cbab8995636b4cde6ec core/agents/engine.py
8f18dc3340869dd75711d40f0dfd37b3 core/budget/guard.py
c0fb300a3ab94cd7a5ce84045e49e3c7 core/budget/prices.py
066909dfa35375c96718e6241135474a core/code/checks.py
13a58f716b8278413305875631f4e11f core/discord/buttons.py
5f61262df8a3aaaae862bdec09db022d core/discord/commands.py
840099141ce15bef2ca8b9c7c3d782e5 core/discord/docs_cards.py
7ee379a7b055003a93344ad81e2051b0 core/discord/docs_commands.py
b964dd138139c8e88a3f467d8aa97b3a core/docs/embed.py
baddfff4dae74108c478c637865a702a core/docs/ext.py
d84685d3440e64bbe7c8fe2590344445 core/docs/fetch.py
d0b773d4f0a4a81e05b08a768cf1e76f core/docs/index.py
cddb154bfbaff2396b008a23eca2ebca core/docs/measure.py
83b0cdb18de1a609e360a8ac21b2ba84 core/docs/parse/child.py
c1027fd3b8e0253478948c1aaed6d28e core/docs/questions.json
8c8b51b2d8975cb050ab016aeebbf8ab core/docs/search.py
56cf16ad1fa79713feaa84035ac3cb45 core/docs/service.py
5cb473d29a3213aa165d20ee793f610b core/docs/split.py
3c8efe6858a9e95ca899620304832fc1 core/docs/tools.py
a6129fed7fa6ac418fa43458e42211f6 core/extensions.py
2f9bb81085bd78991532fa667d0058af core/functions/logs/masking.py
ddcc45597041fe64e9acce1badf34f20 core/growth/gaps.py
5d38020164122b8b5c512e072987f88e core/interfaces.py
81d38347a8e387e14de9f574482727f6 core/migration/versions/0021_docs.sql
9d7cf52d234bb87aed9c983ca0593f8a core/provider/google/adapter.py
b26c9a5348eff1b3c0162b43d91c46be core/settings/service.py
3ca690d0dda2619212bcfedd308d09ad core/tools_builtin/fetch_child.py
684e5e4f4f4fb46669d955350433eeca core/tools_builtin/net.py
57e64765e3aa80fee29b9a7dddf74a2d core/tools_builtin/service.py
ca4a0fa9e268b587adcbf87d8d24e9a6 docs/specs/2026-12-27-docs-rag-spec.md
6c4e4176ad82c23c56e7291528daf1c6 core/gate/reply_gate.py
8643772e0484bf6220c60106a66fea73 core/gate/context_buffer.py
89beb284c13b2bb5cd7c7fc3399f2728 core/library/service.py
956b30096c81d14ba8c5494078af4afb core/discord/threads.py
6fd56861a24d3ead679400e1a6c22024 core/mcp/gateway.py
f0a1deb7b0104777fb6b5cee4ab794cf core/migration/runner.py
b65e71ffb5b3326a3f4d99ad2568eecf deploy/employee.service
772715c2479662214749b5e0adcf29e1 deploy/autodeploy.py
```
The last eight are outside the diff and were read in the parts the findings rely on.

## 11. Re-check of the fixes
Scope: `git diff b47081b..HEAD` at `fabc386`, and `core/__main__.py` of `b47081b`. Sections 1 to 10 describe `cb25ce8` and stay as they were.

### 11.1 Verdicts
| Question | Answer |
| :--- | :--- |
| Merge | **Yes**, with `docs.enabled` off |
| Turn `docs.enabled` on | **Yes, after points 4 to 6 of section 2** (daily ceiling, paid tier, both collections built and `/docs test full` gives PASS). No open finding stops it |

These are the verdicts of the second re-check, `git diff fabc386..595acab`. At `fabc386` the second answer was "not yet". Sections 11.2 to 11.7 describe `fabc386`, except the block "Second re-check" in 11.2.

### 11.2 State of the findings
| Finding | State | Proof |
| :--- | :--- | :--- |
| 01 memory | **Fixed.** A Low rest, 11.4 | Measured, 11.4 |
| 02 marks | **Fixed for chat.** Open for meeting and project threads (09, 10) and for one tool (08) | 11.3 |
| 03 open cards block a refresh | Fixed | `_room_for(open_too=False)`; `test_open_cards_do_not_stop_a_restore` |
| 04 private title in the approval channel | Fixed | `_hq_title`; test fails without it |
| 05 timeouts not recorded | Fixed for builds | `_call` records; test fails without it. By reading only: a search call cancelled by the 12 s limit of the query may still go unrecorded. Very small sums |
| 06 parser line | Fixed | `_LINE` on 60 MB: 0.4 to 1.2 s, no extra memory; it accepts every shape tried that the child can write |
| 07 help texts | Fixed | `docs/helper/setup.md` 13.r, `PRIVACY.md` |
| `core/__main__.py` | Correct by reading | `docs.stop()` runs before the pool closes, and only when the service exists |

**Second re-check, at `595acab`**

| Finding | State | Proof |
| :--- | :--- | :--- |
| 08 company web search | Fixed | `mcp_search_*` and `analysis_audio` with `hint` are refused after a words-only read, and only then (test) |
| 09 marks in projects and reviews | Fixed | A meeting thread gets no mark; `approval_review` takes none (tests) |
| 10 thread of a meeting | Fixed. A Low rest, 12 below | The private read gives `not_found` in the thread and still works in the room (test) |
| 11 card text | Fixed | In `PRIV`, Gate 1 and spec 10.2; the test that compares card and Gate 1 passes |
| Index left open at a stop | Fixed for the normal case. A Low rest, 13 below | Both builder's tests pass |

- **G2T100-12 (Low) The rule for meeting threads ends when the meeting's row is deleted.** Closed meetings are deleted after `TASKS_RETENTION_DAYS` (default 180), but an unfinished project keeps its thread. Proof: after the deletion, with the project still live, the same `docs_read` went from `not_found` to success. A later change of the plan would read that history again. It needs a project older than 180 days after its last meeting, so it does not stop the switch. **Fix**, in the query of `looked` in `core/docs/tools.py`: add `UNION ALL SELECT 1 FROM projects WHERE thread_id = ?1`. Tried: `not_found` both times. **Fixed by the builder as written above, with a test each; not re-checked by this gate.**
- **G2T100-13 (Low) A small race in `Index.open`.** When the thread has finished but the loop has not yet taken its result, a cancel runs `_close_late` on the loop's thread. SQLite refuses that ("objects created in a thread can only be used in that same thread"), the error is only logged, and the connection stays open. Proof: reproduced with a test. The effect is a log line and a connection that the end of the process closes; no data is at risk. **Fix:** `ex.submit(_close_late, opening)` in place of `opening.add_done_callback(_close_late)`; it runs on the index thread, after the opening. Tried: closed, no error. **Fixed by the builder as written above, with a test each; not re-checked by this gate.**
- No deadlock found by reading: `stop()` does not wait for the opening, and `_close_late` takes no lock. The process can end only after a running check of the index file has finished.

**Ways round the meeting rule.**

| Way | Result (by reading, unless a test is named) |
| :--- | :--- |
| An ordinary or task thread that becomes a meeting after a private read | Not possible. A new meeting always makes a new thread and its row; only the thread of an earlier meeting can be continued. From a task thread the meeting opens in the tasks channel |
| Second meeting in the same thread | The same row is opened again, so the rule never stopped |
| Parent channel | A private read there is allowed and marks the parent. The meeting thread does not read the parent's history, and a marked persona cannot start a meeting there, because `brainstorm_start` is refused. A person who types private text into a topic or a thread still can |
| `/docs list` in the thread | Only the caller sees the answer, so it is not in the history |

Run with one test process: `229 passed in 41.34s` (gate 2, tools, index, service, cards, engine); with both trial fixes `119 passed in 16.92s` (gate 2, index, tools). Not checked: the full suite, which the coordinator runs, and a real meeting. The single lock for memory was not built and stays a Low note.

md5 at `595acab`:
```text
137c84ec98dd304345c86cae4a5e3a30 core/agent_tools/registry.py
53be2353ad8a2f8c1a031db7f775970e core/agents/engine.py
ec2a8b0e425dad3701110cdd0c7bd552 core/discord/docs_cards.py
f67830696735ede70e088e794beeb173 core/docs/index.py
a6dc38d20f4fd69f27a8140522c8fb2a core/docs/service.py
f8135ace8d47bb937ac726bc9fa47dd4 core/docs/tools.py
6cd49ba0179ad9cb6ffaf9988f77471f tests/docs/test_gate2.py
```

### 11.3 New findings

#### G2T100-08 (Medium) The company web search still runs after a words-only read
**Where:** `core/agent_tools/registry.py`, `WORDS_ONLY_BLOCKED` and `PRIVATE_SAFE_PREFIXES`.
**Proof:** in a room with the mark of a words-only read, `web_search` is refused, but a stand-in registered as `mcp_search_web_search` was let through the dispatch (`error=None`). The gateway behind it was read only: it stops writes, not reads. It is open to every persona (`mcp/access.toml`, `depts = ["*"]`) and sends the query to outside search engines. This breaks the owner's decision that such tools are refused.
**Fix:** add `or spec.name.startswith("mcp_search_")` to the `words` condition. Tried in a scratch copy: refused with `private_source`. Text alone could cover it ("and into a web search" on the card), but the owner chose refusal, and its twin `web_search` is refused already. The other `mcp_` reads go to the company's own accounts and can stay. By reading, `analysis_audio` with `hint` also carries up to 300 free characters to the speech provider; treat it like `analysis_docs` with `media`.

#### G2T100-09 (Medium) A mark in a project thread stops the project and keeps itself alive
**Where:** `core/agents/engine.py` `_mark`; `core/projects/rounds.py`, `report.py`.
**Proof:** one private read in a room, then runs with the project and approval triggers, 25 minutes apart, under the same room key (a thread uses the same code with its own id): `project_step`, `project_step`, `project_plan` and `approval_decide` were all refused with `private_source`. Each run renews the mark, so it does not end while the project works. By reading: a round without its step counts as "continue", so paid rounds are used up to the limits of the project, and a report fails after 3 tries.
**Fix:** the fix of G2T100-10 removes the cause, because such a thread can no longer get a mark. Every project starts from a closed meeting (`report.py` `meeting_closed` is the only caller of `repo.create`), so its thread always has a `brainstorm` row. Until then the help text "about 30 minutes after the last answer" is wrong for project threads.
**Related, Low:** an AI head's review runs in the approval's channel. When that room is marked, `approval_decide` is refused and the approval goes up to a human. That is safe, but the review never sees the room's context. Skip `_recall` when `req.trigger == "approval_review"`.

#### G2T100-10 (Medium) Private text leaves its room through the thread of a meeting
**Where:** `core/projects/report.py` `_request` (last 100 messages), `core/tasks/brainstorm.py` (summary, copy to the task thread, board).
**Path:** in the thread of a meeting under a private room, a person asks a persona, which reads a private document and answers. The thread history has no age limit and carries no mark. The report run reads it later, and the plan goes to a card, a Google Drive document and the tasks. The summary is copied to the thread of the linked task, which can be in another room.
**Proof:** three hours after the read, a `project_report` run with the secret sentence in its context could call `project_plan` (`error=None`): nothing marks that text. The context was given by hand in the test. That `threads.history` returns persona messages uncut and without an age limit, and the way from the plan to Drive and to the card, were read, not run.
**Limits:** meeting turns themselves have no `docs_*` tools, so a person must ask in that thread. The project service must be on for the report. Text that people type there takes the same way today.
**Fix:** in the thread of a meeting, the document tools see public documents only. In `looked` of `core/docs/tools.py`:
```python
scopes = await search.scopes_for(svc.ctx.library, tctx)
if await svc.ctx.db.fetchval("SELECT 1 FROM brainstorm_threads WHERE kind = 'brainstorm' AND thread_id = ?1",
                             tctx.thread_id or tctx.channel_id):
    scopes = ("public",)  # a meeting's thread becomes a report, a Drive document and tasks
```
Tried in a scratch copy: the private `docs_read` gives `not_found`. With this, the line for G2T100-08 and the `approval_review` line, 184 tests passed.

#### G2T100-11 (Low) The card is not the whole truth
**Where:** `PRIV` in `core/discord/docs_cards.py`.
The first sentence is true: a words-only document is not sent to Google to make vectors. The third is not complete. The name check of the gate sends the last 5 lines, 300 characters each, persona answers included, to `reply_tier2_model`. The board of a meeting goes to the owner's `cheap_model`. Either can be another provider than the persona's own. Text is enough. Add after the third sentence:

> Its answers are ordinary chat: short parts of them can also go to the bot's other AI models (Anthropic or Google), for example to see who is meant.

> คำตอบถือเป็นข้อความแชตปกติ บางส่วนอาจถูกส่งให้โมเดล AI อื่นของบอต (Anthropic หรือ Google) ด้วย เช่น เพื่อดูว่ากำลังพูดถึงใคร

`test_priv_text_equals_spec` compares `PRIV` with the Gate 1 file, so change it there and in spec 10.2 too. The card has room for it (`PRIV` is 587 characters, the embed holds 4,000). The text assumes that G2T100-08 is fixed.

### 11.4 Answers
**Memory (01).** Measured on the loaded Mac, whole test process, about 460 to 540 MB before the work:

| Input | Peak | Time | Longest stop of the loop |
| :--- | :--- | :--- | :--- |
| One 20 MB file, two-character lines | 801 MB | 15 s | 0.8 s |
| Four at once | 941 MB | 61 s | 1.1 s |
| One, with one emoji (4 bytes for each character) | 973 MB | 17 s | 0.8 s |
| Four at once, with one emoji | **1,615 MB** | 54 s | 2.3 s |
| One, 70,000 long headings, with one emoji | 1,078 MB | 6 s | 0.3 s |
| Four at once, the same (three then got `too_many_parts`) | **1,910 MB** | 24 s | 1.0 s |
| Four at once, 23 MB of empty headings (all `too_many_parts`) | 1,266 MB | 19 s | 0.9 s |
| Eight at once, two-character lines | 921 MB | 48 s | 3.7 s |
| Eight at once, 23 MB of short words | 1,393 MB | 33 s | 4.1 s |

- 24 MB of two-character lines does not reach the splitter in the real path: a line break takes two bytes in the package, which then passes the size cap (`parse_failed`). So 20 MB was used. The 502 MB and 22 s of the builder fit these figures.
- Two such proposals can run together. In both runs with eight, four were accepted and four got `busy`. The splits run one after another.
- **Acceptable** under `MemoryMax=2600M`, but not with much room. Worst row: 450 MB normal use + 1,370 MB growth + up to about 240 MB (the test shares one source text, real fetches do not) = about 2.1 GB. Other heavy work at the same moment could reach the limit. A kill then is one restart, and the proposal is not repeated by itself.
- The loop is not blocked for the whole time, but it stops for up to a few seconds. With `CPUQuota=60%` it will be longer; that was not measured. Advised, Low, not a condition: let one proposal at a time hold its text (one lock from fetch to measure), which brings the worst case near the single rows.

**Ways round the marks (02).**

| Way | Result |
| :--- | :--- |
| Next message, another persona, a queued run, a run already going | Closed. Tests exist, and each guard taken out makes one fail |
| Thread and its parent, direct message | Separate context and separate mark; no text goes across (reading, and a builder's test for the thread) |
| Company tool that writes, in the next message | Closed: the run was `tainted` in a test, and the gateway refuses writes then (reading) |
| Voice chat | Same gate and same room key (reading). A spoken answer also goes to the speech provider and into the transcript file on the server (mode 0600), as every spoken answer does |
| Task follow-up | Its context is the task card only (reading) |
| Restart, reconnect | A restart clears the marks and the gate's context together (reading) |
| Meeting, project | **Open: G2T100-10** |

**Ordinary work.** A public document sets no mark, and `task_create` ran in the next message (test). A Founder's button does not pass through the engine, so a mark cannot stop it (reading). The persona's run after the decision can be refused tools such as `task_update` while the room is marked.

### 11.5 What was run
- `1203 passed in 247.46s`: `tests/docs`, card and command tests, engine, gate, gateway, masking and migration tests, in a copy of `fabc386`.
- 15 of 15 removed guards made a test in `tests/docs/test_gate2.py` fail.
- No live calls. All attacks ran in scratch copies.

### 11.6 Not checked
- The server itself: its memory, its CPU limit and Python 3.13. All figures come from the Mac with Python 3.14.
- The values of `reply_tier2_model` and of the live settings, because `.env` files are not read.
- Worse shapes of text than those in 11.4, and the notes of a recorded voice meeting in which a persona speaks a private answer.
- The whole test suite, and a real meeting or project from start to end.

### 11.7 Re-checked files
md5 at `fabc386`:
```text
9be6f8655ef4158ab73a6b334174f2e8 core/__main__.py
baf2806c5b4a2a4b88b48e7b017c420a core/agents/engine.py
19baa399c6315ea4aac513ad84cf0fe3 core/agent_tools/registry.py
49b402cb74605d73b4a469332fcf555f core/gate/reply_gate.py
befdbbeb07e227a0b0c3ea56e2d60041 core/docs/split.py
6d4ae6a558d0cf890298e08e78d68969 core/docs/service.py
cdc04b546d94a52556788fa06963456d core/docs/embed.py
5e9d74e8752bfe3cbfaf82b0bcc32b2f core/docs/fetch.py
3c8efe6858a9e95ca899620304832fc1 core/docs/tools.py
e99297504656fd9bb872909bc9bd4cb1 core/discord/docs_cards.py
2a87b77cf3cf0da87db19aa99656e151 core/discord/docs_commands.py
21e3ce30f3d97cb41917f4bd3f851e29 docs/helper/setup.md
e11b1c897c61c1bd22c88f88f3356aa9 PRIVACY.md
5555f87b5c17c621915eeb2544de3c69 docs/specs/2026-12-27-docs-rag-spec.md
ad1b41e52cbba41256d6c4fde0b8a7d3 tests/docs/test_gate2.py
cce6016c7cc962c2727a021cde0af216 tests/docs/test_acceptance.py
```

## 12. Third re-check: are G2T100-01 to 07 closed?
2026-12-28, at `e48b111` (branch `feat/latest-models`, holds `a83337a`). The reason: `docs.enabled` is on in production, and the report still said CONDITIONAL_APPROVE.

### 12.1 Verdict
| Question | Answer |
| :--- | :--- |
| G2T100-01 to 07 | **All closed**, both High ones included |
| `docs.enabled` on with public documents only | **It may stay on.** A public document sets no mark, and none of the new findings touches it |
| Private documents | **Do not propose or approve any yet.** Fix G2T100-14 first. 15 and 16 should go with it |

Nothing in the code stops a private proposal: a page or file proposed in a private room gets a card. Until 14 is fixed, a Founder refuses cards that say `private document`. Run `/docs list` in the approval channel once to see that none is live.

### 12.2 State of the findings
"Caught" means: the guard was removed in a scratch copy, and a test in `test_gate2.py` failed.

| Finding | State | Evidence |
| :--- | :--- | :--- |
| 01 memory (High) | **Closed** | `_sections` cuts `m.group(2)[:300]`; `split_page` cuts the path before it is a key and stops at `PARTS_CAP` and `BUILT_CAP`; `_measure` counts all pages; `_check` moves `next_check` before the fetch. 3 guards caught. Own probes: 12.3 |
| 02 marks (High) | **Closed** for the gate's context | `Engine._recall` before the run and before each call, `_mark` after; `Registry._invoke` refuses. Guard caught by 6 tests. Own probes: 12.4 |
| 03 open cards | Closed | `_room_for(open_too=False)`; caught |
| 04 private title | Closed | `_hq_title` and `docs_cards.py`; caught |
| 05 timeouts | Closed for builds | `embed._call` records; caught. The very small rest for searches in 11.2 stays |
| 06 package line | Closed | `_LINE.fullmatch` before `json.loads`; caught |
| 07 help texts | Closed | `setup.md` 13.r: Google, restore, going back. `PRIVACY.md`: embedding calls |
| 12 and 13 (not re-checked before) | Closed | The `projects` part of the query in `looked`; `ex.submit(_close_late, opening)`. Their tests pass |

### 12.3 Memory probes
Real service, fake network, a member as proposer, one process per row, Mac. "Before" is from section 3.

| Input | Growth | Time | Longest stop of the loop | Result |
| :--- | :--- | :--- | :--- | :--- |
| H1 of 1,000,000 characters, 600 H2 | 6 MB (before: 579) | 0.2 s | 0.03 s | accepted |
| `# a`, `b`, 300,000 times | 51 MB (before: 177) | 1.2 s | 0.05 s (before: 0.32) | `too_many_parts` |
| The same H1, 4,000 times `## b` | 8 MB | 0.2 s (before: 3.7 for one part) | 0.03 s | accepted |
| 3.2 MB: H1 of 1,500,000 characters, 150,000 H2 | 75 MB | 1.5 s | 0.06 s | `too_many_parts` |
| Six levels of 299 characters, 90,000 sections | 82 MB | 1.1 s | 0.06 s | accepted |
| 1,200 long emoji headings; one heading of 400,000 emoji | 10 and 8 MB | 0.2 s | 0.03 s | accepted |
| `Bearer x`, 200,000 lines | 31 MB | 0.8 s | 0.18 s | accepted |

Files near the 25 MiB limit and several at once were measured in 11.4 and not again.

### 12.4 Ways out for private text
Real gate, engine, registry, tools and knowledge store, scripted model.

| Way | Result |
| :--- | :--- |
| Next message, same or **another persona** | Closed. The text was in the context, and `knowledge_write` to `memory`, `web_search`, the company search and `respond` to another thread were refused. A library search sent nothing to Google |
| **Restart**, then "remember that" | Closed. Marks and context are both empty; the text was not in the new prompt. No table of the main database held it |
| **Channel history** | The gate never reads it. `threads.history` is read only for meetings and projects, whose threads see public documents only |
| **Reply to an old answer** | Text of the old message: not read. Its embeds and files: **read, with no mark. Open: G2T100-14** |
| **A saved draft** | **Open: G2T100-15** |

So to the question about a restart: private text does not come back by itself, from the database or from the history. It comes back when a person replies to an embed or a file, or opens a draft.

### 12.5 New findings

#### G2T100-14 (Medium) A reply to a persona's card brings private text back without its mark
**Where:** `core/discord/attachments.py` `previews` and `refs` (`srcs.append(res)`: the message that is replied to); `core/gate/reply_gate.py` `dispatch`.

**Cause.** `respond` with `type=embed` posts up to 500 readable characters as an embed. When a person replies to that message, the gate puts the embed into the new run. The mark lives in memory, for about 31 minutes after the last marked answer.

**Proof.** Private room: `docs_read`, then the answer as an embed. New gate and engine (a restart). A person replies to the embed with "praw remember that". The secret sentence was in the context, `knowledge_write` to `memory` succeeded, and the file has `visibility: "public"`. After 31 minutes without a restart the result is the same (by reading). A file that a persona made from the document comes back in the same way through `refs` (by reading).

**Impact.** The effect of G2T100-02, but a person must reply to that message, and the persona must have answered with an embed or a file.

**Smallest fix** (not tried): when the replied-to message was written by a persona and has embeds or files, and the room sees a live source that is not public, start the run with `private_read` and `words_only_read` set. Rooms with public documents only do not change. The original file that a person uploaded has no mark either, but that is so in every room today, with or without the library.

**Test to add:** `test_reply_to_an_old_card_carries_the_mark`, with a new engine. **Owner:** backend.

#### G2T100-15 (Low) A draft loses the mark
**Where:** `core/agent_tools/knowledge.py` `write` and `read`.

After a private read, `drafts` is the one area that may be written. The draft stays on disk and does not say where its text came from. **Proof:** after a restart, the same person had a persona open the draft and write the sentence to `memory`, which is public. By reading, this works from any room, because the check looks at the person and not at the room. Only the requester and approvers can open the draft.

**Fix** (not tried): write `private: true` into the frontmatter when `ctx.private_read` is set, and set both marks when such an entry is read.

#### G2T100-16 (Low) The file name of a draft shows its title to everybody
**Where:** `core/knowledge/store.py` `write_entry`: `slugify(slug or title)`.

The index hides title and tags of a restricted entry, but not the file name. **Proof:** a draft with the title "Salary cut of Somchai in May" gave the line `[(restricted)](salary-cut-of-somchai-in-may.md)`. Another person, who may not open it, got this line with `knowledge_read_index`. Thai characters are dropped from the name. This is older than the library and concerns every draft.

**Fix** (not tried): in the `write` handler, pass `slug=f"draft-{ctx.run_id[:8]}"` for the area `drafts`. Changing `write_entry` for all restricted entries was tried and breaks `test_purge_and_erase`.

### 12.6 What was run
- `tests/docs/test_gate2.py`: 39 passed, in a scratch copy of `e48b111`.
- 8 guards removed one at a time: 8 caught.
- 13 own probes: 4 for private text, 9 for memory (one of them an ordinary page).

### 12.7 Not checked
- Production itself: its switches, whether a private source is live there, and points 4 to 6 of section 2 (daily ceiling, paid tier, `/docs test full`).
- The full suite, live Discord, Google, and a real model.
- Memory on the server, and files near the size limit in this round.
- A voice meeting whose note holds a spoken private answer. By reading, the note is for members only.

### 12.8 To correct in other files
- This report: `status` and `verdict` in the frontmatter, section 1, and a Contents line for section 12. Proposed: `approved` for public documents, private ones held by G2T100-14.
- `docs/test-reports/2026-12-27-task100-docs-rag.md`: F1 is closed (frontmatter, section 1, section 7). "Do not propose private documents" stays, now because of G2T100-14.
- `docs/helper/setup.md` 13.r: the sentence that the limits end after about 30 minutes needs the replies and drafts of 14 and 15, until they are fixed.

### 12.9 Checked files
MD5 at `e48b111`.

```text
befdbbeb07e227a0b0c3ea56e2d60041 core/docs/split.py
a9e87a9b9a66a10d65ef1b5b77ecbb91 core/docs/service.py
3654d945aae261b3ae3f454ef47941e3 core/docs/tools.py
cdc04b546d94a52556788fa06963456d core/docs/embed.py
5e9d74e8752bfe3cbfaf82b0bcc32b2f core/docs/fetch.py
483f98211a6f10666cb664cc4de57acd core/docs/index.py
1ceaa9625e918b4fc7070e0ff9491370 core/agents/engine.py
206a0246d86c9dcd7cd12af648498401 core/agent_tools/registry.py
067373166d5562a6de23f0f1015436fc core/agent_tools/knowledge.py
acf5a71fee95ae09ccad9ad00bbbd8ca core/knowledge/store.py
32639b8a3c7c1044ea114909a068338f core/gate/reply_gate.py
89e62174bf8defc2468bb2dc913518f8 core/discord/attachments.py
ec2a8b0e425dad3701110cdd0c7bd552 core/discord/docs_cards.py
68ac4fa08a33ae4414314dfd2375d9de tests/docs/test_gate2.py
```

## 13. Fourth re-check: private documents
2026-12-28, `git diff 8973102..8efabb1` on `fix/private-marks`, and the fixes this gate made on top of it (13.3).

### 13.1 Verdict
| Question | Answer |
| :--- | :--- |
| G2T100-14, 15 and 16 | **Closed** |
| New findings | 17, 18 and 19: fixed here. 20 and 21 (Low): open, accepted |
| Private documents | **Yes**, they may be proposed and approved **once this branch, with the fixes of 13.3, runs in production**. Until then the answer of 12.1 stays: no |

One check before the first private approval: `/docs list` in the approval channel shows no private document, and none was live earlier. The new signs do not reach back: a draft that was written after a private read before this change has no `private` field.

### 13.2 State of the findings
| Finding | State | Evidence |
| :--- | :--- | :--- |
| 14 card or file | **Closed** with 17 to 19 | `carded` in all three handlers, the check in `Engine.run`, `private_live`. The answer to such a reply marks the room again |
| 15 draft | **Closed** | `private: true` in the frontmatter; `inherit` in `read` and `search`. In a meeting or project thread the draft is `not_found` |
| 16 file name | **Closed** for new drafts | `draft-<run id>`; the index line shows no title |

### 13.3 New findings, fixed by this gate
Each one was shown with a failing test first: from `ReplyGate.dispatch` on, the reply "praw remember that" wrote the secret to `memory` (real engine, registry and store; scripted model, fake library, hand-made approval row). By reading: replies in an approval channel do reach the gate, because only the admin log channel is excluded. No second reader has reviewed these fixes.

- **G2T100-17 (Medium) An approval card carries private text into another room.** `approval_request` runs after a private read (accepted at Gate 1: the approvers see the text). Its card, with title and summary, stands in the HQ or department channel, and that room does not see the source, so `private_live` said no. Gate 1 accepted that approvers read the text, not that it goes on into public memory. **Fix:** `private_live` also says yes in a channel that holds an approval card. Test: `test_a_reply_to_an_approval_card_in_another_room_is_marked`.
- **G2T100-18 (Low) An unknown room, or a copy that is not live, gave no mark.** `scopes_for` answers "public only" when the room cannot be judged. That is safe for a read, but here it removed the mark, for example when Discord does not return the channel. The same happened while the private copy was `failed` or `indexing`. **Fix:** an error means marked, and every private source that was live once (`checked_at` is set) counts, whatever its state now. Tests: `test_a_card_in_a_room_that_cannot_be_judged_is_marked`, `test_a_card_is_marked_while_the_copy_is_not_live`.
- **G2T100-19 (Low) A persona that is not logged in.** Its bot is missing in `persona_by_user_id`, but `refs` and `previews` read its card all the same. **Fix:** the message of any bot counts. Test: `test_a_card_of_a_persona_that_is_not_logged_in_is_marked`.

**Price of the fixes.** While the library holds a private source, a reply to any bot's embed or file in an approval channel sets the limits there for about 30 minutes, also when the card has nothing to do with the document. Where a department uses its approval channel for daily work, that can be felt. A proposal that no Founder approved does not count: any member can make one, so it would let a member limit DMs and approval channels. Test: `test_a_proposal_that_no_founder_approved_marks_nothing`.

### 13.4 Open, accepted
- **G2T100-20 (Low) `/docs remove` ends the protection of old cards and files.** The source row is deleted, so nothing says that the room had a private document. Text in drafts keeps its sign. It needs a removal, then a reply to an old card. `setup.md` 13.r now says to delete the old answers. **Smallest fix:** keep the scope of a removed private source (for example in its `audit_log` row) and count it in `private_live`. Owner: backend.
- **G2T100-21 (Low, by reading) The title of a decided approval comes back without a mark.** The `approval_decided` run gets the title (up to 256 characters) in the room that asked, perhaps hours later. No person starts that run, so tools that need one (`knowledge_write`, `reminder`) are refused, and its answer does not enter the gate's context. `task_create` and `web_search` do not need one and could carry the title on. **Smallest fix:** set both marks for this trigger when `private_live` says yes. Owner: backend.

### 13.5 The points the builder left open
| Point | Judgement |
| :--- | :--- |
| Source removed or replaced | Replaced: no gap, the source row stays. Removed: G2T100-20 |
| Persona not logged in | Was a gap: G2T100-19, fixed |
| Drafts from before the change | Accepted, with the check of 13.1. The old file names stay visible |
| Draft after a public words-only document | Accepted. After such a read `memory` may be written directly, so the draft opens nothing more |
| Call sites in `threads.py` and `client.py` | Test added: `test_the_other_two_handlers_pass_the_card_on` |
| Name `draft-<run id>` | Accepted. `write_entry` looks for a free name under the lock of the area: the second draft gets `-2`. Test: `test_two_drafts_of_one_run_get_two_names` |

### 13.6 Other ways looked at (by reading)
| Way | Result |
| :--- | :--- |
| Private text into a meeting or project thread by a card or draft | No way found. The thread is always new, a marked run may answer only where it is or in a DM to the asker, and a marked draft is `not_found` there. A person who uploads or types private text still can |
| Other readers of a replied-to message | Only `refs` and `previews`. The gate, `task_followup` and `default_message_handler` call them, and all three pass the sign on |
| Read button of a proposal | The file is shown to the Founder only, so nobody can reply to it |
| Voice meeting note (open in 12.7) | It holds what people said, not the persona's answers |
| A search by an approver | Approvers may see all drafts, so a hit on a private draft of another person marks the room they are in. It only refuses more |

### 13.7 What was run
- `tests/docs`, the reply gate, attachment, engine, thread and Discord layer tests and `acceptance_tools/test_policy.py`, with the fixes: `556 passed in 86.16s`.
- 20 guards removed one at a time in a scratch copy (baseline green): 19 caught. The one that was not, the DM branch of `private_live`, changes nothing any more: the real `room_scope` raises in a DM, and an error now means marked.
- The full suite of the coordinator at `8efabb1`, before the fixes of 13.3: 8 parts, all passed.

### 13.8 Not checked
- The full suite with the fixes of 13.3.
- Production, live Discord (which author and embeds a real reply carries), Google, a real model.
- A department approval card after it was moved to HQ: its old copy stays in the department channel, and that channel is marked only when it holds another approval card.

### 13.9 Checked files
MD5 with the fixes of 13.3.

```text
001aef0630d5b868db704440cb48d62c core/docs/service.py
f93cb34529b7120cab47210ad441dac0 core/docs/search.py
e0897c73fe5cad56bcaa8b87b70afd07 core/docs/tools.py
00b300183e323e497c3dc36986b09c5a core/discord/attachments.py
611037e81a7119db4cfcb3991d217060 core/discord/client.py
e80ccbdc81d11e281ed34390f8ca4ec6 core/discord/threads.py
f0b5fffc952ac37579db8fd12fd34000 core/gate/reply_gate.py
f9f6e4fb61567560ec2238f5ff574f4b core/agents/engine.py
4ca22d70fc7f0c62d5fcd6867638e320 core/agent_tools/knowledge.py
5abf98e80c0c5722205d6e5d36c247cc core/knowledge/store.py
5db9daa309796a8c3ac5ebdbe2e7722b core/interfaces.py
71ae62818b862f5d2d996f61035bdbe0 tests/docs/test_gate2.py
2872a3fac0d8d72e0c65a5475368b876 tests/docs/test_tools.py
```
