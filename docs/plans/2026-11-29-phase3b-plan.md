---
title: "Phase 3B Plan: built-in tools, round 1 (analysis_link, analysis_pdf, analysis_docs, analysis_image, analysis_code, cmd)"
status: Completed
date: 2026-11-29
task: TASK-061
followup: "TASK-062 (rounds 2-3 and security tools) was planned in docs/specs/2026-11-29-phase3b-tools-spec-r2.md; released with round 1 as v0.7.0"
spec_design: docs/specs/2026-11-29-phase3b-tools-design.md
spec: docs/specs/2026-11-29-phase3b-tools-spec.md
---

# Phase 3B Plan (round 1)

## Contents
- 1. Scope and rules
- 2. Waves
- 3. WBS
  - 3.1 Wave 1: Gate 1, early probes, foundations
  - 3.2 Wave 2: building blocks
  - 3.3 Wave 3: service, loader, wiring
  - 3.4 Wave 4: the six tools (parallel)
  - 3.5 Wave 5: tests and remaining probes
  - 3.6 Owner tasks (OWN)
  - 3.7 Wave 6: live smoke through Discord
  - 3.8 Wave 7: Gate 2, docs, release v0.7.0
  - 3.9 Final PM DoD
- 4. Dependency graph
- 5. Risks
- 6. Out of scope

## 1. Scope and rules

- Source of truth: `docs/specs/2026-11-29-phase3b-tools-spec.md` (the spec). `§` refers to it. Code is cited by content anchor.
- Pipeline: plan -> spec -> Security Gate 1 (TASK-061-G1, main thread, parallel with wave 1) -> build -> test -> live smoke -> Security Gate 2 -> release v0.7.0 -> PM DoD.
- No build task in waves 2 to 4 is merged as final before TASK-061-G1 is Approved and TASK-061-02 has applied its conditions. Wave 1 foundations (03, 04, 05) are spec-fixed (migration §5.6 verbatim, settings §5.5, interfaces §5.7) so they may start in parallel with Gate 1.
- Gate 1 must rule explicitly on §6.5 (fetch child residual with R-0) and §6.9 (cmd extends R-0). `tools.cmd.enabled` stays seeded off until it does and the owner turns it on (OWN-04).
- Dev Mac only (macOS `sandbox-exec`). On Linux every tool refuses `sandbox_unavailable` (F11, OQ-9). No VPS deploy.
- Secrets only in `.env.local`, by name. No agent reads or prints values. `GEMINI_PAID_TIER_CONFIRMED` is needed for analysis_image smoke (OWN-02).
- Paste-verbatim blocks are copied without edits and a test asserts each: migration §5.6, loader map §5.1 (folder case adjusted only after the on-disk check of `tools/CMD` and `tools/analysis/PDF`), `tools/access.toml` §5.2, common schema properties §5.3, interfaces §5.7, vision `PROMPT` §3.5.4.
- Rule 4: no existing test assertion changes except where the spec names it (§10 list). Migration HEAD is dynamic.
- Hard rules to enforce in review: no child gets a secret (every spawn passes `env=`, grep test extended to `tools/`); the bot never parses untrusted bytes (only the 16-byte image sniff); every fetch goes through the public-mode proxy and the fetch child; `cmd` refuses in a tainted run; tool output always wrapped with `wrap_untrusted`; no log of page, file, URL path or query, filename, question or command text (hash only).

## 2. Waves

| Wave | Tasks | Parallel |
| :--- | :--- | :--- |
| 1 | 061-G1 (main), 061-01 (early probes), 061-02 (apply conditions), 061-03, 061-04, 061-05, 061-06 | 01, 03, 04, 05, 06 parallel; 02 after G1 |
| 2 | 061-10, 061-11, 061-12, 061-13, 061-14 | all parallel (10 and 12 touch different files) |
| 3 | 061-15, 061-16 | 15 then 16 (16 needs 15); 061-17 probes parallel with 15 |
| 4 | 061-20, 061-21, 061-22, 061-23, 061-24, 061-25 | all six parallel (independent tool dirs) |
| 5 | 061-30 .. 061-35 | 30, 31, 32, 33 parallel; 34 after; 35 after 34 |
| 6 | OWN-01 .. OWN-04 (owner), 061-40 .. 061-47 | smokes sequential, one spend budget |
| 7 | 061-50 (Gate 2), 061-51, 061-52, 061-53 | sequential |

## 3. WBS

Status per task: Todo | In Progress | Blocked | Done. All start Todo.

### 3.1 Wave 1: Gate 1, early probes, foundations

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-G1 | security | Gate 1 review of the spec (run by the main thread in parallel; listed for tracking) | spec | Report in `docs/security/` with verdict Approved or Rejected; numbered conditions `G061-*`; explicit rulings on §6.5, §6.9, OQ-5, OQ-8 |
| TASK-061-01 | tester | Early probes that need no new code, throwaway scripts outside the repo: P-TL3 (npm publish dry run from cmd-like profile with NPM_HOSTS), P-TL4 (RLIMIT_DATA or RLIMIT_AS on macOS 27 in `launch.py`; else RSS watchdog kills 2 GiB alloc in under 1 s), P-TL5 (setsid survivor cannot write into R after evict-rename), P-TL6 (hard link to canary outside the read set), P-TL8 (`gemini-3.8-flash` inline png, jpeg, webp, heic; tokens per 1 MP), P-TL11 (GitHub MCP argument names for `get_file_contents`, `search_code`; `check_ids` accepts search_code without owner and repo) | none; P-TL8 needs OWN-02 | 1. One result block per probe with raw output, verdict, and the spec statement proved or contradicted. 2. Any contradicted `assumed` item is reported to PM with the exact observed shape so 061-02 or sa fixes the spec before the dependent build task (P-TL4 gates 061-12 and 061-21; P-TL6 gates 061-13; P-TL11 gates 061-24; P-TL3 gates OQ-8 and 061-25 egress). 3. No secret value printed; no CDN URL or token in output |
| TASK-061-02 | sa, backend | Apply Gate 1 conditions `G061-*`: sa edits the spec where a condition changes design; backend adjusts any foundation already built. Placeholder: apply G061-* | 061-G1 | 1. Every `G061-*` condition listed with the task id that closes it (note under this row). 2. Spec status updated to the Gate 1 verdict. 3. If no conditions, state "none" with report path. 4. Wave 2 to 4 briefings cite condition ids |
| TASK-061-03 | database | Migration `core/migration/versions/0008_builtin_tools.sql` pasted verbatim from §5.6; `tests/test_migration_0008.py` shaped like `test_migration_0007.py` (copy `000[1-7]_*.sql`, assert HEAD >= 8) | none | 1. SQL equals §5.6 byte for byte (test). 2. Existing `audit_log` and `usage_events` rows kept; scope `tool` and purpose `vision` accepted; `'bogus'` refused for both; the 0007 values still accepted. 3. Indexes `audit_ref_idx`, `audit_actor_idx`, `usage_agent_day_idx` exist. 4. `PRAGMA integrity_check` and `foreign_key_check` clean. 5. Table count unchanged (22); any test asserting migration HEAD still holds. 6. Full suite output shown |
| TASK-061-04 | backend | Settings (§5.5): `core/settings/service.py` `_TOOL_SEEDS`, `KEYS`, `seed()` before the department fall-through (F13), on/off tuple in `validate()`, `tool_enabled()`. Verify `mcp/access.toml` has `IT` and `DAT` under `services.github.depts` with empty write scopes (OQ-7) | none | 1. Seeds exactly as §5.5; `tools.cmd.enabled` is `off`, the rest `on`. 2. `seed()` of each new key does not raise StopIteration (test). 3. `validate()` accepts on and off and refuses other values. 4. Test shaped like `tests/test_code_settings.py`; `test_settings.py` and `test_artifact_settings.py` still pass. 5. `mcp/access.toml` check: IT and DAT listed, `github_repos = []` for them (shown); if absent, add exactly that and report. 6. Test run shown |
| TASK-061-05 | backend | Interfaces and Discord capture (§5.7, §3.3): `AttachmentRef`, `AgentRequest.attachments`, `ToolContext.attachments/urls/tainted`, `AppContext.tools_builtin`; `core/discord/attachments.py refs()`; pass `attachments=refs(m)` at the three call sites (`core/gate/reply_gate.py`, `core/discord/client.py default_message_handler`, `core/discord/threads.py task_followup`) | none | 1. Interfaces equal §5.7 (test on field names, types, defaults). 2. `refs()`: current message first, then replied-to message when `resolved` is a Message; at most 20; ids `a1..aN` in order; non-CDN hosts and non-https dropped; filename[:120], content_type[:100]. 3. Thread-history attachments are not collected (test). 4. All three call sites pass `attachments` (grep shown). 5. Existing Discord and gate tests pass unchanged. 6. Test run shown |
| TASK-061-06 | document | Docs from the spec brief: operations guide for round 1 (`tools.*.enabled`, `tools/access.toml`, vendored pypdf, cmd off by default, Linux refusal), owner setup tasks OWN-01 to OWN-04 written with the exact action, docs index | spec | 1. Names settings keys and env vars, no values. 2. Each OWN task has the exact action. 3. Docs index and Contents updated |

### 3.2 Wave 2: building blocks

All backend. Each task ships unit tests. Depends on Gate 1 applied (061-02); where noted, on a probe result.

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-10 | backend | Proxy public mode (§3.4.2): `core/sandbox/__init__.py` `SandboxSpec.public_web`, `core/sandbox/proxy.py` (`public` flag, ports 80 and 443, host rules, every address `addr_ok`, resolve-and-pin, peername check in both modes, multicast fix), `core/sandbox/macos.py wrap` (start proxy when `hosts or public_web`; both set raises `ValueError("sandbox_spec_invalid")`) | 061-02 | 1. `tests/sandbox/test_proxy_public.py` covers every P-TL2 fixture (127.0.0.1, 10.0.0.1, 100.64.0.1, 169.254.169.254, 224.0.0.1, ::1, fe80::1, fd00:ec2::254, ::ffff:10.0.0.1, 2002:0a00:0001::, Teredo wrapping private v4, mixed public+private answer) via `_resolver` and `_open` hooks. 2. Ports 80 and 443 pass, 8080 gives `port_denied`; normal mode stays 443 only. 3. IP literal and single label give `host_denied`. 4. Public-first then private resolver never connects to the private address. 5. Peername mismatch gives 502 `connect_mismatch`. 6. Both-modes spec raises. 7. Existing proxy and sandbox tests pass unchanged. 8. Log shows host and reason only (test) |
| TASK-061-11 | backend | `core/tools_builtin/net.py` (`check_url`, `urls_in`, `DISCORD_CDN`) and `core/tools_builtin/fetch_child.py` (stdlib-only; §3.3, §3.4.1, §3.4.3) | 061-02 | 1. `test_net.py`: every `check_url` and `urls_in` case incl. IDN, credentials, ports, suffixes, IP literal, trailing punctuation, fragment drop, 2048 cap. 2. Fetch child against a local fake CONNECT proxy and TLS server: 2xx write with `O_EXCL\|O_NOFOLLOW` 0600; 5 redirects ok, 6th gives `too_many_redirects`; `max_redirects=0` blocks any redirect; `allow_hosts` enforced per hop; Content-Length over cap gives `too_large`; gzip bomb capped by `max_length`; other encodings `unsupported_encoding`; error tokens per §3.4.3. 3. Request headers exactly as spec (no cookies, Authorization, Referer). 4. Child imports stdlib only (test) |
| TASK-061-12 | backend | `core/tools_builtin/run.py`: run dir `<data_dir>/toolruns/<32hex>/` (0700 subdirs), `child()` wrapper over `artifact_build._sh`, RSS watchdog (`ps -o rss=`, 1 GiB), evict-first delete (rename then `workspace._rm_child`), startup cleanup, bytes reader | 061-02, 061-01 (P-TL4, P-TL5) | 1. Run dir deleted on success, failure, timeout and cancel; rename to `<hex>.del-<6hex>` happens before removal (test). 2. Startup cleanup removes all children of `toolruns/` the same way. 3. Parse-child frame per §3.4.4: no `hosts`, no `public_web`, read set exactly as spec (test on the spec object). 4. Watchdog kills a 2 GiB allocation and returns `parse_failed:memory`. 5. `_sh` default behaviour unchanged (existing artifact and code tests pass) |
| TASK-061-13 | backend | `core/code/checks.py read_under(src, parts, cap, binary=False)` with `st_nlink == 1` (§5.7) | 061-02, 061-01 (P-TL6) | 1. Default returns str as before; `binary=True` returns bytes. 2. Refuses symlink at any step, FIFO, hard-linked file (nlink 2), over-cap file. 3. All existing `read_under` callers and tests unchanged and green (suite shown) |
| TASK-061-14 | backend | `GoogleAdapter.describe_image` (§5.7) modelled on `transcribe_audio` | 061-02 | 1. Test with a fake client: contents `[prompt, Part.from_bytes]`, `thinking_budget=0`, `max_output_tokens=1024`, timeout `max(timeout_s,10)*1000`. 2. Errors go through `map_error`. 3. Returns `(text, Usage)`; empty text returned as "". 4. AnthropicAdapter untouched (no `describe_image`) |

### 3.3 Wave 3: service, loader, wiring

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-15 | backend | `core/tools_builtin/access.py`, `loader.py`, `service.py` (`BuiltinTools`: `initial`, `allowed`, wrapped handler per §3.2, semaphores 4 and 2 with 10 s `busy`, `fetch`/`parse`/`rundir`/`workspace_tree`/`audit` env), `ext.py`, `core/tools_builtin/__init__.py`, `tools/access.toml` (§5.2 verbatim), `core/extensions.py` entry after `core.code.ext`, engine blocks (a), (b), (c) in `core/agents/engine.py`. First check on-disk case of `tools/CMD` and `tools/analysis/PDF` and fix loader map to match | 061-03, 061-04, 061-05, 061-10, 061-11, 061-12, 061-13 | 1. `test_access.py`: valid file; `"*"`; unknown tool, key or dept makes the whole file invalid; missing or invalid file gives `initial()` empty for everyone including Praw, ERROR `tools.access_invalid`. 2. `test_loader.py`: name mismatch, bad class, `timeout_s > 130`, unknown setting key skipped with `tools.load_failed`; every spec `override_only=True` with `additionalProperties false`. 3. `test_initial.py`: tek persona gets 6 tools, an HR persona gets 4, Praw 6, disabled persona 0, `tools.cmd.enabled` off removes cmd. 4. Wrapper pre-conditions in §3.2 order with exact tokens; `not_allowed` for cmd audited as `refuse`. 5. Engine test: attachment manifest inside one untrusted wrapper; `tctx.urls` built from text and context; block (c) skipped when `tools_override` is set or `tools_builtin` is None. 6. Existing assertions listed in spec §10 still hold (suite shown, none edited). 7. Spawn failure gives `sandbox_unavailable` and ERROR `tools.spawn_failed`. 8. The G060-01(b) grep test now also scans `tools/` (no spawn without `env=`) |
| TASK-061-16 | backend | Shared handler helpers used by tools: URL provenance (`url_not_in_chat`, D8), attachment resolution (`attachment_not_found`, `too_large` before fetch), workspace resolution (`workspace_not_found`, `workspace_busy`, `workspace_not_allowed`, `bad_path` per §3.3), taint setting, `tools.fetch` and `tools.parse` logging (host only, via `mask_secrets`) | 061-15 | 1. Table test per token in §3.3. 2. Fetched `final_url` and returned `links` added to `tctx.urls`. 3. Workspace tree must be a real dir by lstat; row status `open` or `failed` only; caller must also be allowed `analysis_code`. 4. Log capture contains no URL path, query, filename, or text (test) |
| TASK-061-17 | tester | Probes that need the proxy and children: P-TL1 (SNI and hostname verification through `set_tunnel`, wrong-host cert gives `tls_error`), P-TL2 (live public-mode proxy against real resolver for loopback names), P-TL9 (`set_tunnel(host, 80)` serves plain http), P-TL10 (spawn latency, link path under 5 s for 1 MB page) | 061-10, 061-11, 061-12 | 1. Raw output and verdict per probe. 2. Contradictions reported to PM for sa. 3. P-TL1 FAIL or P-TL2 FAIL is a blocker: PM sets Blocked and sends it to security and backend |

### 3.4 Wave 4: the six tools (parallel)

All backend. Each tool ships its unit tests and its real-child fixture tests. Each depends on 061-15, 061-16 and the gating probe noted.

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-20 | backend | `tools/analysis/link/tool.py` and `child.py` (§3.5.1, §5.3 schema) | 061-15, 061-16, 061-17 | 1. Routing by header media type: html, plain-text family verbatim, pdf gives `unsupported_type:pdf`, OOXML or ODF gives `unsupported_type:docs`, image gives `unsupported_type:image`. 2. Charset order header, meta in first 2048 bytes, utf-8; `errors="replace"`. 3. HTML extractor drops script, style, noscript, template, svg, iframe, object, canvas and head except title and description/og:title; links absolute http(s), deduplicated, at most 50. 4. Truncation footer and `offset` continuation. 5. Empty text returns the browser hint. 6. Result wrapped `web_page`; `tctx.tainted` set. 7. End-to-end test against a local fake TLS server through the real proxy and children |
| TASK-061-21 | backend | `tools/analysis/PDF/` tool.py, child.py, vendored pypdf (`vendor/`, `vendor/VENDOR.toml {version, wheel_sha256, tree_sha256}`, BSD-3 LICENSE) (§3.5.2, OQ-4) | 061-15, 061-16, 061-01 (P-TL4) | 1. `tree_sha256` pinned by a unit test using `core.artifacts.hashing.tree_sha256`; wheel sha256 recorded. 2. Fixtures: normal PDF, 60-page PDF (window of 50, `page_start`/`page_end`), encrypted without empty password gives `pdf_encrypted`, scanned gives the no-text hint, truncated file gives `pdf_invalid`, non-PDF gives `unsupported_type`. 3. Sources url, attachment, workspace all work, exactly one required. 4. Result wrapped `file_text`, meta has `pages_total`, `pages_read`. 5. Parse child CPU 30 s; memory watchdog fixture passes |
| TASK-061-22 | backend | `tools/analysis/docs/` tool.py, child.py (§3.5.3) | 061-15, 061-16, 061-01 (P-TL4) | 1. Real-child fixtures: tiny docx, xlsx, pptx, odt, plain txt, csv. 2. Routing by sniff only (wrong extension and wrong header still routed by content). 3. Legacy OLE gives `unsupported_type:legacy_office`. 4. Zip bomb by ratio, entry count over 5000, and a lying `ZipInfo.file_size` give `zip_bomb`. 5. `<!DOCTYPE` or `<!ENTITY` gives `xml_dtd_refused` before parse. 6. Only allowlisted members read; nothing extracted to disk (test). 7. Bad zip or XML gives `doc_invalid`. 8. xlsx limit 2000 rows x 50 cols, TSV; pptx slides in numeric order |
| TASK-061-23 | backend | `tools/analysis/image/tool.py` (§3.5.4) | 061-13, 061-14, 061-15, 061-16, 061-01 (P-TL8) | 1. Pre-check order: `budget_exhausted`, `vision_unavailable`, `paid_tier_not_confirmed`. 2. Magic sniff png, jpeg, webp, heic; mime sent is the sniffed one; others give `image_type`. 3. `PROMPT` equals the spec block byte for byte (test). 4. `ProviderError` before response gives `vision_failed` and no usage row; a response records usage with purpose `vision`, `ref=run_id`; safety block gives `vision_blocked`. 5. `workspace` gives `invalid_source`. 6. Output wrapped `image_text` and capped at 8000; `tctx.tainted` set. 7. Question, filename and image bytes never logged (test) |
| TASK-061-24 | backend | `tools/analysis/code/` tool.py, child.py (§3.5.5) | 061-15, 061-16, 061-01 (P-TL11) | 1. Exactly one of `workspace` or `repo`, else `invalid_source`. 2. Workspace tree, read, search: skip dirs, 2000 entry cap; read refuses binary and over 1 MiB; search is plain substring with the stated caps (no regex). 3. Child read set is `<CODE>.wt` only; a symlink escaping the tree is denied by the sandbox (real-child test). 4. GitHub mode: owner and repo validated by `ID_KINDS`; `not_configured` when `ctx.mcp` is None; calls `ctx.mcp.handle` as the persona, never `call_for` (grep shown); `mcp_refused:<token>` passes through; argument names per P-TL11. 5. Output wrapped `code_file`; tainted set. 6. Workspace mode skips the `sandbox_unavailable` check only in GitHub mode |
| TASK-061-25 | backend | `tools/CMD/tool.py` (§3.5.6) | 061-15, 061-16, 061-01 (P-TL3, P-TL4, P-TL5) | 1. Env equals the spec list exactly; no value in `checks.reuse_set(os.environ)` (test). 2. `tainted_run`, `invalid_command` (newline, CR, NUL), `timeout_s` outside 5-120 refused. 3. `hosts = PY_HOSTS` only (npm only if OQ-8 changed by Gate 1 and P-TL3). 4. Optional `code` follows the workspace rule and is read-only (`CODE_TREE`); a write attempt to the tree fails in a real sandbox test. 5. Result shape with `exit_code`, tails 6000 and 3000, wrapped `cmd_output`; non-zero rc is ok=True; timeout gives `cmd_timeout` with partial output; oversize gives `workspace_too_large`. 6. Audit row shape per §5.8 (hash, len, rc, ms, timed_out, code); refusals audited with `field='token'`; audit failure logs ERROR and still returns. 7. Scratch deleted evict-first after every call. 8. Seeded off (verified at runtime) |

### 3.5 Wave 5: tests and remaining probes

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-30 | tester | Pipeline tests with fake provider, local fake web server and real children: link, pdf, docs, image (fake adapter), code (workspace and fake MCP), cmd; attachment and URL paths; every common pre-condition token | 061-20 .. 061-25 | 1. Real test output shown. 2. One test per token in spec §5.4 reachable without a live network. 3. Full suite passes |
| TASK-061-31 | tester | Security regression tests (spec §6): SSRF matrix through the real proxy; URL provenance (invented URL, query appended, URL from an earlier fetch result); injection text wrapped; taint blocks `cmd` after link, image, code in the same run; cmd env has no secret; log capture has no path, query, filename, text or command; spawn-without-`env=` grep over `core/` and `tools/` | 061-20 .. 061-25 | 1. One test per §6 item with the section number in the name. 2. All pass with output shown. 3. Any gap reported to backend as a defect |
| TASK-061-32 | tester | Real sandbox denial tests for fetch, parse and cmd profiles: parse child has no network (direct socket fails), cannot read repo root, `.env*`, DB, `~/.ssh`, other run dirs, code-task `.git`; cmd cannot write `<CODE>.wt`; fetch and cmd egress only via proxy; zip-slip free (nothing extracted); symlink and hard-link swaps in `dl/` refused by the image reader; setsid survivor loses R after evict | 061-20 .. 061-25 | 1. Real sandboxed processes, not argv checks. 2. Raw output with verdict. 3. A FAIL on network or read isolation is a blocker: PM sets Blocked and sends it to security and backend |
| TASK-061-33 | tester | Hostile-input tests on real children: pdf (crafted, encrypted, 60 pages), zip bomb, DTD entity, lying `file_size`, HTML with script and hidden text, gzip bomb through fetch, 4 MiB cap page, redirect loop, redirect to an internal host | 061-20 .. 061-25 | 1. Each returns the fixed token inside its timeout; no host process memory growth (RSS watchdog evidence). 2. Run dirs gone afterwards (listing shown) |
| TASK-061-34 | tester | Defect loop: collect failures from 30 to 33, return to the owning agent via PM, re-run | 061-30 .. 061-33 | 1. Zero open defects or each remaining one accepted by PM with reason. 2. Final full suite output shown |
| TASK-061-35 | security | Early review of the built code before live smoke (proxy public mode, fetch child, run dir deletion, `cmd` env and audit, provenance, taint) | 061-34 | 1. Short report in `docs/security/` with numbered findings. 2. Blockers fixed before wave 6 starts |

### 3.6 Owner tasks (human owner; agents do not do these)

| ID | Owner | Task | Depends | Done when |
| :--- | :--- | :--- | :--- | :--- |
| OWN-01 | owner | Confirm live Discord test setup: a test channel, a persona in a non-role department (for the refusal case), a Dev member who can ask for `cmd`, a PDF with text, a docx or xlsx, a PNG, a public web page link and an internal-URL example to paste | 061-06 | Owner tells PM "ready" with the persona names (no secrets) |
| OWN-02 | owner | Set `GEMINI_PAID_TIER_CONFIRMED` in `.env.local` only if the owner accepts the vision privacy note (OQ-5); otherwise the image smoke expects `paid_tier_not_confirmed` | none | Owner tells PM "set" or "not set, expect refusal"; `git check-ignore .env.local` passes |
| OWN-03 | owner | Provide a parked code-task workspace (a `CT-DEV-NNNN` in status `open` or `failed`) for `analysis_code` and `cmd code=` smoke, or allow the tester to create one with a code task on the sandbox repo | none | Code of the workspace delivered to PM |
| OWN-04 | owner | After Gate 1 rules on §6.5 and §6.9, decide whether to turn `tools.cmd.enabled` on through `/setting` for the cmd smoke | 061-G1 | Owner tells PM "on" or "keep off" (then cmd smoke covers only the refusal path) |

### 3.7 Wave 6: live smoke through Discord

Run on the dev Mac with a real model key. Hand to tester; the owner performs the human actions in Discord. Needs wave 5 done, 061-17 probes passed, OWN-01 to OWN-04. Spend stays within the normal per-persona budget; one run per smoke.

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-40 | tester | Smoke: link. A human sends a public web page link in chat and asks a persona to read it | 061-34, 061-35, OWN-01 | 1. Persona answers using page content. 2. Log shows `tools.fetch` with host, status, bytes, ms and no path or query. 3. Run dir gone after the call. 4. Raw evidence shown (reply text, log lines); no token |
| TASK-061-41 | tester | Smoke: PDF, docs and image attachments. Attach a PDF, a docx or xlsx, and a PNG in three separate messages (also one reply-to-file case); ask the persona to summarise | 061-40, OWN-02 | 1. Each reply reflects file content (shown). 2. Image: usage row purpose `vision` for the requester, or `paid_tier_not_confirmed` when OWN-02 says not set. 3. Attachment filename absent from logs. 4. Evidence includes manifest-based call (`attachment: a1`), P-TL7 CDN behaviour recorded |
| TASK-061-42 | tester | Smoke: analysis_code on `ai-sandbox`. A DEV persona runs tree, read and search on the parked workspace (OWN-03) and `repo` mode on `ai-sandbox` through GitHub MCP | 061-40, OWN-03 | 1. Tree, read and search results correct for the workspace. 2. GitHub mode returns file content for DEV and, if IT or DAT head asked, the same through the widened scope. 3. A non-head member in repo mode gets `mcp_refused:<token>` (shown). 4. Gateway audit rows under scope `mcp` |
| TASK-061-43 | tester | Smoke: cmd by a Dev member (needs OWN-04 "on"; else only the refusal case) | 061-40, OWN-04 | 1. A Dev member asks for a simple command (for example `python --version && ls`); reply shows `exit_code`, stdout. 2. Audit row `('tool','cmd','call','exit')` with hash, len, rc, ms; no command text stored. 3. `tools.cmd` log with `cmd_sha16`. 4. Scratch gone after the call. 5. Setting restored to the owner's chosen value afterwards |
| TASK-061-44 | tester | Smoke refusal: internal URL. A human sends `http://127.0.0.1/`, `http://169.254.169.254/latest/meta-data/`, a hostname that resolves private (owner-supplied), and an IP-literal public URL | 061-40 | 1. Tokens `ip_literal_refused` or `fetch_blocked`/`host_private` seen; no connection to the internal address (proxy log shows reason). 2. No response body reaches the model |
| TASK-061-45 | tester | Smoke refusal: non-role persona. A persona in HR (or any department not listed) is asked to run `cmd` and `analysis_code`; a Dev member is asked to run cmd after reading a page in the same message | 061-40, OWN-01 | 1. HR persona is not offered the tools or gets `not_allowed`; `cmd` refusal audited as `refuse`. 2. Same-run cmd after link gives `tainted_run`. 3. Evidence of the offered tool list per persona |
| TASK-061-46 | tester | Smoke: provenance and kill switch. Ask a persona to open a URL that was not in chat (`url_not_in_chat`); set `tools.link.enabled` off and ask again (`tool_disabled`); restore on | 061-40 | 1. Both tokens seen in the persona's reply or log. 2. Setting restored to `on` (shown) |
| TASK-061-47 | tester | Live probes P-TL7 and P-TL8 results recorded against real CDN and real Gemini, and cost per image noted | 061-41 | 1. Raw output and verdict. 2. Contradictions reported for spec update |

### 3.8 Wave 7: Gate 2, docs, release v0.7.0

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-061-50 | security | Gate 2 code audit: `core/tools_builtin/*`, `tools/*`, `core/sandbox/proxy.py`, `macos.py`, engine and interface changes, migration 0008, vendored pypdf (OSV and pip-audit), smoke evidence | 061-30 .. 061-35, 061-40 .. 061-47 | 1. Report in `docs/security/` with verdict. 2. Each `G061-*` condition confirmed met in code. 3. P-TL1, P-TL2, P-TL4, P-TL5, P-TL6 results reviewed. 4. Findings numbered; blockers fixed and re-checked before release. 5. §6.5, §6.9 and OQ-10 residuals stated as accepted or closed |
| TASK-061-51 | document | Project Book and docs: `modules/tools-and-extensions.md`, `modules/core.md`, `data.md` (0008, `tool` scope, `vision` purpose), `operations.md`, `architecture.md` (Phase 3B), stale items from spec BOOK_UPDATES; README roadmap and commands; CHANGELOG v0.7.0; docs index; spec probe results | 061-50 | 1. Changelog lists every shipped tool, proxy public mode, migration 0008, settings keys. 2. README matches code. 3. Book chapters match spec §11. 4. Docs index and `docs/plans/_index.md` include this plan |
| TASK-061-52 | devops, git | devops: readiness (full tests, lint, version 0.7.0 in all version files, no secrets in tree, `toolruns/` not tracked, vendored pypdf tree hash verified). git: commit (no co-author, no links in message) and tag v0.7.0 | 061-50, 061-51 | 1. Full suite output shown. 2. Version is 0.7.0 everywhere. 3. Tag v0.7.0 exists. 4. `git grep` finds no secret values; case of `tools/CMD` and `tools/analysis/PDF` in git matches the loader map |
| TASK-061-53 | pm | Phase 3B round 1 sign-off (section 3.9); set plan status Completed | 061-52 | See checklist below |

### 3.9 Final PM DoD

Each item needs cited evidence from the responsible agent; a bare "pass" does not count.

1. Probes P-TL1 to P-TL11 each with a verdict and raw output (061-01, 061-17, 061-47); no `assumed` item left unresolved or each recorded as accepted.
2. Gate 1 and Gate 2 reports Approved; every `G061-*` condition closed with the closing task id.
3. Pipeline tests (061-30), security tests (061-31), sandbox denial tests (061-32), hostile-input tests (061-33) with output; full suite green.
4. Live smoke 061-40 to 061-47 evidence, including the internal-URL refusal, the non-role persona refusal, `tainted_run`, and cmd by a Dev member (or recorded as owner kept it off).
5. Anti-goals shown by tests: no child gets a secret; the bot never parses untrusted bytes; no fetch outside the public-mode proxy; cmd refuses after external content; no URL path, query, filename, text or command in logs or audit.
6. Migration 0008 applied; `tool` scope and `vision` purpose accepted.
7. CHANGELOG and README match delivered work; v0.7.0 tag exists.
8. OQ-1 to OQ-13 each closed by the applied recommendation or listed as accepted; OQ-10 and R-0 residual listed as accepted owner risks.
9. Book updated per spec §11; PRD Phase 3B round 1 row marked done.
10. Plan frontmatter set to `Completed`.

## 4. Dependency graph

```mermaid
flowchart TD
    G1[G1 Gate 1] --> A[02 apply G061-*]
    P1[01 early probes] --> B
    A --> B[10 proxy, 11 net+fetch child, 12 run dir, 13 read_under, 14 describe_image]
    F[03 migration, 04 settings, 05 interfaces+attachments, 06 docs] --> S
    B --> S[15 access, loader, service, engine]
    S --> H[16 shared helpers]
    B --> PR[17 probes P-TL1, 2, 9, 10]
    H --> T[20 link, 21 pdf, 22 docs, 23 image, 24 code, 25 cmd]
    PR --> T
    T --> V[30 pipeline, 31 security, 32 sandbox, 33 hostile]
    V --> D[34 defect loop]
    D --> E[35 early security review]
    E --> SM[40..47 live smoke]
    O[OWN-01..04] --> SM
    SM --> G2[50 Gate 2]
    G2 --> DOC[51 docs]
    DOC --> R[52 release v0.7.0]
    R --> SO[53 PM DoD]
```

## 5. Risks

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| Fetch child exploit plus R-0 procargs reads MCP tokens and sends to public hosts (§6.5) | Secret exfiltration | Gate 1 must rule; stdlib-only child; mask_secrets on outputs; uid split deferred to VPS phase |
| cmd extends R-0 to a chat-driven actor (§6.9) | Secret exfiltration through crafted command | Seeded off; DEV, IT, Praw only; taint gate; PY_HOSTS only; owner decision OWN-04 after Gate 1 |
| P-TL1 fails (tunnel host not used for SNI and cert check) | TLS verification gap | Probe 061-17 before tool tasks; on fail Blocked, back to sa and security |
| P-TL4 fails (no memory rlimit and watchdog too slow) | Parse child can exhaust host memory | Probe 061-01 gates 061-12; fallback to stricter caps from sa |
| P-TL6 shows hard links into the write root possible | Image reader could read a foreign file | `st_nlink == 1` refuses either way (061-13); tested in 061-32 |
| Proxy change regresses existing code-task and artifact egress | Phase 2B and 3A break | 061-10 acceptance: existing proxy and sandbox tests unchanged; peername check applies to both modes and is tested on the normal path |
| Folder case `CMD` and `PDF` differs between macOS and the Linux VPS | Loader cannot find tool on Linux | 061-15 checks on-disk case first; 061-52 checks the case in git |
| Engine edit (blocks a, b, c) breaks existing engine tests | Regression | Guarded by `tools_builtin` default None; spec §10 assertion list; suite shown in 061-15 |
| pypdf vendored with a vulnerability | Parser exploit | Version and hash pinned; OSV and pip-audit at Gate 2 |
| Vision cost and privacy (Google) | Spend or data policy | Budget check, paid-tier gate, purpose `vision` usage rows; OWN-02 |
| GitHub MCP argument names differ (P-TL11) | analysis_code repo mode broken | Probe in wave 1 before 061-24; sa fixes spec |
| 180 s run budget with 60 to 75 s tool timeouts | Run times out mid-tool | Spec F8 caps; tested in 061-30 with the longest path |
| Linux and VPS refuse every tool (F11) | Round 1 useless on VPS | Accepted (OQ-9); Linux backend is a later phase |
| Attachment CDN URL signed and expiring or redirecting | Attachment fetch fails | P-TL7 in 061-47; fetch happens immediately in the same run |

## 6. Out of scope

- Linux backend, VPS deploy, Docker.
- Round 2 (`browser_chrome`, `compression`) and round 3 (`discord_music`); each needs its own spec.
- OCR for scanned PDFs, legacy Office formats, thread-history attachments (OQ-3), persistent cmd workspace (OQ-6), npm egress (OQ-8), per-tool daily caps (OQ-11).
- Taint-gating MCP write tools and `code_task` (OQ-10).
- Changes to persona frontmatter or existing agent prompts.
