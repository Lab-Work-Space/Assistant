# File library — design (TASK-083)

Owner request 2026-12-03: personas should be able to save or download files into a folder that has an index, so a later request can find the file and read it or send it back straight away.

## Contents
- Facts · Intent · Goals / non-goals · Approaches · Decisions · Constraints · Left to the sa spec

## Facts (2026-12-03)
- `knowledge/` is an index-first markdown store (`core/knowledge/store.py`, `_index.md` per area, `public` / `members:<id>` visibility). It holds text only.
- `file_send` (TASK-080) posts text files the model writes; no binary store exists. Attachments are reachable only as `a1..a20` refs of the current message and the replied-to message; `analysis_image` `history` (commit `1584c74`) reads images of recent channel messages.
- Downloads go through `core/tools_builtin/net.py` (sandbox egress proxy, CDN host lists, URL must appear in human chat text: `tctx.urls`).
- Google MCP (Drive, Docs, Sheets, Calendar) is live behind the policy gateway; `create_drive_file` and `create_drive_folder` are scoped by `google_drive` folder ids (`mcp/google/policy.toml`).
- The Founder category holds private rooms (hidden from @everyone); other allowlisted rooms are visible to members.

## Intent
A shared, searchable place for files the team decides to keep (contracts, logos, screenshots, reports, downloads), so a persona can answer "send me the logo we saved last week" or "read the contract we stored" without the human uploading it again.

## Goals
- Organise files by job/category folders (D6) and fill owner-made document templates (D7).
- Save on request only: from attachments (message, replied-to, recent history), from a URL in the human's chat, or from a file the bot produced (`file_send`, `image_generate`).
- Every saved file gets an index row: id, filename, title, short description, tags, type, size, sha256, saved-by (human and persona), source room, scope, time, Drive copy status.
- Find by search over the index; read through the existing analysis tools (image, PDF, docs, data, audio, video) by library id; send the file back into the chat as an attachment.
- Keep a copy in Google Drive automatically.

## Non-goals
- Auto-saving every attachment (owner chose save-on-request).
- Versioning or editing stored files; full-text search of file contents (the index holds what the persona writes about the file).
- Making Drive the primary store, or sharing Drive files with people (folder sharing is the owner's job in Drive).

## Approaches
- **A (chosen by the owner).** New built-in tool `file_library` (save, search/list, info, send, delete) with a local `library/` folder, index in SQLite plus a generated `_index.md` per scope, and a server-side Drive copy through the Google MCP gateway after each save.
- B. A `files` area inside the knowledge store. Rejected: the store, its search, retention and erase paths assume markdown entries.
- C. Drive as the primary store with a local cache. Rejected: the owner wants local plus Drive; Drive is slower and depends on quota and auth.

## Decisions (owner, 2026-12-03)
- D1 Storage: local folder on the bot host **and** an automatic copy in Google Drive.
- D2 Save only when a human asks (a tainted run or text from files/web cannot trigger a save).
- D3 Visibility follows the room the file was saved from: files saved in a private room (hidden from @everyone, e.g. the Founder category) can be found, read and sent only in rooms of the same private scope; files from public rooms are visible in every allowlisted room. DMs are refused.
- D4 Drive: two owner-created folders, General and Founder; private-scope files go only to the Founder folder; the owner manages Drive sharing. Folder ids come from config, not from the model.
- D5 No size or total quota limit (owner choice). Main-thread call: still refuse a save when free disk space would drop under a safety floor, so the bot cannot fill the disk (not a quota).
- D6 Files are organised by job/category, never one flat folder: `library/<scope>/<category>/<file>`, one `_index.md` per category plus a top index listing categories. A save names its category (an existing one, or a new one the human asked for); Thai display names allowed, folder names are server-made slugs. Drive mirrors the same category subfolders under the General or Founder folder.
- D7 Document templates: a reserved category `templates` holds owner-made `.docx` and `.xlsx` files with `{{field}}` placeholders (main-thread call on format; the owner may change it before the spec). A persona lists templates, reads a template's field names, fills them from the conversation, and posts the filled document; the filled document can be saved into a job category on request. Only humans add or replace templates (save into `templates` needs a human request naming it). PDF output from a template is out of scope unless the sa finds a no-new-dependency path.
- D8 When the work passes all gates, the main thread enables `tools.library.enabled` (owner instruction 2026-12-03) after the owner gives the Drive folder ids; local save works without them (Drive copy reports `drive_not_configured`).

## Constraints
- Stored files are untrusted data: never executed, served only as attachments or fed to the analysis tools; filenames sanitised; paths never model-chosen; ids server-assigned.
- URL downloads keep the existing net rules (URL from human chat text, sandbox egress, redirect and host checks).
- Drive copy failure never fails the save; status recorded and retried or reported.
- New switch `tools.library.enabled`, seeded `off`; enable is the owner's `/setting`.
- No new dependency. A migration for the index table is expected.
- Files larger than the Discord upload limit cannot be sent back as attachments; the reply then offers the Drive copy instead.

## Left to the sa spec
- Scope key definition (per private category vs one private class), how rooms map to scopes, and the check at search, read and send time.
- Tool contract (actions, args, error tokens), how analysis tools take a `library` source, and how bot-produced files are referenced for saving.
- Index schema, `_index.md` format, id format, delete rules (who may delete), backup and retention, disk safety floor value.
- Drive upload path (whether the MCP `create_drive_file` accepts binary or a local file; fallback if it does not), retry, folder config names.
- Category rules (name length, allowed characters, max depth = 1, rename/move), template placeholder parsing across Word runs, field listing, missing-field behaviour, and xlsx cell placeholders.
- Tests and live probes.
