---
title: "Phase 3C — more built-in tools: images, documents, search, capture (design)"
date: 2026-11-30
status: approved by owner 2026-11-30 ("ที่เสนอมาได้เลย")
prd: docs/prd/2026-11-23-ai-team-prd.md (§6 tool registry)
follows: docs/specs/2026-11-29-phase3b-tools-design.md
---

# Phase 3C — more built-in tools (design)

## Contents
- 1. Intent
- 2. Goals, non-goals, anti-goals
- 3. Rounds
- 4. Design per tool
- 5. Approaches
- 6. Calls made by the main thread
- 7. Open owner questions

## 1. Intent

After Phase 3B the team can read web pages, PDFs, Office files, images, code and archives, but it cannot produce files, cannot look anything up beyond links people send, and several image cases fail. The owner asked for every image-reading gap to be closed, plus screen capture and the tools proposed on 2026-11-30, so that every department is covered ("ที่เสนอมาได้เลย").

## 2. Goals, non-goals, anti-goals

Goals:
- Every image a member sends can be read: phone photos (HEIC, over 5 MB), GIF/BMP/TIFF, scanned PDFs, images inside Office files, Discord link-preview images, web pages (browser screenshot).
- Agents can create files (docx, xlsx, pdf, pptx), search the web, compute exactly, draw diagrams and charts, transcribe audio, and search company documents.
- Screen capture: web pages (browser), the bot host's screen (owner only, card each time), company dashboards through MCP data rendered as charts.
- The same rules as 3B: trusted repo code in `tools/`, access by department, sandboxed parsing, untrusted output, seeds off, zero errors and warnings.

Non-goals:
- Receiving Discord screen-share video (Discord gives bots no video).
- Logging in to websites or dashboards, or solving bot checks.
- Writing to company systems beyond what 2A MCP and 3A code tasks already do.

Anti-goals:
- A capture or file that leaks a secret into chat without the owner's approval.
- A converter or renderer that runs untrusted bytes outside the sandbox.
- Search or model spend that bypasses the budget guard.

## 3. Rounds

| Round | Content | Depends on |
|---|---|---|
| A | Image gaps 1–4 (normalise and convert, OCR of scanned PDFs, images in Office files, link-preview images), `doc_create`, `web_search` (Google Search grounding, owner OQ-1), `calc` | nothing |
| B | Worker uid split; then enable `browser_chrome`, `discord_music`, `cmd` (after the binary CVE check); image gap 5 (web screenshot + describe); `diagram` (moved from A, owner OQ-3) | uid split |
| C | `screen_capture` of the bot host (owner only, HQ card), `data_analyze` (CSV/Excel with charts, and MCP data rendered as dashboard images), `analysis_audio` (attachments and YouTube captions), `knowledge_search` | B (chart renderer = `diagram` on chromium, owner OQ-3) |

## 4. Design per tool

- **Image normalise step (shared):** before any vision call, the sandboxed converter turns the image into JPEG or PNG within the provider's limits (long side and bytes), first frame for GIF. Used by `analysis_image`, OCR, Office images, previews and screenshots.
- **OCR of scanned PDFs:** `analysis_pdf` pages with no text layer are sent through the normalise step to vision, with a page cap and budget check.
- **Images in Office files:** `analysis_docs` lists embedded images (docx/pptx/xlsx media); a follow-up call reads one by index through vision.
- **Link-preview images:** `analysis_image` accepts `preview` (p1..) from the Discord previews of the current message, fetched only from Discord's media hosts.
- **`doc_create`:** the model gives structured content (headings, paragraphs, tables, slides); a sandboxed child renders docx/xlsx/pptx/pdf with Thai fonts; the file is posted to chat. No macros, no external links fetched.
- **`web_search`:** a search provider returns titles, snippets and URLs; results are untrusted and their URLs join the run's link provenance so `analysis_link` can open them. Counted against the budget.
- **`calc`:** exact decimal arithmetic and Thai business formulas (VAT 7%, withholding tax, discounts, interest); no code execution.
- **`diagram`:** Mermaid text to a PNG, rendered in the sandbox; also the chart renderer for `data_analyze`.
- **`screen_capture` (round C):** macOS `screencapture` of the host screen; only the owner may ask, every capture needs an HQ card, the image is posted only after approval; unavailable on the VPS.

## 5. Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Same pattern as 3B: trusted tools in `tools/`, sandboxed children, pinned installs, department access, seeds off. | Reuses the tested sandbox, proxy, pins, access and budget; consistent review at Gate 1/2. |
| B | Third-party MCP servers (search, office, OCR). | Faster, but unpinned supply chain and env-token exposure (R-0). |
| C | AI-built artifacts per tool (2B). | Each tool needs its own approval and rebuild budget; core features belong in the repo. |

## 6. Calls made by the main thread

- Rounds and order in §3; round A starts first because it needs no uid split.
- The image converter reuses the pinned ffmpeg for GIF/BMP/TIFF/WebP/PNG/JPEG. The pinned static build has no HEIF demuxer, so HEIC needs another path; the spec chooses one (candidates: macOS `sips` in the sandbox, or a pinned decoder that also works on Linux for the VPS phase).
- Host screen capture is owner-only with a card every time, and is documented as macOS-only.
- Dashboards are built from MCP data, never by logging in to a web UI.

## 6a. Owner decision 2026-11-30: no uid split on the Mac
The owner will do the worker uid split on the VPS (final phase), not on this Mac. Round B (uid split, enabling browser/music/cmd, web screenshots, `diagram`) moves to the VPS phase. Round C goes ahead now without anything that needs the split:
- `analysis_audio` for audio attachments (YouTube captions need yt-dlp, which stays off with music until the split);
- `knowledge_search` over company documents;
- `screen_capture` of the Mac (owner only, HQ card each time; macOS only);
- `data_analyze` for CSV/Excel as tables and numbers; charts wait for `diagram` on the VPS.

## 7. Open owner questions

- `web_search` provider and budget (candidates: Gemini grounding with Google Search or Anthropic web search on the existing keys, or a separate search API).
- Department access for `doc_create`, `web_search` and `screen_capture` beyond the defaults the spec proposes.
