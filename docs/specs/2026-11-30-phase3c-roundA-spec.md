---
title: "Phase 3C round A — image gaps, doc_create, web_search, calc (spec, TASK-063)"
date: 2026-11-30
status: "ready for Gate 1"
design: docs/specs/2026-11-30-phase3c-tools-design.md
---

# Phase 3C round A — image gaps, doc_create, web_search, calc (spec)

Plan ref: docs/specs/2026-11-30-phase3c-tools-design.md (approved 2026-11-30).
Status: REQUIRES SECURITY GATE 1. The spec touches decoders, egress, file posting, budget and a migration.

## Contents
- 0. Code facts that bind this round
- 1. Module and file layout
- 2. Actors and boundaries
- 3. Image normalise step (shared)
- 4. analysis_image changes
- 5. Link-preview image refs
- 6. OCR in analysis_pdf
- 7. analysis_docs embedded media
- 8. doc_create
- 9. web_search
- 10. calc
- 11. Diagram: recommendation is to defer to round B
- 12. Diagrams
- 13. Contracts
- 14. Security notes (Gate 1)
- 15. Probes
- 16. Tests and invalidated assertions
- 17. Open questions
- 18. Book chapters affected
- Sources
- Owner answers

## 0. Code facts that bind this round
- F-A1. `vision.describe` (core/tools_builtin/vision.py) runs `precheck` (budget, Gemini paid tier, provider), then `sniff` (png/jpeg/webp/heic only), then refuses on Anthropic when the image is heic or `len > ANTHROPIC_MAX` (5 MiB raw). It records purpose `vision` and sets taint. GIF, BMP and TIFF currently get `image_type`.
- F-A2. `svc.parse` runs `python -I -S -B` from base_python (stdlib only) with stdout `cap=1<<20`. Image bytes must not travel over stdout. A child writes them to `R/work`, which needs `rundir(work=True)`, and the host reads them with `read_under`. A child that needs site-packages must use `trun.child` with `.venv-tools/bin/python`, following music `_download`.
- F-A3. The loader limits `timeout_s` to 130 or less (`loader._check`). Every new SPEC key outside the allowed set gives `bad_keys`.
- F-A4. `usage_events.purpose` has a CHECK list (0008_builtin_tools.sql). A new purpose needs migration 0009. Without it, `budget.record` fails the CHECK and the cost lands only in `_unrecorded`.
- F-A5. `net.DISCORD_CDN` (= attachments.DISCORD_CDN) is the attachment allowlist. Do not widen it.
- F-A6. `previews(m, sleep)` (core/discord/attachments.py, 377018e) returns text rows. Callers: client.py `link_previews=await previews(message)`, threads.py (same), reply_gate.py `att, pv = refs(m), await previews(m)`. Tests in tests/test_attachment_refs.py:90–110 assert the tuple-of-str return.
- F-A7. Vendored pypdf `filters.py` sets `JBIG2DEC_BINARY = shutil.which("jbig2dec")`, and JBIG2Decode spawns that binary. CCITTFaxDecode returns TIFF-wrapped data. Non-JPEG `page.images` needs PIL, which is absent in the -S child.
- F-A8. `compression` (class read) posts files through `sink.send_file`. `DiscordSink.send_file` replaces anything outside `[A-Za-z0-9._-]` in the filename (`_FILE`) and sends with `suppress_embeds=True`. File bytes are never masked (R-C1).
- F-A9. The grep guard `test_repo_code_has_no_ffmpeg_subprocess_or_move` (tests/acceptance_b2/test_b2_session_misc.py, `ALLOWED_FFMPEG`) scans core/, scripts/ and tools/, including .md and .toml files. Any line mentioning ffmpeg fails unless the file is allowlisted or the line is a negation.
- F-A10. The `UNTAINTED` set is {respond, task_update} plus the prefixes approval_ and brainstorm_ (engine.py). New tools taint by default.
- F-A11. Pinned ffmpeg 9.1 (Martin Riedl static, constraints/tools.toml) has no HEIF demuxer (verified by the main thread). `pins.require("ffmpeg")` gives `not_installed:ffmpeg`.
- F-A12. Department codes are FIN HR MKT SAL OPS IT LEG PRC SUP DAT DSN PRD DEV HQ (core/approvals/depts.py). The live test marker is `@pytest.mark.live_net`.

## 1. Module and file layout (MOD-TOOLS / TASK-063)
New files:
- core/tools_builtin/imgconv.py: `normalise`, extended `sniff`, and the ffmpeg and sips argv. This is the only new file that mentions ffmpeg.
- tools/doc/create/tool.py, child.py (stdlib OOXML), pdf_child.py (fpdf2), fonts/Sarabun-Regular.ttf, fonts/Sarabun-Bold.ttf, fonts/OFL.txt
- tools/search/web/tool.py
- tools/calc/tool.py
- core/migration/versions/0009_search.sql

Edits:
- vision.py, loader.py (MODULES), core/settings/service.py (_TOOL_SEEDS), tools/access.toml
- pins.py (`_PKG` += fpdf2, uharfbuzz)
- constraints/tools.in and tools.lock
- core/budget/prices.py and guard.py
- core/provider/anthropic/adapter.py (`web_search`)
- attachments.py, client.py, threads.py, reply_gate.py, interfaces.py (`AgentRequest.preview_refs`, `ToolContext.previews`), engine.py (ToolContext build)
- tools/analysis/{image,PDF,docs}/tool.py and the PDF and docs child.py
- the test allowlist
- docs/helper/setup.md

## 2. Actors and boundaries
- Callers are personas, with access per §9.4. Praw has every tool.
- Untrusted inputs: image bytes from members, Discord previews and the web; PDF and Office bytes; search results (titles, snippets, URLs); doc_create text written by the model (it may carry injected text).
- Trusted fixed hosts:
  - Discord media proxy hosts (`assumed`, P-IM4)
  - api.anthropic.com, through the existing adapter in the bot process (no new egress host)
- New children, all running as the owner uid (R-0):
  - (j) image ffmpeg child, no network
  - (k) sips child, no network
  - (l) docs or PDF image-extract parse child (existing parse profile)
  - (m) OOXML render child (parse profile)
  - (n) PDF render child: venv python, no network
- Linux has no backend, so every tool refuses there (r2 §10).

## 3. Image normalise step (shared)

### 3.1 Placement
`vision.describe` calls `imgconv.normalise(image)` right after `precheck` and before the provider call. A `ToolErr` becomes `ToolResult(ok=False, error=token)`. Delete the Anthropic heic and size refusals in both the main and fallback branches; normalise guarantees both. Callers (analysis_image, PDF OCR, docs media, previews) get normalise without code changes. Comments in vision.py must not mention ffmpeg (F-A9).

### 3.2 Decision: normalise only when needed (deliberate choice)
- Pass-through, with no child and no pin, when all of these hold:
  - mime is png, jpeg or webp
  - `len <= MAX_OUT`
  - for PNG only, the IHDR width and height are 8000 or less (big-endian u32 at bytes 16..24)
- Reason: PNG/JPEG reading must not start depending on an installed ffmpeg (no regression).
- Residual: EXIF is still sent on pass-through (R-T6, already accepted). Converted images lose metadata (`-map_metadata -1`).

### 3.3 Constants (PASTE VERBATIM)
```python
TARGET_LONG, FALLBACK_LONG = 2048, 1568
MAX_IN = 20 << 20
MAX_OUT = 3_670_016  # 3.5 MiB raw: Anthropic's 5 MB cap is assumed to count base64 bytes (P-IM3); also inside Gemini's 20 MB inline cap
PASS = {"image/png", "image/jpeg", "image/webp"}
DEMUX = {"image/png": "png_pipe", "image/jpeg": "jpeg_pipe", "image/webp": "webp_pipe", "image/gif": "gif",
         "image/bmp": "bmp_pipe", "image/tiff": "tiff_pipe"}
DEC = {"image/png": "png", "image/jpeg": "mjpeg", "image/webp": "webp", "image/gif": "gif", "image/bmp": "bmp", "image/tiff": "tiff"}
SIPS = "/usr/bin/sips"
```

Sniff additions, in this order after the existing checks:
- `GIF87a` / `GIF89a` → image/gif
- `BM` → image/bmp
- `II*\0` / `MM\0*` → image/tiff
- ftyp brands at bytes 4..12 in {heic, heix, heim, heis, hevc, hevx, mif1, msf1} → image/heic
- `ftypavif` / `ftypavis` → image/avif

### 3.4 Flow
1. `sniff`. None → `image_type`.
2. Pass-through test (§3.2).
3. `len > MAX_IN` → `too_large`.
4. No backend → `sandbox_unavailable`.
5. `with run.rundir() as rd`: write `rd.dl/in` (O_CREAT|O_EXCL, 0600).
6. heic or avif → sips (§3.6). Everything else → ffmpeg (§3.5).
7. Read the output with `run.read_dl(rd, name, MAX_OUT + 1)`. Re-sniff it: it must equal the expected out mime and be MAX_OUT or less.
   - Attempt 1 too big → attempt 2 (JPEG at FALLBACK_LONG).
   - Attempt 2 still too big → `image_too_large`.
   - Any child failure (rc != 0, timed out, memory, missing or wrong magic) → `image_convert_failed`.

### 3.5 ffmpeg child (argv PASTE VERBATIM; L is TARGET_LONG on attempt 1 and FALLBACK_LONG on attempt 2)
```python
def argv(exe, mime, src, out, long_side, jpeg):
    enc = ["-c:v", "mjpeg", "-q:v", "3" if long_side == 2048 else "5", "-pix_fmt", "yuvj420p"] if jpeg else ["-c:v", "png"]
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
            "-f", DEMUX[mime], "-format_whitelist", DEMUX[mime], "-codec_whitelist", DEC[mime], "-max_pixels", "100000000",
            "-i", src, "-frames:v", "1", "-map_metadata", "-1",
            "-vf", f"scale=w='min({long_side},iw)':h='min({long_side},ih)':force_original_aspect_ratio=decrease",
            *enc, "-f", "image2", "-update", "1", out]
```
- Output format by attempt:
  - Attempt 1: JPEG when the source is JPEG; otherwise PNG, which keeps alpha and line art (out.png).
  - Attempt 2: always JPEG (out.jpg). Transparent areas take the stored colour (residual; text on transparent PNG may be lost only on this fallback).
- GIF and multi-page TIFF use the first frame only (`-frames:v 1`).
- `trun.child(be, rd, "tool.image.ff", ff, argv[1:], env, read=(ff, rd.dl), timeout=20, cpu_s=15, rss_mb=768, cwd=rd.tmp, fsize_mb=8, nofile=64, rules="")`. env = PATH, HOME, TMPDIR, LANG as in music `_env`. Stderr is dropped. Only rc and the output file are used.

### 3.6 HEIC path: decision `sips` on macOS for round A, gated on probe P-IM1
- Command: `trun.child(be, rd, "tool.image.sips", SIPS, ["-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z", "2048", IN, "--out", OUT_JPG], env, read=(SIPS, rd.dl), timeout=20, cpu_s=15, rss_mb=1024, cwd=rd.tmp, fsize_mb=8, nofile=64, rules="")`. An oversize result gets a second run with `-Z 1568` and formatOptions 60.
- Trade-offs:
  - sips adds no new supply chain, is patched by macOS updates and is system-linked (F-R7 compatible).
  - It is macOS-only. That costs nothing at runtime in round A because Linux has no backend.
  - Apple ImageIO has a zero-click CVE history; the sandbox with no network bounds it (R-A4).
  - HEVC decoding may want IOKit or VideoToolbox, and `build_profile` refuses `iokit-open`. P-IM1 is therefore gating.
- If P-IM1 needs iokit, a MACH_DENY service or any EXTRA rule: drop sips. Fallback is pinned `pillow-heif` + Pillow in .venv-tools (hash-locked, `--only-binary`), run as a venv-python child. It also works on Linux, but it adds libheif and libde265 (CVE history) to the SBOM. This is OQ-5.
- The VPS (Linux) HEIC path is decided in the Linux-backend spec. Candidates: pillow-heif, or a pinned Linux ffmpeg with HEIF item support.

### 3.7 Log
`write_log("tools", "tools.image_norm")`: path (pass|ff|sips), src_mime, out_mime, in_bytes, out_bytes, ms, error. Never filenames or URLs.

## 4. analysis_image changes
- Schema adds `preview` with pattern `^p[1-3]$`. The tool, not `pick_source`, requires exactly one of url, attachment or preview (`invalid_source`).
- CAP goes from 10 to 20 MiB. `timeout_s` goes from 75 to 100.
- accept = `image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff,image/heic,image/heif,image/avif`.
- Preview source, in order:
  1. precheck
  2. `ref = next(p for p in tctx.previews if p.id == v)`, else `preview_not_found`
  3. `net.fetch(ref.url, rd.root, max_bytes=CAP, max_redirects=0, accept=…, allow_hosts=net.PREVIEW_HOSTS)`
  4. `svc.read_body`, then describe
- Preview URLs never join `tctx.urls`.

## 5. Link-preview image refs
- `attachments.PREVIEW_HOSTS = ("media.discordapp.net", "images-ext-1.discordapp.net", "images-ext-2.discordapp.net")`. Status `assumed` until P-IM4. `net.py` re-exports it like DISCORD_CDN.
- `previews(m, sleep=asyncio.sleep, images: list | None = None) -> tuple[str, ...]`. The return type is unchanged, so F-A6 tests hold.
  - When `images` is a list, for each embed (same cap MAX_PREVIEWS=3, same `cur` message) take `e.image.proxy_url`, else `e.thumbnail.proxy_url`.
  - Keep it only if `https` and the host is in PREVIEW_HOSTS. Then append `AttachmentRef(f"p{n}", "", "", 0, url)` and add ` [image p{n}]` to that row.
  - An embed with only an image gives the row `[image p{n}]` (site name first if present).
  - Never use `e.image.url` or `e.thumbnail.url`. They are origin URLs: SSRF and IP leak.
- Callers (client.py, threads.py, reply_gate.py): build `img = []` and `pv = await previews(message, images=img)` as locals first, then pass `link_previews=pv, preview_refs=tuple(img)`.
- `AgentRequest.preview_refs: tuple = ()` and `ToolContext.previews: tuple = ()`. The engine passes `previews=req.preview_refs` in the ToolContext build. The run is already tainted by `link_previews`.

## 6. OCR in analysis_pdf
- Schema adds `ocr` (boolean, default false). `timeout_s` goes from 75 to 130.
- When `ocr` is false and no text was found, the existing "no text layer (scanned PDF?)" text stays, plus: "call again with ocr=true to read page images with the vision model (costs budget, up to 3 pages per call)". tests/tools_builtin/test_tool_pdf.py:106 still holds.
- When `ocr` is true:
  1. `vision.precheck` before the fetch.
  2. `rundir(work=True)`.
  3. Parse kind `pdf_images`, extra {root, rel, page_start, page_end, work}, timeout 30, cpu_s 25, fsize_mb 21. The child walks pages a..b, at most 50 pages scanned. It collects at most OCR_PAGES = 3 pages whose `extract_text().strip() == ""`, and for each takes the largest `/Subtype /Image` XObject. Search the page resources directly, then Form XObjects one level deep.
- Filter matrix (read `/Filter` before any decode; never call `get_data` on JBIG2):
  - DCTDecode (sole or last filter) → raw stream bytes → `p<N>.jpg`
  - CCITTFaxDecode → `get_data()` (TIFF-wrapped, F-A7) → `p<N>.tif`
  - FlateDecode or no filter, with ColorSpace DeviceGray/DeviceRGB/ICCBased N∈{1,3}, BitsPerComponent 8 (or 1 for gray or ImageMask) → check `W*H*n*bpc/8 <= 64 MiB` before `get_data()` → stdlib PNG writer (IHDR, filter byte 0 per row, zlib, IEND, crc32) → `p<N>.png`
  - JPXDecode → status `assumed` (P-IM2). If the probe fails it is unsupported.
  - JBIG2Decode, Indexed, CMYK/DeviceN, or anything else → unsupported
- Child stdout: `{"ok": true, "pages_total", "ocr": [{"page": N, "file": "p<N>.<ext>"} | {"page": N, "skip": "unsupported_image"|"no_image"|"too_large"}]}`. Each file must be 20 MiB or less.
- Host:
  - Each file name must match `^p[0-9]{1,6}\.(jpg|tif|png)$`. Read it with `read_under(rd.work, (name,), 20 MiB + 1)`.
  - Then `asyncio.gather` over at most 3 `vision.describe(app, tctx, b, "Transcribe all text on this scanned page exactly, keep line order.")` calls. Each describe re-checks the budget level through precheck.
  - Output lines: `page N (OCR):` + wrapped text, or `page N: skipped (<reason>)`. Pages beyond the cap get "call again with page_start=…".
  - Time budget: 30 s parse + 15 s normalise + 80 s describe with fallback stays under 130.
- Log `tools.ocr`: pages_scanned, pages_ocr, skipped_n, ms, error.

## 7. analysis_docs embedded media
- Schema adds `media` (string, pattern `^(list|m[1-9][0-9]{0,2})$`) and `question` (500 characters or fewer).
- Media members are names under `word/media/`, `ppt/media/`, `xl/media/` and ODF `Pictures/`, sorted by name, capped at 500. The list is truncated with a note.
- `list` (free): child kind `media_list` reads 16 bytes per member for the magic. Output rows: `m<i> <type|unknown> <claimed size> bytes <escaped name>`. Names are escaped per G062-03 and flagged `unsafe_name`. The result is wrapped `file_text`.
- `m<i>`: precheck first, then `rundir(work=True)`. Child kind `media_get` extracts member i with the existing `Zip.read(name, cap=20<<20)` guards (MAX_ENTRIES, ratio, total, symlink and duplicate refusal) into `R/work/media.bin` and returns `{"ok":true,"file":"media.bin","bytes":n}`. The host reads it, then describes it.
  - Out of range → `media_not_found`.
  - EMF/WMF/SVG → `image_type` (no decoder).
- Log `tools.docs_media`: action, count, bytes, error.

## 8. doc_create (class read, everyone, timeout_s 90, setting tools.doc.enabled)

### 8.1 Schema (`additionalProperties: false` everywhere, no oneOf)
- `format` (required): enum [docx, xlsx, pptx, pdf]
- `filename`: pattern `^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$`, default "document"
- `title`: string, 200 characters or fewer
- `blocks`: up to 400 items of {`type` (required) enum [heading, paragraph, bullets, numbered, table, page_break], `text` ≤5000, `level` int 1..3, `items` up to 100 strings of ≤1000, `rows` up to 500 rows of up to 20 strings of ≤1000, `header` bool}
- `slides`: up to 50 items of {`title` ≤200, `bullets` up to 12 strings of ≤300}
- `sheets`: up to 10 items of {`name` pattern `^[^\[\]:*?/\\]{1,31}$`, `rows` up to 5000 rows of up to 50 strings of ≤1000, `header` bool}
- Per-format content:
  - docx and pdf need blocks only
  - pptx needs slides only
  - xlsx needs sheets only
  - Anything else → `doc_content_mismatch`
- Sheet names that clash after casefold → `doc_bad_sheet_name`. Total characters over 300,000 → `doc_too_large`.

### 8.2 Host pre-pass on every string, in this order
1. Remove C0 except \n and \t, C1, U+FFFE/FFFF and lone surrogates (they are illegal in XML).
2. Remove Cf except U+200B/C/D. Thai users type ZWSP as a word break.
3. Apply `mask_secrets`. This is mandatory: file bytes are never masked afterwards (F-A8).

### 8.3 OOXML child (child.py, `svc.parse` kinds docx/xlsx/pptx, `rundir(work=True)`, timeout 40, cpu_s 30, fsize_mb 9)
- Determinism rules:
  - Fixed member order.
  - `ZipInfo(date_time=(1980,1,1,0,0,0))`, `create_system=3`, `external_attr=0o644<<16`, ZIP_DEFLATED.
  - No docProps parts.
  - Same input and same build give the same bytes.
- Forbidden content: relationships other than internal styles, numbering, sheets, slides, layout, master and theme (never `TargetMode="External"`); hyperlinks; fields; altChunk; images; macros (content types are only the .docx/.xlsx/.pptx main types); formulas (`<f>`); sharedStrings; definedNames; externalLinks.
- docx parts:
  - Parts list: `[Content_Types].xml`, `_rels/.rels`, `word/document.xml`, `word/styles.xml`, `word/numbering.xml`, `word/_rels/document.xml.rels`
  - Styles: Title, Heading1–3
  - Bullets: abstractNum 0. Numbered lists: abstractNum 1, with a new `w:num` and startOverride 1 per numbered block.
  - Tables: single borders; the header row is bold with `tblHeader`.
  - `\n` becomes `<w:br/>`; page_break becomes `<w:br w:type="page"/>`.
  - Fonts: `rFonts` ascii/hAnsi/cs/eastAsia = "Tahoma", `<w:lang w:val="en-US" w:bidi="th-TH"/>`
- xlsx parts:
  - Parts list: `[Content_Types].xml`, `_rels/.rels`, `xl/workbook.xml`, `xl/_rels/workbook.xml.rels`, `xl/styles.xml` (Tahoma regular and bold), `xl/worksheets/sheet<n>.xml`
  - A cell is a number only if it matches `^-?(0|[1-9][0-9]{0,14})(\.[0-9]{1,10})?$`. Leading zeros stay text (phone numbers).
  - Every other cell is `t="inlineStr"`, so "=…" is never a formula.
  - A header row is bold, with the top row frozen.
- pptx parts:
  - Parts list: `[Content_Types].xml`, `_rels/.rels`, `ppt/presentation.xml` + rels, `ppt/slideMasters/slideMaster1.xml` + rels, `ppt/slideLayouts/slideLayout1.xml` + rels, `ppt/theme/theme1.xml`, `ppt/slides/slide<n>.xml` + rels
  - Slide size 16:9 (12192000×6858000 EMU), one title shape and one body shape. Theme fonts are latin and cs "Tahoma".
  - No notes in round A; they need a notesMaster.

### 8.4 PDF child (pdf_child.py)
- Install pins: `pins.require("fpdf2")` and `pins.require("uharfbuzz")`. fpdf2 hard-depends on Pillow and fonttools; all four are exact pins with hashes in tools.in and tools.lock, `--only-binary`.
- Child call: `trun.child(be, rd, "tool.doc.pdf", venv_py, ["-I","-B",PDF_CHILD], env, read=runtime_reads(venv_py)+(PDF_CHILD, FONTS_DIR), timeout=60, cpu_s=60, rss_mb=1024, cwd=rd.tmp, fsize_mb=9, nofile=64, stdin=json)`. No network. The JSON carries only the cleaned document and the out path in R/work.
- fpdf2 setup: A4, `add_font("Sarabun","",Regular)` and "B" (Bold), `set_text_shaping(use_shaping_engine=True, script="thai", language="THA")`, fixed `set_creation_date(datetime(2000,1,1,tzinfo=UTC))`, fixed producer, and a document /ID derived from sha256 of the input (`assumed` API, P-DC2).
- Never call an fpdf2 image API, so Pillow decoders are unreachable.
- Thai line wrap is our own; shaping does not break lines. Rules:
  - Break opportunities are spaces, U+200B, and Thai grapheme-cluster boundaries. A cluster is a base character plus the following characters in {U+0E31, U+0E34–U+0E3A, U+0E47–U+0E4E}.
  - No break after U+0E40–U+0E44 (leading vowels).
  - No break before U+0E30, U+0E32, U+0E33, U+0E45, U+0E46.
  - Measure with `get_string_width` and place each line with `cell`.
  - Table cells are pre-broken with the same rule at an equal column width, then passed to `pdf.table()`.
  - `shortcut: cluster breaks, not dictionary word breaks; upgrade to chromium print or a Thai dictionary if owners complain.`
- Fonts: Sarabun Regular and Bold (Google Fonts, SIL OFL 1.1) are committed with OFL.txt. Their sha256 values are constants in tool.py and a test asserts them. They are trusted repo data.

### 8.5 Post
- Read `out.<ext>` with `read_under(rd.work, …, 8 MiB + 1)`. It must be 8 MiB or less (`doc_too_large`) and start with `PK\x03\x04` or `%PDF-`, else `doc_render_failed`.
- Then `sink.send_file(f"{filename}.{ext}", data)`.
- Result: `posted <name>, N bytes`, data {file, size, message_id}.
- Log `tools.doc`: format, blocks_n, bytes, ms, error.

## 9. web_search (class read, everyone, timeout_s 40, `sandbox: False`, setting tools.search.enabled)

### 9.1 Provider recommendation: the Anthropic web search server tool (`web_search_20250305`) on the existing key, model `claude-haiku-5-5` (P-WS1)
- Why:
  - It returns real URLs, titles and page_age.
  - It is the same vendor and data terms as chat.
  - It costs $10 per 1,000 searches plus tokens (search results count as input tokens).
- Rejected: Gemini grounding.
  - Its URIs are `vertexaisearch.cloud.google.com/grounding-api-redirect/…` redirect links (`assumed`), which are bad for provenance and titles.
  - Google's terms require showing Search Suggestions.
  - The 12.12.23 paid-tier rule keeps company queries off unconfirmed Gemini.
- Rejected: a separate API (Brave, Tavily and others), because it brings a new vendor, a new secret and a new egress host.
- Owner item: enable web search for the org in the Anthropic Console.

### 9.2 Schema
`query` (required) string 2..200; `max_results` int 1..8, default 5.

### 9.3 Flow
1. `q = " ".join(query.split())`. If `mask_secrets(q) != q` → `query_refused`. The query is an outbound, model-written string, so it is an exfil channel.
2. Caps, as module constants with process-local deques:
   - more than 5 per run_id (bounded dict, last 256 runs) → `search_limit:run`
   - more than 30 per agent per hour → `search_limit:hour`
   - more than 200 per day across the process → `search_limit:day`
3. Budget level ok or warn, else `budget_exhausted`. No anthropic adapter with `web_search` → `search_unavailable`.
4. Call `ad.web_search(model, query=q, max_results, timeout_s=30)` → `(results, usage, n_searches)`.
5. Always call `budget.record(agent, "anthropic", SEARCH_MODEL, usage, "search", units=n, ref=run_id)` when a response arrived.
6. Normalise each URL with `check_url`; drop failures. Add the URLs to `tctx.urls` only when `tctx.trigger == "human_message"` (F-R4, G061-04).
7. Return text `i. title\nurl\nsnippet`, wrapped `search_results`. The inner model's prose is never returned.

### 9.4 Adapter method (Anthropic)
- Call `messages.create(model, max_tokens=600, timeout, tools=[{"type":"web_search_20250305","name":"web_search","max_uses":1,"user_location":{"type":"approximate","country":"TH","timezone":"Asia/Bangkok"}}], messages=[{"role":"user","content":PROMPT+q}])`.
- Parse `web_search_tool_result` items (`url`, `title`[:200], `page_age`[:40]); `encrypted_content` is ignored.
- Snippet = the first `cited_text` (300 characters or fewer) from text-block citations of type `web_search_result_location` for that URL, else "".
- n = `usage.server_tool_use.web_search_requests`. When missing and a result block exists, n = 1, so cost is never under-counted.
- A `web_search_tool_result_error` code maps to a token:
  - too_many_requests → `search_failed:rate_limited`
  - invalid_input, query_too_long → `search_failed:query`
  - unavailable → `search_failed:unavailable`
- `ProviderError` → `search_failed`. Exception text is never copied.

### 9.5 Budget
- `prices.SEARCH_FEE = 10_000` micro-USD per search.
- In `guard._cost`, before the UNIT branch: `if purpose == "search": cost = token cost(model, usage) + units * prices.SEARCH_FEE`.
- Migration 0009_search.sql, PASTE VERBATIM: copy the `usage_events` rebuild block from 0008, lines `CREATE TABLE usage_events_new` through `CREATE INDEX usage_agent_day_idx`, with the purpose list `('chat','tier2','brainstorm','summary','image','tts','stt','note','artifact_build','code_task','vision','search')`. Header `-- migrate: foreign_keys=off`. No audit_log change.

### 9.6 Log
`tools.search`: query_len, results_n, searches, ms, error. Never the query or URLs.

## 10. calc (class read, everyone, timeout_s 5, `sandbox: False`, setting tools.calc.enabled)

### 10.1 Schema
- `op` (required): enum [eval, vat_add, vat_remove, wht, discount, compound]
- `expr`: string ≤500
- Decimal strings `amount`, `rate`, `vat_rate` (default "7"): pattern `^-?[0-9]{1,15}(\.[0-9]{1,6})?$`
- `wht_rate`: enum ["1","2","3","5"]
- `include_vat`: bool
- `discounts`: 1..5 strings (0 < p < 100)
- `years`: int 1..100
- `per_year`: enum [1, 2, 4, 12, 365]
- Wrong fields for the op → `calc_bad_args`.

### 10.2 eval grammar (own tokenizer and recursive descent; never eval or ast)
```text
expr  := term (("+"|"-") term)*
term  := unary (("*"|"/") unary)*
unary := ("+"|"-") unary | power
power := atom ("^" unary)?
atom  := NUMBER | "(" expr ")" | FUNC "(" expr ("," expr)* ")"
NUMBER := [0-9]{1,30}("." [0-9]{1,30})?
FUNC  := round(x[, n 0..10]) | abs | min | max | sum
```
- Limits: 200 tokens or fewer, nesting depth 32 or less. Otherwise `calc_too_long` or `calc_syntax`.
- The `^` exponent must be an integer with |e| ≤ 36500, else `calc_bad_power`. 0^negative → `calc_div_zero`.
- Context: `Context(prec=50, Emax=999, Emin=-999, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow])`. Overflow → `calc_overflow`.
- Output: the exact value (normalised) and `rounded` = `quantize(Decimal("0.01"), ROUND_HALF_UP)`.

### 10.3 Thai helpers (q = round to satang, HALF_UP; derived parts are found by subtraction so totals tie)
- vat_add: vat = q(amount × vat_rate/100); gross = amount + vat
- vat_remove: vat = q(amount × vat_rate/(100 + vat_rate)); net = amount − vat
- wht: wht = q(amount × wht_rate/100). Without include_vat: payable = amount − wht. With include_vat: also vat and gross; payable = amount + vat − wht.
- discount: final = q(amount × Π(1 − p/100)); discount_total = amount − final
- compound: fv = q(P × (1 + rate/100/per_year)^(per_year × years)); interest = fv − P
- The output is labelled lines only and never echoes `expr`.
- Log `tools.calc`: op, error. Never the expression.

## 11. Diagram: recommendation is to defer to round B
- Round A has no viable option without Node:
  - Rust and Python Mermaid ports (mmdr, merman, merm) are young reimplementations with unpinned supply chains.
  - JS-in-Python options (mmdc, mermaidx) embed a JS engine, which is a large new surface.
  - Thai label shaping in the raster step is unproven in all of them.
- Round B plan: render the official mermaid.js (vendored, sha256-pinned) in the pinned chromium child (`page.setContent`, screenshot of the SVG). It reuses the browser profile and shapes and wraps Thai through ICU.
- Consequence: browser_chrome stays off until the uid split, so `diagram`, and data_analyze charts in round C, depend on round B. Design §3 row C ("A (chart renderer)") needs an amendment (OQ-3).
- If the owner insists on round A: own SVG for a flowchart subset plus a pinned static resvg (Thai shaping via rustybuzz). Gated on a Thai shaping probe.

## 12. Diagrams

### 12.1 Image normalise flow
```mermaid
flowchart TD
    A["image bytes from caller"] --> B{"sniff"}
    B -->|"none"| X1["image_type"]
    B -->|"png/jpeg/webp and <= 3.5 MiB<br/>and PNG dims <= 8000"| P["pass-through"]
    B -->|"heic/avif"| S["sips child<br/>no network"]
    B -->|"gif/bmp/tiff or oversize"| F["ffmpeg child<br/>whitelists, max_pixels, 1 frame"]
    S --> R{"re-sniff and size"}
    F --> R
    R -->|"ok"| P
    R -->|"too big on attempt 1"| F2["attempt 2: JPEG 1568"]
    F2 --> R2{"re-sniff and size"}
    R2 -->|"ok"| P
    R2 -->|"fail"| X2["image_too_large or image_convert_failed"]
    P --> V["provider describe_image<br/>record purpose vision, taint"]
```

### 12.2 OCR sequence
```mermaid
sequenceDiagram
    participant AG as Agent
    participant T as analysis_pdf
    participant C as Parse child
    participant N as imgconv
    participant VP as Vision provider
    AG->>T: "url or attachment, ocr=true, page_start"
    T->>T: "vision.precheck (budget, provider)"
    T->>C: "kind pdf_images {root, rel, pages, work}"
    C-->>T: "{ocr: [page, file or skip]} files in R/work"
    loop "up to 3 pages, gathered"
        T->>N: "normalise(page image)"
        N-->>T: "jpeg or png within caps"
        T->>VP: "describe_image(transcribe prompt)"
        VP-->>T: "text, usage"
        T->>T: "budget.record vision, taint"
    end
    T-->>AG: "wrapped page texts plus next page_start"
```

### 12.3 web_search sequence
```mermaid
sequenceDiagram
    participant AG as Agent
    participant W as web_search
    participant AN as Anthropic API
    participant BG as Budget
    AG->>W: "query, max_results"
    W->>W: "mask check, rate caps, budget level"
    W->>AN: "messages.create with web_search_20250305, max_uses 1"
    AN-->>W: "web_search_tool_result, citations, usage"
    W->>BG: "record purpose search, units = searches"
    W->>W: "check_url each URL; add to tctx.urls if human_message"
    W-->>AG: "untrusted search_results: title, url, snippet"
```

## 13. Contracts

### 13.1 Error tokens (all match `^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$`)
- image: `image_type`, `image_too_large`, `image_convert_failed`, `preview_not_found`, `not_installed:ffmpeg`, `too_large`, `sandbox_unavailable`
- docs: `media_not_found`
- doc_create: `doc_content_mismatch`, `doc_bad_sheet_name`, `doc_too_large`, `doc_render_failed`, `not_installed:fpdf2`, `not_installed:uharfbuzz`
- search: `query_refused`, `search_limit:run|hour|day`, `search_unavailable`, `search_failed`, `search_failed:rate_limited|query|unavailable`, `budget_exhausted`
- calc: `calc_syntax`, `calc_too_long`, `calc_bad_args`, `calc_bad_power`, `calc_div_zero`, `calc_overflow`

### 13.2 Settings
Append `tools.doc.enabled`, `tools.search.enabled` and `tools.calc.enabled` to `_TOOL_SEEDS`, all `"off"`. The image gaps ride the existing image, pdf and docs switches.

### 13.3 tools/access.toml additions (PASTE VERBATIM)
```toml
[tools.doc_create]
depts = ["*"]
[tools.web_search]
depts = ["*"]
[tools.calc]
depts = ["*"]
```

### 13.4 MODULES additions
- `doc_create: tools/doc/create/tool.py`
- `web_search: tools/search/web/tool.py`
- `calc: tools/calc/tool.py`

Add them in the same commit as the access rows (test_policy REAL_ACCESS). No module-level import of fpdf2 or uharfbuzz (F-R2).

### 13.5 Migration
0009 as in §9.5. No new tables. Audit rows: none (all tools are class read).

### 13.6 Enable order (after Gate 2)
1. calc
2. image gaps and doc_create OOXML
3. doc_create pdf, after `tools-install.sh` installs the fpdf2 set
4. web_search, after the owner enables search in the Console and answers OQ-1

## 14. Security notes (Gate 1)
- SSRF: previews fetch only the exact Discord proxy hosts with `max_redirects=0`; origin embed URLs are never fetched. Search URLs only join provenance on human_message. The fetch still goes through the public proxy (no IP literals, no private hosts, CONNECT only).
- Exfil:
  - Search queries are masked or refused, at most 200 characters, capped per run, hour and day.
  - Residual R-A1: the model can encode data in a query that Anthropic sees (same vendor). Accept.
- Injection: search titles and snippets, OCR text, docs media and preview images are untrusted. They are wrapped and taint the run.
- doc_create:
  - Text is masked before rendering.
  - No external relationships, macros, formulas, hyperlinks or images; only fixed part lists.
  - Filenames are pattern-limited and re-sanitised by the sink.
  - Residual R-A2: secrets that match no pattern can reach a posted file. Same class as R-C1.
- Decoder surface:
  - ffmpeg image decoders run with format, codec and protocol whitelists, `-max_pixels`, one frame, no network, CPU/RSS/fsize caps, and re-sniffed, size-capped output.
  - R-A3: an exploited decoder can only shape the image sent to the vision provider and the exit code (R-M2 analogue). Accept.
  - R-A4: sips/ImageIO has a zero-click history; sandboxed, no network, patched by OS updates. Accept, subject to P-IM1.
- pypdf: JBIG2 is never decoded (no subprocess). The Flate size is checked before decoding. Images go to R/work only.
- Supply chain:
  - fpdf2, fonttools, Pillow and uharfbuzz are exact pins with hashes, bump policy as in r2 §3.5, OSV check at each bump.
  - Fonts are committed with sha256 tests.
  - Pillow is reachable only through the fpdf2 image API, which is never called.
- Budget:
  - OCR is explicit opt-in, at most 3 pages per call, with a level check per page.
  - Search records tokens plus the fee in one `search` row.
  - Previews and docs media use the existing `vision` path.
- calc: no code execution; the exponent and Emax are bounded.
- R-0: every new child runs as the owner uid; the uid split (round B) narrows it.
- Never logged: queries, expressions, document text, member or file names, URLs or paths, OCR text.

## 15. Probes (all `assumed` until run)
- P-IM1 (gating HEIC): sips under the generated profile decodes an iPhone HEIC (grid) and an AVIF with no iokit, no MACH_DENY and no EXTRA rule. Also confirm whether `-Z` upsizes small images.
- P-IM2: ffmpeg 9.1 `-demuxers`/`-decoders` list png_pipe, jpeg_pipe, webp_pipe, gif, bmp_pipe and tiff_pipe. Check that `-max_pixels` and `-codec_whitelist` act as input options; animated WebP and GIF give the first frame; pypdf CCITT G4 TIFF decodes; JPX (`jpeg2000`) decodes. Record the denial log.
- P-IM3 (`live_net`): Anthropic accepts a 3.6 MiB raw JPEG and refuses a 4.2 MiB one (base64 vs raw cap). If the cap is raw, MAX_OUT may rise to 5 MiB. Note that today's `ANTHROPIC_MAX` = 5 MiB raw may already fail for images between 3.75 and 5 MiB.
- P-IM4: log only the host of `proxy_url` for previews of YouTube, X, a news site, a direct image link, a GIF provider and a Discord message link. Fix PREVIEW_HOSTS from the result.
- P-WS1 (`live_net`): `web_search_20250305` on claude-haiku-5-5. Check the field names, `server_tool_use.web_search_requests`, the error shape when the org has not enabled search, and whether citations are present at max_tokens 600.
- P-DC1 (manual): docx, xlsx and pptx open without repair in Word, Excel, PowerPoint, LibreOffice and a Google Drive import, with Thai text shown.
- P-DC2: fpdf2 with Sarabun places Thai tone and vowel marks correctly; `get_string_width` is shaping-aware; two runs give the same bytes (/ID, dates).

## 16. Tests and invalidated assertions

### 16.1 New tests
- imgconv: sniff table; pass-through needs no backend; argv golden (PASTE text); fake child for the attempt-2 path and wrong-magic output; MAX_IN.
- previews: image refs, host refusal, origin URL ignored, `images=None` unchanged.
- analysis_image preview path.
- PDF child filter matrix with fixtures (DCT, CCITT, Flate gray/RGB/1-bit, JBIG2 skipped without a subprocess); PNG writer round-trip via zlib; OCR cap and gather; `ocr=false` hint.
- docs media list and get, including bombs reused from the existing fixtures.
- doc_create:
  - parts list exact; no "External", `<f>` or `vbaProject`
  - deterministic bytes; inlineStr for "=1+1" and leading zero
  - mask applied; content mismatch
  - 8 MiB cap; fonts sha256
- web_search: fake adapter; mask refusal; caps; budget row purpose `search` with units; URLs added only on human_message; error mapping.
- guard `_cost` search branch.
- test_migration_0009, mirroring 0008.
- calc: grammar fuzz (no eval or ast import, grep); HALF_UP cases (0.005 → 0.01); VAT 107 → 100.00 + 7.00; wht; discounts; compound; overflow; bad power.
- live_net: P-IM3, P-WS1.

### 16.2 Invalidated assertions (old → new)
- tests/tools_builtin/test_tb_vision.py:77: `b"GIF89a"` → image_type becomes a non-image fixture (`b"\0\0\0\0"`); the GIF case moves to imgconv tests.
- tests/tools_builtin/test_tb_vision.py:118: heic → image_type becomes "heic goes to the sips path" (fake).
- tests/tools_builtin/test_tb_vision.py:119: `PNG + ANTHROPIC_MAX` → image_type becomes "converted" (fake); `vision.ANTHROPIC_MAX` is replaced by `imgconv.MAX_OUT`.
- tests/acceptance_tools/test_policy.py:255: GIF → image_type becomes non-image bytes.
- tests/tools_builtin/test_tool_image.py:89–92: same change.
- tests/tools_builtin/test_tb_framework.py:119: `len(_TOOL_SEEDS) == 12` → `== 15`.
- The loader-registers-all-tools test and REAL_ACCESS gain three names.
- tests/acceptance_b2/test_b2_session_misc.py:143: `ALLOWED_FFMPEG` += `"core/tools_builtin/imgconv.py"`. No other new file may mention ffmpeg.
- test_attachment_refs.py:90–110 holds unchanged (signature kept).

Quality bar: no new warnings and no startup log lines when tools are off or not installed; no fpdf2 or uharfbuzz import in the bot or test process.

## 17. Open questions

### 17.1 Owner
- OQ-1: web_search provider [recommend Anthropic web search, $10 per 1,000 + tokens]. Caps 5 per run, 30 per agent per hour, 200 per day. Enable search in the Anthropic Console.
- OQ-2: departments for doc_create, web_search and calc [recommend "*" for all three].
- OQ-3: defer `diagram` to round B (chromium + mermaid.js) and amend design §3 so round C charts depend on B [recommend yes].
- OQ-4: PDF in round A via fpdf2 + uharfbuzz + Sarabun with cluster line breaks [recommend], vs waiting for chromium print in round B (dictionary word breaks).
- OQ-8: WHT rates beyond 1/2/3/5 (for example 1.5, 10, 15)?

### 17.2 Main thread or Gate 1
- OQ-5: HEIC fallback if P-IM1 fails: pillow-heif pinned [recommend] vs dropping HEIC on macOS.
- OQ-6: add calc to UNTAINTED (its output is a pure function of the model's arguments) [recommend Gate 1 decides; default taint].
- OQ-7: OCR by page-image extraction (specified) vs sending a pypdf-written sub-PDF of the textless pages to the provider as a document. The second option is less code and covers JBIG2 and JPX, but needs a new adapter method on both providers. [Specified: extraction, per design §4.]

## 18. Book chapters affected
- modules/tools-and-extensions.md, modules/core.md (normalise, previews refs, ToolContext.previews, the budget search branch), data.md (migration 0009, purpose search), operations.md (three settings, fpdf2 pins, fonts, enable order, Console item), architecture.md (Phase 3C status).

MISSING CONTEXT: there is no project CLAUDE.md and no team project rules (rules/employee/sa.md). Discord docs do not state the proxy hosts (P-IM4). Anthropic web-search field names come from memory (P-WS1).

Learnings carried from the brief:
- fact project: every new budget purpose needs a migration (usage_events purpose CHECK) | proposed rule: a spec that adds a `budget.record` purpose includes the migration in the same task.
- fact project: vendored pypdf would spawn `jbig2dec` if it is on PATH | proposed rule: PDF children check `/Filter` before calling `get_data`, and never decode JBIG2.
- fact project: the ffmpeg grep guard scans .md and .toml files under tools/ and core/ | proposed rule: none.

Not verified: the Discord proxy hosts, the Anthropic web-search field names and Haiku support, sips behaviour in the sandbox, and fpdf2 determinism. All are marked `assumed`, each with a probe. diagram is deferred, pending the owner's answer to OQ-3.

## Sources
- [Anthropic web search API announcement](https://claude.com/resources/articles/web-search-api)
- [Anthropic pricing](https://docs.claude.com/en/docs/about-claude/pricing)
- [fpdf2 text shaping](https://py-pdf.github.io/fpdf2/TextShaping.html)
- [fpdf2 on PyPI](https://pypi.org/pypi/fpdf2/json)
- [Discord link previews](https://docs.discord.com/developers/link-previews/overview)
- [mermaid-rs-renderer](https://github.com/1jehuang/mermaid-rs-renderer)
- [merman](https://docs.rs/crate/merman/latest)
- [mmdc (PyPI)](https://pypi.org/project/mmdc/0.6.0/)

## Owner answers
Answered 2026-11-30.

- **OQ-1 web_search provider: Google Search (Gemini grounding), not the Anthropic tool.** §9 is amended by §19 below; §9.1 and §9.4 no longer apply, and §9.2, §9.3 steps 1–3 and 5–7, §9.5 and §9.6 still apply with the changes in §19.
- **OQ-2 access:** `doc_create`, `web_search` and `calc` are open to every department (`depts = ["*"]`, §13.3 unchanged).
- **OQ-3 diagram:** deferred to round B (chromium + vendored mermaid.js). The design doc §3 row C is amended: charts depend on round B.
- **OQ-4 PDF:** round A with fpdf2 + uharfbuzz + Sarabun and cluster line breaks (§8.4 unchanged).
- **OQ-8 WHT rates:** not answered; keep 1/2/3/5 for round A.

## 19. web_search on Google Search grounding (amends §9)
19.1 Call. New Google adapter method `web_search(model, query, timeout_s) -> (results, usage, n_queries)`:
- `client.aio.models.generate_content(model, contents=PROMPT + q, config=GenerateContentConfig(tools=[Tool(google_search=GoogleSearch())], max_output_tokens=600, http_options timeout))`.
- Model: `parse_model(config.default_cheap_model)` when its provider is google (today Gemini flash). Refuse with `search_unavailable` when `config.gemini_paid_tier_confirmed` is false (the 12.12.23 rule: the free tier trains on inputs, and queries are company data).
- Parse `candidates[0].grounding_metadata`: `grounding_chunks[i].web.uri` and `.title`; `web_search_queries` length = n_queries (at least 1 when any chunk exists, so cost is never under-counted); snippet = the text of the first `grounding_supports` segment whose `grounding_chunk_indices` include i (300 characters or fewer), else "". The model's own answer text is never returned.
- Errors: `ProviderError` rate_limited → `search_failed:rate_limited`; other codes → `search_failed`; no chunks → empty result list (not an error).

19.2 Redirect URLs. Chunk URIs are Google redirect links (`vertexaisearch.cloud.google.com/grounding-api-redirect/…`, status `assumed`, probe P-WS2). For each result (max_results 8 or fewer):
- Resolve with one `net.fetch(uri, …, max_redirects=0, extra={"any_status", "headers"}, max_bytes=0)` through the public proxy; take the `Location` header of a 30x answer; `check_url` it. Failure → drop the result. Resolution runs with `asyncio.gather`, total timeout 15 s.
- Only resolved, checked origin URLs are shown and join `tctx.urls` (human_message only, as §9.3 step 6). Redirect URIs never join provenance.
- `title` from the chunk is the source domain or page title (≤200).

19.3 Search Suggestions. Google's grounding terms require showing the Search Suggestions (`search_entry_point.rendered_content`, HTML) with grounded results. Discord cannot render that HTML. Round A shows, after the results, the line `Google Search: <query>` per `web_search_queries` entry with the link `https://www.google.com/search?q=<urlencoded query>`. Status `assumed` compliant; the owner accepts the terms risk (OR-1). Gate 1 may require a different form.

19.4 Budget. Purpose `search` and migration 0009 unchanged. `prices.SEARCH_FEE` is the Google grounding price per search query for the configured model (`assumed`: set from the Google pricing page at build time, probe P-WS2). Cost = token cost of the call + n_queries × SEARCH_FEE.

19.5 Probes. P-WS1 is replaced by P-WS2 (`live_net`): grounding on the configured Gemini model returns chunks with redirect URIs; one redirect resolves with `max_redirects=0` to a 30x with `Location`; field names `grounding_chunks`, `grounding_supports`, `web_search_queries`, `search_entry_point` match the installed google-genai SDK; current per-query price.

19.6 Tests. As §16 for web_search, with a fake Google adapter and a fake redirect fetch: redirect URIs never in output or `tctx.urls`; unresolved results dropped; suggestions line present; paid-tier false → `search_unavailable`; units = n_queries.


## 20. Gate 1 conditions (binding)
Gate 1 (docs/security/2026-11-30-gate1-task063.md) approved round A with conditions G063-01 to G063-09 and the corrections in its §8. They override this spec where they differ; builders read that report's §5 and §8 before coding. Decisions: OQ-5 — if P-IM1 fails, HEIC and AVIF are refused with `image_type` and a hint to send JPEG or PNG (no pillow-heif in round A); OQ-6 — `calc` joins UNTAINTED, provided G063-07 holds.
Stale (2026-11-30): the OQ-5 decision above no longer applies to HEIC. HEIC goes raw to paid-tier Gemini (14 MiB cap); AVIF stays refused. See `docs/security/2026-11-30-gate2-task063.md` G2T063-01.
Registration is done in the main thread (stub tools, `loader.MODULES`, `_TOOL_SEEDS`, `tools/access.toml`); builders replace the stub bodies and SPECs.
