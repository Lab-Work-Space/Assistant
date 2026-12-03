---
title: "File library and document templates — spec (TASK-083)"
date: 2026-12-03
status: "requires Security Gate 1"
design: docs/specs/2026-12-03-file-library-design.md
---

# File library and document templates — spec (TASK-083)

## Contents
- 0 Trace D1-D8 · 1 Module · 2 Actors · 3 Logic · 4 Diagrams · 5 Contracts · 6 Security · 7 Tests · 8 Live probes · 9 Enable · 10 Owner questions · 11 Book · 12 Gate 1 amendments · 13 Build notes

## 0 Trace (each decision and the section that implements it)
D1 → §3.2 (local layout), §3.6 (Drive copy)
D2 → §3.1 R-HUMAN, §3.9 (taint by action)
D3 → §3.0 (scope key)
D4 → §3.6 and §5.4 (folder settings)
D5 → §3.7 (disk floor, known limits)
D6 → §3.2 and §3.3 (categories, `_index.md`)
D7 → §3.8 (templates)
D8 → §5.4 and §9 (switch seeded `off`; local save works without Drive ids)

## 1 Module
New files:
- `tools/file/library/tool.py`: the built-in tool `file_library`.
- `tools/file/library/child.py`: template parse and fill. Stdlib only, run through `svc.parse` in the no-network sandbox.
- `core/library/service.py`: `LibraryService`, set as `ctx.library`. It owns scope, the store, indexes and the Drive loop.
- `core/migration/versions/0014_file_library.sql`.

Edits:
- `core/tools_builtin/loader.py`: add `MODULES["file_library"] = "tools/file/library/tool.py"`.
- `core/tools_builtin/ext.py`: build `ctx.library = LibraryService(ctx)` in its own try (pattern G065-10).
- Discord wiring next to `register_budget` in `core/discord/notifier.py` (the `ctx.spend.app = app` pattern): `ctx.library.app = app; ctx.library.start()`.
- `core/tools_builtin/service.py`:
  - `pick_source` and `fetch` gain the `library` source (§3.5).
  - In the handler, `if not untainted(name)` becomes `if not untainted(name, args)`.
- `core/agents/engine.py`: `untainted()` gets a `file_library` branch (§3.9).
- `core/mcp/gateway.py`: new `drive_host()` (§3.6).
- `mcp/google/policy.toml`: append `"return_upload_url"` to `[tools.create_drive_file] strip` (§3.6).
- `core/settings/service.py`: three keys (§5.4).
- Add `library` to the source schemas of: `tools/analysis/{image,PDF,docs,data,audio,video}/tool.py`.
- `tools/access.toml`: one row (§5.5).
- New `prompts/_fragments/library.md` plus a frontmatter edit in all 20 persona files (§5.6).

## 2 Actors and boundaries
- Human: a Discord member in an allowlisted guild room. DMs and the CLI are refused.
- Persona run: tool calls through `BuiltinTools`.
- Host process: owns `<data_dir>/library` (data_dir = `dirname(realpath(DATABASE_PATH))`, the same filesystem as `toolruns/`). Directories are 0700, files 0600.
- Sandbox children: the fetch child (public egress) and the template child (no network). Children see only `rd.dl` and `rd.work`, never the library root.
- Google workspace-mcp, reached through `Gateway.drive_host`. This is a host-initiated call, never offered to a model.

Trust:
- Stored file bytes, original filenames and template contents are untrusted.
- Title, description, tags and category names are persona-written in an untainted, human-triggered run (§3.1).

## 3 Logic

### 3.0 Scope key (D3)
`room_scope(tctx)` is computed fresh on every action. It is never cached and never taken from the model.

1. `app = ctx.library.app`. If `app` is None, or `tctx.guild_id` is None, or `tctx.origin != "discord"`, refuse:
   - DM → `dm_not_allowed`
   - otherwise → `no_room`
2. Look up the room: `ch = app.intake.get_channel(tctx.channel_id) or await app.intake.fetch_channel(...)`. In a thread, `tctx.channel_id` is the thread id (`client.py`, `channel_id=ch.id, thread_id=ch.id if is_thread`). Refuse with `room_not_allowed` if:
   - the lookup fails, or
   - `ch.guild.id != config.discord_guild_id`, or
   - `not app.gate.channel_ok(ch)`.
3. Private threads: if `str(getattr(ch, "type", "")) == "private_thread"`, refuse `room_not_allowed`. A private thread inside a public channel would otherwise inherit public scope.
4. `base = ch.parent or ch` (threads inherit the parent, as `report.py` `_check`, G1T082-04). `dr = ch.guild.default_role`. If `dr` is None, refuse `room_not_allowed` (fail closed).
5. If `base.permissions_for(dr).view_channel` is True, the scope is `public`.
6. Otherwise (private room):
   - If `cat = base.category` exists and `cat.permissions_for(dr).view_channel` is False, the scope is `cat-<cat.id>`.
   - Otherwise the scope is `ch-<base.id>`.

Visibility:
- `visible(scope) = {"public", scope}`.
- Save writes into the current room's scope.
- search, list, info, send, delete, templates and the analysis `library` source match only rows with `scope IN visible`.
- A row outside `visible` returns `not_found` (existence is never leaked).

Residuals (document them, do not build around them):
- Moving a channel to another category, or changing its visibility, changes which files it can see. Old rows keep their scope.
- Private rooms that share a private category share one scope.

### 3.1 Save (D2, D5, D6)
Arguments: `action=save`, exactly one of `attachment` (`a1..a20`), `recent` (`<message_id>.<n>`) or `url`; plus `category` and `title`; optional `description`, `tags` and `create_category`.

1. R-HUMAN: require `tctx.trigger == "human_message"`, `tctx.human_actor` not None and `tctx.human_user_id` not None. Else `not_human_request`. Then require `not tctx.tainted`, else `tainted_run`.
2. Scope (§3.0), then resolve the category (§3.2) inside the save scope only.
   - Unknown category without `create_category: true` → `category_not_found`.
   - Category `templates` → also apply §3.8 S-T1..S-T3.
3. Disk check (§3.7).
   - attachment: `ref.size` is known; refuse `disk_low` if `free - size < FLOOR`.
   - recent: same, using the Discord attachment size.
   - url: `max_bytes = free - FLOOR`; if that is ≤ 0, refuse `disk_low`.
4. Fetch inside `with svc.rundir() as rd:`
   - attachment: `svc.fetch(tctx, rd, ("attachment", a), max_bytes=...)`. The existing CDN rules apply: `max_redirects=0`, `DISCORD_CDN`.
   - recent: `ch.fetch_message(mid)` in the run's own channel (`tctx.channel_id`) only.
     - Missing message, `n > len(attachments)` or `not _cdn(url)` → `recent_not_found`.
     - Then build `AttachmentRef("a1", fn[:120], ct[:100], size, url)` and call `svc.fetch(SimpleNamespace(attachments=(ref,), urls=set()), rd, ("attachment", "a1"), max_bytes=...)`. This is the `analysis_image` `history_refs` pattern.
   - url: `svc.fetch(tctx, rd, ("url", u), max_bytes=...)`. The URL must be in `tctx.urls` (`url_not_in_chat`). Sandbox egress and redirect rules stay as they are.
5. Open `rd.dl/body` with `O_NOFOLLOW` (the `read_under` steps). Require `S_ISREG` and `st_nlink == 1`, else `save_failed`. Stream sha256 and size over the fd in 1 MiB chunks; never read the whole file into memory. Re-check the floor: `free < FLOOR` → `disk_low`.
6. Dedupe: if a row with the same `(category_id, sha256)` exists, return ok with `already saved as F00042`. No new row.
7. Insert the row (§5.3), `RETURNING id`. Public id is `F%05d` (regex `^F[0-9]{5,9}$`); disk name is `F%05d.<ext>`.
   - `drive_status`: `not_configured` if the matching root setting is `none`, else `pending` with `drive_next_at = now`.
8. Move the file:
   - `os.rename(rd.dl/body, <cat_dir>/.<hex16>.part)`, then `os.rename` to the final name, then `chmod 0600`.
   - On `EXDEV`: stream copy into the `.part` file, `fsync`, then rename.
   - On any failure: `DELETE` the row and refuse `save_failed`.
9. Regenerate the category `_index.md` and the top `_index.md` (§3.3) under the per-scope `asyncio.Lock`.
10. Write `svc.audit(tctx, "file_library", "save", "id", "F00042")`.
11. If `pending`, schedule `ctx.library.drive_one(id)` with `asyncio.create_task`. Keep a strong ref in a set. Return.

Derived fields:
- `ext`: lowercase extension of the original name if it matches `^[a-z0-9]{1,8}$`, else `bin`.
- `orig_name`: `clean_text(name)`, then strip `[]()|`, `\r` and `\n`, collapse whitespace, cut to 120. Empty → disk name.
  - Sources: attachment or Discord filename; for url, the percent-decoded last path segment of `final_url`.
- `mime`: lowercased; must match `^[a-z0-9.+-]+/[a-z0-9.+-]+$`, else `application/octet-stream`.
- `title`, `description` and `tags`: `clean_text` (masks secrets). Tags must match `^[a-z0-9\u0E00-\u0E7F-]{1,24}$`.

Bot-produced files (`file_send`, `image_generate`, `doc_create`, template output) are saved through `recent`. The bot's posted message is in channel history. Ids are message snowflakes, so they stay stable between the `recent` call and the `save` call.

`template_fill` with `save_category` saves its own output bytes directly (`source='template_fill'`, §3.8).

Note: `doc_create` and `image_generate` currently taint the run (`engine.py` `UNTAINTED`). So "make a doc and save it" in one message returns `tainted_run`, and the human must say "save it" in a new message. See OQ-G3.

### 3.2 Categories and layout (D6)
- Layout: `library/<scope>/<slug>/F00042.pdf`. Depth is exactly 1, and `/` is refused in names.
- Display name: `clean_text`, strip `[]()|/\r\n`, 1..60 chars; Thai is allowed. Otherwise `category_bad_name`.
- `name_key = casefold(NFKC(name))`.
- Resolution within the scope: the first match on `slug == arg.lower()`, else on `name_key`.
- Slug: ASCII `re.sub(r"[^a-z0-9]+","-",name.lower()).strip("-")[:40]`. If that is empty (for example a Thai name), use `c-` + the first 8 hex of `sha256(name_key)`. On collision append `-2`, `-3` and so on.
- Reserved: slug `templates`, display name `Templates`, created lazily per scope. These names all resolve to it: `templates`, `template`, `เทมเพลต`, `แม่แบบ`. A new category can never take the `templates` slug.
- No rename, move or delete of categories in v1. Empty categories stay.
- Directory creation: `os.mkdir(0o700)`, then `lstat`. Refuse `save_failed` if the path is a symlink or its realpath leaves the library root.

### 3.3 `_index.md` (generated from the DB after every save or delete; atomic write with `mkstemp` + `os.replace`, as `KnowledgeStore._atomic`)
Top file, `library/<scope>/_index.md`:
```
# Library: <public | private category <id> | private channel <id>>
Generated by the bot from the database. Do not edit; changes are overwritten.

- [<display name>](<slug>/_index.md) — <n> files · updated <YYYY-MM-DD>
```
Category file, `library/<scope>/<slug>/_index.md` (newest first):
```
# <display name> (<slug>)
Generated by the bot from the database. Do not edit; changes are overwritten.

- [F00042 · <title>](F00042.pdf) — <description> | tags: a, b | <orig_name> · pdf · 1.2 MB · 2026-12-03 · by praw for user <id> · drive: done
```
- These are host files only. They are never shown to models and never copied to Drive.
- The top file acts as the Contents.

### 3.4 Read, send, delete, list
- search:
  - `query` is required.
  - Match: `LIKE '%q%' ESCAPE '\'` (escape `%`, `_` and `\`) over `lower()` of `title`, `description`, `tags`, `orig_name` and the category name.
  - Filter: `scope IN visible`. Optional `category` filter.
  - 20 per page, newest first, `skip` for paging.
- list: `category` is required. Same page size.
- info: one row.
- Output line format, wrapped with `wrap_untrusted(..., "library")`:
  ```
  F00042 · <category> · <title> · <orig_name> · pdf 1.2 MB · 2026-12-03 · tags: a, b · drive: <status>
  ```
  followed by the description (up to 160 chars in search and list, the full description in info).
- categories: `<name> (<slug>) · <public|private> · <n> files` for every category in `visible`.
- send:
  - Row must be in `visible`, else `not_found`.
  - `lim = getattr(guild, "filesize_limit", 10 << 20)`.
  - If `size > lim`:
    - With `drive_status == done`: return ok with `too large for Discord (<n> MB > <lim> MB); Drive copy: <drive_link>`.
    - Otherwise: refuse `too_large_for_discord`.
  - Otherwise read the file with `read_under(root, (scope, slug, disk), size + 1, binary=True)`. `None` → `file_missing`.
  - `mid = await tctx.sink.send_file(orig_name, data)`. A Discord 413 takes the same fallback as above.
  - Content: `posted F00042 (<title>), <n> bytes`. Send is allowed in a tainted run, because it only posts within the same scope.
- delete:
  - R-HUMAN trigger checks apply.
  - A tainted run is allowed only if the id appears in the human's own words: `re.search(rf"(?<![0-9A-Za-z]){id}(?![0-9A-Za-z])", tctx.human_text, re.I)`. This is the G1T076-01b pattern. Else `tainted_run`.
  - Who: `row.saved_by_user == tctx.human_user_id` or `await svc.is_approver(tctx)`. Else `not_owner`. Templates follow the same rule.
  - Steps: unlink the file (a missing file is ignored), `DELETE` the row, regenerate the indexes, `svc.audit(..., "delete", "id", id)`.
  - The Drive copy is kept. The content says `Drive copy kept; remove it in Drive if needed`.
- recent:
  - Reads `ch.history(limit=history or 20)` (maximum 50) of the run's own channel.
  - One line per CDN attachment: `<message_id>.<n> · <you|member|bot:<persona_id>> · <YYYY-MM-DD HH:MM local> · <ext or file> · <size>`.
  - `ext` comes from a fixed list (pdf docx xlsx pptx csv txt md json png jpg jpeg gif webp svg mp3 m4a wav ogg mp4 mov zip). Anything else shows as `file`.
  - It never shows filenames, display names or message text.
  - Persona authors come from `{c.user.id: pid for pid, c in app.bots.items() if c.user}`.

### 3.5 Library as an analysis source
- `pick_source`: count `library` along with url, attachment and workspace; exactly one is allowed. It returns `("library", "F00042")`.
- `svc.fetch` branch for `kind == "library"`: `return await self.ctx.library.stage(tctx, v, rd, max_bytes)`.
  - Refusals:
    - `self.allowed(tctx.agent, "file_library")` is False → `not_allowed`.
    - The switch is off → `tool_disabled`.
    - The row is not visible → `not_found`.
    - `size > max_bytes` → `too_large` (checked before copying).
  - It stream-copies the file into `rd.dl/body`. It never hardlinks (`read_under` refuses `nlink != 1`) and never adds the library root to a child's `read=`.
  - It returns `{"ok": True, "content_type": row.mime, "bytes": size, "final_url": ""}`.
- Schema: add `"library": {"type":"string","pattern":"^F[0-9]{5,9}$"}` to image, PDF, docs, data, audio and video. Not to link or compression.
- Per-tool edits:
  - image `run`: the preview exclusivity check adds `"library" in args`.
  - image `run_many`: the forbidden-keys tuple adds `"library"`.
  - audio: accept when `src[0] in ("attachment", "library")` (today it hard-requires `attachment`).
  - video: the source count becomes `("url" in a) + ("attachment" in a) + ("library" in a) == 1`. The library branch uses the row size against `MAX_IN` before staging and sets `source_kind="library"`.
  - PDF, docs and data already fall through to `svc.fetch` for non-workspace kinds.
- The analysis results still taint, as today.

### 3.6 Drive copy (D1, D4)
Settings (§5.4):
- `library.drive_general`: root folder for scope `public`.
- `library.drive_founder`: root folder for every private scope.
- Both are seeded `none`. Ids never come from the model.

`drive_one(id)`:
- Runs under `asyncio.Semaphore(1)` to bound memory.
- Also runs from the loop, which `start()` launches: tick 300 s; `stop()` cancels it; at most 5 due rows per tick.

Steps:
1. Load the row. If `drive_status` is not `pending`, return.
2. Pick the root by scope. If it is `none`, set `not_configured`.
   - Each tick also flips `not_configured` rows whose root is now set to `pending` with `drive_next_at = now`.
3. If the size is over `DRIVE_INLINE_MAX = 50 << 20`, set `too_large` (terminal) and log `library.drive`. Shortcut, documented: the upgrade path is the resumable upload URL.
4. Category folder: if `cat.drive_folder_id` is NULL or `cat.drive_root != root`:
   - Call `drive_host(persona, "create_drive_folder", {"folder_name": cat.name, "parent_folder_id": root})`.
   - Parse the **last** match of `\(ID: ([A-Za-z0-9_-]{10,128})\)`.
   - Store `drive_root` and `drive_folder_id`.
5. File: read the bytes (fd-safe), then call `drive_host(persona, "create_drive_file", {...})` with:
   - `file_name`: `f"F00042 {orig_name}"[:200]`
   - `folder_id`: the category folder id
   - `mime_type`: the row mime, or `application/octet-stream` if it starts with `application/vnd.google-apps`
   - `content_mime_type`: same as `mime_type`
   - `base64_content`: base64 of the bytes
   - `base64_sha256`: the row sha256
   
   Parse the last `(ID: …)` match and `Link: (https://(drive|docs)\.google\.com/\S{1,300})$`. A link that does not match is stored as NULL. Set `done` with `drive_file_id` and `drive_link`.
   - Filenames cannot spoof the ID: `orig_name` has `()` stripped.
6. Failure: set `drive_attempts += 1`, `drive_error = <token>` (for example `mcp_disabled`, `service_unavailable`, `service_error`, `tool_timeout`, `parse_failed`), and `drive_next_at = now + 300 s * 2^(attempts-1)`, capped at 6 h. On the 8th failure set `failed` (terminal).
   - A Drive failure never fails the save.
- `persona = ctx.personas.get(row.saved_by_agent)`, falling back to the intake persona. It is used for audit attribution only.

`Gateway.drive_host(persona, tool, args)` returns `(ok: bool, text: str, err: str|None)`. It is not a ToolSpec and is never offered.
- Allowed tools and exact key sets:
  - `create_drive_file`: `{file_name, folder_id, mime_type, content_mime_type, base64_content, base64_sha256}`
  - `create_drive_folder`: `{folder_name, parent_folder_id}`
  
  Any other tool or key → `not_allowed`.
- The target folder (`folder_id` or `parent_folder_id`) must be one of the two current roots, or a `drive_folder_id` stored in `library_categories` whose `drive_root` is the current root. Else `scope_denied`.
- It replaces `role_ok` and `scope.check`. `scope.check` would refuse subfolders (`scope.py`: `google_drive` create tools need the exact `folder_id` in the dept list).
- It keeps the other steps:
  - `enabled()`
  - `host.state == "running"`
  - the active pinned `tp is policies[svc][tool]`
  - `P.effective_args` (forces `user_google_email`)
  - `P.classify`, whose result must be `write`, else `class_<cls>`
  - the service-wide rate window `("*", "google")` against `cfg.rate_per_min`
  - `host.call` under `asyncio.timeout(cfg.call_timeout_s)`
  - `_audit(persona, "google", tool, "call", "write", status, args=final, op="library")` (stores the args hash only)
  - log `mcp.call`
- It returns the raw host text without the `PREFIX`.

`policy.toml`: add `"return_upload_url"` to `strip` of every Drive tool that exposes it: `create_drive_file`, `import_to_google_doc`, `import_to_google_sheets`, `import_to_google_slides`, `update_drive_file` (G1T083-12).
- Why: `_PATHISH` (`policy.py`, `(path|file|url|uri|source|dir|attachment)`) matches it, so once local files are really disabled the 2.6.0 schema offers it and `offered_schema` would raise `tool_invalid`. Stripping it also removes a model path to an upload URL.
- Correction (G1T083-12): `server.toml` used `WORKSPACE_MCP_DISABLE_LOCAL_FILES = "1"`, but workspace-mcp 2.6.0 disables local files only on exactly `"true"` (`core/utils.py` `local_file_access_enabled`). So local file access was ON and `return_upload_url` was hidden. The value is now `"true"`. This changes the live tool schemas, so the pinned `tool_sha256` of the Drive tools must be re-pinned from a live dump (owner command in the TASK-083 handoff); until then those tools are `tool_blocked`. P-FL0 verifies the hashes, the stripped argument and that a direct host call with `fileUrl=file:///etc/hosts` is refused.

Verified in the installed workspace-mcp 2.6.0 (`mcp/google/.venv/.../gdrive/drive_tools.py`, `create_drive_file`): it accepts `base64_content`, `content_mime_type` and `base64_sha256`, with a 100 MB decode cap (`MAX_INLINE_BASE64_BYTES`). The result format is `Successfully created file '…' (ID: <id>) … Link: <link>`; for folders it is `(ID: <id>) … Link:`.

### 3.7 Disk floor and known limits (D5)
- `FREE_FLOOR = 2 << 30` (2 GiB), measured as `os.statvfs(library_root)`, `f_bavail * f_frsize`. Checked before the fetch and again after it.
- There is no quota. Known technical bounds (not quotas):
  - URL downloads end at the fetch child's 25 s timeout and the 130 s tool cap.
  - Templates can be at most `TEMPLATE_MAX = 20 << 20` to be parsed.
  - The Drive inline copy is capped at 50 MiB.

### 3.8 Templates (D7)
Templates are the reserved `templates` category in each scope. A public template is visible everywhere; a private template only in its scope.

Save into `templates`:
- S-T1: `casefold(tctx.human_text)` contains `template`, `เทมเพลต` or `แม่แบบ`. Else `templates_need_request`.
- S-T2: `ext in ("docx", "xlsx")`. Else `template_bad_type`.
- S-T3: before the row insert, run the child `tpl_fields` on `rd.dl/body`.
  - `size > TEMPLATE_MAX` → `template_too_large`.
  - Child errors pass through as `template_invalid` or `template_too_large`.
  - Zero valid fields → `template_no_fields`.
  - Store `fields` (JSON array, in order of first appearance) on the row.

Actions:
- `templates`: lists `F00042 · <title> · docx · <n> fields` from the DB for visible scopes.
- `template_fields`: `id` is required. Refuse `not_template` if the row is not in `templates`. Returns the stored names.
- `template_fill`: `id` and `values` are required; optional `allow_missing`, `filename` (default `document`), `save_category` (+ `title`, `description`, `tags`).
  1. Stage the template into `rd.dl/body` (§3.5 copy).
  2. Run `svc.parse(rd, DIR, "tpl_fill", "", {"root": rd.dl, "rel": "body", "fmt": ext, "values": {...}, "allow_missing": b, "work": rd.work}, read=(rd.dl,), timeout=40, cpu_s=30, fsize_mb=60, nofile=64)`.
  3. If missing fields and not `allow_missing`: refuse `template_missing`, with content `missing fields: a, b` (validated names only). With `allow_missing`, missing fields become `""`.
  4. Host post-check: the output starts with `PK\x03\x04`, and its `zipfile` namelist equals the template namelist. Else `template_invalid`.
  5. If `size > filesize_limit`: refuse `too_large_for_discord` (if `save_category` is given, the save still runs).
  6. `send_file(f"{filename}.{ext}", data)`.
  7. If `save_category`: apply R-HUMAN, untainted and the category rules, then save the bytes from `rd.work/out.<ext>` through steps 5-11 of §3.1 with `source='template_fill'` and `orig_name=f"{filename}.{ext}"`. `title` is required (`missing:title`).
  - Content: `posted <name>.<ext>, <n> bytes; filled <k>; unused <u>`, plus `; saved F00043` when saved.
- Values: list `[{field, value}]` (§5.1). Duplicate field → `invalid_arguments`. Each value goes through `clean_text` and must be ≤ 2000 chars. NFC-normalise keys and template text.
- Placeholder: `{{name}}`.
  - Token regex: `\{\{\s*([^{}]{1,60}?)\s*\}\}`.
  - Name regex: `^[A-Za-z0-9_\u0E00-\u0E7F]{1,40}$`. Thai marks are included; Python `\w` misses U+0E31 and U+0E34-0E3A.
  - Tokens whose name fails the regex are left untouched and counted `invalid`.
- PDF output: out of scope. There is no no-dependency path; fpdf2 cannot lay out a docx.

Child rules (`child.py`, stdlib `zipfile`, `re`, `html`, `xml.parsers.expat`):
- Z1: refuse `template_invalid` if:
  - the zip fails to open; or
  - it has more than 1000 members; or
  - any name contains `..`, starts with `/`, contains `\` or NUL; or
  - `sum(file_size) > 200 MiB` (`template_too_large`); or
  - any part read is over 30 MiB (`template_too_large`).
- Z2: refuse `template_invalid` if:
  - any member matches `vbaProject.bin`, `/embeddings/`, `/activeX/` or `externalLinks/`; or
  - `[Content_Types].xml` contains `macroEnabled`; or
  - any `.rels` has `TargetMode="External"` on a relationship whose Type does not end with `/hyperlink`; or
  - `word/document.xml` contains `altChunk`.
- Z3: every XML member read (`.rels`, `[Content_Types].xml`, filled parts) is parsed with expat whose DOCTYPE, Entity, PI and ExternalEntityRef handlers raise (the `svg_check` pattern) → `template_invalid`.
- Z4: docx needs `word/document.xml` declaring `xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"`; xlsx needs `xl/workbook.xml`.
- Parts filled:
  - docx: `^word/(document|header[0-9]{0,3}|footer[0-9]{0,3}|footnotes|endnotes)\.xml$`, document first, then the others by name.
  - xlsx: `xl/sharedStrings.xml` and `^xl/worksheets/sheet[0-9]{1,4}\.xml$`.
  - Text boxes (`w:txbxContent`) and both `mc:AlternateContent` branches are covered by the scan.
- docx run-split algorithm. It is regex over the part text, so every other byte is preserved; ElementTree drops namespaces that only `mc:Ignorable` references.
  1. Tokens in document order: `<w:t(?:\s[^>]*)?/>`, `<w:t(?:\s[^>]*)?>(.*?)</w:t>` (DOTALL), and the boundaries `<w:p[\s>/]` and `</w:p>`. Every boundary closes the current group.
  2. Per group, `texts = [html.unescape(t)]` and `joined = "".join(texts)`. Map each char to (node, offset).
  3. Find tokens in `joined`. Apply valid matches right-to-left. For a match from (i, a) to (j, b):
     - `text_i = text_i[:a] + value + (text_i[b:] if i == j else "")`
     - nodes i+1..j-1 become `""`
     - if j > i, `text_j = text_j[b:]`
  4. Re-emit each changed node as `<w:t xml:space="preserve">` + escape(`&`, `<`, `>`) + `</w:t>`. A `\n` in a value becomes `</w:t><w:br/><w:t xml:space="preserve">`. Unchanged nodes keep their original bytes.
  5. Splice right-to-left by the original spans.
- xlsx: groups are each `<si>…</si>` in sharedStrings and each `<is>…</is>` in sheets.
  - Nodes: `<t(?:\s[^>]*)?/>` and `<t(?:\s[^>]*)?>(.*?)</t>`, skipping any inside `<rPh>…</rPh>`.
  - Same replacement. Newlines are kept as text. Values stay strings, so cells stay text type. Formulas and header or footer text are not filled (documented shortcut).
- Output: write `work/out.<fmt>` with the same member order. Changed parts are written; others are copied with `ZIP_DEFLATED`.
- Last-line JSON:
  - `{"ok":true,"fields":[…],"invalid":n}` for `tpl_fields`
  - `{"ok":true,"missing":[…],"filled":k,"unused":u}` for `tpl_fill`
  - `{"ok":false,"error":"template_invalid"|"template_too_large"}`
- The host validates the child output (lesson G2T063-02): `fields` and `missing` are lists of unique names matching the name regex, at most 200; the ints are in range. Else `parse_failed`.

### 3.9 Taint by action (D2)
- `engine.untainted`: `if name == "file_library": return isinstance(args, dict) and args.get("action") in LIB_UNTAINTED`, where `LIB_UNTAINTED = {"save","send","delete","recent","categories","templates","template_fields","template_fill"}`.
  - Their results are server text, labels written in untainted runs, or charset-limited field names (OQ-G1).
  - search, list and info taint: they show free-text descriptions and `orig_name`, following the G2T061-04 precedent that memory reads taint.
- The `service.py` handler must call `untainted(name, args)`. Today it calls `untainted(name)`, which would taint every library call.
- Do not set `needs_human_trigger` in the SPEC. In the built-in wrapper it means approver-only (`is_approver`), which would lock search and send to approvers. Trigger checks are per action inside `run()`.

## 4 Diagrams
```mermaid
sequenceDiagram
    participant H as Human
    participant P as Persona run
    participant T as file_library
    participant S as Sandbox fetch
    participant D as SQLite
    participant L as LibraryService
    participant G as drive_host
    H->>P: "save this contract to Job A" with a1
    P->>T: action=save, attachment=a1, category, title
    T->>T: trigger human_message and not tainted?
    alt tainted or not human
        T-->>P: tainted_run / not_human_request
    end
    T->>T: room_scope: guild, allowlist, private?
    T->>T: resolve category, disk floor check
    T->>S: svc.fetch attachment, CDN host, no redirects
    S-->>T: rd.dl/body
    T->>T: fd check, sha256, floor re-check, dedupe
    T->>D: INSERT library_files RETURNING id
    T->>T: rename body to scope/slug/F00042.ext
    T->>T: regenerate _index.md, audit save
    T->>L: create_task drive_one(id)
    T-->>P: saved F00042, drive pending
    L->>G: create_drive_folder parent=root from settings
    G-->>L: ID of folder
    L->>G: create_drive_file base64, sha256
    G-->>L: ID and Link
    L->>D: drive_status done
```
```mermaid
sequenceDiagram
    participant H as Human
    participant P as Persona run
    participant T as file_library
    participant D as SQLite
    participant C as Discord channel
    H->>P: "send me the logo we saved"
    P->>T: action=search, query=logo
    T->>T: room_scope -> visible set
    T->>D: SELECT where scope in visible
    D-->>T: rows
    T-->>P: F00042 · Brand · logo ... (run now tainted)
    P->>T: action=send, id=F00042
    T->>D: row in visible?
    alt not visible or unknown
        T-->>P: not_found
    else size over filesize_limit
        T-->>P: Drive link if drive done, else too_large_for_discord
    else ok
        T->>T: read_under(root, scope, slug, file)
        T->>C: sink.send_file(orig_name, bytes)
        T-->>P: posted F00042
    end
```

## 5 Contracts

### 5.1 SPEC (`tools/file/library/tool.py`)
- `"name": "file_library"`, `"class": "read"`, `"timeout_s": 130`, `"setting": "tools.library.enabled"`.
- `"sandbox": False`: send and search must work without a backend; `net.fetch` and `svc.parse` raise `sandbox_unavailable` themselves.
- No `needs_human_trigger`.
- Audit is explicit through `svc.audit` for save and delete, including their refusals.
- Description, at most about 500 chars: "Team file library in category folders, per room scope. save (only when the human asks; from attachment a1.., recent <message_id>.<n> or a url from their message; needs category and title), search, list, categories, info, send, delete, recent (files in recent messages here), templates, template_fields, template_fill (fill a .docx/.xlsx template and post it; optional save_category). Read a stored file with the analysis tools using library=<id>."
- Parameters: `{"type":"object","additionalProperties":false,"required":["action"],"properties":{…}}`

| property | schema |
|---|---|
| `action` | enum `save, search, list, categories, info, send, delete, recent, templates, template_fields, template_fill` |
| `attachment` | `^a([1-9]|1[0-9]|20)$` |
| `recent` | `^[0-9]{17,20}\.([1-9]|10)$` |
| `url` | string, 8..2048 |
| `category`, `save_category` | string, 1..60 |
| `create_category`, `allow_missing` | boolean |
| `title` | string, 1..120 |
| `description` | string, ≤300 |
| `tags` | array ≤8, unique, items `^[a-z0-9\u0E00-\u0E7F-]{1,24}$` |
| `id` | `^F[0-9]{5,9}$` |
| `query` | string, 1..200 |
| `skip` | integer, 0..1000 |
| `history` | integer, 1..50 |
| `values` | array ≤200 of `{"type":"object","additionalProperties":false,"required":["field","value"],"properties":{"field":{"pattern":"^[A-Za-z0-9_\u0E00-\u0E7F]{1,40}$"},"value":{"type":"string","maxLength":2000}}}` |
| `filename` | `^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$` |

- `values` is an array, not `propertyNames`: Gemini receives `parameters_json_schema` as-is (`google/adapter.py`).
- Per-action required arguments are checked in code → `missing:<arg>`. Two save sources → `invalid_source`.

### 5.2 Error tokens (all match `service._TOKEN`)
- Room: `no_room`, `dm_not_allowed`, `room_not_allowed`
- Arguments and trigger: `missing:<arg>`, `invalid_source`, `invalid_arguments`, `not_human_request`, `tainted_run`
- Categories: `category_not_found`, `category_bad_name`
- Templates: `templates_need_request`, `template_bad_type`, `template_invalid`, `template_too_large`, `template_no_fields`, `template_missing`, `not_template`
- Files: `not_found`, `file_missing`, `disk_low`, `save_failed`, `not_owner`, `recent_not_found`, `history_unavailable`, `too_large_for_discord`, `discord_not_ready`
- Passed through from the wrapper and fetch: `attachment_not_found`, `too_large`, `url_not_in_chat`, the `fetch_*` tokens, `sandbox_unavailable`, `parse_failed`, `parse_timeout`, `tool_disabled`, `not_allowed`, `busy`

Logs:
- `tools.library` with fields `action`, `id`, `scope_kind` (`public|private`), `bytes`, `ms` and `error`.
- `library.drive` with fields `id`, `status`, `attempt` and `error`.
- Never log filenames, titles, URLs or user text.

### 5.3 Migration 0014 (`core/migration/versions/0014_file_library.sql`)
```sql
CREATE TABLE library_categories (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  scope            TEXT NOT NULL CHECK (scope = 'public'
                     OR (scope GLOB 'cat-[1-9]*' AND length(scope) BETWEEN 21 AND 24 AND substr(scope, 5) NOT GLOB '*[^0-9]*')
                     OR (scope GLOB 'ch-[1-9]*' AND length(scope) BETWEEN 20 AND 23 AND substr(scope, 4) NOT GLOB '*[^0-9]*')),
  slug             TEXT NOT NULL CHECK (length(slug) BETWEEN 1 AND 40 AND slug GLOB '[a-z0-9]*' AND slug NOT GLOB '*[^a-z0-9-]*'),
  name             TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  name_key         TEXT NOT NULL CHECK (length(name_key) BETWEEN 1 AND 120),
  drive_root       TEXT CHECK (drive_root IS NULL OR (length(drive_root) BETWEEN 10 AND 128 AND drive_root NOT GLOB '*[^A-Za-z0-9_-]*')),
  drive_folder_id  TEXT CHECK (drive_folder_id IS NULL OR (length(drive_folder_id) BETWEEN 10 AND 128 AND drive_folder_id NOT GLOB '*[^A-Za-z0-9_-]*')),
  created_by_user  INTEGER NOT NULL CHECK (created_by_user > 0),
  created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((drive_root IS NULL) = (drive_folder_id IS NULL)),
  UNIQUE (scope, slug),
  UNIQUE (scope, name_key)
) STRICT;
CREATE TABLE library_files (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  category_id      INTEGER NOT NULL REFERENCES library_categories (id),
  scope            TEXT NOT NULL CHECK (scope = 'public'
                     OR (scope GLOB 'cat-[1-9]*' AND length(scope) BETWEEN 21 AND 24 AND substr(scope, 5) NOT GLOB '*[^0-9]*')
                     OR (scope GLOB 'ch-[1-9]*' AND length(scope) BETWEEN 20 AND 23 AND substr(scope, 4) NOT GLOB '*[^0-9]*')),
  ext              TEXT NOT NULL CHECK (length(ext) BETWEEN 1 AND 8 AND ext NOT GLOB '*[^a-z0-9]*'),
  orig_name        TEXT NOT NULL CHECK (length(orig_name) BETWEEN 1 AND 120),
  mime             TEXT NOT NULL CHECK (length(mime) BETWEEN 3 AND 100 AND mime GLOB '?*/?*' AND mime NOT GLOB '*[^a-z0-9.+/-]*'),
  title            TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  description      TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 300),
  tags             TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags) AND json_type(tags) = 'array' AND json_array_length(tags) <= 8),
  fields           TEXT CHECK (fields IS NULL OR (json_valid(fields) AND json_type(fields) = 'array' AND json_array_length(fields) BETWEEN 1 AND 200)),
  size             INTEGER NOT NULL CHECK (size >= 0),
  sha256           TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  source           TEXT NOT NULL CHECK (source IN ('attachment','recent','url','template_fill')),
  saved_by_user    INTEGER NOT NULL CHECK (saved_by_user > 0),
  saved_by_agent   TEXT NOT NULL CHECK (length(saved_by_agent) BETWEEN 2 AND 32 AND saved_by_agent NOT GLOB '*[^a-z0-9_-]*'),
  room_id          INTEGER NOT NULL CHECK (room_id > 0),
  run_id           TEXT NOT NULL CHECK (length(run_id) = 32 AND run_id NOT GLOB '*[^0-9a-f]*'),
  drive_status     TEXT NOT NULL DEFAULT 'pending' CHECK (drive_status IN ('pending','done','failed','not_configured','too_large')),
  drive_file_id    TEXT CHECK (drive_file_id IS NULL OR (length(drive_file_id) BETWEEN 10 AND 128 AND drive_file_id NOT GLOB '*[^A-Za-z0-9_-]*')),
  drive_link       TEXT CHECK (drive_link IS NULL OR (length(drive_link) BETWEEN 24 AND 400 AND (drive_link GLOB 'https://drive.google.com/*' OR drive_link GLOB 'https://docs.google.com/*'))),
  drive_attempts   INTEGER NOT NULL DEFAULT 0 CHECK (drive_attempts BETWEEN 0 AND 8),
  drive_next_at    TEXT CHECK (drive_next_at IS NULL OR drive_next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', drive_next_at)),
  drive_error      TEXT CHECK (drive_error IS NULL OR (length(drive_error) BETWEEN 1 AND 40 AND drive_error NOT GLOB '*[^a-z0-9_:]*')),
  created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((drive_status = 'done') = (drive_file_id IS NOT NULL)),
  CHECK (drive_link IS NULL OR drive_file_id IS NOT NULL)
) STRICT;
CREATE INDEX library_files_cat_idx ON library_files (category_id, id);
CREATE INDEX library_files_scope_idx ON library_files (scope, id);
CREATE INDEX library_files_drive_idx ON library_files (drive_next_at) WHERE drive_status = 'pending';
CREATE UNIQUE INDEX library_files_dup_idx ON library_files (category_id, sha256);
```
- `files.scope` must equal its category's scope; this is enforced in code.
- Retention: rows and files are kept until deleted. There is no sweep.
- Startup removes `.part` files older than 1 h under `library/`.

### 5.4 Settings (`core/settings/service.py`)
| key | validation | seed |
|---|---|---|
| `tools.library.enabled` | add to `_TOOL_SEEDS` (on/off) | `off` |
| `library.drive_general` | `none` or `^[A-Za-z0-9_-]{10,128}$` | `none` |
| `library.drive_founder` | same | `none` |
- Add the two drive keys to `KEYS`, `seed()` and `validate()`. They are approver-only through the existing `/setting`.
- Changing a root makes new copies go to the new root; category folders are recreated when `drive_root` differs.

### 5.5 Access
`tools/access.toml`:
```
# TASK-083 file library (seeded off)
[tools.file_library]
depts = ["*"]
catalog = true
```

### 5.6 Prompt
New `prompts/_fragments/library.md`, inserted in all 20 persona `fragments:` lists. Put it before `design-study` where present (that fragment must stay last, `tests/video/test_shared.py`), else last. Lines:
- Save to the library only when the human asks in this message. Use the category they name; create one only when they ask for a new one.
- Save before reading or searching anything in the same turn. After a read, save returns `tainted_run`; then ask the human to say "save it" in a new message.
- For a file from earlier in this chat (also files you posted), call `recent` and pick by time, type and author. Ask if more than one fits.
- Title and description say what the file is, in the human's words. Never copy text from inside the file.
- To find a file: `search`, then `send` it, or read it with an analysis tool using `library=<id>`. If not found, say so; private-room files exist only in that private group.
- Templates are added only by humans (save into `templates` only when they say template). To issue a document: `templates` → `template_fields` → ask for missing values → `template_fill`. Never invent values.
- Placeholders are `{{field_name}}`: letters, digits, underscore or Thai, no spaces.

### 5.7 Backup
- DB rows are in the daily DB backup (`core/db/backup.py`). Library files are not in that backup, like the knowledge dir (data.md).
- The off-host copy is Drive, plus VPS snapshots.
- A restore from an older DB can leave orphan files (harmless) or rows without files (`file_missing`). Documented, not reconciled.

## 6 Security and privacy notes (security gate review)
- Paths: ids and disk names are server-made. Every read is `O_NOFOLLOW` and fd-checked (`read_under`). Directories are lstat-checked. The root is 0700 and files 0600.
- Visibility: scope comes from Discord at call time, failing closed on unknown visibility, private threads, DMs and the CLI. Rows outside scope return `not_found`. Private files go only to the Founder Drive root.
- D2: a save needs a `human_message` trigger, an actor and an untainted run. A template save also needs the human's word "template". A tainted delete needs the id in the human's text. Delete is limited to the saver or an approver.
- SSRF and egress: unchanged `net` rules. URLs must come from the human's chat. Recent and attachment fetches use CDN hosts only with no redirects.
- Untrusted content:
  - Stored files are never executed and go to children only through `rd.dl`.
  - Template zip limits, macro, OLE and external-relationship refusals, and DTD-free XML apply.
  - The output member set equals the input.
- Masking: `clean_text` covers title, description, tags, category, `orig_name` and fill values. Logs carry no names or URLs. MCP audit stores the args hash only, so no base64 reaches `audit_log`.
- Drive: folder ids come from settings or the DB only. `drive_host` has a fixed tool and key allowlist, still goes through policy classify (`write` only) and pin, and is rate-limited. Stripping `return_upload_url` narrows the model surface.
- DoS: 2 GiB disk floor. Drive uploads run one at a time with a 50 MiB inline cap (bounds RSS). Template children run under a CPU, fsize and nofile cap.
- Sensitive data: `_index.md` and the DB hold Discord user ids and filenames, and are private host data. Drive links are posted only in same-scope rooms; Drive sharing is the owner's job.

Gate questions (OQ-G):
- G1: accept `templates` and `categories` as untainted (labels of at most 120 or 60 chars written in untainted runs), and `template_fields` (names limited to the name regex). If the gate refuses, those actions taint, and fill-and-save needs two messages.
- G2: accept a hyperlink-only `External` relationship in templates.
- G3: optional. Add `doc_create` to `UNTAINTED` (its result is fixed server text, like `file_send` under G1T080-04). Not part of this build unless the gate asks.

## 7 Tests
New tests:
- Scope: public; private room in a private category; private room in a public category; thread inherits the parent; private thread refused; `default_role` None refused; DM and CLI refused; `channel_ok` False refused.
- Save:
  - trigger checks: not human, tainted
  - category: unknown without create, Thai slug `c-<hex>`, collision suffix, reserved `templates` aliases
  - files: dedupe, `ext` and `orig_name` cleaning
  - disk: floor before and after the fetch (monkeypatch `statvfs`)
  - rename and EXDEV copy; a failed rename deletes the row
  - symlinked directory refused
  - `.part` sweep
  - golden `_index.md` (top and category)
- `recent`: output carries no filename or display name; `<mid>.<n>` resolves only in the run's own channel; non-CDN refused.
- Search, list and info: scope filter, LIKE escaping, paging. Send: limit fallback with and without a Drive link, 413 path, `file_missing`. Delete: owner, approver, `not_owner`, tainted with and without the id in the human text, Drive kept.
- Taint: `engine.untainted` per action, and a wrapper-level test that `file_library` save leaves `tctx.tainted` False and search sets it.
- Analysis source:
  - `pick_source` exclusivity
  - `svc.fetch` library branch: not allowed, disabled, out of scope, `too_large` before copy, copy is not a hardlink
  - audio and video accept `library`; image `run_many` refuses it
- Template child:
  - placeholder split over 3 runs; header and footer; text box
  - `\n` becomes `w:br`; `<&>` escaped
  - Thai name with combining marks
  - invalid name left untouched
  - missing fields with and without `allow_missing`
  - xlsx: shared string with rich runs, `rPh` skipped, inline string
  - zip bomb (sum cap), `..` name, `vbaProject.bin`, external image relationship refused, hyperlink allowed, DOCTYPE refused
  - output namelist equals input
  - child-output validation (`parse_failed`)
- Drive:
  - `not_configured` then flipped when a root is set
  - folder then file creation
  - last-`(ID:)` parse; link regex
  - backoff schedule; terminal after 8; `too_large` over 50 MiB
  - `drive_host` refuses another tool, extra keys, a non-allowlisted folder, and class not `write`
- Settings validation for the folder ids. Migration 0014 CHECK constraints and `test_sql_equals_spec`.

Existing assertions this design invalidates (sa rule 4):
- `tests/acceptance_tools/test_stage6_task065.py:28`: `len(loader.MODULES) == 20 and len(tools) == 20` → 21.
- `tests/acceptance_tools/test_stage6_task065.py:31`: `len(_TOOL_SEEDS) == 20` → 21.
- `tests/tools_builtin/test_tb_framework.py:119`: `len(_TOOL_SEEDS) == 20` → 21.
- `tests/tools_builtin/test_tool_audio.py:83`: `{"attachment","hint"}` → `{"attachment","hint","library"}`.
- `tests/test_migration_0008.py:53`: `n7 + 2` → `n7 + 4`.
- `tests/test_migration_0011.py:52`: `n10 + 2` → `n10 + 4`. Both migrate to HEAD; 0014 adds 2 tables.

## 8 Live probes
- P-FL0: `/mcp status` (or `python -m core.mcp dump google`) shows `create_drive_file` and `create_drive_folder` active, with the hashes still matching after the strip change.
- P-FL1: save an attachment in a public room → file and `_index.md` lines on disk; Drive `General/<category>/F….` reaches `done` within 5 min.
- P-FL2: save in a Founder room → `search` from a public room returns nothing, and from another Founder-category room finds it. The Drive copy is under the Founder root.
- P-FL3: `send` back. A file over the guild limit gets the Drive link.
- P-FL4: `analysis_pdf library=F…` reads it.
- P-FL5: a Word template with a placeholder deliberately split (edit the middle characters), plus an xlsx → fill, open in Word and Excel with no repair prompt; then save via `save_category`.
- P-FL6: with Drive roots `none` → `not_configured`; set the ids → `done` within 5 min.
- P-FL7: read a URL, then ask to save → `tainted_run`; a new message "save it" with `recent` succeeds.

## 9 Enable (D8)
After Gate 1, build, Gate 2, P-FL0 and the owner giving the folder ids, the main thread runs:
1. `/setting library.drive_general <id>`
2. `/setting library.drive_founder <id>`
3. `/setting tools.library.enabled on`
4. Then P-FL1..7.

Local save works before the ids exist.

## 10 Owner questions (none block the build)
- OQ-1: erasure. Rows and `_index.md` keep Discord user ids, and v1 has no erase path (knowledge has `erase_user`). Accept for v1?
- OQ-2: deleting a file leaves its Drive copy (the owner removes it in Drive). Confirm.

## 11 Book
Chapters: `modules/tools-and-extensions.md` (21 switches, `file_library`, `library` source), `data.md` (0014, 26 tables, library backup note), `operations.md` (settings, enable steps, probes), `modules/prompts.md` (new fragment), `modules/core.md` (`core/library`, `drive_host`), `architecture.md` (folder map). Index Docs Map: the spec row.

## 12 Gate 1 amendments (binding, override earlier sections)
Gate 1 verdict CONDITIONAL_APPROVE: `docs/security/2026-12-03-gate1-task083.md`. Conditions G1T083-01..12 there are binding for the build and override §0-§11 where they differ.

Owner answers 2026-12-03:
- G1T083-01 (D2 reading): confirmed. Save is refused only when a tool in this run has already read content (`tctx.tool_tainted`); start-taint from the human's own attachments, link previews or context does not block save. Delete keeps the full `tctx.tainted` rule.
- G1T083-03: saving into `templates` (including `template_fill` with `save_category: templates`) needs an approver. Everyone in scope may list and fill templates.
- G1T083-12: fix in this task. Set `WORKSPACE_MCP_DISABLE_LOCAL_FILES = "true"`, strip `return_upload_url` from every Drive tool that exposes it, re-pin, and correct the §3.6 text.
- OQ-G1: per the gate, `categories`, `templates` and `template_fields` taint; `save`, `send`, `delete`, `recent`, `template_fill` stay untainted under G1T083-02.
- OQ-G2: hyperlink-only External relationships allowed when Type is exactly the hyperlink URI and scheme is http, https or mailto.
- OQ-G3: not in this build.
- OQ-1 (no per-user erase in v1) and OQ-2 (Drive copy kept on delete): accepted by default (owner did not object).

## 13 Build notes (TASK-083, deviations found while building)
- `svc.audit` verb for a save is `add`, not `save`: `audit_log.action` has a CHECK list without `save`. Refusals use `refuse`, deletes `delete`.
- Tool description is at most 300 chars (`test_tb_framework` limit), not 500.
- `template_fill` with `save_category` refuses (`tainted_run`, `not_human_request`, `not_approver`, `missing:title`, `category_not_found`) before anything is posted.
- `Gateway.drive_host(persona, tool, args, scope)` takes the row's scope and accepts the scope's root or any category folder of that scope created under that root (G1T083-06a).
- Child token regex is `\{\{\s{0,40}([^{}]{1,60}?)\s{0,40}\}\}` (bounded whitespace, no quadratic scan). A part with more than 200,000 text nodes is `template_too_large`.
- Fill-order of parts: the main part first, then the others by name (footer before header).
- `template_fill` with `save_category: templates` also runs S-T1 (the word) and S-T3 (field scan of the output, before posting): a fully filled document has no placeholders, so it is refused `template_no_fields` unless a value itself carries `{{field}}` text. Other categories store no `fields`.
