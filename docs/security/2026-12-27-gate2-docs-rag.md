---
title: "Security Gate 2 — TASK-100 document library"
date: 2026-12-28
status: conditional
verdict: CONDITIONAL_APPROVE
task: TASK-100 (T100-12)
scope: "origin/master...cb25ce8 on feat/task100-docs-rag; re-checks b47081b..fabc386 and fabc386..595acab on feat/task100-gate2 (section 11)"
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
- [11. Re-check of the fixes](#11-re-check-of-the-fixes) (**the verdict that counts now**)

## 1. Verdict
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
