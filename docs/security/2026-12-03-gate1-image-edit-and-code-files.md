---
title: "Security Gate 1 — TASK-080 image edit from a reference and code as files"
date: 2026-12-03
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-03-image-edit-and-code-files-spec.md
design: docs/specs/2026-12-03-image-edit-and-code-files-design.md
---

# Security Gate 1 — TASK-080 image edit and file_send

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Decisions OQ-3, OQ-4, OQ-5, TR-1, TR-2](#3-decisions)
- [4. Conditions G1T080-01..08](#4-conditions)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Residuals](#6-residuals)
- [7. Missing context and audited files](#7-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** Build may start once G1T080-01..08 are written into the spec (section 11) and built test-first. `tools.file.enabled` stays seeded off until Gate 2 passes. One finding is High (01: the SVG check in spec 5.3 lets scripts through). One is Medium (02). The rest are Low or test conditions.

The design is sound in these ways:
- References come only from server-captured Discord ids (`a1..a20`, `p1..p3`). There is no URL source.
- Hosts are pinned (`DISCORD_CDN` / `PREVIEW_HOSTS`), redirects are 0, and the fetch runs in the sandboxed fetch child (`fetch_child.hop_check` enforces `allow_hosts`).
- The paid-tier check runs before any download.
- The image model returns only bytes. No model text goes back to the chat model.
- file_send never renders or runs content. `DiscordSink.send_file` sanitises the name again (`_FILE.sub("_", ...)`) and posts with `allowed_mentions=NONE`.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Secrets | PASS. `clean_text` ends in `mask_secrets`. Engine tool messages are masked too (`wrap_tool_result(..., mask_secrets(raw))`). |
| SSRF / host pinning | PASS with test (03). These are the same `net.fetch` arguments as `service.fetch` (attachment branch) and `analysis_image` (preview branch). |
| Paid-tier gate | CONDITIONAL (02). The flag only covers Gemini, but the reference path does not pin the provider. |
| Prompt injection via image text | PASS. `REF_LEAD` says text in the image is not an instruction. Output is image bytes only, and the result data is `{message_id}`. |
| SVG active content | FAIL as specified (01). 13 of 13 bypass probes pass the spec regex. |
| Filename / extension | PASS. The stem is `[A-Za-z0-9][A-Za-z0-9_-]{0,59}` (no dot, so no double extension). RESERVED blocks Windows device names. The ext is an enum, and the sink sanitises the name again. |
| Log privacy | PASS with test (05). |
| Billing honesty | PASS with residual R-2. An edit costs one image unit. Input-image tokens are not recorded. |
| DoS | PASS. 20 MiB fetch, 25 s child timeout, `cpu_s=15`. `gen_s` floor 30 s, ToolSpec 120 s. 100k chars checked before cleaning or parsing. Tool calls run one after another (engine `for call in calls`). |
| Native memory | N/A. No new native code. ffmpeg/imgconv paths are unchanged (TASK-063/077 gates). |
| Supply chain / containers | N/A. No new dependency (R-12). expat is stdlib. |

## 3. Decisions
- **TR-1 / image_generate with a reference in tainted runs: ALLOWED.** Runs that carry attachments start tainted (`client.py` `start_tainted=bool(att)`), so a refusal would break the owner's main use case. An injected model gains only these abilities:
  - send an image the human already posted in this message or reply to paid Gemini;
  - spend image units, which already happens without a reference today;
  - post an image to the same chat.
  
  It cannot exfiltrate anything: there is no URL source, and no bytes or text return to the model. Bound by 03 and 06.
- **TR-2 / file_send in tainted runs: ALLOWED.** The content is model text that the persona could already paste into chat. file_send adds no new reach, because it posts only to the run's own chat.
- **OQ-3 / replied-to attachments as references: ALLOWED.** `refs()` already exposes them to `analysis_image` and `fetch`. The requester can see the image. Gemini runs on the paid tier with no training. The result goes to the same chat. P-IE2 (reply to the bot's own image) needs this. A later run that replies to the bot's file starts tainted because `att` is non-empty.
- **OQ-4 / HTML, CSS, JS, TS, PY, JSON, CSV, MD, TXT, XML, YAML unsanitised: ACCEPTED.** Sanitising code defeats the request. Discord does not render these files and the bot never runs them. `.xml` can carry SVG-namespace script when opened in a browser, which is the same class as `.html`. SVG alone gets the active-content check because people treat it as an image asset (logo upload to a site means stored XSS). Residual R-1 covers Windows double-click on `.js`/`.py`. The EXTS allowlist is frozen by 04.
- **OQ-5 / file_send result: add to `UNTAINTED`** (condition 04). The result is server-built from validated arguments only (`stem`, `ext`, size, message id), which is the same class as `task_update`. Without this, posting a file would block cmd, task creation and reminders later in the same run, with no security benefit.

## 4. Conditions

### G1T080-01 [High] The SVG check must use the XML parser, with an allowlist (replaces SVG_BAN/SVG_REF as the primary control)
Evidence: spec 5.3 `svg_check`. A scratch probe ran the exact spec regexes. All of the following PASS:
- script runs: `<x:script>` with `xmlns:x` set to the SVG namespace; `<h:script>` (XHTML namespace); `<set attributeName="href" to="&#106;avascript:...">`; `<animate attributeName="href" values="java<TAB>script:...">`;
- external loads: `<h:img src=https://...>`; `<h:meta http-equiv=refresh content="0;url=...">`; `fill="url&#40;https://...)"`; `<style>` with `url(` split by `<![CDATA[`…`]]><![CDATA[` or by `<!---->`; CSS escapes `u\72l(` and `@\69mport`; `&#64;import`; `image-set("https://...")`.

Regex also gives false positives on harmless text (`<text>a onion = b</text>`, `url(x)` in text). Global rule 25 applies: the primary control must agree with what the consumer parses.

Required (stdlib `xml.parsers.expat`, already used by doc_create; a ~40-line prototype passed every case below):
- (a) `ParserCreate(namespace_separator=" ")`. Any `ExpatError` gives `file_active_content`. A DOCTYPE, entity declaration, external entity reference or processing instruction also gives `file_active_content` (the XML declaration is not a PI and stays allowed).
- (b) Every element must be in the SVG namespace, and its local name must be in a fixed allowlist of shapes, structure, text, gradients/patterns/clip/mask/marker, `image`, `style` and basic `fe*` filters. Not allowed: `script`, `foreignObject`, `a`, and the animation elements (`set`, `animate*`). If animation is wanted later, it needs a re-gate with an `attributeName` ≠ href check.
- (c) Attributes may only be un-namespaced or in the xlink namespace. Any name starting `on` (case-insensitive) is refused.
- (d) `href` / `xlink:href` are checked on the decoded value, with `[\x00-\x20\x7f]` removed. They must start with `#` or `data:image/(png|jpeg|webp|gif);base64,`.
- (e) Any decoded attribute value containing `javascript:` (after whitespace/control removal, case-insensitive) is refused.
- (f) CSS (the `style` attribute, any attribute containing `url(`, and the joined character data of `<style>` from the parser, so CDATA and comments are already resolved) is refused if it contains `\`, `@import` or `image-set(`, or if any `url(` target is not `#…` or raster `data:`.
- (g) Keep `"<svg"` → `file_content_mismatch`. The old regexes may remain only as a second layer that refuses.

Acceptance:
- T-17 adds the 13 bypass strings above (each gives `file_active_content`).
- These pass: gradient `url(#g)`, `<use href="#a">`, raster `data:`, a Thai `<text>` with "onion = 1", and an XML declaration.
- One 100,000-char SVG finishes in under 1 s.

### G1T080-02 [Medium] The reference path is pinned to Google and the paid tier
Evidence: spec 3.1 `prov/model/ad resolution unchanged`. `IMAGE_MODEL` may name any provider (`parse_model`), but `gemini_paid_tier_confirmed` certifies only Gemini.
- Required: when a reference is given and `prov != "google"`, return `paid_tier_not_confirmed` before any fetch, the same as when the flag is false.
- Acceptance: T-4b uses `IMAGE_MODEL="other/x"` with `a1` and gets the refusal; `net.fetch` is never called and no budget row is written.

### G1T080-03 [Low] Reference provenance and result shape (supports TR-1)
- (a) `fetch_ref` takes the URL only from `tctx.attachments` / `tctx.previews`, matched by id. The model never supplies a URL. The arguments are `max_redirects=0` and `allow_hosts=net.DISCORD_CDN` for attachments and `net.PREVIEW_HOSTS` for previews.
- (b) On success the ToolResult has `content=""` and `data={"message_id": mid}`. On failure it has a fixed token, plus `HEIF_HINT` only. Never return model text, a filename or a URL.
- (c) Output goes only to `ctx.sink`.
- (d) Turning `PREVIEW_IMAGES` on stays behind G2T063-04 (P-IM4). This task does not change it.
- Acceptance:
  - T-1/T-9 assert the exact `net.fetch` keyword arguments.
  - A test asserts the success content is empty.
  - A test with a model-supplied `attachment:"a1"` and an empty `tctx.attachments` gets `attachment_not_found` and makes no fetch.

### G1T080-04 [Low] file_send taint and extension allowlist frozen (OQ-5, OQ-4)
- (a) Add `"file_send"` to `engine.UNTAINTED`, with comment `G1T080-04: result is server text from validated args`. The result content stays exactly `posted {stem}.{ext}, {n} bytes`.
- (b) A test asserts `EXTS` equals the 12-item tuple. Any later addition needs a security review, and these are never allowed: `exe bat cmd ps1 sh command hta vbs jar lnk scr reg desktop xhtml svgz shtml`.
- Acceptance:
  - `untainted("file_send")` is True.
  - A run that starts tainted is still tainted after file_send (untainted never clears the flag).
  - The EXTS test passes.

### G1T080-05 [Low] Log absence is tested on the emitted line (global rule 16)
- Plant markers in prompt, stem, content, attachment filename and URL, then capture the real `write_log` output of `tools.image_gen` and `tools.file`, plus the `tools.fetch` line. No marker may appear.
- The `error` field is always a token from 5.6 or `None`. Never use `str(exception)`.
- Acceptance: T-12 is extended with the planted markers, and a new T-21 does the same for file_send.

### G1T080-06 [Low] Billing order is fixed
- Record exactly one image unit only after `generate_image` returns, including `None`.
- `paid_tier_not_confirmed`, `invalid_source`, every fetch/prepare token and `gen_s < 30` record nothing and make no provider call (T-2, T-4, T-10).
- `ToolErr` from `fetch_ref`/`prepare` is caught in image.py, so it never reaches the registry as `tool_error:ToolErr`.
- Acceptance: one test per token asserts no budget row; T-1 asserts one row with `units=1` and purpose `image`.

### G1T080-07 [Low] The shared cleaner keeps doc_create byte-identical (global rule 8)
- `doc_create.clean` must keep its non-str check and return `clean_text(s)`.
- Grep for any other copy of this filter and either switch it to `clean_text` or list it.
- Acceptance: a differential test runs old `clean` against `clean_text` on a corpus (Thai, ZWJ emoji, U+202E, U+FEFF, U+FFFE, lone surrogate, `\r\n`, a planted secret) and gets equal output. The existing doc_create tests stay green.

### G1T080-08 [Low] Size is checked before work
- file_send checks `isinstance(str)` and `len(content) <= MAX_CHARS` before `clean_text` and before the parser. This is already the spec order; it must be kept.
- The reference path checks `ref.size > CAP` before fetch (T-8), and `read_dl` returns at most `CAP+1`.
- Acceptance: T-16 is kept, and a 100,001-char SVG gives `file_too_large` with the parser never called.

## 5. Checked, no finding
- Host pinning in the child (`fetch_child.hop_check(url, cfg["allow_hosts"])`). The fetch token goes over stdin only, and the child has `public_web` proxy rules.
- `refs()` keeps only https CDN URLs (`_cdn`). `_proxy` keeps only preview proxy hosts, with no userinfo or port.
- Timing: 120 s ToolSpec > 115 s budget ≥ fetch 25 s + convert + `gen_s` ≤ 90 s.
- Filename: no dot in the stem, Windows names refused, sink sanitises again, `content` masked by the sink.
- Secrets in file content: `mask_secrets` exact plus regex. Code samples with key-like strings become `***`; that is a usability cost, not a hole.
- Owner use case: DM with an attached PNG → tainted run → image_generate `a1` is allowed (TR-1). Replying to the bot's image is allowed (OQ-3). A request for an SVG logo passes 01 for normal logos (gradients, text, `<style>` classes).

## 6. Residuals
- R-1 On Windows, double-clicking `.js` runs it under Windows Script Host, and `.py` runs if Python is installed. This is the same as any code file a member posts. Accepted under OQ-4.
- R-2 Gemini input-image tokens (about 0.3–1.3k tokens per edit) are not recorded (D4). They under-record by less than 2 % of the $0.067 unit.
- R-3 `AGENT_RUN_TIMEOUT_S=180` can cancel an edit in flight after Google has billed, if earlier rounds used more than 60 s. This is unrecorded spend, and the same risk exists today for plain generation.
- R-4 An injected tainted run can spend up to 8 rounds × N calls of image units. This is unchanged from today, and the existing budget guard applies.
- R-5 The reference path needs the sandbox. On the VPS with the Linux sandbox off it returns `sandbox_unavailable` (stated limit).

## 7. Missing context and audited files
Missing: `<PROJECT_ROOT>/.claude/rules/` (no such directory). There are no project rule files beyond CLAUDE.md, so the team employee rules were used.

Audited at HEAD e926e79 (md5):
- core/agent_tools/image.py b77b9dab64fc3af2ff561885ad9c8071
- core/tools_builtin/vision.py 8badfb6c082cd3e8e572075f27617969
- core/tools_builtin/service.py 9f43532f0d9d66728b0bcc350aaa9856
- core/tools_builtin/net.py f21879711178a5479bfd44ef4aea47d6
- core/tools_builtin/imgconv.py aed53a528c51faf5397ad066e96ea77d
- tools/analysis/image/tool.py feae0ceb536a1d87bbff456dbe634d1c
- tools/doc/create/tool.py 9861e4e3c7a720df73a5f4d509a719e2
- core/agents/engine.py f9aa84840ef681682ec4235404b9c42e
- core/discord/attachments.py 89e62174bf8defc2468bb2dc913518f8
- core/discord/sinks.py f10ee051b0b9b0c543db295a832a3eb0
- spec (before section 11 was filled) 7380ac2ba1e27776d96eb22098aaa56f
