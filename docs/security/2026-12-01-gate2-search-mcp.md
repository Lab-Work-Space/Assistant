---
title: "Security Gate 2 — TASK-074 web search MCP (SearXNG)"
date: 2026-12-01
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-01-search-mcp-spec.md
gate1: docs/security/2026-12-01-gate1-search-mcp.md
---

# Security Gate 2 — TASK-074 web search MCP

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. New findings](#3-new-findings)
- [4. Fixes applied in this audit](#4-fixes-applied-in-this-audit)
- [5. Supply chain](#5-supply-chain)
- [6. Acceptance against the original request](#6-acceptance-against-the-original-request)
- [7. Pre-enable owner steps](#7-pre-enable-owner-steps)
- [8. Audited files (md5)](#8-audited-files-md5)

## 1. Verdict
**CONDITIONAL_APPROVE for macOS.** G1T074-01..06 and -10 are MET. -07 and -09 are MET in code; their live probes are owner steps to run before enabling (section 7). -08 is PARTIAL: the installed SearXNG venv is not yet scanned. There are no High or Critical findings. Two Low findings were fixed in this audit (G2T074-02, -03). The remaining Low findings do not block a macOS release. VPS enablement stays blocked by TASK-075 and G2T074-05.

Tests: the targeted MCP, install and artifact-check suites passed, `375 passed in 115.97s`, after the fixes.

## 2. Gate 1 conditions
| ID | Status | Evidence |
|---|---|---|
| 01 "*" means read | MET | `gateway.py` `role_ok` runs the artifact check first, then Praw, then `_star`/`_star_safe` (non-empty policy, read only, no dispatch, rules read only). `handle` refuses `not_allowed` when `_star(svc) and cls != "read"`. `policy.py parse_access` accepts "*" only when it stands alone. Tests: `test_mcp_search_gateway.py` `test_every_persona…`, `test_disabled_persona_refused`, `test_star_on_github_refused_for_non_head` (also `code_role_ok`), `test_star_with_empty_or_raised_policy_refused`, `test_call_time_class_must_be_read_under_star`. |
| 02 URL hook | MET | `gateway.py _search_after`: `json.loads` → shape check → `mask_obj` → a URL changed by masking is skipped → `check_url(raw)`, at most 10 URLs, only for `human_message`, only when `svc == "search" and not _art`. The child drops URLs over 2048 characters and serialises with `ensure_ascii=False`; `OUT_CAP` is 30,000. Tests: `test_urls_join_only_for_human_message_and_bad_ones_never` (all 8 vectors), `test_snippet_urls_never_join_and_secrets_masked` (`Bearer abc"}`), `test_task_assigned_and_artifact_join_nothing`, `test_hook_parse_shape_bounds_and_fallback`, `test_ten_max_thai_results_all_join_and_fit`. All of these drive the real Gateway, McpHost and child (rule 29). |
| 03 query egress | MET (PII: see G2T074-01) | `_query_ok` refuses Cc/Cf and anything the masker changes, raw or NFKC. It runs on `final` after `effective_args`. `Gateway.__init__` calls `add_exact` for every `MCP_*` value (`os.environ` via `ext.py:43`). Tests: `test_secret_shaped_or_hidden_queries_refused` (ghp, U+200B split, full-width, bidi), `test_configured_hostinger_token_refused_while_hostinger_stopped`. |
| 04 aliases | MET (owner chose the broad list, spec §8a) | `ALIASES["search"]`; `test_mcp_use_and_aliases_and_taint`. |
| 05 local_ports | MET | `host.py load_server` accepts 0-2 unique, non-bool ints in 1024-32767 and defaults to `()`. `_run` passes `()` for artifacts. `macos.py wrap` raises `sandbox_spec_invalid` when `wildcard_ok` is False, when `public_web` is set, or on bad values. `checks.RESERVED` gains "search". The port is 18888, not 8888. Tests: `test_load_server_refuses_bad_local_ports` (13 values), `test_macos_backend_refuses_unsafe_local_ports`, `test_macos_profile_has_the_port_only_when_set`, `test_local_ports_reach_only_the_listed_port_live`, `artifacts/test_checks.py::test_c3_reserved[search]` (reserved=∅, so `mcp/search/` is absent). |
| 06 child HTTP | MET | `server.py fetch`: `ProxyHandler({})` and `_NoRedirect`, `READ_CAP` 2 MiB, every exception maps to a fixed token. Tests: `test_redirect_is_not_followed` (no second request), `test_bad_answers_are_searxng_error` (100,000 nested `[`), `test_error_text_is_a_fixed_token_never_the_exception`, `test_proxy_env_is_ignored`. |
| 07 SearXNG hardening | MET in code; live probe P-SX4 pending (section 7) | `settings.yml`: `debug: false`, `image_proxy: false`, `favicon_resolver: ""`, `bind_address: 127.0.0.1`, `keep_only` engines, `formats: [json]`. At the PIN, `/image_proxy` and `/favicon_proxy` are protected only by an HMAC keyed with `secret_key` (`webapp.py:1023`, `favicons/proxy.py:133`). External bangs redirect (`webapp.py:687`), and the child refuses any 3xx. `app.run(host=bind_address)` (`webapp.py:1360-1374`). The unit's `ExecStartPre` refuses a secret shorter than 32 characters. The dev command gap is fixed (G2T074-03). |
| 08 supply chain | PARTIAL: `mcp/search/.venv` binary scan passes; the installed SearXNG venv scan is pending before enable; residual G2T074-05 | Full-SHA PIN with a `rev-parse` check, `--require-hashes --only-binary=:all:`, and `runuser -u searxng` (`install.sh` step 7b). `install_py` keeps both flags plus `--no-deps`. SearXNG runs from the checkout, so no setup.py runs on the host (a stronger form of `--no-deps`). The grype scan is in section 5. |
| 09 query never logged | MET in code; live P-SX2 pending | `test_marker_query_is_in_no_log_or_audit_row` captures the emitted `write_log` calls (`ELog`, rule 16) and the audit rows. No `write_log` call in `core/` carries args, input or query (grep). The unit sends stdout and stderr to null. The DuckDuckGo vqd cache keys are HMACs of the query (`engines/duckduckgo.py:229`), never the plain text. |
| 10 failure modes | MET | `test_slow_searxng_times_out_within_the_deadline_chain` (9 s fake, under 8.9 s), `test_closed_port_is_unavailable_at_once` (under 1 s), `test_searxng_down_is_service_error_with_token`, `test_gateway_rate_limit_per_service`. setup.md §10.9 item 5 notes the service-wide rate limit. |

## 3. New findings
- **G2T074-01 [Low] Owner record names no PII.** `_query_ok` lets email, phone and 13-digit Thai ID through. My probe confirmed it for `john.doe@acme.co.th`, `081-234-5678` and `1103700012345`. Spec §8a says "names" but names neither PII nor Brave, which is enabled (`settings.yml keep_only`), while setup.md §10.9 names both. Scenario: a persona searches a customer's phone number and it reaches four engines. Owner action: confirm that R-S1 covers PII and Brave, or ask backend for PII refusals. Owner: main thread / owner.
- **G2T074-02 [Low] Fixed. Unsanitised result `url`.** `shape()` cleaned the title, snippet and engine fields but not `url`. `check_url` accepts `https://a.example/x‮y`, a space and U+200B, so a bidi override could reach the model, be joined, and be echoed to Discord as a visually spoofed link. Owner: backend (fixed).
- **G2T074-03 [Low] Fixed. Dev start with an empty secret.** SearXNG takes `SEARXNG_SECRET=""` as is (`settings_defaults.py:96`) and starts, because `""` is not `ultrasecretkey`. The HMAC on `/image_proxy` then becomes forgeable, which allows SSRF from the Mac through DNS rebinding. The local-dev command had no length check, even though the `settings.yml` header said it did. Owner: devops (fixed in the doc).
- **G2T074-04 [Low] Tool description still says "Wikipedia"** (`server.py` `web_search` description), but the Wikipedia engine is dropped. The model is told about a source that does not exist. Fix: edit the description, re-dump, and update `tool_sha256` in `policy.toml`. Owner: backend.
- **G2T074-05 [Low] Recurring scan gap (VPS).** `employee-audit.service` does not scan `mcp/search/.venv` or `/opt/searxng/venv`. The SearXNG lock was resolved on Python 3.14/macOS, and its header defers re-resolution on 3.13/Debian to Gate 2. That could not be done offline. Both block VPS enablement only, which TASK-075 blocks anyway. Owner: devops.
- **Info.** `mcp/search/.venv` keeps pip 26.1.2 (GHSA-qwm4-qh6w-59xr, Medium, not loaded at runtime). An emoji ZWJ sequence (U+200D is Cf) is refused as `query_refused`; this is accepted by design. Gate 1's DNS-rebinding and local-user residuals are unchanged.

## 4. Fixes applied in this audit
1. `mcp/search/server.py shape()` now skips any URL that contains a category C or Z character. The tool hash is unchanged because only the body changed. Test first: `test_url_with_control_format_or_space_chars_is_dropped` failed, then passed. Thai paths still pass.
2. `docs/helper/local-dev.md`: the start command now refuses a secret shorter than 32 characters (`[ "${#SEC}" -ge 32 ] && …`).
3. `docs/helper/local-dev.md`: added a step to grype both Mac venvs with a fresh DB and a positive control before the first start (G1T074-08, rule 18). Before this, the scan step appeared only in the VPS path (setup.md §10.9 step 4).

## 5. Supply chain
grype 6.1.10 ran with the cached DB, built 2026-11-22. The age check was off and the run was offline.
- `dir:mcp/search/.venv`, installed binaries: only pip, rated Medium.
- The 29 packages in the `mcp/search` lock and the 35 packages in the SearXNG lock: no vulnerabilities.
- Positive control (`jinja2==2.10`, `requests==2.19.0`): High findings reported, so the scanner works.

Limits:
- The SearXNG lock was scanned from its pins, not from an installed venv.
- The SearXNG source at the PIN is not a package, so it was not scanned.
- Re-run with a fresh DB before enabling.

## 6. Acceptance against the original request
**ACCEPTED for macOS.** Every persona gets real-time open-web search through a self-hosted SearXNG on loopback, with no API key and no paid service (`server.toml`, `settings.yml`). Linux is deferred to TASK-075: the unit is installed but not started. The R-S1 and alias sign-offs are in spec §8a, with the gaps noted in G2T074-01.

## 7. Pre-enable owner steps
1. Run the live probes on the Mac instance:
   - P-SX4: `/image_proxy?url=…` without `h` returns 400.
   - `lsof -iTCP:18888 -sTCP:LISTEN` shows 127.0.0.1 only.
   - P-SX2: a marker query absent from the bot logs and audit_log.
2. Run a fresh-DB grype scan of the installed venvs.
3. Confirm G2T074-01.
4. Run `core.mcp dump search` after the G2T074-04 fix.

## 8. Audited files (md5)
```
220095197e3ec49f1801cfb96e8e4a0a core/sandbox/__init__.py
7ec92311424c5be571a1fd9d1642d2cf core/sandbox/macos.py
c3f2f0a0b1b7081d3b4ffe15a6caebf6 core/mcp/host.py
5639f32afae0b8154fc9eadb0bf2cf09 core/mcp/policy.py
cc413a06378970ddb69f30292fa2bbcd core/mcp/gateway.py
d9ea6d5b149dcfd5e74827aa307fb767 core/artifacts/checks.py
103791f3084e33e0a337e0082af92729 mcp/access.toml
24e6d7aa6acf0962a930779aea4d12d4 mcp/search/server.py
d958d8f77dd1a133d2d85e6590502786 mcp/search/server.toml
a323c6932a394c3624f2352ce5e23832 mcp/search/policy.toml
ce6dac2530e865a5f1e0df4dbad31bcf mcp/search/requirements.lock
9e1790c963586e5d0b3c0d545b59ab6a deploy/searxng/PIN
354279ae40dbc876799af974e053f65f deploy/searxng/settings.yml
d763c584c8711c98009d4419bb6597f8 deploy/searxng/requirements.lock
131effc762735ceab9d11baf1fdec9e7 deploy/searxng.service
05554ddb6b3b9f95a588042def8fb658 deploy/install.sh
2e694e31601742cc98ced9522890ed76 scripts/mcp-install.sh
80889b5d545e115b6ceccc1da7405865 docs/helper/local-dev.md
b54325f46ccc200f525741805bfcac22 docs/helper/setup.md
e083d844819a65d6e3d4522969ee7063 tests/test_mcp_search_server.py
e1cb438419af415412e68d16b13c0905 tests/test_mcp_search_gateway.py
9a0ccbd276532ca3b3d167ba658ecb6b tests/test_install_searxng.py
bd2a75623e25cd4c4b4b1bb82c33fc2c tests/test_mcp_configs.py
805bf3eab730daabd9b7a65e5c3f9868 tests/test_mcp_gateway.py
463986d7256cafdb69f2e1ab18946a03 tests/test_mcp_host_sandbox.py
cac5e5265050d58ef0e91d29f14f42ee tests/test_install_plan.py
```
