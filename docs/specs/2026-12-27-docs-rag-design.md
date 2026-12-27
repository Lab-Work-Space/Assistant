# Learning from important documents (RAG) — design (TASK-100)

Status: draft, waits for the owner's approval.

Owner request 2026-12-27: a RAG system, so the AI staff can learn from important documents such as OWASP, the Claude documentation, or any other document.

## Contents
- Facts · Intent · Goals, non-goals, anti-goals · Approaches · Decisions · How it works · Limits and cost · Security · Left to the sa spec

## Facts (measured 2026-12-27)
- `knowledge_search` finds words in index lines only. No tool searches the full text of a document.
- OWASP Cheat Sheet Series: 146 sheets, 3 MB, licence CC-BY-SA-4.0. Claude documentation: one file `llms-full.txt`, 1,352 English pages, 76 MB. Of that, 56.5 MB is three API reference parts (`api/beta`, `api/compliance`, `api/organization`); the rest is 19.5 MB.
- A trial SQLite FTS5 index of everything: 46,781 parts, 157 MB, built in 7 s on a Mac. It answered in at most 65 ms. The right document was in the first 5 for 11 of 14 questions. The 3 misses used other words than the document.
- FTS5 is available in the server's Python (SQLite 3.46.1).
- Meaning search without a new package: 50,000 vectors of 768 bits compared in 10 ms and the best 200 scored again in 11 ms on the server, in plain Python. numpy is not installed.
- Google `gemini-embedding-2`: 0.20 USD per 1M input tokens, 8,192 tokens per input (longer text is cut silently), over 100 languages. The bot already has a Google key and client. Vectors of different embedding models cannot be mixed.

## Intent
A persona that answers a question about security, the Claude API or another subject with a trusted source looks it up in that source and names it, instead of answering from memory.

## Goals
- Search full documents by words and by meaning, with a question in Thai and a document in English.
- Read by table of contents: see the outline of a document, then open one section.
- Every answer from the library names the document, section, address and date of the copy.
- Anyone, a persona too, can propose a document. A Founder approves it with a card.
- Documents from the web are refreshed by themselves.
- First content: OWASP Cheat Sheet Series and the Claude documentation.

## Non-goals
- Training or fine-tuning a model. "Learning" here means looking up.
- Replacing `knowledge/` (the company's own notes) or the file library.
- Crawling a website. A source is one page, one file, or one known collection.

## Anti-goals
- Text in a document gives the AI orders.
- A document of a private room is quoted in a public one.
- An old copy is presented as current.
- A search that found nothing leads to an invented answer.

## Approaches
- **A (chosen by the owner).** Words, meaning, question rewriting and table of contents together. Best recall; the text of approved documents goes to Google for the vectors.
- B. Words and rewriting only. Free and local; misses documents that use other words. It stays as the fallback when the embedding service is down.
- C. A vector database or a hosted search service. Rejected: a new service or package on a 1-CPU server, with no need at this size.

## Decisions
Owner, 2026-12-27:
- D1 Search uses words, meaning, a rewritten question and the table of contents.
- D2 Anyone may propose a document; a Founder approves each one by card.

Main thread (the owner can change them):
- D3 The persona that asks rewrites the question itself: the search tool takes 1 to 4 phrasings and its description asks for English ones. No extra model call.
- D4 Vectors come from `gemini-embedding-2` with 768 dimensions, stored in SQLite. The model name is stored with each vector; another model means building again.
- D5 The index is its own SQLite file, not the main database. It can be rebuilt from the sources, so it stays out of the daily backup. The list of sources and approvals is in the main database and is backed up. Originals of uploaded files are kept and backed up.
- D6 Web sources are checked once a week. Only changed parts get new vectors. The approval covers later versions from the same address; when more than half of a document changes, the old copy stays in use and a Founder is asked again.
- D7 The three large API reference parts of the Claude documentation are left out at first.
- D8 Switch `docs.enabled`, seeded `off`, Founder only.

## How it works
1. **Propose.** `/docs add` with a link or a file, or the tool `docs_propose` for a persona. The host fetches the document through the existing guarded download, and nothing is searchable yet.
2. **Approve.** The card shows title, address or file, size, number of parts, estimated cost, who proposed it, who will be able to see it, and the first lines. Founder buttons: Approve, Refuse. The approval is bound to the hash of the fetched copy.
3. **Index.** The document is split at its headings, into parts of at most about 2,500 characters. Each part keeps its path of headings. Words go into FTS5, vectors into a table.
4. **Search** (`docs_search`). Words and meaning give one list each; the two lists are merged by rank. The result is up to 8 parts with document, section path, date and a short extract.
5. **Contents and read** (`docs_contents`, `docs_read`). The outline of a document, then one section in full.
6. **Answer.** The prompt rule: use the library for questions its sources cover, name the source, and say so when nothing was found.
7. **Look after.** `/docs list`, `/docs remove` (Founder), weekly refresh, and a notice when a source fails or changes a lot.

## Limits and cost
- First build without the large reference parts: about 22.5 MB, roughly 5 to 6 million tokens, about 1.2 USD once. A question costs well under 0.001 USD. The first build runs only after the estimate is shown on the card.
- Embedding spend is counted in the global daily ceiling. At the ceiling, indexing waits and search uses words only.
- One document: at most 25 MB of text; a known collection may be larger. Library: at most 100,000 parts. Indexing stops below the disk floor that the file library uses.
- Indexing runs as a background job in small steps, so chat stays quick on one CPU.

## Security
- Document text is wrapped as untrusted, and a run that read it counts as tainted, also for approved documents.
- Visibility follows the room of the proposal, as in the file library (its D3). Search filters by the room before it ranks, so a private document does not show even as a count.
- Private documents would go to Google for vectors. By default they are searched by words only; the card has a separate Founder choice to allow vectors.
- Only the host fetches, only over https, through the existing address and redirect checks. A persona cannot approve, remove or refresh.
- Logs hold ids, sizes and codes, never questions or document text.
- OWASP text is CC-BY-SA-4.0: the source and licence are stored and shown, and the text is not copied into this repository.

## Left to the sa spec
- Tables and migration (0021), the format of the index file, and the swap from an old index to a new one.
- Exact fetch rules for the two collections (archive from GitHub, one 76 MB text file) against today's download limits.
- Rank merging, the numbers for extracts and results, Thai word splitting for documents in Thai (trigram index).
- A question set of at least 40 (Thai and English, two sources) with a pass mark: the right document in the first 5 for at least 90 percent; measured before the switch goes on.
- Card and command texts, states and restart of an indexing job, removal, retention of old copies.
- How `/docs` relates to `file_library` for a file that is saved in both.
