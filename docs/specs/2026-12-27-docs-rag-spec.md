---
title: "TASK-100 spec: learning from important documents (RAG)"
status: Approved with the conditions of section 21 (Gate 1, 2026-12-27)
date: 2026-12-27
task: TASK-100 (T100-01)
design: docs/specs/2026-12-27-docs-rag-design.md
plan: docs/plans/2026-12-27-docs-rag-plan.md
output: docs/specs/2026-12-27-docs-rag-spec.md
---

# TASK-100 Specification: learning from important documents

SPECIFICATION HANDOFF BRIEF (for document and security). **Requires security gate.**
Module: `core/docs` ("the document library"). Template: freeform.
The design holds the decisions, the code holds current behaviour, and this file holds everything new. Where this file changes the plan, this file wins (section 1.3).
`assumed` marks a claim that was not run. Nothing here was executed: the writer had read and search tools only.

## Contents
- 1 Scope (1.1 design items, 1.2 the four coordinator points, 1.3 plan changes, 1.4 design changes)
- 2 Main database (2.1 Migration 0021, 2.2 Rollback, 2.3 Meaning)
- 3 Index file (3.1 SQL, 3.2 opening, damage, rebuild, 3.3 swap)
- 4 Files on disk, backup, retention
- 5 Fetching and parsing
- 6 Splitting, ids, hashes, change size
- 7 Embedding calls and cost
- 8 Search
- 9 Tools for personas
- 10 Commands and cards
- 11 States, runner, restart, automatic starts
- 12 The switch: what works while it is off
- 13 Limits, each with a Thai test
- 14 Log events
- 15 Question set and pass mark
- 16 Files per task and merge notes
- 17 Tests per task, existing tests that change
- 18 Security notes for Gate 1
- 19 Assumed claims and probes
- 20 Open questions, Book, learnings
- 21 Gate 1 conditions (binding)

## 1 Scope
Actors: any server member (propose, ask), a persona (search, read, propose for a human), a Founder (decide, remove, refresh, measure), the host (fetch, index, refresh).
Trust boundary: everything fetched or uploaded is untrusted. Only the sandboxed child parses it. Only a Founder's click makes it searchable.

### 1.1 Design items left to the spec
| Item | Section |
| :--- | :--- |
| Tables, index format, swap | 2, 3 |
| Fetch rules for the two collections | 5 |
| Rank merging, extracts, Thai words | 8 |
| Question set | 15 |
| Texts, states, restart, removal, retention | 4, 10, 11 |
| `/docs` and `file_library` | 4 |

### 1.2 The four coordinator points
1. **Usage purpose: reuse `note`, no table rebuild.** Only `image` (`repo.image_units`), `search` (`Guard._cost`) and the `prices.UNIT` keys (`image`, `tts`, `stt`) are read specially, so `note` gets the plain token price. The model name `gemini-embedding-2` and the agent `_docs` separate this spend in the reports. Widening the CHECK would rebuild the money table, and its rollback would have to change rows. Do not use `search`: it adds a web search fee.
2. **Build while the switch is off: yes, for a Founder only.** Exact table in section 12.
3. **Loop breaker.** Build and refresh spend is recorded with agent `_docs`. `Guard.record` still grows `_today` and inserts the row, and skips only `add_recent` for that agent. So the daily ceiling counts it at once and the 10-minute rule never sees it (7.3).
4. **100,000 parts: not measured.** Straight-line estimate from the 50,000 measurement: about 20 ms to compare plus 11 ms to score the best 200 again, so about 31 ms for one phrasing and 125 ms for four. Memory: about 144 bytes per part (128 for the number, 16 for list slots), so about 14 MB. Only the 96-byte vectors are in memory; the 768-byte ones are read from SQLite for 200 candidates. `asyncio.to_thread` does not free the single CPU; Python switches threads about every 5 ms, so chat slows but does not stop. Probe P-3 sets the bound and the action if it fails.

### 1.3 Plan changes
| Plan place | Change |
| :--- | :--- |
| T100-03 "usage purpose for embeddings exists" | Becomes "embedding usage is recorded with purpose `note`"; moves to 05 |
| T100-06 "swap is atomic" | The swap is one main-database transaction, not a file swap (3.3) |
| T100-09 commands | Adds `/docs refresh` and `/docs test` |
| Section 6, AS-1 `off` | "no new step, except for a version a Founder approved or refreshed while the switch was off" |
| Section 7, L-3 | Run with `/docs test mode:full` |
| Section 11, step 1 | Add: a build approved while off is stopped with `/docs remove` |

### 1.4 Design changes, with the reason
| Design | Smallest change | Reason |
| :--- | :--- | :--- |
| Switch from an old index to a new one | Old and new copies live side by side in one index file; going live is one transaction in the main database | Two databases cannot share one commit when a file is replaced; this also avoids a second 160 MB file |
| Commands absent when off | `/docs` is always registered and answers that the library is closed | Slash commands are registered at start; a switch cannot remove them without a restart, and a Founder needs them while off |
| Vectors for public documents | Only when `gemini_paid_tier_confirmed` is true; else words only | Existing tools refuse to send content to Google without it, because the free tier trains on inputs |
| "About 1.2 USD" | The card may show about 1.5 USD | The Gemini API returns no token count for embeddings; our estimate rounds up |

## 2 Main database
### 2.1 Migration 0021
PASTE VERBATIM as `core/migration/versions/0021_docs.sql`.

```sql
CREATE TABLE docs_sources (
  id          INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('page','file','owasp','claude')),
  address     TEXT CHECK (address IS NULL OR (length(address) BETWEEN 10 AND 500 AND address GLOB 'https://*')),
  host        TEXT CHECK (host IS NULL OR (length(host) BETWEEN 3 AND 253 AND host NOT GLOB '*[^a-z0-9.-]*')),
  title       TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  licence     TEXT CHECK (licence IS NULL OR length(licence) BETWEEN 1 AND 60),
  scope       TEXT NOT NULL CHECK (scope = 'public' OR scope GLOB 'cat-[0-9]*' OR scope GLOB 'ch-[0-9]*'),
  vectors     INTEGER NOT NULL DEFAULT 0 CHECK (vectors IN (0,1)),
  orig_sha256 TEXT CHECK (orig_sha256 IS NULL OR (length(orig_sha256) = 64 AND orig_sha256 NOT GLOB '*[^0-9a-f]*')),
  orig_bytes  INTEGER CHECK (orig_bytes IS NULL OR orig_bytes > 0),
  proposed_by TEXT NOT NULL CHECK (proposed_by GLOB 'discord:*'),
  agent_id    TEXT CHECK (agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
  room_id     INTEGER NOT NULL,
  checked_at  TEXT CHECK (checked_at IS NULL OR checked_at IS strftime('%Y-%m-%dT%H:%M:%fZ', checked_at)),
  next_check  TEXT CHECK (next_check IS NULL OR next_check IS strftime('%Y-%m-%dT%H:%M:%fZ', next_check)),
  fails       INTEGER NOT NULL DEFAULT 0 CHECK (fails >= 0),
  error       TEXT CHECK (error IS NULL OR length(error) <= 60),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((kind = 'file') = (address IS NULL)),
  CHECK ((address IS NULL) = (host IS NULL)),
  CHECK ((kind = 'file') = (orig_sha256 IS NOT NULL)),
  CHECK ((orig_sha256 IS NULL) = (orig_bytes IS NULL)),
  CHECK (kind != 'file' OR next_check IS NULL)
) STRICT;
CREATE UNIQUE INDEX docs_sources_address_idx ON docs_sources (scope, address) WHERE address IS NOT NULL;
CREATE UNIQUE INDEX docs_sources_file_idx ON docs_sources (scope, orig_sha256) WHERE orig_sha256 IS NOT NULL;
CREATE INDEX docs_sources_check_idx ON docs_sources (next_check);

CREATE TABLE docs_versions (
  id          INTEGER PRIMARY KEY,
  source_id   INTEGER NOT NULL REFERENCES docs_sources (id) ON DELETE CASCADE,
  card_id     TEXT NOT NULL UNIQUE CHECK (length(card_id) = 36 AND card_id NOT GLOB '*[^0-9a-f-]*'),
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  status      TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','indexing','live','refused','failed')),
  pages       INTEGER NOT NULL CHECK (pages >= 1),
  parts       INTEGER NOT NULL CHECK (parts BETWEEN 1 AND 100000),
  bytes       INTEGER NOT NULL CHECK (bytes >= 1),
  est_tokens  INTEGER NOT NULL CHECK (est_tokens >= 0),
  changed_pct INTEGER CHECK (changed_pct IS NULL OR changed_pct BETWEEN 0 AND 100),
  auto        INTEGER NOT NULL DEFAULT 0 CHECK (auto IN (0,1)),
  run_off     INTEGER NOT NULL DEFAULT 0 CHECK (run_off IN (0,1)),
  spent_micro INTEGER NOT NULL DEFAULT 0 CHECK (spent_micro >= 0),
  attempts    INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  next_at     TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  error       TEXT CHECK (error IS NULL OR length(error) <= 60),
  message_id  INTEGER,
  decided_by  TEXT CHECK (decided_by IS NULL OR decided_by GLOB 'discord:*'),
  decided_at  TEXT CHECK (decided_at IS NULL OR decided_at IS strftime('%Y-%m-%dT%H:%M:%fZ', decided_at)),
  fetched_at  TEXT NOT NULL CHECK (fetched_at IS strftime('%Y-%m-%dT%H:%M:%fZ', fetched_at)),
  live_at     TEXT CHECK (live_at IS NULL OR live_at IS strftime('%Y-%m-%dT%H:%M:%fZ', live_at)),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((status = 'proposed') = (decided_by IS NULL)),
  CHECK ((decided_by IS NULL) = (decided_at IS NULL)),
  CHECK ((status = 'live') = (live_at IS NOT NULL)),
  CHECK (status != 'failed' OR error IS NOT NULL)
) STRICT;
CREATE UNIQUE INDEX docs_versions_live_idx ON docs_versions (source_id) WHERE status = 'live';
CREATE UNIQUE INDEX docs_versions_open_idx ON docs_versions (source_id) WHERE status IN ('proposed','indexing','failed');
CREATE UNIQUE INDEX docs_versions_refused_idx ON docs_versions (source_id) WHERE status = 'refused';

CREATE TABLE docs_posts (
  key        TEXT NOT NULL PRIMARY KEY CHECK (length(key) BETWEEN 3 AND 80 AND key NOT GLOB '*[^A-Za-z0-9_:.-]*'),
  version_id INTEGER REFERENCES docs_versions (id) ON DELETE CASCADE,
  place      TEXT NOT NULL CHECK (place IN ('card','hq','room')),
  channel_id INTEGER NOT NULL,
  text       TEXT CHECK (text IS NULL OR length(text) BETWEEN 1 AND 1800),
  nonce      TEXT NOT NULL CHECK (length(nonce) = 24 AND nonce NOT GLOB '*[^0-9a-f]*'),
  status     TEXT NOT NULL DEFAULT 'unsent' CHECK (status IN ('unsent','sent','gone')),
  tries      INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at    TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((place = 'card') = (text IS NULL)),
  CHECK (place != 'card' OR version_id IS NOT NULL)
) STRICT;
CREATE INDEX docs_posts_status_idx ON docs_posts (status, created_at);
```

### 2.2 Rollback
Stop the service first. PASTE VERBATIM.

```sql
BEGIN IMMEDIATE;
DROP TABLE docs_posts;
DROP TABLE docs_versions;
DROP TABLE docs_sources;
DELETE FROM settings WHERE key = 'docs.enabled';
DELETE FROM schema_version WHERE version = 21;
COMMIT;
```
Then delete `<data>/docs/`. Keep `<KNOWLEDGE_DIR>/.docs/` until the owner agrees to lose the uploads. Rows in `usage_events` and `audit_log` stay valid: they use existing values only.

### 2.3 Meaning
- One source = one document or collection, shown as `D<id>`. A version is one fetched copy. `sha256` is the hash of the text package (section 4), and the approval belongs to that row.
- `vectors = 1` means the text may go to Google.
- `auto = 1`: a refresh went ahead under the earlier approval; `decided_by` and `decided_at` are copied from the live version.
- `run_off = 1`: the job may run while the switch is off (section 12).
- `next_at` on a version delays both the word index and the embedding step.
- A held version that is refused stays as `refused` (one per source, the older one is deleted), so the same text is not asked about again. A first proposal that is refused is deleted with its source.
- Audit rows use existing CHECK values: scope `tool`, ref `D<id>`; actions `propose`, `decide`, `activate`, `delete`, `request`. The host's own actor is `agent:_docs`.

## 3 Index file
Path `<data>/docs/index.db`, where `<data>` is the folder of `DATABASE_PATH`. Folder 0700, file 0600. Opened with `core.db.sqlite.connect(path, create=True)` inside `Database(conn, ThreadPoolExecutor(1))`: its own thread and lock, so a build does not block the main database.

### 3.1 SQL
PASTE VERBATIM into `core/docs/index.py` as `SCHEMA`.

```sql
CREATE TABLE meta (k TEXT NOT NULL PRIMARY KEY, v TEXT NOT NULL) STRICT;
INSERT INTO meta (k, v) VALUES ('schema', '1');
CREATE TABLE vers (
  id     INTEGER PRIMARY KEY,
  sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
  done   INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0,1))
) STRICT;
CREATE TABLE parts (
  id    INTEGER PRIMARY KEY,
  ver   INTEGER NOT NULL REFERENCES vers (id),
  page  TEXT NOT NULL CHECK (length(page) = 12),
  sec   TEXT NOT NULL CHECK (length(sec) = 12),
  n     INTEGER NOT NULL CHECK (n >= 0),
  ord   INTEGER NOT NULL CHECK (ord >= 0),
  url   TEXT,
  title TEXT NOT NULL,
  head  TEXT NOT NULL,
  body  TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 2500),
  th    INTEGER NOT NULL CHECK (th IN (0,1)),
  hash  BLOB NOT NULL CHECK (length(hash) = 32),
  skip  INTEGER NOT NULL DEFAULT 0 CHECK (skip IN (0,1)),
  UNIQUE (ver, sec, n)
) STRICT;
CREATE INDEX parts_page_idx ON parts (ver, page, ord);
CREATE INDEX parts_hash_idx ON parts (hash);
CREATE VIRTUAL TABLE parts_en USING fts5(title, head, body, content='parts', content_rowid='id', tokenize='porter unicode61');
CREATE VIRTUAL TABLE parts_th USING fts5(title, head, body, content='parts', content_rowid='id', tokenize='trigram');
CREATE TABLE vectors (
  hash  BLOB NOT NULL CHECK (length(hash) = 32),
  model TEXT NOT NULL CHECK (length(model) BETWEEN 1 AND 64),
  bits  BLOB NOT NULL CHECK (length(bits) = 96),
  v8    BLOB NOT NULL CHECK (length(v8) = 768),
  PRIMARY KEY (hash, model)
) STRICT, WITHOUT ROWID;
```

Rules:
- `parts_th` holds only rows with `th = 1` (at least 3 Thai characters in a row in title, head or body).
- Insert 200 parts per transaction: `parts`, then `INSERT INTO parts_en(rowid,title,head,body) SELECT id,title,head,body FROM parts WHERE id BETWEEN ?1 AND ?2`, and the same for `parts_th` with `AND th=1`. `await asyncio.sleep(0)` between batches.
- Delete 500 parts per transaction, FTS rows first: `INSERT INTO parts_en(parts_en,rowid,title,head,body) SELECT 'delete',id,title,head,body FROM parts WHERE id BETWEEN ?1 AND ?2 AND ver=?3`; for `parts_th` add `AND th=1` (deleting a row that is not in the table damages it); then `DELETE FROM parts`.
- These are external-content tables, so no newer SQLite is needed than for `trigram` (3.34; `MIN_SQLITE` is 3.37).
- `bits`: bit i is 1 when value i is above 0, first value in the highest bit. `v8`: `round(value * 127 / max(abs(values)))` as signed bytes.
- Vectors are keyed by text hash, so an unchanged part keeps its vector across versions. After a version is removed: `DELETE FROM vectors WHERE hash NOT IN (SELECT hash FROM parts)`.

### 3.2 Opening, damage, rebuild
`Index.open()` runs in the index thread: connect, `PRAGMA quick_check`, `meta.schema = '1'`, one FTS query.
1. **Missing:** create it.
2. **Damaged or other schema** (`sqlite3.DatabaseError`, failed check): close, delete `index.db`, `-wal`, `-shm`, create a new one, log `docs.index_damaged`.
3. **Cannot be created:** `ctx.docs.index = None`; every read tool returns `index_unavailable`. Try again every 10 minutes.
4. A `sqlite3.DatabaseError` with "malformed" or "not a database" during use does step 2 at the next tick.

A live version is **ready** when `vers` has its id with the same `sha256` and `done = 1`. The runner indexes every live version that is not ready again from its package. Until then a search leaves it out and says how many visible documents are being prepared. The hash comparison also protects against a main database restored from a backup, where a version id may be used again.
A new embedding model: change `MODEL` in `core/docs/embed.py`. Vectors of another model are never read. Old ones are deleted once a version has all its new ones; until then words only.

### 3.3 Swap
1. Write all parts of the new version; set `vers.done = 1`.
2. One main-database transaction: delete the old live version row, then set the new row `live` with `live_at`, then write the audit row.
3. The runner deletes parts of versions that the main database does not know, but only when it saw the same orphan on the tick before (at least 30 s), so a search that started before step 2 still finds its text.

A search reads the list of live versions once and uses only those ids, so it sees the old copy or the new one, never both.

## 4 Files on disk, backup, retention
| What | Where | Backup | Deleted |
| :--- | :--- | :--- | :--- |
| Text package | `<data>/docs/pkg/<version id>.jsonl.gz` | no | when the version row goes or is refused |
| Original of an upload | `<KNOWLEDGE_DIR>/.docs/D<source id>.bin` | daily and off-host | `/docs remove`, or refusal of a first proposal |
| Index | `<data>/docs/index.db` | no (D5) | rebuilt when needed |

- **Package:** one JSON line per page, `{"k": page key, "u": address or null, "t": title, "b": text}`. `sha256` is taken over the uncompressed lines. The hash is checked again at approval and before indexing; a mismatch gives `package_changed` and nothing is indexed.
- **Why `.docs` in the knowledge folder:** `backup_knowledge` archives the whole folder except `.tmp-*`, the off-host copy takes that archive, and `restore_knowledge` brings it back, so no backup code changes. Knowledge tools cannot reach it: an area name must match `^[a-z0-9-]{1,32}$`.
- **Cap:** all originals together at most 40 MiB, because the off-host upload reads the archive into memory (its own note says fine below about 100 MB) and 14 daily copies are kept.
- Files are written to a temporary name, synced, then renamed. Directory steps use `O_NOFOLLOW`; reads use `checks.read_under`.
- **Lost package:** an upload is parsed again from its original. A web source is fetched again; the same hash is indexed, another hash becomes a new proposal, because its change cannot be measured.
- **Old copies:** only the live copy and at most one open copy are kept. Removed text can remain in backups for 14 days.
- **`/docs` and `file_library`:** two separate copies. `/docs add library:F00042` copies a saved file through `LibraryService.stage` with the library's own room rule. Deleting one never deletes the other. `file_library` keeps files to send and fill; `/docs` makes text searchable.

## 5 Fetching and parsing
### 5.1 Changes to the guarded download
- `core/tools_builtin/net.py` `fetch(...)`: new keyword arguments `timeout_s: float = 25` and `cpu_s: int = 15`, used in place of the two fixed numbers. Add `https_only` to `EXTRA_OK`.
- `core/tools_builtin/fetch_child.py`, right after `hop_check(...)` in `run`: `if "https_only" in want and scheme != "https": raise Fail("bad_redirect")`. The check runs before the connection, so no hop leaves over http.
- Every docs download passes `extra={"https_only": True}`, except Discord attachments, which keep `allow_hosts=DISCORD_CDN, max_redirects=0`.

### 5.2 Sources
| Kind | Address | Limits | Hosts, redirects |
| :--- | :--- | :--- | :--- |
| `page` | the given https link | 25 MiB, 60 s | any public host, 5 |
| `file` | attachment, or `F00042` | 20 MiB, 60 s | Discord CDN, 0 |
| `owasp` | `https://codeload.github.com/OWASP/CheatSheetSeries/tar.gz/refs/heads/master` | 40 MiB, 180 s | `codeload.github.com`, 2 |
| `claude` | `https://platform.claude.com/llms-full.txt` | 120 MiB, 180 s, `cpu_s=60` | `platform.claude.com`, 2 |

- Collections are fixed entries in code; nobody can give their address. Fixed titles: `OWASP Cheat Sheet Series` with licence `CC-BY-SA-4.0`, and `Claude documentation` with no licence recorded.
- `host` stores the final host of the first approved copy. A refresh that ends on another host fails with `address_moved`; the old copy stays.
- Before a download: `ctx.library.reserve(3 * limit)` keeps the 2 GiB floor (`disk_low`). One fetch at a time; a second waits 10 s, then `busy`.

### 5.3 The parse child
`core/docs/parse/child.py`, run through `BuiltinTools.parse` with `rundir(work=True)`: no network, standard library plus the vendored `pypdf` folder for PDF (read-only path passed in `read`). Time limit 60 s for a page or file, 180 s for a collection; `fsize_mb=130`. Standard output is capped at 1 MiB, so the child writes `work/pkg.jsonl.gz` and prints only counts or an error token. The host then reads the package line by line and checks it: exactly four keys, string types, lengths, page count, total text.

| Input | Rule |
| :--- | :--- |
| Markdown, plain text | UTF-8, or the declared charset; a NUL byte gives `unsupported_type` |
| HTML | `HTMLParser`. Drops script, style, nav, header, footer, aside, form, svg, template, noscript. Uses `<main>` or `<article>` when present. `h1`-`h6` become `#` headings, `pre` becomes a fence, `li` becomes `- ` |
| PDF | At most 20 MiB and 1,000 pages; heading `# Page n` per page; no text gives `no_text` |
| Office, images, other | `unsupported_type` |

**OWASP archive.** Read as a stream (`tarfile.open(mode="r|*")`) and never extracted: member text goes straight into the package, so no path from the archive touches the disk. Only regular files whose name fully matches `^[^/]+/cheatsheets/([A-Za-z0-9_.-]{1,120})\.md$`; links, devices and all other names are skipped. Before reading a member its size must be at most 2 MiB. Stops: 20,000 members, 200 MiB unpacked, 500 sheets, 25 MiB of text (`too_large`). Fewer than 80 sheets gives `format_changed`. Page key = file name without `.md`; title = first `# ` heading; address `https://cheatsheetseries.owasp.org/cheatsheets/<name>.html`.

**Claude file.** Read line by line. Checked in the sample with a search: 1,352 lines start with `url: https://platform.claude.com/docs/`. A page starts with front matter, not with `URL:`.

```text
---
title: <title>
url: https://platform.claude.com/docs/en/<path>
description: <optional>
---
```
- A page start needs `---`, then `title:`, then a matching `url:` within the next 3 lines. Any other `---` is ordinary text.
- Between pages stand loose navigation headings. Drop heading-only and empty lines at the end of each page.
- Page key = `<path>`. Keep only `/docs/en/`; the first page wins when a key repeats.
- Left out (D7): path equal to, or starting with, `api/beta/`, `api/compliance/`, `api/organization/` (725 pages in the sample; 627 remain). `api/beta-headers` stays.
- Stops: 3,000 pages, 40 MiB of kept text. Fewer than 300 kept pages gives `format_changed`.
- The host checks the shape of each package line before it parses it (G2T100-06): the four keys in the order `k`, `u`, `t`, `b`, each a string, `u` also `null`. Any other line gives `parse_failed`.

Error tokens: the existing `FETCH_ERRORS` and `http_error:NNN`, plus `https_only`, `unsupported_type`, `no_text`, `too_large`, `too_many_parts`, `format_changed`, `address_moved`, `disk_low`, `originals_full`, `pdf_encrypted`, `pdf_invalid`, `parse_timeout`, `parse_failed`, `sandbox_unavailable`, `busy`.

## 6 Splitting, ids, hashes, change size
`core/docs/split.py`, pure functions: `split_page(key, title, text) -> list[Part]`.
1. Headings are lines matching `^#{1,6} +\S` outside a code fence (` ``` ` or `~~~`). A heading starts a new section. Its path is the list of headings above it; text before the first heading has the page title as path.
2. A section with no text gives no part.
3. A part ends at **2,500 characters or 7,000 UTF-8 bytes**, whichever comes first. Cut at the last blank line, else the last line end, else at the limit. A cut inside a fence closes the fence and opens it again in the next part; the added lines count toward the limit.
4. `head` = path joined with ` > `, cut to 300 characters and 700 bytes before anything is done with it; `sec` is taken over this cut path, and a single heading keeps its first 300 characters (G2T100-01). `title` is cut to 120 characters and 200 bytes for the vector text.
5. Every part goes through `clean_text` (control characters removed, secrets masked) **before** it is hashed, stored or sent.
6. Early stops (G2T100-01): more than 100,000 parts, or sections in one page, gives `too_many_parts`; more than 64 Mi characters of title, heading and body over all pages of a document gives `too_large`.

| Id | Value |
| :--- | :--- |
| `page` | first 12 hex digits of sha256(page key) |
| `sec` | first 12 hex digits of sha256(page key, NUL, cut path, NUL, how many times this path came before on the page) |
| part | `(sec, n)`, n from 0 |
| `hash` | sha256 of the exact vector text (7.1) |

The same input gives the same ids and hashes, also after a refresh, so a reference in an old answer keeps working while the heading exists.

**Change size:** `100 - 100 * common / max(old, new)`, rounded up, where the values are characters and `common` counts parts with equal `hash` (each old part used once). Above 50 the new copy is held and a Founder is asked. Exactly 50 goes ahead.

## 7 Embedding calls and cost
### 7.1 The call
New method on `GoogleAdapter`. The pinned google-genai 3.6.1 has `client.aio.models.embed_content` and accepts this model.

```python
async def embed(self, text: str, *, model: str, dims: int = 768, timeout_s: float = 10.0) -> list[float]
```
- `contents=[types.Content(parts=[types.Part(text=text)])]`, one per call. A list of plain strings would give one mixed vector for this model.
- `config=types.EmbedContentConfig(output_dimensionality=dims, http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))`, inside `asyncio.wait_for(timeout_s + 2)`. Errors through `map_error`. A reply that is not exactly `dims` finite numbers raises `ProviderError("unavailable", retryable=True)`.
- Document text: `title: {title} > {head} | text: {body}`. Query text: `task: search result | query: {phrasing}`. No `task_type`: this model does not use it.
- **No silent cut:** body 7,000 + head 700 + title 200 + fixed words stay under 8,000 bytes. A token covers at least one byte (`assumed`, P-1), so an input cannot pass 8,192 tokens. `embed.py` checks the byte length and refuses a longer text (`input_too_long`) instead of sending it.

### 7.2 When no call is made
Any one of these gives words only: paid tier not confirmed; no Google provider; the source has `vectors = 0`; `budget.over_ceiling()` is true (Founders too); a global loop pause (builds only); the version reached its spend cap; the disk floor (builds only).

### 7.3 Build calls and cost
- Four at a time. All gates are read again before each group of four.
- Retryable error: wait 5, 30, 120 s, then set `next_at` 10 minutes ahead and log `docs.embed_wait`. `bad_request`: set `skip = 1` on that part and go on. `auth` or `model_not_found`: `next_at` 6 hours ahead and one HQ notice.
- Tokens are estimated as `ceil(UTF-8 bytes / 3)`, rounded up on purpose (P-1).
- A call that times out may be billed: it is recorded with its estimated tokens and counts toward `spent_micro`, so the spend cap ends a run of timeouts with its notice (G2T100-05).
- After each successful call: `ctx.budget.record("_docs", "google", "gemini-embedding-2", Usage(tokens, 0), "note", ref="D3v12")`, then `spent_micro` grows. Query calls use the persona's id instead of `_docs`.
- `core/budget/prices.py`: `TOKEN["gemini-embedding-2"] = (200_000, 0)` and `CACHE["gemini-embedding-2"] = (200_000, 0)`.
- `core/budget/guard.py`: `DOCS = "_docs"`; in `record`, the line that calls `self.add_recent(...)` runs only `if agent_id != DOCS`. No other line changes and the `BudgetGuard` protocol stays as it is.
- **Spend cap per version:** 3 times its estimate, at least 0.01 USD. It stops a rebuild or retry loop that the 10-minute rule cannot see. Then words only, one HQ notice. **Reset: `/docs refresh`.**

## 8 Search
`core/docs/search.py`: `async def search(svc, scopes, phrasings, agent_id) -> SearchResult`.
1. **Visible first.** Scopes = `library.visible(await library.room_scope(tctx))`. When `room_scope` raises (direct message, no room, a sink that posts elsewhere) use `("public",)`. Read the live, ready versions of those scopes. Every list below is limited to these ids before ranking, so a private document gives no hit and no count.
2. **Lists** for each phrasing:
   - `en`: words `\w+` that are not Thai and not in a list of 30 common English words, at most 32, each quoted, joined with `OR`. `... WHERE parts_en MATCH ?1 AND p.ver IN (SELECT value FROM json_each(?2)) ORDER BY bm25(parts_en, 6, 4, 1) LIMIT 50`.
   - `th`: every run of 3 or more Thai characters cut into sliding groups of 3, no repeats, at most 60, quoted, joined with `OR`, on `parts_th` with the same weights and limit.
   - `vec`: compare the query bits with every visible part that has a vector (`(q ^ b).bit_count()`), take the best 200, score again with `math.sumprod(q, v8) / norm(v8)`, keep 50. Below `MIN_COS = 0.65` a part is dropped (measured, P-2).
3. **Merge:** `score = sum(1 / (60 + rank))` over all lists, rank from 1, every list with weight 1. Ties: lower part id.
4. At most 2 parts per page and **8 parts** in all. One extract each: 600 characters around the first query word found, else the start.
5. The query vectors of all phrasings are fetched together with 12 s in all. On any failure or gate the search goes on with words and the result says so.

Vector lists are kept per version as `array('q')` of part ids and a list of Python integers. They load on first use and are dropped when a version's vectors change or the version goes. Steps 2 (`vec`) and 3 run in `asyncio.to_thread`.

Result text, inside `wrap_untrusted(text, "docs")`:

```text
Closest parts. They may not answer the question.
1. ref D3-1f9c2a4b5d6e | OWASP Cheat Sheet Series > Password Storage > Argon2id
   https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html | copy of 2026-12-28, checked 2027-01-04
   <extract>
```
An upload shows `uploaded file` instead of an address. Last lines, only when true: `Meaning search was not available; words only.` and `<n> documents are still being prepared.`

## 9 Tools for personas
`core/docs/tools.py`, `make_docs_tools(svc)`. All four are registered with a literal `override_only=True` and offered by `ctx.docs.initial(persona, text)` when the switch is on. Every persona gets them in normal chat; the `deny` list still removes them. Runs with a fixed tool list get none of them, except as section 22 says (TASK-101).

`core/agents/engine.py`, after the `gaps` block and before the `deny` filter:

```python
            if getattr(self.ctx, "docs", None):  # TASK-100: docs_* tools, only while docs.enabled is on
                allowed += self.ctx.tools.for_agent(persona, tuple(await self.ctx.docs.initial(persona, req.text)))
```
No name is added to `UNTAINTED`, so all four results taint the run. Handlers check the switch again.
`initial` returns names, so the engine turns them into specs with the exact-name rule of the registry.
`docs_propose` answers `Proposed D<id>. A Founder decides with a card. Nothing is searchable before that. Tell the person.`
It needs a `human_message` run with a human actor (`needs_human`). A SQLite error that is not damage gives `index_unavailable` and is logged as `docs.index_failed`.
While `private_read` is set (G1T100-01), `knowledge_write` returns `private_source` except for area `drafts`, and `respond` returns `target_not_allowed` for every target except `here` and a DM to the human who asked.
Also while it is set, the one tool dispatch (`Registry._invoke`) runs only the names in `PRIVATE_SAFE` (each with its reason) and the prefixes `self_` and `mcp_`. Every other name, also an unknown one, returns `private_source` with the hint `This run, or a recent one in this room, read a private document, so this tool is off here. Answer here; a person can ask for this in another room, or here after a while with no persona answer here.` `PRIVATE_BLOCKED` names the refused tools; a test fails when a tool is in neither set.

**The marks stay with the room (G2T100-02).** The engine keeps `private_read` and `words_only_read` per room (the thread id, else the channel id) for the life of the gate's context (`CONTEXT_BUFFER_TTL_S`, plus 60 s), counted again from the end of every run that carries them, because its answer enters the context again. Every persona of the room gets them when its run starts and again before each tool call. A mark counts when it had not ended at the moment the run's context was taken (`AgentRequest.context_at`, set by the reply gate), so waiting for a slot does not lose it. They are in memory only, like the context: a restart drops both. So in a room where personas keep answering, the marks stay.

Two things outlive the memory and carry their own sign:

- **A reply to a bot's embed or file** (G2T100-14; any bot, because a persona that is not logged in is not known as one, G2T100-19). The gate reads them into the run, so the run starts with both marks when the room may read a source that is not public and that was live once (`DocsService.private_live`; a proposal that nobody approved does not count). In a DM and in a channel that holds approval cards any such source counts, because `respond` and an approval card can carry a private answer there (G2T100-17). A room whose scope cannot be read is marked (G2T100-18). Also while `docs.enabled` is off.
- **A draft written after a private read** (G2T100-15) has `private: true` in its frontmatter. `knowledge_read`, and a `knowledge_search` hit (its line shows title and tags), set both marks, also in a room that sees public documents only. In a meeting or project thread and in a work run such a draft is `not_found` instead, as private documents are, and a card reply there is not marked. The file name of every new draft is `draft-<run id>`, not the title, because everybody sees it in the index (G2T100-16).

Not covered: a card whose private source was removed since (G2T100-20), the approval title that an `approval_decided` run brings back (G2T100-21), and drafts written before this change (no `private` field, title in the file name).

**After a words-only read** (also a marked room) `web_search`, `analysis_image`, `analysis_video`, `browser_chrome`, `image_generate` and `analysis_docs` with `media` are refused too: they take a question to a provider. With a private read that is not words-only they stay as above.

PASTE VERBATIM (descriptions):

```text
docs_search: Search the full text of the approved reference documents, for example the OWASP Cheat Sheets and the Claude documentation. Use it before you answer a question that such a document may cover, instead of answering from memory. Give 2 to 4 phrasings of the question, not only the person's own words: 2 or 3 in English, at least one with the technical terms the document itself would use, also when the question is in Thai, and one in Thai when the document may be in Thai. Do not put names of people, customers or other private details into the phrasings. In your answer name the document, the section, the address and the date of the copy. If no result answers the question, say that the document library has nothing on it; never present your own knowledge as if it came from a document. This is not knowledge_search (the company's own notes), file_library (saved files) or analysis_docs (one Office file).

docs_contents: Show the table of contents of one document from docs_search: the pages of a collection, or the sections of a page. Use it to find the right section, then open that section with docs_read.

docs_read: Read one section or page in full, by the ref that docs_search or docs_contents gave. Read the section before you quote it or rely on details.

docs_propose: Propose a new document for the library when the human asks for it in this message: one https link from this chat, or one attached file. A Founder decides with a card, and nothing is searchable before that. Call it before you read anything else in the same turn.
```

| Tool | Parameters (`additionalProperties: false`) | Time |
| :--- | :--- | :--- |
| `docs_search` | `queries`: array, 1 to 4 unique strings of 2 to 300 characters, required | 30 s |
| `docs_contents` | `ref`: string `^D[1-9][0-9]{0,5}(-p[0-9a-f]{12})?$`, required; `from`: integer from 1, default 1 | 10 s |
| `docs_read` | `ref`: string `^D[1-9][0-9]{0,5}-p?[0-9a-f]{12}$`, required; `from`: integer from 0, default 0 | 10 s |
| `docs_propose` | exactly one of `url` (at most 500) and `attachment` (`^a([1-9]\|1[0-9]\|20)$`); optional `title` (at most 120); checked in the handler | 130 s, `needs_human_trigger=True` |

- A ref with `-p` is a page, without `p` a section. `docs_contents` returns at most 200 lines, each with its ref, and says how to go on. `docs_read` returns at most 12,000 characters with document, path, address and copy date on top, and `Continue with from=<n>`.
- Nothing found: `ok = true`, text `No document in the library matched. Tell the person that the library has nothing on this.`

| Error | Meaning |
| :--- | :--- |
| `docs_disabled` | switch off |
| `index_unavailable` | the index file cannot be opened |
| `not_found` | no such ref, or not visible from this room (same answer for both) |
| `invalid_source`, `url_not_in_chat`, `attachment_not_found` | propose: bad input |
| `tainted_run` | propose: a tool result was already read in this run (`tool_tainted`) |
| `already_in_library`, `too_many_open`, `daily_limit` | propose: limits |
| the tokens of section 5 | propose: fetch or parse failed |

Proposal limits: 20 open cards in all; 5 proposals per person in 24 hours, counted from `audit_log` (`propose`, that actor). Founders have no daily limit, which is also the way around it. A proposal by a persona counts for the human who asked.

## 10 Commands and cards
### 10.1 Commands
`core/discord/docs_commands.py`, `register_docs_commands(app)`, called on the last lines of `register_commands`. Every command: `_start`, `defer(ephemeral=True)`, then the checks, then `followup.send`.

| Command | Who | Does |
| :--- | :--- | :--- |
| `/docs add link\|file\|library\|collection [title]` | anyone | exactly one source; `collection` is a choice of `owasp` or `claude`; fetch, parse, count, store, card |
| `/docs list` | anyone | the documents this room may see; a Founder in the approval channel sees all. The newest 100 by number, then `MORE` with the count left out |
| `/docs remove id` | Founder | deletes the source; not found by search at once |
| `/docs refresh id` | Founder | web: check now. Upload: index again. Resets `attempts`, `spent_micro`, `skip`, `fails`, `next_at`; moves `failed` to `indexing` |
| `/docs test mode:words\|full` | Founder | the question set (section 15) |

`room_scope` and `stage` get a small namespace: `origin="discord"`, `guild_id`, `channel_id`, `sink.channel_id` equal to `channel_id`, and `agent` = the intake persona.
There is no undo for `remove`; the reverse is `/docs add` and a new approval. An upload can be taken from a backup for 14 days.

PASTE VERBATIM (replies):

```text
CLOSED     = "ระบบคลังเอกสารยังปิดอยู่"
FOUNDER    = "เฉพาะ Founder เท่านั้นที่ทำได้"
ONE        = "โปรดเลือกแหล่งเอกสารเพียงอย่างเดียว: link, file, library หรือ collection"
PROPOSED   = "ส่งคำขอเพิ่ม D{id} แล้ว รอ Founder อนุมัติ ยังค้นหาไม่ได้จนกว่าจะอนุมัติ"
EXISTS     = "เอกสารนี้มีอยู่ในคลังแล้ว"
FULL       = "มีคำขอรออนุมัติครบ 20 รายการแล้ว โปรดรอ Founder ตัดสินก่อน"
DAILY      = "วันนี้เสนอเอกสารครบ 5 รายการแล้ว"
FAILED     = "เพิ่มเอกสารไม่ได้ ({token})"
EMPTY      = "ยังไม่มีเอกสารในคลัง"
LINE       = "D{id} {title} | {state} | {parts} ส่วน | เวกเตอร์ {have}/{want} | สำเนา {date}"
NONE       = "ไม่พบ D{id}"
REMOVED    = "ลบ D{id} แล้ว"
REFRESHING = "กำลังตรวจ D{id}"
SAME       = "D{id} ไม่มีการเปลี่ยนแปลง"
NOT_READY  = "ดัชนีเอกสารยังไม่พร้อม"
MORE       = "และเอกสารเก่ากว่าอีก {n} รายการที่ไม่ได้แสดง"
```
States in `LINE`: `proposed` รออนุมัติ, `indexing` กำลังทำดัชนี, `live` ใช้งานได้, `failed` ล้มเหลว. A held copy adds ` (มีเวอร์ชันใหม่รออนุมัติ)`. Titles go through `esc_card`.

### 10.2 The card
`core/discord/docs_cards.py`. Posted by the intake bot in the approval channel (HQ), from a `docs_posts` row with `place='card'` and `enforce_nonce=True`. The card pings nobody, like the other approval cards.
`core/discord/buttons.py`, three places: `docs` in `CUSTOM_ID`; `"docs": "SELECT message_id AS m FROM docs_versions WHERE card_id=?1"` in `_RECORD`; `docs` in the intake-only kinds of `_bound`.

PASTE VERBATIM:

```text
TITLE_NEW  = "New document D{id}: {title} / ขอเพิ่มเอกสารในคลัง"
TITLE_HELD = "D{id} changed by {pct}%: {title} / เอกสารเปลี่ยนไปมาก"
BODY = """Source / แหล่งที่มา: {address}
Size / ขนาด: {size}, {pages} pages / หน้า, {parts} parts / ส่วน
Cost once / ค่าใช้จ่ายครั้งเดียว: about / ประมาณ ${usd}
Proposed by / เสนอโดย: {who}
Can be found by / ผู้ที่ค้นเจอ: {seen}
Licence / สัญญาอนุญาต: {licence}
Code / รหัส: {sha12}
First lines, not checked / บรรทัดแรก ยังไม่ได้ตรวจ:
{first}"""
SEEN_PUBLIC  = "everyone in the server / ทุกคนในเซิร์ฟเวอร์"
SEEN_PRIVATE = "only the private room <#{room}> / เฉพาะห้องส่วนตัว <#{room}>"
SEEN_GROUP   = "the private category of <#{room}> / หมวดส่วนตัวของ <#{room}>"
HELD  = "The old copy stays in use until you decide. / ระบบยังใช้สำเนาเดิมจนกว่าคุณจะตัดสิน"
LATER = "Approval also covers later versions from this address when half or less changes. / การอนุมัตินี้ครอบคลุมเวอร์ชันต่อไปจากที่อยู่เดิม หากเปลี่ยนไม่เกินครึ่ง"
PRIV  = "Approve: words only, the document is not sent to Google to make vectors. Approve with vectors: the whole text is sent to Google. In both cases a persona that answers from it sends the parts it reads to its own AI provider (Anthropic or Google), and an encrypted backup of an uploaded file is kept in Google Drive. Its answers are ordinary chat: short parts of them can also go to the bot's other AI models (Anthropic or Google), for example to see who is meant. / อนุมัติ: ค้นด้วยคำเท่านั้น ไม่ส่งเอกสารให้ Google ทำเวกเตอร์ อนุมัติพร้อมเวกเตอร์: ส่งข้อความทั้งหมดให้ Google ทั้งสองแบบ พนักงาน AI ที่ตอบจากเอกสารนี้จะส่งส่วนที่อ่านให้ผู้ให้บริการ AI ของตน (Anthropic หรือ Google) และไฟล์ที่อัปโหลดมีสำเนาสำรองแบบเข้ารหัสใน Google Drive คำตอบถือเป็นข้อความแชตปกติ บางส่วนอาจถูกส่งให้โมเดล AI อื่นของบอต (Anthropic หรือ Google) ด้วย เช่น เพื่อดูว่ากำลังพูดถึงใคร"
BUTTONS = "Approve / อนุมัติ" (approve), "Approve with vectors / อนุมัติพร้อมเวกเตอร์" (vectors), "Refuse / ไม่อนุมัติ" (refuse), "Read / อ่านข้อความ" (read)
OK_APPROVED = "Approved. Indexing starts now. / อนุมัติแล้ว กำลังทำดัชนี"
OK_REFUSED  = "Refused. / ไม่อนุมัติแล้ว"
OLD_CARD    = "This card is old or already decided. / การ์ดนี้เก่าแล้วหรือถูกตัดสินไปแล้ว"
CHANGED     = "The stored copy no longer matches this card. Nothing was approved. / สำเนาที่เก็บไว้ไม่ตรงกับการ์ดนี้ ยังไม่ได้อนุมัติอะไร"
```
- For a private source `{title}` is `private document`, on the card and in the three `HQ_*` notices: a title can be the first line of the document (G2T100-04).
- `vectors` is shown only on the first card of a private document. `LATER` only for web sources. `{first}` is at most 300 characters. `{licence}` is `-` when unknown. `{who}` is `<@id>`, plus the persona's name when a persona proposed it.
- **Click:** `actor_from_interaction`, then a fresh `is_owner`, then hash the package again, then one conditional update `WHERE card_id=?1 AND status='proposed'`. No row changed means `OLD_CARD`. So a double press acts once.
- Approve sets `sources.vectors = 1` for a public document, 0 for a private one; `vectors` sets 1. A held version keeps the source's value.

### 10.3 Notices
```text
ROOM_LIVE    = "D{id} {title} พร้อมค้นหาแล้ว"
ROOM_REFUSED = "Founder ไม่อนุมัติเอกสาร {title}"
HQ_FAILS     = "D{id} {title}: could not be checked 3 times ({token}). The copy of {date} stays in use. / ตรวจเอกสารไม่สำเร็จ 3 ครั้ง ยังใช้สำเนาวันที่ {date}"
HQ_INDEX     = "D{id} {title}: indexing failed ({token}). Use /docs refresh. / ทำดัชนีไม่สำเร็จ ใช้ /docs refresh"
HQ_EMBED     = "D{id} {title}: vectors stopped ({token}); words still work. Use /docs refresh. / หยุดทำเวกเตอร์ แต่ยังค้นด้วยคำได้ ใช้ /docs refresh"
```
Room notices go to the room of the proposal through the intake bot. Failed posts are tried again after 60, 300 and 3,600 s; no access means `gone`. Sent and gone rows are deleted after 14 days.

## 11 States, runner, restart, automatic starts
```mermaid
stateDiagram-v2
    [*] --> proposed: fetched, parsed, stored
    proposed --> indexing: Founder approves
    proposed --> refused: Founder refuses a held copy
    proposed --> [*]: Founder refuses a first copy
    [*] --> indexing: refresh, half or less changed
    indexing --> live: all words written, one transaction
    indexing --> failed: 5 attempts
    failed --> indexing: docs refresh
    live --> [*]: newer copy goes live, or docs remove
```

```mermaid
sequenceDiagram
    participant H as Human or persona
    participant S as DocsService
    participant C as Sandboxed child
    participant F as Founder
    participant I as Index file
    participant G as Google
    H->>S: add (link, file or collection)
    S->>S: room scope, limits, address check
    S->>C: fetch over https, then parse without network
    C-->>S: text package, counts or error token
    S->>S: check package, split, hash, estimate
    S->>F: card bound to the package hash
    F->>S: Approve (fresh Founder check, hash check)
    S->>I: write words in small batches
    S->>S: set live in one transaction
    loop groups of 4, gates checked each time
        S->>G: vector text of one part
        G-->>S: 768 numbers
        S->>I: store bits and v8
    end
```

A document is searchable by words as soon as it is live; vectors follow. `/docs list` shows how many are ready.

**Runner** (`core/docs/service.py`): one task in the bot process, started once from the wrapped `ctx.approvals.recover`, as in `core/projects/ext.py`. A tick runs every 30 s or when woken; each step catches its own errors: (1) send posts, (2) delete orphan parts, (3) write words for approved versions and for live versions that are not ready, (4) add missing vectors, (5) one weekly check.
It does not use `core/jobs`: those are separate processes without database access and without the Google key.

| State at a restart | After |
| :--- | :--- |
| During fetch or parse of a proposal | nothing was stored; the person proposes again; run folders and packages without a row are cleaned at start |
| `proposed`, card not posted | the unsent `docs_posts` row is sent |
| `indexing` | parts of that version are deleted and written again; words cost nothing |
| Vectors half done | only parts without a vector are sent; at most the 4 calls in flight are paid twice |
| Between `done = 1` and going live | the live transaction runs at the next tick |

A failed word step waits 1, 5, 30, 60 minutes; the fifth failure gives `failed` and one HQ notice. Reset: `/docs refresh`.

**Weekly refresh.** `next_check` is 7 days after the last good check, so a missed week runs once. The same hash only updates `checked_at`. The hash of the refused copy changes nothing. A new hash follows the change size rule of section 6. An open proposal of the same source is replaced by the newer copy and its card is closed; a version in `indexing` skips the check. `next_check` moves one day ahead before the fetch (back again when the fetcher is busy), so a source that kills the process is not tried first after each restart. A failure keeps the old copy and its date and tries again the next day; after 3 failures one HQ notice, then weekly.

| AS | Off or cancel | Restart | Cost ceiling | Orphan |
| :--- | :--- | :--- | :--- | :--- |
| 1 index job | `test_as1_off`: no step, except `run_off = 1`; removal ends it before the next group | `test_as1_restart`: no stored vector is requested again | `test_as1_cost`: words go live, vectors wait and continue the next day | `test_as1_orphan`: removed during the job, no parts or vectors stay |
| 2 weekly refresh | `test_as2_off`: no fetch | `test_as2_restart`: one check per source | `test_as2_cost`: fetch and words go on, changed vectors wait | `test_as2_orphan`: source removed during the fetch, result dropped; dead address, one notice |

A global loop pause also makes vector calls and weekly checks wait (`loopguard.global_rule`), so the pause stays a full stop.

## 12 The switch: what works while it is off
`docs.enabled`, seed `off`. Only a Founder turns it on; an approver may turn it off, as with the other switches.

| Action | Off | On |
| :--- | :--- | :--- |
| `docs_search`, `docs_contents`, `docs_read`, `docs_propose` | not offered; a forced call gives `docs_disabled` | yes |
| `/docs add`, `/docs list` by others | `CLOSED` | yes |
| `/docs add`, `list`, `remove`, `refresh`, `test` by a Founder | yes | yes |
| Card buttons, posts | yes, Founders only as always | yes |
| Index job of a version approved or refreshed while off | yes (`run_off = 1`) | yes |
| Index job approved while on | stops at the next group, resumes when on | yes |
| Weekly refresh | no | yes |

Turning the switch off therefore stops everything automatic except a build that a Founder started while it was off. `/docs remove` stops that one.

Settings: `_DOCS_SEEDS = {"docs.enabled": "off"}` next to `_FIX_SEEDS`; add `*_DOCS_SEEDS` to `KEYS` and to the on/off tuple of `validate`, and one `if` in `seed`. In `core/discord/commands.py` insert `"docs.enabled", ` in `OWNER_ON` **directly before `"projects.enabled"`**: `tests/projects/test_scans.py:206` pins the text from there to the end.

## 13 Limits, each with a Thai test
Tests are in `tests/docs/test_limits.py` unless named otherwise, with Thai text at the limit and one over.

| Limit | Value | Test |
| :--- | :--- | :--- |
| Part | 2,500 characters or 7,000 bytes (Thai reaches the bytes first, at 2,333) | `test_thai_part_stays_under_byte_limit` |
| Vector text | under 8,192 bytes | `test_thai_vector_text_never_cut` |
| Heading path | 300 characters, 700 bytes, no half character | `test_thai_heading_cut` |
| Title | 120 characters | `test_thai_title_limit` |
| Query | 2 to 300 characters | `test_thai_query_limit` |
| Thai groups per query | 60 | `test_thai_long_query_capped` |
| Extract | 600 characters | `test_thai_extract_limit` |
| `docs_read` | 12,000 characters | `test_thai_read_continues` |
| Card preview | 300 characters, card at most 4,000 | `test_thai_card_fits` |
| `/docs list` | 2,000 characters, whole lines only | `test_thai_list_fits` |
| Notice | 1,800 characters | `test_thai_notice_fits` |

Without text: 25 MiB per document, 20 MiB per upload, 40 MiB of originals, 100,000 parts in all (a new proposal counts every version; approval and refresh do not count undecided cards, G2T100-03), 64 Mi characters built from one document, 2 GiB disk floor. No limit is configurable, so no startup check is needed.

## 14 Log events
System `docs`. Fields are ids, counts, times and codes only; never a title, address, question or text.

| Event | Level | Fields |
| :--- | :--- | :--- |
| `docs.proposed`, `docs.decided`, `docs.live`, `docs.removed` | INFO | id, version, parts, status, by |
| `docs.search` | INFO | agent, run, queries, hits, mode, ms |
| `docs.refresh` | INFO | id, status, changed |
| `docs.fetch_failed`, `docs.embed_wait`, `docs.embed_stopped`, `docs.post_failed` | WARNING | id, error |
| `docs.init_failed`, `docs.tick_failed`, `docs.index_failed`, `docs.index_damaged` | ERROR | step or id, error (type name) |

Causes outside our code are WARNING, so they do not start the fix pipeline as faults. The four ERROR events are added to `COUNTED_EVENTS` in `core/growth/gaps.py`; `test_error_inventory` fails without that.

## 15 Question set and pass mark
`core/docs/questions.json`, a list. Only ids and our own questions; no source text.

```json
{"id": "q01", "lang": "th", "ask": "ควรเก็บรหัสผ่านผู้ใช้อย่างไร", "queries": ["how to store user passwords", "password hashing algorithm"], "source": "owasp", "pages": ["Password_Storage_Cheat_Sheet"]}
```
- At least 40 with a right answer: at least 15 per language and 15 per source. At least a third use other words than the page. `queries` is what a persona would send (1 to 4). `pages` are page keys; more than one may be right.
- At least 5 more with `"pages": []`: nothing in the library answers them. They are reported on their own and are not in the pass mark; they serve to set `MIN_COS`.
- The set is committed before the first measurement. A later change to a question is named in the test report.
- **Hit:** one of the first 5 results belongs to a page in `pages`. **Pass:** hits at least `ceil(0.9 * N)`; for N = 40 that is 36.

| Run | Cost | Use |
| :--- | :--- | :--- |
| `pytest tests/docs/test_measure.py` | none | invented documents, fake vectors; proves counting and failing |
| `/docs test mode:words` | none | the real index, words only; a comparison, no pass mark |
| `/docs test mode:full` | far below 0.01 USD | the pass mark (L-3); uses the bot's own key and is recorded like any search |

`core/docs/measure.py`: `async def run(svc, mode: str) -> str`. Prints hits and total, per language and source, the ids of misses with their rank, middle and longest time, number of parts, and vectors ready. When a source is missing or vectors are not complete the first line is `NOT COMPLETE` and there is no pass.
It searches only the public scope. No tool is offered to a persona, so it works while the switch is off.

## 16 Files per task and merge notes
| Task | Creates | Changes |
| :--- | :--- | :--- |
| 03 | `core/migration/versions/0021_docs.sql`, `core/docs/__init__.py` (empty), `core/docs/index.py`, `tests/test_migration_0021.py`, `tests/docs/test_index.py` | `tests/projects/test_acceptance_lenses.py` |
| 04 | `core/docs/fetch.py` (sources, package read and write, originals), `core/docs/split.py`, `core/docs/parse/child.py`, `tests/docs/test_fetch.py`, `test_parse_child.py`, `test_split.py` | `core/tools_builtin/net.py`, `core/tools_builtin/fetch_child.py` |
| 05 | `core/docs/embed.py`, `tests/docs/test_embed.py` | `core/provider/google/adapter.py`, `core/budget/prices.py`, `core/budget/guard.py` |
| 06 | `core/docs/service.py`, `core/docs/ext.py`, stubs of `core/docs/tools.py`, `core/docs/measure.py`, `core/discord/docs_cards.py`, `tests/docs/test_service.py`, `test_auto_start.py` | `core/extensions.py`, `core/interfaces.py`, `core/settings/service.py`, `core/discord/commands.py` (`OWNER_ON`), `core/growth/gaps.py` |
| 07 | `core/docs/search.py`, `tests/docs/test_search.py` | none |
| 08 | `core/docs/tools.py` (full), `tests/docs/test_tools.py` | `core/agents/engine.py` |
| 09 | `core/discord/docs_commands.py`, `core/discord/docs_cards.py` (full), `tests/discord/test_docs_commands.py`, `test_docs_cards.py` | `core/discord/buttons.py`, `core/discord/commands.py` (register call) |
| 10 | `core/docs/measure.py` (full), `core/docs/questions.json`, `tests/docs/test_measure.py`, `tests/docs/test_limits.py` | none |

- 06 writes `ext.py` in full and makes the stubs, so 08, 09 and 10 never touch it. Stub shapes: `make_docs_tools(svc) -> list`, `run(svc, mode) -> str`, `DocsSurface(app)` with `async send(row) -> bool` and `async close(version)`, `make_docs_handler(app)`.
- `core/extensions.py`: insert `core.docs.ext` directly after `core.projects.ext` and add it to `DISCORD_ONLY`, not to `REQUIRED`. Existing tests pin the neighbours before that point only. `init` fails soft: `ctx.docs = None` and `docs.init_failed`.
- `core/interfaces.py`: one field, `docs: Any | None = None  # DocsService, set by core.docs.ext (TASK-100)`.
- `ext.py` registers the `docs` button handler inside the wrapped `recover`, first call only.

**Merge notes.**
- One pull request, merged last of the three branches. 0021 is a held path: manual install, soon after the merge.
- `feat/task099-fix-auto` adds a test that three lists classify every tracked file the same. Its open list names single files, so all new files here are guarded by default and **no list needs a change**.
- A different list is `PROTECTED` in `core/code/checks.py`, for self-grow changes. It names what is closed, and `core/docs/` and `core/discord/docs_*` are not in it. Gate 1 decides whether to add `"core/docs/"` and `"core/discord/docs_"`, since they hold the approval and the room filter.
- If another branch takes 0021 first, renumber the file, this spec's headings and the two test values.

## 17 Tests per task, existing tests that change
| Task | Tests |
| :--- | :--- |
| 03 | `test_sql_equals_spec`, `test_upgrade_from_0020_keeps_old_rows`, `test_checks_refuse_bad_rows`, `test_rollback_then_upgrade_again`, `test_originals_are_in_daily_backup_and_index_is_not`, `test_index_missing_is_created`, `test_index_damaged_is_rebuilt`, `test_index_reused_version_id_is_not_ready`, `test_delete_leaves_no_words` |
| 04 | `test_http_hop_refused_before_connect`, `test_fetch_defaults_unchanged`, `test_archive_skips_links_and_other_paths`, `test_archive_stops_at_limits`, `test_claude_front_matter_and_loose_headings`, `test_claude_left_out_parts` (keeps `api/beta-headers`), `test_format_changed`, `test_html_headings_and_code`, `test_pdf_text_and_encrypted`, `test_split_keeps_fences`, `test_same_input_same_ids`, `test_over_25_mb_refused` |
| 05 | `test_embed_one_content_per_call`, `test_embed_prefixes`, `test_embed_bad_reply`, `test_embed_input_too_long_not_sent`, `test_docs_spend_skips_loop_breaker_and_counts_to_ceiling` (above the trip point: `recent_micro` unchanged, `over_ceiling()` true), `test_no_call_without_paid_tier`, `test_price_known` |
| 06 | `test_propose_needs_founder_approval`, `test_approval_bound_to_hash`, `test_swap_old_or_new_never_mix`, `test_weekly_refresh_changed_parts_only`, `test_over_half_changed_asks_again`, `test_refused_copy_not_asked_twice`, `test_address_moved`, `test_private_document_sends_nothing`, `test_spend_cap_and_refresh_reset`, `test_failed_and_refresh_reset`, `test_remove_deletes_everything`, `test_remove_then_add_again`, `test_part_limit_and_disk_floor`, `test_founder_builds_while_off`, `test_loop_pause_waits`, the 8 `test_as*` |
| 07 | `test_room_filter_before_rank`, `test_dm_sees_public_only`, `test_rank_merge_exact`, `test_two_parts_per_page`, `test_words_only_fallback` (error, ceiling, no vectors, other model), `test_thai_document_found_by_words`, `test_result_carries_source_fields`, `test_stale_copy_shows_its_date`, `test_contents_then_read_section`, `test_not_visible_equals_not_found` |
| 08 | `test_texts_equal_spec`, `test_document_text_is_untrusted_and_taints_run`, `test_switch_off_not_offered_and_forced_call_refused`, `test_no_hit_says_not_found`, `test_propose_refused_after_reading`, `test_propose_url_must_be_in_chat`, `test_no_tool_approves_removes_or_refreshes`, `test_deny_list_removes_docs_tools` |
| 09 | `test_card_texts_equal_spec`, `test_card_founder_only_and_fresh`, `test_double_press_acts_once`, `test_vectors_button_only_first_private`, `test_old_card`, `test_closed_reply_when_off`, `test_room_notice_without_persona_access`, `test_post_retry_same_nonce`, `test_untrusted_title_escaped` |
| 10 | `test_question_set_shape`, `test_counts_and_pass_mark`, `test_fails_under_90`, `test_not_complete_has_no_pass`, all of section 13 |
| Logs (11) | `test_logs_have_no_content`: a marker word in title, address, question and text never appears in the log |

Existing tests that change:

| Place | Old | New |
| :--- | :--- | :--- |
| `tests/projects/test_acceptance_lenses.py:529` | `migrate(path, VERSIONS_DIR) == 20` | `== 21` |
| `tests/projects/test_acceptance_lenses.py:532` | `max(version) ... == 20` | `== 21` |

To check while building: the button kinds near `tests/discord/test_project_cards.py:318`, which may list the allowed kinds. `tests/test_migration_0020.py` builds up to 20 on its own copy and stays.

## 18 Security notes for Gate 1
| Threat | Answer | Left over |
| :--- | :--- | :--- |
| Hidden orders in a document | wrapped as untrusted, `<` escaped, run tainted, Founder approval | the card shows only the first 300 characters; a Founder should open the address |
| An approved page changes later | more than half changed asks again; another host is refused | an owner of the page can change up to half without a question (D6) |
| Private text in a public room | versions filtered before ranking; same answer for hidden and missing; scope computed on each call; after a private read the dispatch refuses every tool that is not judged safe (section 9) | word weights (bm25) use counts of the whole index, a very small signal; no result or count shows it |
| Private text at Google | words only unless a Founder presses `vectors`; paid tier required | the **questions** of a private room go to Google as query vectors, also when only public documents match |
| Private text in HQ | first lines of a private proposal are on the card | people who can read the approval channel see them |
| Bad download target | existing address checks and proxy, https on every hop, fixed hosts for collections | none new |
| Archive or PDF bomb | nothing extracted, limits before reading, no-network sandbox with memory, time and file limits | none new |
| Persona acts alone | propose needs a human in this message, a chat address and an unread run; no tool for approve, remove, refresh | none |
| Spend | estimate on the card, ceiling, cap per version | the 10-minute rule does not see builds, on purpose |
| Logs | section 14 | the existing `tools.fetch` line logs the host name, as today |

AuthN and AuthZ: `actor_from_interaction`, then `is_owner` at the time of the click or command. Masked fields: part text before storing, all replies through `mask_secrets` or `esc_card`.

## 19 Assumed claims and probes
| Id | Claim | Probe | If it fails |
| :--- | :--- | :--- | :--- |
| P-1 | Tokens are at most bytes / 3 on our text and never more than bytes | before Gate 2: `count_tokens` on 20 English, code and Thai samples with an available Gemini model, and compare the first bill | raise the estimate; lower the byte limit |
| P-2 | `MIN_COS = 0.65` separates answers from noise | in L-3, print the best score of right and of unanswerable questions | change the one constant, measure again |
| P-3 | 100,000 parts: at most 250 ms for four phrasings, at most 40 MB more memory | on the server before L-2: 100,000 random 768-bit numbers and 200 rescored rows with the code of `search.py` | lower the part limit to 50,000 in code (the table CHECK may stay) |
| P-4 | The model works on this key with 4 calls at a time without 429 | one call, then the first build | the wait and retry of 7.3 cover it; go to 2 |
| P-5 | codeload sends the archive without a content encoding | first `/docs add` | `r\|*` also reads a plain tar |
| P-6 | py-cord accepts a file option in a slash command | build task 09 | use a chat attachment with `docs_propose` |
| P-7 | Server and CI SQLite have FTS5 with `trigram` (design: server 3.46.1) | `test_index_missing_is_created` in CI | the library reports `index_unavailable` |

## 20 Open questions, Book, learnings
**Open questions** (none blocks the build; the default is used)
1. Owner: should project rounds and brainstorms also get the read tools? Answered 2026-12-28: yes, see section 22.
2. Owner: the Claude documentation has no licence recorded in the design. The bot stores a private copy, sends the text to Google for vectors and quotes short parts with the address. Default: go on as approved.
3. Gate 1: may the questions of a private room be sent for query vectors? Default yes, as chat text already goes to the model providers. The other choice is words only in private rooms.
4. Gate 1: add the two entries to `PROTECTED` (section 16)?

**Book chapters affected:** data (three tables, the index file, `.docs` in the knowledge backup), core (new module, the loop breaker exception, the new `fetch` arguments), and the operations guide `docs/helper/setup.md`.

**MISSING CONTEXT:** none reported missing. Not run: any live call, any test, any probe.

**LEARNINGS**
- [decision] [project] A derived index beside the main database goes live by one status update in the main database, not by replacing a file | proposed rule: keep "what is live" in one database only.
- [fact] [project] `Guard.record` feeds both the daily ceiling and the 10-minute loop rule | proposed rule: a background job that spends must say which of the two it counts toward, with a test.
- [mistake] [project] Meaning search always returns something, so "nothing found" needs a lowest score and unanswerable questions in the test set | proposed rule: every ranking spec defines its empty result.

**BOOK_UPDATES**
- data and core chapters: add the module after the merge. No stale statement was found.

Skipped on purpose: a file swap, a new backup kind, a new usage purpose, a separate job process.
Main risks: recall is exactly at the mark (section 21), and the 100,000-part numbers are an estimate until P-3.

## 21 Gate 1 conditions (binding)
From `docs/security/2026-12-27-gate1-task100.md`. Sections 3 to 5 of that file hold the attack, the exact fix and the replacement texts for each condition. **They win over every earlier section of this spec and over the plan.** A task is not done without the tests named here.

| Condition | Severity | Task | Proof |
| :--- | :--- | :--- | :--- |
| G1T100-01 private read blocks public writes | High | 06, 08 | `test_private_read_blocks_public_knowledge`, `test_private_read_blocks_other_targets`, `test_every_tool_is_judged_for_a_private_read`, `test_private_read_blocks_tool_in_engine`, `test_public_read_changes_nothing`, `test_public_read_blocks_nothing` |
| G1T100-02 Founder can read what is indexed | High | 04, 09 | `test_read_button_founder_only_and_ephemeral`, `test_read_shows_hidden_html_text`, `test_read_on_held_copy_shows_only_changes`, `test_card_shows_final_address`, `test_private_card_has_no_document_text` |
| G1T100-03 true text about Google, rules for query vectors | High | 07, 08, 09, 13 | `test_priv_text_equals_spec`, `test_no_query_vector_after_words_only_part`, `test_no_query_vector_without_visible_vectors`, `test_query_is_masked_before_embedding` |
| G1T100-04 unknown room refuses | Medium | 06 | `test_propose_without_room_is_refused`, `test_collection_is_always_public` |
| G1T100-05 changes add up; no redirect on refresh | Medium | 06 | `test_small_changes_add_up_and_ask`, `test_approval_restarts_the_sum`, `test_refresh_refuses_same_host_redirect` |
| G1T100-06 bounds on package and child | Medium | 04 | `test_package_bomb_stops_early`, `test_package_link_refused`, `test_docs_child_limits_are_passed`, `test_archive_counts_header_bytes` |
| G1T100-07 no long work on the event loop | Medium | 06 | `test_split_does_not_block_the_loop`, P-3 |
| G1T100-08 no forged source | Medium | 04, 06, 07 | `test_extract_cannot_forge_a_result`, `test_title_and_heading_are_one_line`, `test_collection_title_is_reserved` |
| G1T100-09 damage by error code, empty query | Medium | 03, 07 | `test_missing_content_row_is_damage`, `test_query_without_words`, `test_query_operators_are_plain_words` |
| G1T100-10 guarded paths | Medium | 06 | `test_docs_paths_are_protected` |
| G1T100-11 limits on failures and build spend | Low | 05, 06 | `test_failed_proposals_are_limited`, `test_build_leaves_budget_for_chat` |
| G1T100-12 room checked before a notice | Low | 06, 09 | `test_room_notice_dropped_when_room_opened` |
| G1T100-13 addresses not openable | Low | 08 | `test_document_addresses_are_not_openable` |
| G1T100-14 masking before the cut, signed links, restore | Low | 04, 13 | `test_secret_across_a_cut_is_masked`, `test_signed_link_refused` |

Files that join the list of spec 16: `core/agent_tools/knowledge.py` and `core/agent_tools/respond.py` (08), `core/tools_builtin/service.py` (04), `core/code/checks.py` (06).

Decisions:
- Section 20, question 3: query vectors are allowed, under the rules of G1T100-03.
- Section 20, question 4: yes, with the entries of G1T100-10.
- Questions 1 and 2 keep their defaults.

Measured on the server, 2026-12-27 (six live calls, public sentences):
- `gemini-embedding-2` gives one normalised vector of 768 numbers per call; four calls at once worked; 0.35 to 0.66 s each (P-4 holds for a small run).
- Cosine: a Thai question and the right English document 0.73, an English paraphrase 0.80, wrong documents 0.56 to 0.62, a question about something else 0.52 to 0.58. So `MIN_COS` starts at 0.65, not 0.55. The question set of section 15 decides the final value (P-2).
- 100,000 parts and four phrasings: 77 ms for the comparison alone, without the 200 rescored rows (P-3 holds so far).
- P-1, measured 2026-12-28 with `count_tokens` on 60 random parts of each source: 4.6 bytes per token (OWASP), 3.77 (Claude docs), so bytes / 3 is safe for English. Thai is not measured.

Measured on the server, 2026-12-28 (P-2, L-3 before the release: a scratch index outside the bot, OWASP 3,319 parts and Claude docs 14,042 parts, the frozen question set):
- **Full mode: PASS, 40 of 44 in the first 5; the mark is 40, so there is no margin.** Thai 20/22, English 20/22; OWASP 22/22, Claude docs 18/22. Misses: q12, q22, q39, q41, all Claude docs with words that the page does not use. Words only: 31 of 44.
- `MIN_COS = 0.65` stays: the lowest best score of a hit was 0.71, the highest of a question without an answer 0.63. Those six questions still return parts through the word search, so the persona must judge the parts (section 9).
- Time per search: 408 ms in the middle, 603 ms at most, the query calls included. Word search alone: 34 ms, 76 ms at most (P-3, 17,361 parts).
- Build: 17,351 calls in 11 min 21 s with 12 calls at once, no error. Cost by the counted tokens: about 1.24 USD.
- The question set holds the phrasings. How well a persona writes them is measured only in the live test.

## 22 Meetings, project rounds and reviews (TASK-101)
Approved by the owner on 2026-12-28. Code: `core/docs/work.py`, `DocsService.readers`, `core/docs/tools.py`.

- **Switch.** `docs.in_projects`, default `off`; only a Founder turns it on. It works only while `docs.enabled` is on too. It goes on after the cost of real runs is measured.
- **Who gets it.** Project rounds, QA lens runs (`project_task`) and meeting turns (`brainstorm_turn`) get `docs_search`, `docs_contents` and `docs_read`. Never `docs_propose`. The `deny` list still removes them. The plain check of a round, the project report, summaries, closings and approval reviews get none.
- **Public documents only,** by the trigger of the run as well as by its thread. This also keeps a run able to end: a private read would refuse `project_step`, `project_findings` and `brainstorm_end`.
- **Cap.** 5 library calls in a round or a lens run, 2 in a meeting turn. Refused calls count. The next call gives `docs_limit`.
- **What goes to Google.** A phrasing with an e-mail address, a phone number, an ID number, a secret or hidden characters is refused with `query_refused`, and nothing is sent. This is the rule of `web_search` in a round (G1T094-07), checked on the text that is sent. Names, amounts, card numbers, dotted or foreign phone numbers and Thai digits are not refused. A meeting in a private room sends its phrasings too, without a person asking (G2T101-04).
- **Prompt.** `work_hint` is added to the system text only when the tools are offered. The text of a run is unchanged while the switch is off.
