---
title: "Security Gate 1 — TASK-077 design study (browser design action, analysis_video)"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-02-design-study-spec.md
design: docs/specs/2026-12-02-design-study-design.md
---

# Security Gate 1 — TASK-077 design study

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Conditions G1T077-01..10](#3-conditions)
- [4. Owner sign-offs (build vs enable)](#4-owner-sign-offs-build-vs-enable)
- [5. Open questions OQ1-OQ6](#5-open-questions-oq1-oq6)
- [6. Checked, no finding](#6-checked-no-finding)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** Build may start with both switches off (`tools.browser.enabled` stays off, `tools.video.enabled` is seeded off). G1T077-01..09 must be written into the spec or plan and built test-first before Gate 2. G1T077-10 lists the checks needed before either switch is enabled. No finding is Critical or High. Five are Medium: 01, 02, 03, 05 and 06.

The design is sound in these ways:
- The page script is fixed. The model never writes JS.
- Vision precheck runs before any navigation or download.
- The tool never posts to Discord (D5).
- ffmpeg runs with no network (`rules=""`).
- The tool takes no user value in argv.
- The rundir is deleted after the call.
- Results are wrapped and taint the run. `service.py` handler: "every result taints except the named set".

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Secrets | PASS. The proxy token travels only on stdin. `dl_child` `_bad` never echoes exception text. The log fields exclude path, query, title, transcript and vision text (3.2 step 10). |
| Injection (page to persona) | CONDITIONAL (01). Every string in `design` is attacker-controlled. Wrapping and taint keep it the same class as `read`, which returns up to 40k chars. The bounds still need to be byte-first and shape-exact. |
| Prompt security | CONDITIONAL (07). The prompts say "data, not instructions". The question is appended after the prompt, and it must never go through `str.format`. |
| SSRF / transport | CONDITIONAL (02). The proxy allows public addresses only. The route allows https/data/blob. Nothing enforces the "second navigation to the same host" claim in §6. |
| Native memory | CONDITIONAL (05, R-V1). ffmpeg 9.1 decoders (hevc, av1/dav1d, vp9, mpeg4) are new reachable surface. |
| Resources | CONDITIONAL (03, 04). The download child's fsize/cpu limits are music's (210 MiB / 240 s). meta.txt is not byte-capped. |
| Log privacy | PASS with a test (08). |
| Skill path | CONDITIONAL (06). Tainted runs can call `artifact_request`. The card shows only an excerpt. |
| Supply chain | N/A at Gate 1. CVE checks are an enable condition (10). |
| Containers | N/A. This is the Mac Seatbelt sandbox. The VPS needs TASK-075 plus an ffmpeg pin (OQ6). |

## 3. Conditions

### G1T077-01 [Medium] Bound the EXTRACT_JS result by bytes, then check its exact shape
Evidence: spec 5.2 and 5.3. `page.evaluate` runs in the page's main world, so a page can override `JSON.parse`, `String.prototype.slice`, `Map` and others. A page can therefore return any object of any size or depth (5.3 last bullet admits it can lie). As written, the 5.2 key rule `[A-Za-z]+` also rejects `roles.h1/h2/h3`, so every page with an `h1` fails closed.
- (a) Wrap EXTRACT_JS, ANIM_JS and COUNT_JS so the page returns `JSON.stringify(result)`. The child requires `str` with `len ≤ 65536` **before** `json.loads` (global rule 10). Anything else becomes `design_extract_failed`.
- (b) `_clean` is an allowlist of the 5.2 shape: each key has a type. Unknown keys are dropped. `bool` is rejected where a number is expected. `null` is allowed only for `cols`, `maxContentW` and `layout.mobile`. Depth is checked iteratively or before recursion.
- (c) Strip characters in categories Cc, Cf, Cs, Co and Cn, the same set as `dl_child` query check.
- (d) The host runs the same `_clean` again on the child's `design` (the child output is the trust boundary), then the ≤32768 B check.
- Pass the ANIM mode as an `evaluate` argument, not as `window.__dsMode`.
- Acceptance:
  - F1 passes with h1, h2 and h3 roles present.
  - A page that overrides `JSON.stringify` to return a 10 MB string gives `design_extract_failed`.
  - A page with `JSON.parse = () => ({evil: "x".repeat(150)})` gives output without the `evil` key.
  - `{"dur": true}` is rejected.
  - A 200-deep nested object gives `design_extract_failed` with no RecursionError.
  - U+202E and lone surrogates are removed.

### G1T077-02 [Medium] Harden every browser context, and send the second navigation to the vetted URL
Evidence: spec 3.1 f-g and 5.1 `_context`. `launch()` today sets `accept_downloads=False`, `service_workers="block"`, `permissions=[]`, the https/data/blob route and the popup closer (`child.py launch`).
- (a) `_context()` applies all of these to the desktop, mobile **and** compose contexts.
- (b) The mobile `goto` uses `cfg["url"]` (chat provenance, after the https upgrade), never `page.url` or the desktop `final_url`.
- (c) The compose context:
  - `java_script_enabled=False` and `offline=True`;
  - a route that aborts every non-`data:` request;
  - HTML from a fixed template whose only variables are base64 JPEGs produced by this child and fixed labels. No title, URL or page string enters it.
- Acceptance:
  - A unit test asserts the options of all three contexts.
  - A fixture page whose JS sets `location` to another host gives a mobile request to the original URL (route log).
  - The compose HTML contains no `http` substring.

### G1T077-03 [Medium] Download child limits for video
Evidence: `tools/discord/music/tool.py _download` hardcodes `fsize_mb=210, cpu_s=240, timeout=300`. In `dl_child` `opts`, `max_filesize` holds only when the size is known in advance. It does not hold for HLS/DASH fragments.
- (a) `ytdl.download` derives `fsize_mb = ceil(max_bytes / MiB) + 1` and `cpu_s ≤ timeout` from its arguments. Music keeps 210/240/300.
- (b) The video format is `best[height<=720][ext=mp4][protocol^=http]/best[height<=720][protocol^=http]/worst[protocol^=http]`. This means a single file over plain http(s), with no m3u8 and no dash.
- (c) After download, the host checks with `stat` that the size is ≤ `max_bytes`, else `video_source_failed:too_large`.
- (d) `video` is a strict `is True` check. `test_stage6_guards` is updated as in spec §7.
- Acceptance:
  - Fake `trun.child` calls record `fsize_mb=101` for video and 210 for music.
  - A format-selector unit test on a fake info dict that has only an m3u8 format gives `video_source_failed:extractor`.
  - A 101 MiB file left by the fake child gives `too_large`.

### G1T077-04 [Low] ffmpeg children: fixed inputs, byte-capped meta.txt, narrow reads
- (a) `src` is a host path `rd.dl/src.<ext>`, with ext matching `[a-z0-9]{1,10}` (as `dl_child` already enforces). Attachments are saved under a fixed name.
- (b) `meta.txt` is read with `trun.read_dl(rd, "meta.txt", 65536)` before the regex. The read fails closed: oversize gives `video_decode_failed`. At most 48 times are kept, non-decreasing and ≤600.
- (c) The ffmpeg child `read=` holds only the exe and `src`.
- (d) `gap_s` passes through `int()`, and the filtergraph holds no other variable.
- Acceptance:
  - An argv test checks that every element is in a fixed set or is `src`/`out`/`str(int)`. `src` appears only right after `-i`.
  - A 70 KiB meta.txt gives `video_decode_failed`.
  - P-VD1 a-e results are recorded before build sign-off.

### G1T077-05 [Medium] R-V1 is not R-M2: it needs an owner sign-off and a narrower decoder list
Evidence: VIDEO_PROMPT asks for "on-screen text, exact". An ffmpeg exploit combined with R-0 can paint secrets (MCP tokens read through `kern.procargs2`, Gate 1 TASK-062 P5) into frames. Gemini or Claude then transcribes those secrets as text into the persona's reply, which goes to chat. That channel is wider than R-M2's audio-only one.
- (a) §6 R-V1 changes from "Proposed: accept" to "owner sign-off before `tools.video.enabled`" (section 4).
- (b) Drop decoders nobody asked for. Keep h264, hevc, vp9, av1/libdav1d (if P-VD1e passes) and the audio set. Drop `mpeg4` and `vp8` unless the owner wants them.
- (c) Run a CVE check of ffmpeg 9.1 (Martin Riedl build) for the listed demuxers and decoders before enable.
- Acceptance:
  - `CODECS` in `ffmpeg_args.py` equals the list approved at Gate 2.
  - The operations doc names the R-V1 sign-off.

### G1T077-06 [Medium] Skill requests from tainted runs: the human must see that a request is tainted and see the full text
Evidence:
- `core/artifacts/*` has no taint check, so a run tainted by a page or video can call `artifact_request`.
- OQ4 ("only when the human asks or agrees") is enforced by the prompt only.
- The card shows `purpose[:300]` and the skill body `[:min(1500, room)]` with no cut marker (`service.py _card`).
- The full SKILL.md is only in the attached review file (`review.py render` `## Source`; `embeds.py` attaches it before the buttons, G050-08).
- The builder gets `purpose` wrapped untrusted (`artifact_build.py` `wrap_untrusted(... "artifact_request")`). That part is good.

Required:
- (a) Persist `tctx.tainted` with the request, using a column or a reserved key the model cannot set (REQUEST_SCHEMA forbids it). The card shows the line `Source: requested from a run that read untrusted content (web/video)`.
- (b) When the body is cut, the card ends the excerpt with `… (excerpt; full text in the review file)`.

This is a small change to `core/artifacts`. The spec's "No code change" in 3.3 must be amended.
- Acceptance:
  - A tainted-run request renders the source line. An untainted request does not.
  - A 4 KiB body renders the cut marker.
  - `artifact_request` with `needs._tainted` set by the model is rejected as `invalid_args`.

### G1T077-07 [Low] Prompt assembly
- VIDEO_PROMPT is filled with `.format(first, last, times)` from parsed numbers only.
- The question is appended afterwards by `vision.describe`, as `prompt + question[:500]`.
- The question never goes through `format`.
- Acceptance: the question `"{first}{0.__class__}"` reaches the fake provider verbatim.

### G1T077-08 [Low] Leak tests capture the emitted log line (global rule 16)
- Acceptance:
  - For `design` and `analysis_video`, capture the real `write_log` and logging output.
  - Assert that these are absent: the URL path or query, the title, a transcript canary, a vision-text canary, the question canary and the proxy token.
  - `host` holds only the hostname.

### G1T077-09 [Low] Taint and wrapping
- Acceptance:
  - `analysis_video` is not in the `engine.untainted` set.
  - Both tools set `tctx.tainted` even when the vision call fails.
  - The `video_study` wrapper is used.
  - Output stays ≤30000 chars and the transcript ≤8000.
  - Nothing reaches `tctx.sink`.
  - A page that runs `Array.from = () => { for(;;){} }` returns `nav_timeout` within the child timeout of 85 s (`evaluate` has no timeout of its own).

### G1T077-10 [Enable] Before each switch
- **Browser (design):**
  - Gate 2 for TASK-077 is PASS.
  - G2T062-05/-07 are re-confirmed (closed in 22ceb1b).
  - A fresh CVE check covers chrome-headless-shell 159.0.8154.6 and Playwright Node v26.13.1.
  - The owner signs R-B1/R-B2, or the uid split is done.
  - `operations.md` states that enabling the browser also enables the paid `design` action, which sends screenshots to the vision provider.
- **Video:**
  - Gate 2 is PASS.
  - The ffmpeg 9.1 CVE check (05c) is done.
  - P-VD1..3 are recorded.
  - The owner signs R-M1 for `analysis_video` and R-V1.
- **Music:** `dl_child.py` changes (new `video` key) and `_download` moves. The R-M1 clearance in Gate 2 TASK-065 §9 is pinned to commit 0ab4c6a, so Gate 2 must re-clear music on the new commit.

## 4. Owner sign-offs (build vs enable)
| When | Sign-off |
| :--- | :--- |
| Build | **None.** Both switches stay off. |
| Enable `tools.browser.enabled` | S1: R-B1/R-B2 (Chromium without its own sandbox plus R-0, exfiltration through the proxy), or the uid split. |
| Enable `tools.video.enabled` | S2: R-M1 extended to `analysis_video`. yt-dlp's generic extractor can fetch any public https link from chat, the same egress music already has. S3: R-V1 (05). S4: privacy. Frames and transcripts of colleagues' attachments go to paid-tier Gemini or Claude. "Do not name real people" is a prompt control only. S5: copyright and terms. Downloading site videos for analysis is an owner decision, not a security block. Nothing is re-hosted, and the rundir is deleted. |

## 5. Open questions OQ1-OQ6
- **OQ1:** agree (S1 plus the CVE check).
- **OQ2:** agree, but R-V1 needs an owner sign-off (05), not an acceptance by security.
- **OQ3:** accept 100 MiB / 10 min, provided G1T077-03 is met.
- **OQ4:** accept as the default. The real gate is human approval, made visible by G1T077-06.
- **OQ5:** agree, no posting (D5).
- **OQ6:** agree. On Linux the tool returns `not_installed:ffmpeg` until TASK-075 is done and ffmpeg is pinned for Linux. Gate 2 for the VPS re-checks the bwrap rules for ffmpeg and the download child.

## 6. Checked, no finding
- SSRF:
  - Links come from chat via `svc.url_ok`.
  - Attachments use `DISCORD_CDN` with `max_redirects=0`, and the declared size is checked before fetch (`service.py fetch`).
  - The child's host rules map everything to NOTFOUND, and traffic goes through the proxy.
- Composite in the child, not the host: images from Chromium are never decoded unsandboxed on the host. Video sheets are sniffed as JPEG and size-capped. `vision.describe` normalises them through the sandboxed `imgconv`.
- `wrap_untrusted` accepts `video_study` (`^[a-z_]{1,32}$`). Nested wrappers are escaped (`_escape`).
- `dl_child` output name is `src\.[a-z0-9]{1,10}`. `restrictfilenames` is set and playlists are refused.
- Budget: each vision call and STT chunk is recorded (`vision.py budget.record`). `slots=1` per tool. The loader cap is 130 s.

## 7. Residuals
- **R-B1/R-B2:** unchanged. `design` adds no reach.
- **R-M1:** extended to video (S2).
- **R-V1:** new (05, S3).
- **R-0:** unchanged until the uid split.
- **Page lies:** a page can falsify its measured tokens. This is accepted, because the output is untrusted and bounded (01).

## 8. Missing context and audited files
- Missing:
  - `<PROJECT_ROOT>/CLAUDE.md`;
  - `<PROJECT_ROOT>/.claude/rules/`.
- Stale:
  - The design Facts say ffmpeg 8.1, but `constraints/tools.toml` pins 9.1.
- Audited files:
  - Browser: `tools/browser/chrome/{child,tool}.py`.
  - Music: `tools/discord/music/{dl_child,tool}.py`.
  - Built-in tools: `core/tools_builtin/{vision,service,audioconv}.py`.
  - Artifacts: `core/artifacts/{service,review,tools}.py`, `core/jobs/kinds/artifact_build.py`.
  - Other code: `core/agents/untrusted.py`, `core/discord/embeds.py`.
  - Config: `tools/access.toml`, `constraints/tools.toml`.
  - Earlier gates: Gate 1/2 TASK-062 and Gate 2 TASK-065.
