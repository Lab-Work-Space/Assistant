# Design study: analyse examples (layout, animation, style, video) and turn them into skills — design (TASK-077)

Owner request 2026-12-02: personas analyse examples in detail — layout, animation, style and video — to learn from them and build skills they use themselves. Owner: "personas in the bot use it; choose the right way and start" (opted out of further questions; main chose the defaults below).

## Contents
- Intent · Facts · Decisions (main's defaults) · Constraints · Non-goals · Left to the sa spec

## Intent
A human drops a website link or a video (Discord attachment or link) and asks e.g. Nicha (design) "study this". The persona returns a structured design study (layout structure, visual style tokens, motion/animation with timings, video shot-by-shot breakdown) and can save what it learned as a reusable skill (SKILL.md artifact) that it and other personas call later with `skill_use`.

## Facts (code, 2026-12-02)
- `browser_chrome` (tools/browser/chrome, TASK-062-B): headless chrome-headless-shell in a sandbox child; actions `read` and `screenshot`; https links from the chat only; output untrusted. Built but seeded off (`tools.browser.enabled`) until the worker uid split (R-B1).
- `analysis_image` describes images via core/tools_builtin/vision (paid, Gemini).
- `analysis_audio` exists; there is no video tool. ffmpeg 8.1 is on the Mac (music transcode uses it); not on the VPS yet (TASK-075 OQ3).
- Artifacts (core/artifacts): personas create typed artifacts including `skill` (SKILL.md only, frontmatter name/description, body 1-16 KiB) through `artifact_request`, and use them via `skill_use`.
- Gemini is the kept provider (owner: no new paid APIs, keep Gemini with resilience).

## Decisions (main's defaults)
- D1 Web: add an action `design` to `browser_chrome` (no new browser). In the page, a fixed script (no model-written JS) extracts: viewport screenshots at desktop and mobile widths; layout tree summary (landmarks, grid/flex containers, columns, gaps, max widths); style tokens (colour palette with counts, font families/sizes/weights/line heights, radii, shadows, spacing scale); motion (CSS transitions and @keyframes with duration/easing/delay, `prefers-reduced-motion` handling, elements animated on load/hover/scroll) plus a short screenshot burst after load for on-load motion. Output is a bounded JSON + images, then one vision call to summarise. Same source rule, sandbox and caps as today.
- D2 Video: new tool `analysis_video` (tools/analysis/video): source = Discord attachment or an https link in the chat that the existing music fetch path can download (size/length caps, e.g. ≤ 10 min, ≤ 200 MB). In a sandbox child, ffmpeg extracts scene-change keyframes (capped count) with timestamps and the audio track; frames go to vision, audio to the existing STT; returns a shot list (time, what is on screen, camera/motion, text on screen, transitions, pacing) plus a transcript summary. Output untrusted.
- D3 Skills: no new storage. The study result is plain text the persona can pass to `artifact_request` type `skill` (existing flow, existing approval/limits). Add a prompt fragment "design study → skill" telling personas how to turn a study into a SKILL.md (principles, tokens, motion rules, do/don't, example prompts), and give the design department persona(s) the two tools.
- D4 Access: `browser_chrome` design action follows the existing tool access (`depts = ["*"]`); `analysis_video` for DSN, MKT, PRD (owner may widen). Both paid (vision) → existing budget guard.
- D5 Copyright/safety: analysis only; never re-host the video or page; the study describes and measures, it does not copy assets; frames and media are deleted after the call.

## Constraints
- Runs on the Mac now; on the VPS once TASK-075 probes pass, R-B1 is resolved for the browser, and ffmpeg is installed.
- Every child sandboxed through core/sandbox; no new network path; untrusted-output wrapping and taint rules unchanged.
- 1 vCPU target: one video job at a time (slots=1), bounded frames.

## Non-goals
- Recording interactive flows (click-through); downloading whole sites; generating code from the study automatically; non-https sources.

## Left to the sa spec
- Exact extraction script and JSON schema, caps (frames, bytes, durations), error tokens, how the music fetch path is reused for video, scene detection parameters, vision prompt, budget estimate per call, prompt fragment text, tests (fixtures: a local static page with known tokens/animations; a short synthetic video), whether the browser `design` action can be enabled before R-B1 on the Mac.
