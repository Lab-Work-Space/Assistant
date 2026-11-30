---
title: "Phase 3C round C — audio, screen capture, data analysis (spec, TASK-065)"
date: 2026-11-30
status: "ready for Gate 1"
design: docs/specs/2026-11-30-phase3c-tools-design.md
---

# Phase 3C round C — audio, screen capture, data analysis (spec)

Plan ref: docs/specs/2026-11-30-phase3c-tools-design.md (§6a, owner decision 2026-11-30).
Target template: docs/specs/2026-11-30-phase3c-roundA-spec.md (same section order).
Status: ready for Gate 1. REQUIRES SECURITY GATE 1: this round touches decoders, an unsandboxed exec, approvals (a new kind plus a decide() gate), a migration and file posting. Company docs search is dropped from this round (owner OQ-2, §4 and §14).

## Contents
0 Code facts · 1 Layout · 2 Actors · 3 analysis_audio · 4 Dropped: company docs search · 5 screen_capture · 6 data_analyze · 7 Diagrams · 8 Contracts · 9 Security notes · 10 Probes · 11 Tests and invalidated assertions · 12 Open questions · 13 Book chapters · 14 Owner answers

## 0. Code facts that bind this round (cite by anchor)
- F-C1. **The name `knowledge_search` is already taken.** `core/agent_tools/knowledge.py` `make_tools` registers `ToolSpec("knowledge_search", "Case-insensitive substring search over index lines only."...)`, and `prompts/_system/hired-persona.md` mentions it. `core/agent_tools/registry.py` `register` raises `ValueError("duplicate_tool")`. `core/tools_builtin/ext.py` `_init` registers every built-in in one loop, and `init` catches the error and sets `ctx.tools_builtin = None`. **So a built-in named knowledge_search would switch off every built-in tool.** The name stays reserved; no tool in this round uses it. (Docs search was dropped, owner OQ-2, §4.)
- F-C2. `core/sandbox/macos.py` `MACH_DENY` contains `com.apple.windowserver*` and `com.apple.tccd*`, and `build_profile` refuses `iokit-open`. `screencapture` therefore cannot run under the sandbox (sips under the same profile gave a black image, imgconv docstring P-IM1). screen_capture must use `"sandbox": False`.
- F-C3. `approvals.kind` has a CHECK list. It was last defined in `0005_mcp.sql` as ('generic','artifact_enable','file_write_outside','destructive_cmd','config_change','mcp_irreversible'). `Router.route` sends every non-generic kind to HQ (`kind_dangerous`). The 0005 CHECK allows an `agent:` decider only for `kind='generic'`. `ApprovalService.request` raises `unsupported_kind` when no handler is registered. A new kind needs migration 0010.
- F-C4. The code has no owner identity. Approver = `APPROVER_ROLE_ID` (`core/discord/approver.py` `DiscordRoleApproverPolicy`), which may cover several people. `decide()` accepts any approver.
- F-C5. Purpose `stt` is already in the usage CHECK (0009). `guard._cost` prices it as `units × prices.UNIT["stt"][model]` and ignores tokens. `UNIT["stt"]` holds `gemini-3.8-flash: 100` (assumed). The voice path records `units=seconds` (`core/voice/session.py` `budget.record(... "stt", units=secs ...)`). `GoogleAdapter.transcribe_audio(model, audio, mime, prompt, timeout_s)` sends bytes inline and uses no Files API. `core/voice/stt.py` provides `PROMPT`, `to_wav` and `seconds_of`. Claude takes no audio, so there is no fallback.
- F-C6. `access.load` refuses an empty `depts`. `test_policy.py:40` indexes `REAL_ACCESS[n]` for every MODULES name, so every new tool needs a row.
- F-C7. The ffmpeg guard (`tests/acceptance_b2/test_b2_session_misc.py` `ALLOWED_FFMPEG`, regex `ffmpeg|libav|pydub|ffprobe`) scans .py, .md and .toml under core/ and tools/. Do not use ffprobe.
- F-C8. Python runs with `-I`, which implies `-P`: a child cannot import a sibling module by name. Reuse goes through `importlib.util.spec_from_file_location`. The docs child's `Zip`, `xml`, `read_file`, `Refuse`, `ln` and `SHEET` are reusable by the data child (§6.1).
- F-C9. The PDF child `work` joins pages with "\n", so page boundaries are lost. Fact only: the PDF child is not changed in this round.
- F-C10. `JobRunner.sweep_once` runs the sweeps one after another, every 24 h, starting at startup. A slow sweep delays the meetings purge that follows it. Fact only: no sweep is added in this round.
- F-C11. MCP reads are company-wide (`mcp/access.toml` header: "Reads are company-wide; scope only limits writes"), and only heads and Praw get MCP. The knowledge store has only public or members-only visibility. **No per-department read control exists anywhere today.**
- F-C12. `DiscordReplySink.send_file` sanitises the name and does not mask bytes. `sinks.for_channel(cid, persona)` raises `TargetError` for channels outside the allowlist. The wake pattern is `core/mcp/replay.py` `_wake`; `AgentRequest.start_tainted` exists (engine.py builds the ToolContext with `tainted=req.start_tainted ...`).

## 1. Layout
New files:
- core/tools_builtin/audioconv.py: sniff, argv, `convert`. **The only new file that mentions ffmpeg.**
- tools/analysis/audio/tool.py
- tools/screen/capture/tool.py (`run` and `on_decision`)
- tools/analysis/data/tool.py and child.py
- core/migration/versions/0010_screen_capture.sql

Edits:
- loader.MODULES
- settings `_TOOL_SEEDS`
- tools/access.toml
- core/config.py (`OWNER_DISCORD_USER_ID`)
- approvals/service.py `decide`
- tools_builtin/ext.py: handler registration (`on_decision`)
- doc_create tool.py: extract `render_post`
- the test allowlist
- docs/helper/setup.md

No change to the PDF child (its additive `split` flag was for the dropped docs search, §4).

## 2. Actors and boundaries
- Personas call the tools under access.toml. Praw gets every tool.
- The owner is the human whose Discord id equals `OWNER_DISCORD_USER_ID` (§5.1).
- Untrusted inputs:
  - audio bytes
  - CSV/TSV/xlsx bytes
  - transcripts and screen descriptions returned to the model
- Trusted inputs: the fixed `/usr/sbin/screencapture` binary; owner config files.
- New children, all running as the owner uid (R-0):
  - (o) audio ffmpeg child, no network
  - (p) data parse child (parse profile)
  - (r) the **unsandboxed** screencapture process
- Linux: audio and data refuse with `sandbox_unavailable`. Screen refuses with `screen_unsupported_os`.

## 3. analysis_audio (class read, `["*"]`, timeout_s 130, setting tools.audio.enabled)
### 3.1 Decision: always convert (deliberate)
- A pass-through cannot enforce a duration cap or count billed seconds without a decoder.
- Converting every input to 16 kHz mono s16 WAV gives:
  - `-t` as a hard cap
  - billed seconds = PCM bytes / 32000
  - stripped metadata
  - one mime Gemini accepts (the voice precedent)
- Cost: every call needs the pinned ffmpeg (`not_installed:ffmpeg`).
### 3.2 Limits, derived
- Inline cap: 20 MB request with base64 growth of 4/3 gives a raw limit of about 14 MiB (`vision.GEMINI_HEIC_MAX` precedent). At 32,000 B/s that is 458 s.
- CHUNK_S = 300 (9.6 MB raw).
- The loader's 130 s allows: fetch ≤ 15 s, convert ≤ 40 s, then chunks transcribed **in parallel** with a per-call timeout of min(75, deadline − now).
- MAX_SECONDS = 900, which gives 3 chunks (owner OQ-5, §14).
### 3.3 Constants and argv (PASTE VERBATIM, core/tools_builtin/audioconv.py)
```python
MAX_IN = 25 << 20
MAX_SECONDS, CHUNK_S, RATE, BPS = 900, 300, 16000, 32000
DEMUX = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/flac": "flac", "audio/mp4": "mov",
         "audio/aac": "aac", "audio/webm": "matroska"}
DEC = {"audio/ogg": "opus,vorbis,flac", "audio/mpeg": "mp3float,mp3",
       "audio/wav": "pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_u8,pcm_mulaw,pcm_alaw", "audio/flac": "flac",
       "audio/mp4": "aac,alac,mp3float", "audio/aac": "aac", "audio/webm": "opus,vorbis"}

def argv(exe, mime, src, out):
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
            "-f", DEMUX[mime], "-format_whitelist", DEMUX[mime], "-codec_whitelist", DEC[mime],
            "-i", src, "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_SECONDS), "-map_metadata", "-1",
            "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", "-bitexact", "-f", "wav", out]
```
Sniff by magic only. The declared content_type is ignored. Check in this order:
1. `OggS` → ogg
2. `RIFF`…`WAVE` (bytes 8..12) → wav
3. `fLaC` → flac
4. `\x1aE\xdf\xa3` → webm
5. bytes 4..8 `ftyp` with a major brand in {`M4A `,`M4B `,`mp42`,`mp41`,`isom`,`iso2`,`3gp4`,`3gp5`,`dash`} → mp4
6. `ID3` → mpeg
7. `\xff` with `(b1 & 0xF6) == 0xF0` → aac (ADTS)
8. `\xff` with `(b1 & 0xE0) == 0xE0` and `(b1 & 0x06) != 0` → mpeg
9. anything else → `audio_type`

Child call: `trun.child(be, rd, "tool.audio.ff", ff, argv[1:], env, read=(ff, rd.dl), timeout=40, cpu_s=35, rss_mb=768, cwd=rd.tmp, fsize_mb=30, nofile=64, rules="")`. The env is the imgconv `_env`. Stderr is dropped.
### 3.4 Flow
1. Validate the source: `pick_source`; attachment only. url or workspace → `invalid_source`.
2. Budget level must be ok or warn, else `budget_exhausted`.
3. Model: `parse_model(config.stt_model)`. Provider must be google and `providers["google"]` must have `transcribe_audio`, else `audio_unavailable`.
4. `gemini_paid_tier_confirmed` false → `paid_tier_not_confirmed` (12.12.23). Steps 2–4 all run before any fetch.
5. `svc.fetch(..., max_bytes=MAX_IN)`, then `read_body`, then sniff.
6. `audioconv.convert(body)`:
   - write `rd.dl/in` (O_EXCL, 0600)
   - run the child
   - rc != 0, timed out, memory, or a missing file → `audio_convert_failed`
   - read with `read_dl(rd, "out.wav", MAX_SECONDS*BPS + 4096)`
   - parse with stdlib `wave`: nchannels 1, sampwidth 2, framerate 16000, else `audio_convert_failed`
   - fewer than 16,000 bytes of PCM → `audio_empty`
7. Split the PCM every CHUNK_S×BPS bytes. Wrap each chunk with `stt.to_wav`.
8. Prompt = `stt.PROMPT` + "\nContext from the colleague (names, topic; may be empty): " + `mask_secrets(hint[:300])`.
9. Send all chunks with `asyncio.gather` to `transcribe_audio(..., mime="audio/wav")`.
10. For each chunk that returned, record `budget.record(agent, "google", model_id, Usage(), "stt", units=stt.seconds_of(chunk), ref=run_id)`. A ProviderError (no response) records nothing, as in vision.
11. Output: a failed chunk becomes `[minutes a–b: transcription failed]`. Any success gives ok=True. All failed gives `audio_failed`, or `audio_failed:rate_limited` when every error was rate_limited. Empty text gives `[no speech]`.
12. When seconds ≥ MAX_SECONDS − 0.1, append `[stopped at the 15-minute cap; the file may be longer]`.
13. Content = `wrap_untrusted(text[:30000], "audio_transcript")`. The run is tainted by default. A summary is the agent's job.

Description (≤300, no ffmpeg word): "Transcribe an audio attachment (a1..): voice messages, mp3, m4a, wav, ogg, flac, webm, aac. Thai and English. Up to 15 minutes; longer files stop at 15 minutes. Optional hint (names, topic). Returns untrusted transcript text; costs model budget."

Schema: `attachment` (pattern `^a([1-9]|1[0-9]|20)$`), `hint` (maxLength 300). `additionalProperties: false`.
Log `tools.audio`: src_mime, in_bytes, seconds, chunks, failed_chunks, ms, error. Never transcript text or filenames.

## 4. Dropped: company docs search (owner OQ-2, 2026-11-30)
The owner chose the bot's existing knowledge tools only. This round has no `docs_search` tool, no docs index, no `docs_search.toml`, no `tools.docs_search` setting, no access row, no migration for it and no tests for it.

Reason kept for future reference: the name `knowledge_search` is reserved (F-C1), so a future company-document search must use another name. MCP reads are company-wide with no per-department control (F-C11), so a future round needs a per-root department filter in the SQL before it can meet the department rule.

## 5. screen_capture (class write, `["HQ"]`, timeout_s 15, `"sandbox": False`, `needs_human_trigger: True`, setting tools.screen.enabled)
### 5.1 Owner identity (OQ-3)
- New config `OWNER_DISCORD_USER_ID: (int, _OPT)` in `.env.local` (owner answer OQ-3, §14). It is not a /setting key, so approvers cannot change it.
- Unset → `owner_not_configured`. The check fails closed.
### 5.2 Request (tool run)
1. `sys.platform != "darwin"` → `screen_unsupported_os`.
2. Owner check, else `owner_only`. All of these must hold:
   - `tctx.trigger == "human_message"`
   - `tctx.origin == "discord"`
   - `tctx.human_user_id == owner`
   - `tctx.human_actor.user_id == str(owner)`
3. A pending `screen_capture` approval already exists → `screen_pending`.
4. `reason` (≤200) fails the mcp `_request` rules (Cf or Cc present, or `mask_secrets` changes it) → `reason_unreviewable`.
5. `approvals.request(kind="screen_capture", title=f"{p.name}: screen capture"[:256], summary="Captures display <d> of the bot's Mac at the moment the OWNER approves, then posts it in <#origin>. Anything on screen is posted (no masking)." + describe line + reason, access=[], requested_by=p.id, origin, human_user_id, origin_channel_id, origin_thread_id, thread_record_id, payload={"screen": {"display": d, "describe": b, "question": masked q, "persona": p.id}})`.
   - ValueError rate_limited → `approval_rate_limited`. Any other failure → `approval_unavailable`.
6. `svc.audit(tctx, "screen_capture", "request", "approval", code)`.
7. Return "Approval requested: <code>. Nothing is captured until the owner approves."

Schema: `display` integer 1..4 (default 1), `describe` boolean, `question` ≤ 500, `reason` ≤ 200.
### 5.3 Decide gate (approvals/service.py decide)
- Add to the UPDATE: `AND (kind != 'screen_capture' OR ?2 = 'rejected' OR ?6 = 1)`, where `?6 = int(actor.ref == f"discord:{config.owner_discord_user_id}")`. Any approver may reject; only the owner may approve.
- When the UPDATE matches nothing, the row is screen_capture, pending and live → `deny("owner_only")`, returning `Decision("not_approver")`.
- Agents can never decide this kind (0005 CHECK, F-C3).
### 5.4 Handler `on_decision(svc, row)`
Registration: `ext._init` calls `ctx.approvals.register_handler("screen_capture", ...)` when the tool loaded.
1. Status not approved → log only.
2. CLAIM, PASTE VERBATIM:
   ```sql
   UPDATE approvals SET payload=json_set(payload,'$.screen.state','claimed') WHERE id=?1 AND kind='screen_capture' AND status='approved' AND json_extract(payload,'$.screen.state') IS NULL AND decided_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-2 minutes') AND created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 minutes') RETURNING *
   ```
   No row → state `stale`, and post "request expired, ask again".
   - **No recovery code is needed:** handlers run only from decide(), so an approval left unclaimed by a restart is never captured late.
3. Re-check, else state `refused:<x>`:
   - the setting is on
   - darwin
   - `decided_by == discord:<owner>`
   - the persona exists and is not disabled
4. Capture in `run.rundir()`:
   - `asyncio.create_subprocess_exec("/usr/sbin/screencapture", "-x", "-t", "png", "-D", str(d), out, env={"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8"}, stdin/stdout/stderr=DEVNULL, start_new_session=True)`
   - 15 s timeout, then kill the group.
   - rc != 0 or a missing file → `failed:permission_denied`.
   - Read with `read_dl(rd, "screen.png", 64 MiB)`; it must sniff as PNG.
   - Blank check: IHDR w,h with `len(png) * 50 < w * h` → `failed:blank` (threshold `assumed`, P-SC2).
5. Over 8 MiB → `imgconv.normalise` (sandboxed downscale).
6. Post: `ctx.sinks.for_channel(origin_thread_id or origin_channel_id, persona).send_file(f"screen-{code}.png", data, content=f"Screen capture approved by the owner ({code}).")`. TargetError → `failed:target`.
7. Set state `done`. Audit row: scope tool, ref screen_capture, action `call`, actor `discord:<owner>`.
8. When describe is set:
   - `vision.describe(app, SimpleNamespace(agent=persona, run_id=f"screen:{code}", tainted=False), img, question)` (purpose vision)
   - then wake the agent as `replay._wake` does, with `start_tainted=True` and the text wrapped as `wrap_untrusted(text, "screen_text")`.
9. The image lives only in the rundir, which is deleted. Log `tools.screen`: action, display, w, h, bytes, ms, state, code. Never pixels or descriptions.
### 5.5 TCC
- The owner grants Screen Recording to the launcher's responsible app (Terminal/iTerm for `scripts/dev-discord.sh`; the python binary under launchd), per P-SC1.
- Residual: that grant covers everything started from that app.

Description: "Owner only: request a screenshot of the bot's Mac screen. Files an HQ approval card; nothing is captured until the owner approves, then the image is posted here. Optional display (1 = main), describe (vision text, costs budget), reason."

## 6. data_analyze (class read, `["*"]`, timeout_s 120, setting tools.data.enabled)
### 6.1 Source
- One of `attachment`, or `workspace` + `path` (via `workspace_tree`, so DEV/IT/DAT only). url → `invalid_source`.
- Fetch cap 20 MiB.
- Parse and ops run in `tools/analysis/data/child.py` via `svc.parse(rd, HERE, "data", "", {root, rel, sheet, header_row, ops, max_rows_out, export}, read=(root, DOCS_DIR), timeout=50, cpu_s=45)`.
- The child loads `../docs/child.py` with `spec_from_file_location` (F-C8) and reuses `Zip`, `xml`, `read_file`, `Refuse`, `ln` and `SHEET`. Stdlib only. **No code execution.**
### 6.2 Reading
CSV and TSV decoding, in order:
1. UTF-8 BOM → utf-8-sig
2. FF FE / FE FF → utf-16 (Excel "Unicode Text" TSV)
3. strict utf-8
4. cp874
5. otherwise → `data_encoding`

CSV and TSV parsing:
- Delimiter: `csv.Sniffer` on the first 64 KiB over `",\t;|"`, else ",".
- `csv.field_size_limit(32768)`.

xlsx:
- The workbook-order sheet name shortcut inherited from the docs child.
- `sheet` names a sheet; otherwise the first. Missing → `data_sheet_not_found`.
- Cell types:
  - `t="s"`, `inlineStr`, `str`: text
  - `b`: TRUE/FALSE
  - `e`: text
  - numeric (none or `n`): `Decimal(format(float(v), ".15g"))`, which removes double-precision noise
- Date cells keep their Excel serial as the numeric value, so aggregates are unchanged. Typed dates are defined in §6.3a. To find each cell's number format, the child reads `xl/styles.xml` (`cellXfs` by the cell's `s` attribute, and `numFmts`).
- .xls → `unsupported_type:legacy_office`. .ods is not supported in this round.

Header:
- `header_row` 1..50 (default 1).
- Empty or duplicate names become `col<N>` or `<name>_2`.
- Name lookup: exact match after NFC+strip, else a unique casefold match, else `data_unknown_column`. The error content lists the column names, wrapped untrusted.

Caps:
- rows ≤ 200,000, cols ≤ 200, cells ≤ 2,000,000, cell ≤ 32,768 chars
- `data_too_large:rows|cols|cells`; `too_large` for bytes
- empty → `data_empty`
### 6.3 Number parsing (PASTE VERBATIM)
```python
THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
NUM = re.compile(r"[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")
def num(s):
    if isinstance(s, Decimal):
        return s
    t = s.strip().translate(THAI_DIGITS).replace(" ", "").replace(" ", "")
    neg = len(t) > 2 and t[0] == "(" and t[-1] == ")"
    if neg:
        t = t[1:-1]
    for cur in ("฿", "THB", "บาท"):
        t = t.removeprefix(cur).removesuffix(cur)
    if len(t) > 40 or not NUM.fullmatch(t):
        return None
    d = Decimal(t.replace(",", ""))
    return -d if neg else d
```
- Arithmetic runs in `decimal.localcontext(prec=50)` and is never float.
- sum, min and max are exact.
- mean and median are quantized to 0.0001, ROUND_HALF_UP.
- Display uses `format(d, "f")`.
- `%` cells stay text.
### 6.3a Dates (owner OQ-6)
A **date cell** is a cell that the rules below turn into a calendar date. Date cells are used only by date keys in group_by, the date_* filter compares and date-only sort (§6.4). Everywhere else a date cell is its original value.

(a) xlsx numeric cell whose number format is a date format:
- Format test: numFmtId 14–22 or 45–47 (built-in), or a custom format code with a `d` or `y` token outside quotes and brackets. An `m` token outside quotes and brackets also counts when the code has no `h` or `s` token, so a time-only code such as `h:mm` is not a date. Bracket content (for example `[$-D07041E]`, a locale tag) is ignored.
- Serial n (floor of the value; the time fraction is ignored):
  - workbook `date1904` is `"1"`: date = 1904-01-01 + n days.
  - otherwise (1900 system):
    - n = 60 (the fake 1900-02-29), n < 1, or a date after 9999-12-31 → no date.
    - 1 ≤ n ≤ 59 → 1899-12-31 + n days.
    - n ≥ 61 → 1899-12-30 + n days (the 1900 leap-year bug: one day removed).
- A numeric cell without a date format is not a date.

(b) Text (CSV, TSV, and xlsx text cells): trimmed; a time part (a space or `T` followed by a time) is ignored; Thai digits are accepted through the §6.3 translation. Accepted forms:
- `YYYY-MM-DD` (ISO, year first).
- `D/M/YYYY` and `DD-MM-YYYY`: day first, always (Thai convention). Day and month have one or two digits; the separator is `/` or `-`.
- `D <Thai month> YYYY` with a space between each part, where the month is one of the full names มกราคม, กุมภาพันธ์, มีนาคม, เมษายน, พฤษภาคม, มิถุนายน, กรกฎาคม, สิงหาคม, กันยายน, ตุลาคม, พฤศจิกายน, ธันวาคม, or one of the abbreviations ม.ค., ก.พ., มี.ค., เม.ย., พ.ค., มิ.ย., ก.ค., ส.ค., ก.ย., ต.ค., พ.ย., ธ.ค.

Year rule (text only): the year is four digits. A year ≥ 2400 is Buddhist Era: subtract 543. A year below 2400 is Gregorian. The result must be a valid calendar date, so 31/02/2026 is no date. Example: `03/04/2026` is 3 April 2026, not 4 March.

Output formats (for a date key with `date_part`):
- `day` → `YYYY-MM-DD`
- `week` → ISO week `YYYY-Www`, using the ISO week-year (2027-01-01 → `2026-W53`; 2025-12-29 → `2026-W01`)
- `month` → `YYYY-MM`
- `quarter` → `YYYY-Qn` (n 1–4)
- `year` → `YYYY`

A cell that is not a date in a date key gives the group `(no date)`. A row that has no date for any date key of the op goes to that group, and the footer counts such rows (§6.5).
### 6.4 Ops (≤ 20, applied in order; no oneOf). Op item schema (PASTE VERBATIM except the two marked additions):
```python
COL = {"type": "string", "minLength": 1, "maxLength": 200}
FN = {"type": "string", "enum": ["sum", "mean", "median", "min", "max", "count"]}
DP = {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]}   # added in round C (§6.3a)
OP = {"type": "object", "additionalProperties": False, "required": ["op"], "properties": {
    "op": {"type": "string", "enum": ["select", "filter", "group_by", "sort", "top_n", "pivot", "describe"]},
    "columns": {"type": "array", "minItems": 1, "maxItems": 50, "items": COL},
    "keys": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "object", "additionalProperties": False,
             "required": ["column"], "properties": {"column": COL, "date_part": DP}}},   # added in round C: group_by only
    "column": COL, "index": COL, "pivot_column": COL, "fn": FN,
    "cmp": {"type": "string", "enum": ["eq", "ne", "lt", "le", "gt", "ge", "contains", "starts_with", "empty", "not_empty", "in", "date_eq", "date_before", "date_after", "date_between"]},
    "value": {"type": ["string", "number"]},
    "values": {"type": "array", "maxItems": 100, "items": {"type": ["string", "number"]}},
    "aggs": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "object", "additionalProperties": False,
             "required": ["fn"], "properties": {"fn": FN, "column": COL}}},
    "by": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "object", "additionalProperties": False,
           "required": ["column"], "properties": {"column": COL, "desc": {"type": "boolean"}}}},
    "n": {"type": "integer", "minimum": 1, "maximum": 1000}}}
```
Semantics:
- **select**: `columns`.
- **filter**: `column`, `cmp`.
  - lt/le/gt/ge are always numeric: the value goes through `num(str(v))`; unparseable → `data_bad_op:<i>`.
  - eq/ne/in are numeric when the value is a JSON number, text otherwise.
  - contains and starts_with are text, compared after NFC and casefold.
  - empty and not_empty take no value.
  - A cell that is not numeric never matches a numeric compare.
  - **date_eq, date_before, date_after** take one `value`; **date_between** takes exactly two `values` (inclusive range). Values must be strict ISO `YYYY-MM-DD` strings (text forms and BE years are refused in values); otherwise `data_bad_op:<i>`. date_eq means the same day; date_before is strictly earlier (<); date_after is strictly later (>).
  - A cell that is not a date (§6.3a) never matches a date compare.
- **group_by**: `keys` ≤ 5 and `aggs`.
  - A key without `date_part` groups by the cell's text as read (for a numeric xlsx cell, its number as text). A key with `date_part` uses §6.3a and gives the output format listed there.
  - A key's output column keeps the source column name.
  - `count` without a column counts rows; with a column, non-empty cells.
  - Other aggregates skip non-numeric cells, and the footer counts them.
  - Output names: `<fn>_<column>`.
- **sort**: `by`. Numbers sort before text; the sort is stable. When every non-empty cell of a sort column is a date (§6.3a), that column sorts by date (earliest first, or desc).
- **top_n**: `n`.
- **pivot**: `index`, `pivot_column`, `column`, `fn`. More than 50 distinct pivot values → `data_pivot_too_wide`.
- **describe**: optional `columns`. Per column: count, empty, numeric_n, sum, mean, median, min, max (numeric), distinct, top 3 values (text).
- A missing required field → `data_bad_op:<i>` (i is 1-based).
### 6.5 Output
- TSV text: header, then up to `max_rows_out` rows (1..200, default 50).
- Footer: `rows: N (shown M); skipped non-numeric: k; sheet: X`. When the op list has a date key, the footer also has `no date: j` (rows in the `(no date)` group).
- ≤ 40,000 chars, wrapped `wrap_untrusted(..., "table_data")`.
- `export: "xlsx"` (optional `filename`):
  - Requires `svc.allowed(persona, "doc_create")` and tools.doc.enabled, else `export_unavailable`.
  - Result ≤ 5000 rows × 50 cols, else `data_too_large:export`.
  - The tool calls the loaded doc_create module (`env.svc.tools["doc_create"][1]`), function `render_post(env, "xlsx", doc, name)`. This is extracted unchanged from doc_create `run`: `_doc` cleaning (mask), child, `read_under`, `check_ooxml`, `send_file`.
  - Numbers go in as plain decimal strings, so the child's `NUM` writes numeric cells. **No second OOXML writer.**

Description: "Analyse a CSV, TSV or Excel file (attachment a1.. or workspace plus path) with a list of ops: select, filter (incl. date compares), group_by with sum/mean/median/min/max/count and optional date_part keys (day, week, month, quarter, year), sort, top_n, pivot, describe. Exact decimals; Thai text and Buddhist-year dates. Returns a text table; export=xlsx posts it. No charts."
Log `tools.data`: fmt, rows, cols, ops_n, out_rows, export, ms, error. Never cell values, column names or filenames.

## 7. Diagrams
```mermaid
sequenceDiagram
    participant O as "Owner (Discord)"
    participant AG as "Persona run"
    participant T as "screen_capture tool"
    participant AP as "ApprovalService"
    participant H as "on_decision handler"
    participant SC as "/usr/sbin/screencapture"
    O->>AG: "message: capture my screen"
    AG->>T: "{display, describe, reason}"
    T->>T: "darwin? owner id == human_user_id? none pending? reason reviewable?"
    T->>AP: "request kind=screen_capture (HQ, kind_dangerous)"
    AP-->>T: "APR-HQ-NNNN"
    T-->>AG: "approval requested"
    O->>AP: "Approve click"
    AP->>AP: "decide: actor.ref == discord:OWNER else not_approver"
    AP->>H: "row (approved)"
    H->>H: "CLAIM within 2 min of decision, 30 min of request; re-checks"
    H->>SC: "-x -t png -D d out (unsandboxed, env minimal, 15 s)"
    SC-->>H: "PNG or rc!=0"
    H->>H: "blank/denied check; normalise if > 8 MiB"
    H-->>O: "send_file to origin channel"
    H->>AG: "optional: wake with untrusted description (start_tainted)"
```
```mermaid
flowchart TD
    A1["attachment a1.."] --> A2["budget, STT_MODEL google, paid tier"]
    A2 -->|"refuse"| AX["budget_exhausted / audio_unavailable / paid_tier_not_confirmed"]
    A2 --> A3["fetch ≤ 25 MiB, sniff magic"]
    A3 --> A4["sandboxed convert: 16 kHz mono WAV, -t 900"]
    A4 --> A5["wave check, split 300 s chunks"]
    A5 --> A6["parallel transcribe_audio (inline)"]
    A6 --> A7["budget stt units=seconds per returned chunk"]
    A7 --> A8["wrap_untrusted audio_transcript"]
```

## 8. Contracts
### 8.1 Error tokens (all match `^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$`)
- audio: `audio_type`, `audio_empty`, `audio_convert_failed`, `audio_unavailable`, `audio_failed`, `audio_failed:rate_limited`, `paid_tier_not_confirmed`, `budget_exhausted`, `not_installed:ffmpeg`, `too_large`, `invalid_source`, `attachment_not_found`, `sandbox_unavailable`
- screen: `screen_unsupported_os`, `owner_not_configured`, `owner_only`, `not_approver`, `screen_pending`, `reason_unreviewable`, `approval_rate_limited`, `approval_unavailable`. Handler states live in `payload.screen.state`: done, stale, `refused:<x>`, failed:permission_denied|blank|target|capture.
- data: `data_encoding`, `data_empty`, `data_sheet_not_found`, `data_unknown_column`, `data_bad_op:<i>`, `data_too_large:rows|cols|cells|export`, `data_pivot_too_wide`, `export_unavailable`, `unsupported_type:legacy_office`, `parse_timeout`, `parse_failed`, plus the doc_create tokens on export
### 8.2 Settings
Append to `_TOOL_SEEDS`, all `"off"`: `tools.audio.enabled`, `tools.screen.enabled`, `tools.data.enabled` (15 → 18).
New env: `OWNER_DISCORD_USER_ID` (optional int, in `.env.local`).
### 8.3 tools/access.toml (PASTE VERBATIM)
```toml
# Phase 3C round C (TASK-065)
[tools.analysis_audio]
depts = ["*"]
[tools.screen_capture]
depts = ["HQ"]  # owner-only is enforced by Discord user id and the HQ card, whatever this row says
[tools.data_analyze]
depts = ["*"]
```
### 8.4 MODULES
- analysis_audio: tools/analysis/audio/tool.py
- screen_capture: tools/screen/capture/tool.py
- data_analyze: tools/analysis/data/tool.py

Add them in the same commit as the access rows.
### 8.5 Migration 0010_screen_capture.sql (PASTE VERBATIM)
```sql
-- migrate: foreign_keys=off
CREATE TABLE approvals_new (
  id                TEXT NOT NULL PRIMARY KEY DEFAULT (lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || substr(lower(hex(randomblob(2))), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) || substr(lower(hex(randomblob(2))), 2) || '-' || lower(hex(randomblob(6)))) CHECK (length(id) = 36),
  code              TEXT NOT NULL UNIQUE CHECK (code GLOB 'APR-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  level             TEXT NOT NULL CHECK (level IN ('dept','hq')),
  dept              TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  kind              TEXT NOT NULL CHECK (kind IN ('generic','artifact_enable','file_write_outside','destructive_cmd','config_change','mcp_irreversible','screen_capture')),
  title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 256),
  summary           TEXT NOT NULL CHECK (length(summary) <= 4000),
  access            TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(access) AND json_type(access) = 'array'),
  payload           TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload) AND json_type(payload) = 'object'),
  reason            TEXT CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 1000),
  value_thb         INTEGER CHECK (value_thb IS NULL OR value_thb BETWEEN 0 AND 1000000000),
  priority          TEXT CHECK (priority IS NULL OR priority IN ('low','normal','high','urgent')),
  due               TEXT CHECK (due IS NULL OR due = date(due)),
  assignee          TEXT CHECK (assignee IS NULL OR (length(assignee) BETWEEN 2 AND 32 AND assignee NOT GLOB '*[^a-z0-9_-]*')),
  other_depts       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(other_depts) AND json_type(other_depts) = 'array'),
  route_reason      TEXT NOT NULL CHECK (route_reason IN ('kind_dangerous','access_requested','value_over_threshold','cross_dept','no_dept','no_head','requester_is_head','ai_disabled','classifier_major','classifier_unavailable','dept_routine','head_escalated','head_no_decision','head_guard_failed','legacy')),
  requested_by      TEXT NOT NULL,
  origin            TEXT NOT NULL CHECK (origin IN ('discord','cli')),
  human_user_id     INTEGER,
  origin_channel_id INTEGER NOT NULL,
  origin_thread_id  INTEGER,
  channel_id        INTEGER,
  message_id        INTEGER,
  status            TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','expired','cancelled')),
  decided_by        TEXT CHECK ((decided_by GLOB 'discord:*' AND length(decided_by) BETWEEN 25 AND 28 AND substr(decided_by, 9) NOT GLOB '*[^0-9]*')
                                OR (decided_by GLOB 'cli:[a-z]*' AND length(decided_by) BETWEEN 5 AND 36 AND substr(decided_by, 5) NOT GLOB '*[^a-z0-9_-]*')
                                OR (decided_by GLOB 'agent:[a-z]*' AND length(decided_by) BETWEEN 8 AND 38 AND substr(decided_by, 7) NOT GLOB '*[^a-z0-9_-]*')),
  decision_reason   TEXT CHECK (decision_reason IS NULL OR length(decision_reason) <= 500),
  overridden_from   TEXT CHECK (overridden_from IS NULL OR overridden_from GLOB 'agent:*'),
  decided_at        TEXT CHECK (decided_at = strftime('%Y-%m-%dT%H:%M:%fZ', decided_at)),
  expires_at        TEXT NOT NULL CHECK (expires_at = strftime('%Y-%m-%dT%H:%M:%fZ', expires_at)),
  created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((status IN ('approved','rejected')) = (decided_by IS NOT NULL)),
  CHECK (decided_by IS NULL OR decided_by NOT GLOB 'agent:*' OR (level = 'dept' AND kind = 'generic' AND access = '[]'))
) STRICT;
INSERT INTO approvals_new (id, code, level, dept, kind, title, summary, access, payload, reason, value_thb, priority, due, assignee,
  other_depts, route_reason, requested_by, origin, human_user_id, origin_channel_id, origin_thread_id, channel_id, message_id, status,
  decided_by, decision_reason, overridden_from, decided_at, expires_at, created_at)
SELECT id, code, level, dept, kind, title, summary, access, payload, reason, value_thb, priority, due, assignee,
  other_depts, route_reason, requested_by, origin, human_user_id, origin_channel_id, origin_thread_id, channel_id, message_id, status,
  decided_by, decision_reason, overridden_from, decided_at, expires_at, created_at FROM approvals;
DROP TABLE approvals;
ALTER TABLE approvals_new RENAME TO approvals;
CREATE INDEX approvals_pending_idx ON approvals (expires_at) WHERE status = 'pending';
CREATE INDEX approvals_agent_decided_idx ON approvals (decided_by, decided_at) WHERE decided_by GLOB 'agent:*';
```
- Builder: diff this DDL against the live `sqlite_master` approvals SQL at head 0009. 0006 to 0009 did not touch approvals (grep).
- The lessons `REFERENCES approvals(id)` survives the rename (the 0005 precedent).
- No usage migration: audio uses `stt` and describe uses `vision`.
### 8.6 Enable order (after Gate 2)
1. data_analyze
2. analysis_audio (needs the ffmpeg install and the paid tier)
3. screen_capture (after `OWNER_DISCORD_USER_ID`, the TCC grant, and P-SC1/P-SC2)

## 9. Security notes (Gate 1)
Unsandboxed exec (R-C1):
- screencapture runs outside Seatbelt, because MACH_DENY blocks WindowServer and TCC.
- Mitigations:
  - fixed absolute path
  - fixed argv; the only model input is an integer 1..4 validated by the schema
  - env built from nothing
  - output only to a rundir
  - 15 s kill
  - darwin only
- It runs as the owner uid.

Screen secrets (R-C2):
- Pixels cannot be masked. **The owner approves the act of capturing, not the content.**
- Mitigations:
  - an owner-only request and an owner-only approve (decide gate)
  - the card states "anything on screen is posted"
  - capture happens after approval (no stored screenshot)
  - 2- and 30-minute claim windows
  - one pending request at a time
- describe also sends the image to the vision provider; the card states this.

TCC (R-C3): the Screen Recording grant to Terminal or iTerm covers every process that app starts. Recommend a dedicated launcher app or LaunchAgent later.

Decoders:
- Audio ffmpeg: format, codec and protocol whitelists, `-t`, no network, caps. The output is re-parsed by `wave` with fixed parameters (R-A3 analogue).
- Data child: stdlib only. Ops are a closed enum; there is no eval. Date parsing is pure string and integer arithmetic with fixed rules (§6.3a).

Exfil and egress:
- Audio goes only to paid-tier Gemini.
- Data export runs through doc_create's mask and post-checks.

Injection: transcripts, table cells and screen descriptions are all wrapped untrusted and taint the run. None of these tools is added to UNTAINTED.

Budget:
- Audio: purpose stt, units = seconds per returned chunk, with checks before any fetch.
- Residual R-C5: the stt unit price is `assumed` and ignores output tokens.
- describe uses the vision path.

Never logged: transcripts, paths, filenames, cell values, column names, pixels or descriptions.

R-0: every child runs as the owner uid (the uid split moved to the VPS phase).

## 10. Probes (all `assumed` until run)
- **P-AU1**, the pinned ffmpeg 9.1. Check:
  - demuxers ogg, mp3, wav, flac, mov, aac, matroska, and decoders opus, vorbis, mp3float, aac, alac, flac, pcm_*
  - `-format_whitelist mov` accepts .m4a
  - `-format_whitelist matroska` accepts .webm
  - an mp4 with video converts under `-vn` and the audio-only codec whitelist
  - a Discord voice message (ogg/opus) converts
  - `-t 900` caps the output
  - `-bitexact` gives a WAV that `wave` reads
- **P-AU2** (`live_net`): STT_MODEL transcribes a 300 s 9.6 MB WAV inline in under 60 s; 3 parallel calls succeed; Thai spot check.
- **P-SC1**: `screencapture -x` from the launcher chain (Terminal → dev-discord.sh → env -i python) with TCC granted: which app TCC names, and a full PNG; also the launchd case.
- **P-SC2**: TCC denied: rc, whether a file appears, the content (black or wallpaper only); calibrate the blank threshold; behaviour of `-D 2` with one display.
- **P-SC3**: the guild's bot upload limit (8 MiB post cap assumed).
- **P-DA1**: Thai fixtures: Excel "CSV UTF-8", "CSV" (cp874), "Unicode Text" (UTF-16 TSV), Google Sheets CSV and xlsx, LibreOffice xlsx.
- **P-DA2**: Thai Excel exports with date cells. Check:
  - a th-TH Excel xlsx with date cells in a Buddhist-calendar display format and in format 14: the stored serial, the numFmtId, and that §6.3a's format test picks them up (bracket locale tags such as `[$-D07041E]` ignored)
  - the 1900 serial of a known date (1900-03-01 is serial 61) and the 1904 flag on a Mac-created workbook
  - a CSV exported in Thai Excel with `dd/mm/yyyy` and with Thai month names reads as day-first dates

## 11. Tests and invalidated assertions
### 11.1 New tests
audio:
- sniff table (the ADTS-before-mp3 order)
- argv golden
- fake child: rc failure, missing file, a bad wav header
- chunk split 900 s → 3 chunks
- partial failure markers
- budget rows (stt, units)
- paid-tier, model and budget refusals happen before the fetch
- the cap note
- the tool file contains no "ffmpeg" (guard)

screen:
- non-darwin, owner unset, a non-owner human, an agent trigger, a CLI origin
- a pending duplicate
- reason refusals
- decide: a non-owner approve → not_approver while the card stays pending; a non-owner reject is allowed
- CLAIM windows; a stale row posts the expiry note
- fake subprocess: rc != 0 → permission_denied; blank threshold
- posting through a fake sink
- describe wakes the agent with start_tainted
- no file left after the call
- the approvals routing case `screen_capture` → `kind_dangerous`

data:
- each op, including pivot width
- typed compares (a JSON number vs a string)
- `num` cases: commas, ฿, บาท, Thai digits, parentheses, `1,23` refused
- xlsx double noise, 0.1+0.2 → 0.3
- median of an even count with HALF_UP
- the cp874 and UTF-16 TSV paths
- caps
- unknown-column hint wrapped
- export through a fake doc_create `render_post`; export_unavailable when doc_create is not allowed
- dates (§6.3a):
  - xlsx serial with a date numFmt (built-in 14 and a custom code with `d`/`y`) becomes a date; the same serial under a plain numeric format does not
  - the 1900 bug: serial 59 → 1900-02-28, serial 60 → no date, serial 61 → 1900-03-01; the 1904 flag
  - Buddhist year: `03/04/2569` → 2026-04-03; year 2400 or more minus 543; 2026 unchanged
  - Thai month names, full and abbreviated, with a Thai-digit day
  - day-first ambiguity: `03/04/2026` = 3 April 2026 (not 4 March); `31/02/2026` → no date
  - week numbering: 2027-01-01 → `2026-W53`; 2025-12-29 → `2026-W01`; quarter and month keys
  - an unparseable cell in a date key → group `(no date)` and the footer `no date: k`
  - date_eq, date_before, date_after and date_between (inclusive); a non-ISO value → data_bad_op
  - sort by date when every non-empty cell of the column is a date

migration: test_migration_0010 (kinds accepted, the lessons FK intact, data preserved).

### 11.2 Invalidated assertions (old → new)
- tests/tools_builtin/test_tb_framework.py:119: `len(_TOOL_SEEDS) == 15` → `len(_TOOL_SEEDS) == 18`.
- tests/tools_builtin/test_task063_stage6.py:515–526:
  - the name `test_clean_startup_15_tools_no_heavy_imports_no_output` → `test_clean_startup_18_tools_no_heavy_imports_no_output`
  - `"15 {} 15 {'off'}"` → `"18 {} 18 {'off'}"`
- tests/acceptance_b2/test_b2_session_misc.py:143: `ALLOWED_FFMPEG` += `"core/tools_builtin/audioconv.py"`. No other new file may mention ffmpeg.
- doc_create tests: they hold if the `render_post` extraction keeps `run`'s output byte-identical.

Still hold (they adjust themselves):
- core/migration/tests HEAD (computed from the file count)
- tests/tools_builtin/test_stage6_guards.py:22 (`len(loader.MODULES)`)
- tests/acceptance_tools/test_policy.py:40, as long as every new tool has a row

Existing decide() tests hold: the new clause is a no-op for other kinds.

## 12. Open questions
### 12.1 Owner (answered 2026-11-30, §14)
- OQ-1 (tool name): moot. No docs search this round, so no `docs_search` name is used.
- OQ-2 (corpus): answered, dropped from this round (§4).
- OQ-3 (owner identity): answered, `OWNER_DISCORD_USER_ID` in `.env.local`.
- OQ-4 (capture timing): answered, capture after approval; no DM preview.
- OQ-5 (audio cap): answered, 15 minutes.
- OQ-6 (date grouping): answered, needed now; §6.3a and §6.4.
- OQ-7 (screen_capture row): answered, `["HQ"]`.
### 12.2 Gate 1 (open)
- G-Q1: accept the unsandboxed screencapture exec (R-C1)?
- G-Q2: accept the TCC grant to the launcher app (R-C3)?
- G-Q3: the stt unit price for attachment audio (R-C5), versus a token-priced `audio` purpose (would need a migration).

## 13. Book chapters affected
- modules/tools-and-extensions.md (three tools, round C)
- modules/core.md (audioconv, the decide owner gate, `OWNER_DISCORD_USER_ID`)
- modules/knowledge.md (pitfall: the knowledge_search name is reserved)
- data.md (migration 0010, kind `screen_capture`)
- operations.md (three settings, env, TCC, enable order)
- architecture.md (Phase 3C round C status)

## 14. Owner answers (2026-11-30)
1. **OQ-2, company docs search: dropped from this round.** The owner uses the bot's existing knowledge tools only. §4 keeps the reason the name `knowledge_search` is reserved (F-C1). The 18-seed count, the enable order and the tests reflect this.
2. **OQ-3, owner identity:** `OWNER_DISCORD_USER_ID` in `.env.local` (as recommended).
3. **OQ-4, capture timing:** capture after approval (as recommended). The owner did not ask for a DM preview.
4. **OQ-5, audio cap:** 15 minutes (MAX_SECONDS = 900, as recommended).
5. **OQ-6, dates:** date grouping is needed in this round. §6.3a defines the date cell rules; group_by uses `keys` with `date_part`; filters add `date_eq`, `date_before`, `date_after` and `date_between`; sort orders dates by date. Tests and probe P-DA2 cover it.
6. **OQ-7, screen_capture row:** `["HQ"]` (as recommended). OQ-1 is moot.
7. **Round A note (not part of this spec):** the owner accepted HEIC raw to paid Gemini. Preview images stay off (`PREVIEW_IMAGES=False`) until P-IM4.

### 14.1 Drafting decisions to confirm at Gate 1
These follow from the answers above and are not in the owner's words:
- The title drops "company docs search" (the frontmatter title changed to match §4).
- The PDF child `split` flag, the docindex module and the docs tests are removed with docs search.
- §6.3a adds the 1904 date system (`date1904`) and treats a `m` token as a date only when there is no `h` or `s` token.
- §6.4 sort uses date order only when every non-empty cell of the column is a date.
- Dates are refused as filter values unless strict ISO.


## 15. Gate 1 conditions (binding)
Gate 1 (docs/security/2026-11-30-gate1-task065.md) approved round C with conditions G065-01 to G065-11; they override this spec where they differ, and builders read that report's findings and §7 corrections before coding. Decisions: G-Q1 (unsandboxed screencapture) accepted; G-Q2 (TCC grant to the launcher) accepted as an owner-signed residual; G-Q3 (stt units = seconds) accepted. Main-thread call for G065-03: the screen_capture describe step is Gemini-only (no Anthropic fallback). G065-01 consequence the owner must know: a capture request is refused when the run is tainted (other people's messages or untrusted tool output in context).
Registration is done in the main thread (stub tools, `loader.MODULES`, `_TOOL_SEEDS` (18), `tools/access.toml`); builders replace the stub bodies and SPECs.

Build notes (main thread, 2026-11-30): screen_capture also uses `screen_tainted`, `screen_bad_origin` and `failed:too_large` (G065-01/-03) and the handler state `refused:target`; data_analyze picks the CSV delimiter by linear field-count scoring over an 8 KiB sample (G065-05), and date filter values must be ISO with a year below 2400; a mov whose audio is only an external reference yields `audio_empty` (drefs stay disabled).
