---
title: "Security Gate 2 — TASK-080 image edit from a reference and code as files"
date: 2026-12-03
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-03-image-edit-and-code-files-spec.md
gate1: docs/security/2026-12-03-gate1-image-edit-and-code-files.md
---

# Security Gate 2 — TASK-080 image edit and file_send

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Gate 1 conditions G1T080-01..08](#3-gate-1-conditions)
- [4. Findings G2T080-01..04](#4-findings)
- [5. Probes and tests run](#5-probes-and-tests-run)
- [6. Residuals](#6-residuals)
- [7. Missing context and audited files](#7-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** Gate 1 conditions 02..08 are met in code and tests. G1T080-01 is met for all 13 Gate 1 bypass strings, but one new bypass class was found: CSS escapes in presentation attributes (G2T080-01, Medium). It loads external resources only; it does not run script. Fix G2T080-01 (one line plus one test) before `tools.file.enabled` is turned on. G2T080-02..04 are Low or Info and do not block.

This audit was read-only on product code. No code was changed.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Secrets | PASS. `clean_text` (`core/tools_builtin/service.py:65`) ends in `mask_secrets`. No secret appears in code or tests. |
| Host pinning / SSRF | PASS. `vision.fetch_ref` (`core/tools_builtin/vision.py:221-241`) takes URLs only from `tctx.attachments` / `tctx.previews` by id. It uses `max_redirects=0` and `allow_hosts=net.DISCORD_CDN` / `net.PREVIEW_HOSTS`, and checks `size > CAP` before the fetch. |
| Paid tier / provider pin | PASS. `core/agent_tools/image.py:48` refuses when `prov != "google"` or the flag is false, before any fetch (T-4 covers both cases). |
| Taint | PASS. `file_send` is in `engine.UNTAINTED` (`core/agents/engine.py:25`). The service only ever sets `tctx.tainted = True` (`service.py:213-214`), so this never clears an existing taint. `image_generate` still taints. |
| Billing | PASS. Exactly one unit is recorded after `generate_image` returns, including a `None` result (`image.py:73`). Every refusal, fetch/prepare token and `gen_s < 30` returns before the provider is called. |
| Prompt injection | PASS. `REF_LEAD` is used. On success the result is `content=""`, `data={"message_id"}`. No model text goes back. |
| SVG active content | CONDITIONAL. All 13 Gate 1 strings are refused, but escaped `url(` in presentation attributes passes (G2T080-01). |
| Log privacy | PASS. `tools.image_gen` logs ref, ms, error, mime and byte counts. `tools.file` logs ext, bytes, ms and error. Error values are fixed tokens (`net.FETCH_ERRORS` or `http_error:NNN`). T-12 and T-21 assert planted markers are absent. |
| DoS / caps | PASS. 100k chars is checked before cleaning or parsing (`tools/file/send/tool.py:508`). A 99,661-char `<style>` parses in 0.001 s, 4,000 attributes in 0.007 s, and deep nesting in 0.009 s. DOCTYPE and entities are refused (no billion laughs). |
| Native memory | N/A. No native code. |
| Supply chain / containers | N/A. No new dependency; expat is stdlib. |

## 3. Gate 1 conditions
| ID | Status | Evidence |
| :--- | :--- | :--- |
| 01 | PARTIAL | expat parser plus allowlist: `tool.py:439-497`. 13 of 13 Gate 1 strings are refused (`test_file_send.py:30-43`, `test_t17_gate1_bypass_refused`). The new class is G2T080-01. |
| 02 | MET | `image.py:48`; T-4 with `image_model="anthropic/x"`. |
| 03 | MET | Exact `net.fetch` kwargs are asserted (T-1, T-9). Empty success content is asserted. A model-supplied `a1` with no captured attachments makes no fetch (T-2). |
| 04 | MET | UNTAINTED entry with comment. The EXTS frozen test exists (`test_g1t080_04_exts_frozen_and_untainted`). |
| 05 | MET (image_gen, file); tools.fetch by inspection | T-12 and T-21 test planted markers on the emitted log line. `net.fetch` is stubbed in `test_image_ref.py:43`, so the real `tools.fetch` line is not exercised. By inspection, `net.py:135` logs only the masked host and a token. A follow-up test is optional (Low). |
| 06 | MET | `ToolErr` is caught in `image.py:53`. One budget row is asserted in T-1. Refusals write no row. |
| 07 | MET | `doc_create.clean` keeps its non-str check and returns `clean_text`. A differential test exists. No other copy of the filter remains in `core/` or `tools/`. |
| 08 | MET | Size is checked before cleaning or parsing. `ref.size > CAP` is checked before the fetch (T-8). `read_dl(..., CAP+1)`. |

Accepted backend deviations:
- The description is 297 characters (cap 300).
- `xml:space` and `xml:lang` are allowed. They are harmless, and `xml:base` is still refused.
- An SVG with no `xmlns` gives `file_active_content`. This fails closed; see G2T080-04.

## 4. Findings

### G2T080-01 [Medium, CVSS 4.3] Escaped `url(` in presentation attributes passes svg_check
- Location: `tools/file/send/tool.py:478`. An attribute goes through `_css_bad` only when it is `style` or its raw value contains `url(`.
- Browsers parse presentation attributes (`fill`, `filter`, `mask`, `clip-path`, `marker-*`) with the CSS tokenizer. That tokenizer resolves `u\72l(` to `url(`.
- These probes pass: `<rect fill="u\72l(https://evil/x#g)"/>`, `filter="\75rl(...)"`, `mask="U\52L(...)"`.
- Impact: when the SVG is opened directly in a browser, it loads an external resource (tracking or IP leak). This is the same class Gate 1 required to be refused. No script runs.
- Fix: in line 478, change `(kl == "style" and not kns or "url(" in v.lower())` to `(kl == "style" and not kns or "url(" in v.lower() or "\\" in v)`. `_css_bad` refuses any backslash.
- Test: add the three probes above to `BYPASS` in `tests/tools_builtin/test_file_send.py`.
- Owner: backend.

### G2T080-02 [Low] Elements nested inside `<style>` are allowed
- `<style><g>@import "https://evil/a.css";</g></style>` passes. Only the style element's direct text is checked (`tool.py:488-490`).
- Per the CSSOM, a style sheet uses only child text content, so this is not exploitable in current browsers. Refusing it fails closed at no cost.
- Fix: at the top of `start()` (`tool.py:468`), add `if stack and stack[-1] == "style": raise _Bad`.
- Owner: backend.

### G2T080-03 [Info] CSS `image()` and `cross-fade()` with string URLs pass
- Neither form is supported as a fetch from a string in Chrome or Firefox today.
- Optional hardening: add `"image(" in t or "cross-fade(" in t` to `_css_bad` (`tool.py:456`). The existing `image-set(` check does not match `image(`.
- Also passes: an XML declaration with `encoding="UTF-16"`, `Shift_JIS`, `ISO-2022-JP` or `UTF-7`.
  - expat parses the `str` as UTF-8, while a browser opening the file may follow the declaration.
  - Shift_JIS trail bytes cannot be `"`, `<`, `>`, `/` or space, so token boundaries are kept. `clean_text` strips ESC and NUL.
  - No reconstruction was found. Optional: set `p.XmlDeclHandler` to refuse any encoding other than None or `utf-8`.
- Owner: backend (optional).

### G2T080-04 [Info] An SVG without `xmlns` is refused with no hint
- Models sometimes omit `xmlns`. The refusal `file_active_content` makes the model think the content was dangerous.
- Usability only. Add one line to `prompts/_fragments/images-and-files.md`: "SVG must start `<svg xmlns=\"http://www.w3.org/2000/svg\"`."
- Owner: ai-prompt.

## 5. Probes and tests run
`.venv/bin/python -m pytest -q tests/test_image_ref.py tests/tools_builtin/test_file_send.py tests/tools_builtin/test_tb_framework.py tests/acceptance_tools/test_stage6_task065.py` gave `149 passed in 3.95s`.

A scratch probe called `svg_check` directly on 13 Gate 1 strings, 29 new strings and 5 harmless logos:
- All 13 Gate 1 strings were refused.
- Of the new strings, these were refused: `xlink:href` external, protocol-relative href, `xml:base`, `feImage`, uppercase `DATA:image/svg+xml`, XInclude, XHTML default namespace, billion laughs, undefined entity, xml-events attribute, `foreignObject` in `switch`, two roots, `@font-face src:url(https)`, external `pattern` / `textPath` href, and spaced `url( https )`.
- These passed: the three G2T080-01 strings, G2T080-02, and the two G2T080-03 strings.
- All 5 harmless logos passed: gradient, `use #`, style classes, `xlink:href="#a"` and Thai text.

No live API calls were made, `.env.local` was not read, and nothing was committed.

## 6. Residuals
Gate 1 residuals R-1..R-5 are unchanged. `tools.file.enabled` is seeded `off` (`core/settings/service.py:26`, asserted by `test_all_seeds_off`).

## 7. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` (neither exists). The team employee rules were used instead.

Audited working tree (uncommitted, on top of e926e79). md5 values:
- image.py a11cfb8a24d7547763a6686dcf4ae816
- adapter.py 244f34508ab495a83a12099d7c7549bb
- vision.py e034c034a67c028b0bd83a0658d0f956
- service.py 4ee188b8c10b50de451927a678301859
- engine.py 8b2838c615f3c93c2221b8c6ce24d498
- file/send/tool.py 9241af7a5710065e83796f84d2b4548c
- doc/create/tool.py 744dcebb7fd30324d323fbbba3cc78fd

Files in scope:
- `core/agent_tools/image.py`
- `core/provider/google/adapter.py`
- `core/tools_builtin/{vision,service,loader}.py`
- `core/settings/service.py`
- `core/agents/engine.py`
- `tools/file/send/tool.py`
- `tools/doc/create/tool.py`
- `tools/access.toml`
- `prompts/_fragments/images-and-files.md` and the 4 persona diffs
- `tests/test_image_ref.py`
- `tests/tools_builtin/test_file_send.py`

## Post-audit fixes (main thread, 2026-12-03)
- G2T080-01 fixed: any attribute containing `\` now goes through `_css_bad` (tools/file/send/tool.py). Tests: BYPASS "G2-01 fill/filter/mask css escape" (fail without the fix, verified).
- G2T080-02 fixed: a start tag while inside `<style>` is refused. Test "G2-02 element in style".
- G2T080-03 fixed: `_css_bad` refuses `image(` and `cross-fade(`; an XML declaration with a non-UTF-8 encoding is refused. Tests "G2-03 ...".
- G2T080-04 fixed: prompts/_fragments/images-and-files.md states the SVG shape rules (xmlns, no scripts/links/animation/external URLs).
- Tester DEF-02 fixed: filter primitives feTurbulence, feDisplacementMap, feMorphology, feTile, feComponentTransfer, feFunc{R,G,B,A} allowed (no URL-bearing attributes beyond the existing checks). Test GOOD "DEF-02 noise filter".
- Tester DEF-01 (Inkscape/sodipodi namespaces refused) kept by design (Gate 1 namespace allowlist).
