---
title: "Security Gate 2 — TASK-077 design study (browser design action, analysis_video)"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-02-gate1-design-study.md
spec: docs/specs/2026-12-02-design-study-spec.md
---

# Security Gate 2 — TASK-077 design study

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions G1T077-01..09](#2-gate-1-conditions-g1t077-0109)
- [3. New findings G2T077-NN](#3-new-findings-g2t077-nn)
- [4. Music R-M1 re-clear](#4-music-r-m1-re-clear)
- [5. Accepted deviations](#5-accepted-deviations)
- [6. Owner enable checklist (S1-S5 and CVE checks)](#6-owner-enable-checklist-s1-s5-and-cve-checks)
- [7. Missing context](#7-missing-context)
- [8. Audited files (md5)](#8-audited-files-md5)

## 1. Verdict
**CONDITIONAL_APPROVE for commit with both switches off** (`tools.browser.enabled`, `tools.video.enabled` seeded `off` in `core/settings/service.py _TOOL_SEEDS`). G1T077-01..09 are met. Two Low findings were fixed in this audit (G2T077-01/02). Neither switch may be enabled until every row of section 6 is done. No Critical, High or Medium finding is open.

Tests run after the fixes: `tests/video tests/browser_design tests/artifacts/test_card_taint.py tests/tools_builtin/test_stage6_guards.py tests/acceptance_tools/test_stage6_task065.py`: 147 passed.

## 2. Gate 1 conditions G1T077-01..09
| ID | Status | Evidence (content anchor) |
| :--- | :--- | :--- |
| 01 | MET | `child.py`: `EXTRACT_CALL = "(mode) => JSON.stringify(("`; `_raw` "type(r) is not str or len(r) > MAX_RAW" before `json.loads`; `_SHAPE` allowlist via `_d` "unknown keys are dropped"; `_n` "bool is not a number"; `_depth_ok` iterative; `_s` strips `_BAD` Cc/Cf/Cs/Co/Cn; host `tool.py _design_checked` re-runs `_child().clean` plus the 32768 B check. Mode is an `evaluate` argument. |
| 02 | MET | `child.py _context` applies downloads/service workers/permissions/route/popup closer to all three contexts; mobile `mp.goto(cfg["url"]`; compose `java_script_enabled=js and not compose`, `offline=True`, route `("data",)`; `compose_html` fixed template, labels fixed. |
| 03 | MET | `ytdl.download` "fsize_mb or math.ceil(max_bytes / (1 << 20)) + 1", `cpu_s or min(timeout, 240)`; music pins 210/240/300; post-download `s.st_size > max_bytes` -> `video_source_failed:too_large`; `dl_child` `cfg.get("video") is True`. |
| 04 | MET | src is `rd.dl/body` or `src.<ext>`; `read=(ff, src)`; `read_dl(rd, "meta.txt", MAX_META + 1)` then `len(meta) > MAX_META`; ≤48 times, non-decreasing, ≤600; `int(gap_s)` only variable in the filtergraph. |
| 05 | MET (build) | `ffmpeg_args.CODECS` has no mpeg4/vp8. R-V1 sign-off is an enable item (S3). |
| 06 | MET | `service.py request` stores `{**needs, "_tainted": True}` when `ctx.tainted`; REQUEST_SCHEMA `needs` `additionalProperties: False`; `_card` appends `TAINT_LINE`; `CUT_MARK` on cut excerpts. Traced: `ctx` is the live `ToolContext`; a later turn starts tainted when its context holds a tainted persona reply (`reply_gate.py` `start_tainted=bool(att) or any(t ...`). The job payload carries the raw `needs`, and only `_card` reads `_tainted`. |
| 07 | MET | `video/tool.py _describe` fills `VIDEO_PROMPT.format(...)` from numbers; `vision.describe` `(prompt or PROMPT) + question[:500]`. |
| 08 | MET | `test_leak_canaries_in_emitted_log_lines` in `tests/video/test_video_tool.py` and `tests/browser_design/test_host_design.py` capture real logging. |
| 09 | MET | both tools set `tctx.tainted = True` before vision; `video_study`/`web_page` wrappers; `MAX_OUT` 30000, `MAX_TRANSCRIPT` 8000; no sink; page loop -> child timeout 85 s -> `nav_timeout` (`test_page_script_loop_is_the_child_timeout_nav_timeout`). |

## 3. New findings G2T077-NN
- **G2T077-01 [Low] FIXED.** `child.py clean`: `math.isfinite(10**400)` raises `OverflowError`, which escaped "except (ValueError, TypeError, RecursionError)". A page (or a forged child line) with a 400-digit integer gave an unhandled exception instead of `design_extract_failed` (global rule 10). Fix: `OverflowError` added to that tuple; probe `clean({"v": 10**400})` -> `design_extract_failed`. Owner: tester to add the probe as a test.
- **G2T077-02 [Low] FIXED.** `video/tool.py _run`: "dur = d or None" kept a NaN or negative duration from the yt-dlp child (`dl_child` match filter lets NaN through). With no audio track, `math.ceil(nan / 40)` raised `ValueError`; a negative value forced full decode. Fix: `dur = d if 0 < d <= fa.MAX_S else None`. Music is untouched (it discards the duration). Owner: tester to add a NaN/-5 duration test.
- Checked, no finding: deeply nested child stdout (`json.loads('['*100000 + ']'*100000)`) parses without RecursionError, and a non-dict is refused in `_browse` and in `ytdl.download`.
- **G2T077-03 [Info] OPEN, enable item.** No operations doc names `analysis_video`, R-V1, or that enabling the browser also enables the paid `design` action (G1T077-05 acceptance and G1T077-10). Owner: document.

## 4. Music R-M1 re-clear
**RE-CLEARED on the md5 tree in section 8.** `dl_child.py`: the only change is `fmt`; music path (`video` absent) is still `"bestaudio/best"` with identical `opts`. `music/tool.py _prepare` calls `ytdl.download(..., max_s=MAX_S, max_bytes=MAX_DL, timeout=300, fsize_mb=210, cpu_s=240)`: same argv, env, `read=`, `rules="deno"`, `public_web`, token-on-stdin, error-token regex and src checks as the removed `_download`. The `music_` prefix replace is a no-op for music. The pin to 0ab4c6a in Gate 2 TASK-065 §9 is superseded by this report.

## 5. Accepted deviations
- EXTRACT_JS mode as an `evaluate` argument: required by G1T077-01.
- Format `[protocol^=http][protocol!*=dash]`: stricter than G1T077-03b (`^=http` also matches `http_dash_segments`).
- `ytdl` optional `fsize_mb`/`cpu_s`: only music pins them; video derives 101 MiB / 45 s.
- Silent clips with unknown duration use keyframes mode: bounded by the 25 s/40 s CPU frame child; no new reach.

## 6. Owner enable checklist (S1-S5 and CVE checks)
CVE status: local `grype` has no DB (`grype db status`: invalid); it was not downloaded (no network commands from the gate). A web advisory pass only was done; treat every CVE row as **OPEN**.

| Switch | Item | Status |
| :--- | :--- | :--- |
| browser | S1: owner signs R-B1/R-B2, or the worker uid split is done | OPEN |
| browser | G2T062-05/-07 re-confirmed on the release commit | OPEN |
| browser | CVE: chrome-headless-shell 159.0.8154.6 vs the latest Chrome stable desktop release notes (web pass found no 159 notes yet; Chrome 154-156 each fixed Critical bugs). If any newer stable release fixes a Critical/High bug, bump Playwright first | OPEN |
| browser | CVE: Playwright driver Node v26.13.1. The October 2026 Node security release (26.12.1, High TLS and Brotli fixes) is older, so it looks covered. Confirm that nodejs.org lists no later 26.x security release | OPEN |
| browser | operations doc: enabling the browser enables paid `design` (screenshots go to the vision provider) (G2T077-03) | OPEN |
| video | S2: R-M1 extended to `analysis_video` (generic extractor reaches any public https link from chat) | OPEN |
| video | S3: R-V1 (an ffmpeg exploit plus R-0 can write secrets into frames that vision transcribes) | OPEN |
| video | S4: privacy. Frames and transcripts of colleagues' attachments go to paid-tier Gemini/Claude | OPEN |
| video | S5: copyright and site terms for downloads | OPEN |
| video | CVE: ffmpeg 9.1 (Martin Riedl). The web pass found 2026 advisories for ≤9.0.x (DASH demuxer, CFHD, MagicYUV, PGS). None are in `FORMATS`/`CODECS`, and none were tied to 9.1. Run `grype`/`osv-scanner` with a fresh DB, or check the ffmpeg.org security page for 9.1.x | OPEN |
| video | P-VD1..3 recorded in the spec or plan (backend reports OK) | OPEN (record) |
| video | VPS: `not_installed:ffmpeg` until TASK-075 plus a Linux ffmpeg pin; re-check the bwrap rules | OPEN |

## 7. Missing context
- `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` do not exist.
- No grype vulnerability DB is present locally.

## 8. Audited files (md5)
Taken at the end of review, after the G2T077-01/02 edits.
```
60b58a274bf956dc0d84cf6f66750e76 core/tools_builtin/ytdl.py
0f08397c75e8a8f9ce78a49948124769 tools/analysis/video/tool.py
78a0d7ae78643a491ecd23983997c54e tools/analysis/video/ffmpeg_args.py
b1ffb9ec4a8541bac2bb11d393edd2e4 prompts/_fragments/design-study.md
f6ffeac214321a3dcd3c2082b1780238 tools/browser/chrome/child.py
1b3c5f6bef29ef6d7b6fd5733616a307 tools/browser/chrome/tool.py
c5b718df336ceff03157f533524aee72 tools/discord/music/tool.py
e986cf73e548763671d45ec898d9ce30 tools/discord/music/dl_child.py
f88c798a0256a6cf65a4027aacd8eb36 tools/analysis/audio/tool.py
47a894e49ff946d5ee62622a085815ec core/tools_builtin/audioconv.py
8badfb6c082cd3e8e572075f27617969 core/tools_builtin/vision.py
38713c2174aec71f49a71cdaf91d739c core/tools_builtin/loader.py
2cfdad04e58d094b77fd11dcdbf66ef1 core/settings/service.py
4404694b21d4894c67d9afe4755ee318 core/artifacts/service.py
befb23159af703883ad634ffb77269c3 core/artifacts/tools.py
3ae11feadfc0c172b5aeb0192215e747 tools/access.toml
```
