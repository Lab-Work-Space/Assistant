---
title: "Security Gate 1 — TASK-074 web search MCP (SearXNG)"
date: 2026-12-01
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-01-search-mcp-spec.md
design: docs/specs/2026-12-01-search-mcp-design.md
prior: docs/security/2026-11-24-gate1-task040.md, docs/security/2026-11-30-gate1-task063.md
---

# Security Gate 1 — TASK-074 web search MCP

## Contents
- [1. Verdict](#1-verdict)
- [2. Facts checked in code](#2-facts-checked-in-code)
- [3. Domain results](#3-domain-results)
- [4. Conditions G1T074-01..10](#4-conditions)
- [5. OQ-3 decision (snippets)](#5-oq-3-decision-snippets)
- [6. Owner sign-offs](#6-owner-sign-offs)
- [7. Notes for Gate 2 and TASK-075](#7-notes-for-gate-2-and-task-075)

## 1. Verdict
**CONDITIONAL_APPROVE.** Build may start on macOS once G1T074-01..10 are written into the spec and built test-first. No finding is rated High. The design keeps page fetching on the existing `analysis_link` → `net.fetch` → EgressProxy path. The MCP child reaches only one loopback port. The run is tainted. Queries are not logged. Enabling search needs the owner to sign off R-S1 (section 6).

## 2. Facts checked in code
| # | Fact | Anchor | Consequence |
|---|---|---|---|
| F1 | `classify` can raise a tool's class at call time through `dispatch` map values and raise-only `rules`. | core/mcp/policy.py `classify` "for r in tp.rules:  # raise-only" | A policy class of `read` is not proof that the call will be read (G1T074-01). |
| F2 | `role_ok` checks artifacts first, then Praw, then the dept head. `offer_service` offers every class in `OFFER_CLASSES`. | core/mcp/gateway.py `role_ok`, `offer_service` | A "*" grant widens access to every class the policy lets through (G1T074-01). |
| F3 | `analysis_link` already adds up to 50 page links to `tctx.urls`. `net.fetch` adds `final_url`. Both happen whether or not the run is tainted. | tools/analysis/link/tool.py "tctx.urls.update(links)"; core/tools_builtin/net.py `fetch` "urls.add(check_url(" | Search result URLs belong to the same provenance class as crawled links. They widen provenance only a little (G1T074-02). |
| F4 | `check_url` refuses IP literals in every numeric form, single-label hosts, `localhost`/`.local`/`.internal`/`.lan`/`.home`/`.arpa`, userinfo and non-default ports. `proxy.addr_ok` refuses non-global addresses at connect time. | net.py `check_url`; core/sandbox/proxy.py `addr_ok` | A smuggled `http://127.0.0.1:8888/`, `http://intranet/` or `http://x:8888/` never joins. A public name that resolves to a private address is stopped by the proxy. |
| F5 | The `Bearer\s+[^\s*][^\s]*` regex consumes JSON quotes and braces. | core/functions/logs/masking.py `_REGEXES` | Running `mask_secrets(text)` before `json.loads` lets one snippet containing "Bearer x" break parsing (G1T074-02). |
| F6 | `set_exact` registers only bot secrets. MCP `from` secrets are added (`add_exact`) only when that service's session starts. Hostinger tokens have no regex. | core/config.py `_secret_values`; core/mcp/host.py `_session` "add_exact(v)" | `query_refused` misses the Hostinger token unless Hostinger has started (G1T074-03). |
| F7 | Artifact `ServerConfig` is built directly as `sandbox={"hosts", "write"}`, with no `local_ports` key. `checks.RESERVED` lacks "search". The only reservation is the `mcp/search/` directory (`reserved_dirs`). | core/artifacts/service.py "sandbox={\"hosts\": list(g[\"hosts\"]), \"write\": []}"; core/artifacts/checks.py `RESERVED` | `cfg.sandbox["local_ports"]` must default safely. An artifact named "search" must be impossible (G1T074-05). |
| F8 | `_shape` caps successful output at `OUTPUT_CAP` = 32,000 and truncates in the middle of the text. | core/mcp/host.py `_shape` | 10 results with Thai text under `ensure_ascii=True` can exceed the cap. Truncated JSON means no URLs join (G1T074-02). |
| F9 | `ToolContext.urls` is a mutable `set`. The MCP handler receives the same `ctx` that `ToolService.url_ok` reads. | core/interfaces.py `ToolContext`; gateway `_spec` handler | The design works as specified. |
| F10 | Child stderr goes to /dev/null. `mcp.call` logs carry no arguments. A refusal writes an audit row that holds only the 16-hex args hash. | host.py `_run` "errlog"; gateway `_refuse_audit`, `_audit` | Logging design passes (G1T074-09 is the test). |

## 3. Domain results
| Domain | Result |
|---|---|
| Secrets | PASS with G1T074-03 and G1T074-07 (SearXNG secret). |
| Injection / SSRF | PASS with G1T074-02, G1T074-05 and G1T074-06. |
| Prompt security | PASS with section 5. Output carries PREFIX, the run is tainted and `UNTAINTED` is unchanged. |
| AuthZ | PASS with G1T074-01 and G1T074-04. |
| Transport / exposure | PASS with G1T074-07. SearXNG listens on loopback only. Two residuals rated Low: DNS rebinding and other local users on the dev Mac. |
| Log privacy | PASS with G1T074-09. |
| Containers / units | PASS with G1T074-08 and G1T074-10. |
| Supply chain | PASS with G1T074-08. Nothing is installed yet; Gate 2 runs the scan. |
| Native memory / safety override | N/A. Pure Python; no override logic. |

## 4. Conditions

### G1T074-01 [Medium] "*" access means read at call time
- The `role_ok` "*" branch must check all of these: `sa.depts == ("*",)`; `self.policies[svc]` is non-empty; every tool whose class is not `blocked` has `cls == "read"`, no `dispatch` and no `rules` entry that raises to a non-read class; the service is not an artifact (the artifact check stays first).
- `handle` records that access came through "*". After `classify`, it refuses `mcp_refused:not_allowed` if `cls != "read"`.
- `code_role_ok` and `CodeService` ignore "*". Today they do because of the `"DEV" in sa.depts` check, so add a regression test that keeps it that way.
- Accept tests:
  - A non-head persona is allowed for `search`.
  - Under "*", a read tool that has a raise rule hit is refused for a non-head persona.
  - "*" with an empty policy is refused.
  - A disabled persona is refused.
  - `github` with `depts=["*"]` is refused for a non-head persona.

### G1T074-02 [Medium] Result URL hook: parse first, strict shape, bounded
- Order inside the after-hook:
  1. `json.loads(text)`.
  2. Require `dict` → `results` list → each item a `dict` whose `url` is a `str`.
  3. Run `check_url(url)` on the raw value; on `ValueError`, skip that item.
  4. `mask_obj` the parsed object, then `json.dumps(..., ensure_ascii=False)` for the model.
  5. If a URL changes under masking, it does not join.
- Any parse or shape failure means no URLs join, and the model still gets `mask_secrets(text)`.
- At most 10 URLs join per call. They join only when `ctx.trigger == "human_message"`, only for `svc == "search" and not self._art(svc)`, and never from `snippet` or `title`.
- The child drops any URL longer than 2048 characters (never truncates it). It serialises with `ensure_ascii=False`.
- Accept tests:
  - 10 results with maximum-length Thai titles and snippets stay below `OUTPUT_CAP` and all URLs join.
  - A snippet containing `Bearer abc"}` still lets the URLs join.
  - Result URLs `http://127.0.0.1:8888/`, `http://localhost:8888/`, `http://[::1]/`, `http://2130706433/`, `http://169.254.169.254/`, `http://printer.local/`, `http://intranet/`, `https://ok.example:8443/` do not join.
  - A `task_assigned` trigger joins none.
  - An artifact service output joins none.

### G1T074-03 [Medium] Query egress check
- The check runs on the final arguments (after `effective_args`).
- Refuse `query_refused` when:
  - any string argument contains a Cc or Cf character (a zero-width split defeats the regexes), or
  - `mask_secrets(unicodedata.normalize("NFKC", v)) != NFKC(v)`, or
  - `mask_secrets(v) != v`.
- At gateway start, register every `MCP_*` secret value present in the environment through `add_exact`, whatever the service's state.
- Accept tests: a query with a fake `ghp_` token, with the same token split by U+200B, with full-width characters, and with the configured Hostinger token while Hostinger is stopped is refused each time. The refusal log and audit row contain no query text.
- PII (email, phone, Thai 13-digit ID including Thai digits) is not a secret. Either add refusals for those shapes or name PII in the R-S1 sign-off (section 6, owner choice).

### G1T074-04 [Low] Aliases (employee rule 1)
- "search" and "ค้นหา" are common words, and the Thai match has no word boundary. Most messages would offer web search, which widens R-S1.
- Use qualified aliases ("web search", "ค้นเว็บ", "เสิร์ชเว็บ"), with `mcp_use("search")` as the general route. The owner may instead accept the broad list in the R-S1 sign-off.
- Accept test: "ช่วยค้นหาไฟล์ในงาน" and "search the task list" do not offer search under the chosen list.

### G1T074-05 [Medium] `local_ports` allow rule
- `load_server`:
  - always sets `sandbox["local_ports"]` (default `()`);
  - accepts 0-2 unique ints in 1024-32767, which stays below the macOS and Linux ephemeral ranges so no other sandbox's EgressProxy or ApiForward port can be named;
  - refuses `bool` values (`True` is an `int`).
- `_wrap` keeps `local_ports=() if art else cfg.sandbox.get("local_ports", ())`.
- `MacosBackend.wrap` checks a second time: it raises `sandbox_spec_invalid` if `spec.local_ports` is set while `wildcard_ok` is False, or when it is combined with `public_web`, so `net.fetch`, ToolHost and artifact_build can never carry it.
- `checks.RESERVED` gains "search".
- Accept tests:
  - `[80]`, `[70000]`, `[40000]`, `[true]`, `["8888"]`, `[8888,8888]` and 3 entries each give `bad_sandbox`.
  - An artifact spec with `local_ports` raises.
  - The macOS profile contains `localhost:8888` only for the search spec.
  - An artifact named "search" fails `check_tree` with `name_reserved` even when `mcp/search/` is absent.
- Port choice (Low): 8888 is Jupyter's default. If SearXNG is down, any process holding 8888 can feed results. Use a less common port (e.g. 8890). A squatter would get the same reach as a hostile search result (G1T074-02 bounds that).

### G1T074-06 [Medium] Child HTTP client and errors
- Use `urllib.request.build_opener(ProxyHandler({}), <redirect handler that refuses>)`. Any 3xx maps to `searxng_error`.
- Read at most 2 MiB + 1 bytes before `json.loads`. Any exception while parsing or mapping (including `RecursionError`) maps to `searxng_error`.
- The `isError` text is exactly one of the four tokens. The child never puts `str(e)`, the query or the SearXNG body in an error.
- Accept tests: a fake SearXNG answering 302 to `http://127.0.0.1:<other>/` gives `searxng_error` with no second request; a body of 100,000 nested `[` gives `searxng_error`; error text from a raised exception carrying a marker string does not contain the marker.

### G1T074-07 [Medium] SearXNG settings hardening
- Set explicitly in settings.yml and test each:
  - `general.debug: false`. The Werkzeug debugger must never be reachable over DNS rebinding.
  - `server.image_proxy: false`.
  - The favicon resolver/proxy is off.
  - `bind_address: "127.0.0.1"`.
  - Only the `keep_only` engines are enabled, and no engine fetches a URL the user supplies.
  - External bangs (`!!`), which redirect, are off or verified harmless at PIN.
- Secret: SearXNG takes the secret from the `SEARXNG_SECRET` environment variable (assumed; verify at PIN). Do not ship a literal `"env:SEARXNG_SECRET"` in `secret_key`, because if that prefix is not parsed it becomes a public key. The unit and the dev command must fail to start when the variable is empty or shorter than 32 characters.
- Accept tests: a dry run of install.sh refuses an empty secret; on the live dev instance, `GET /image_proxy?url=https://example.com` and the favicon endpoint do not fetch anything (probe P-SX4); `ss`/`lsof` shows a listener on 127.0.0.1 only.

### G1T074-08 [Low] Supply chain and install
- PIN: a full 40-hex SHA, checked with `git rev-parse HEAD` after checkout; on mismatch, abort. Never `git pull` at install time.
- `deploy/searxng/requirements.lock` and `mcp/search/requirements.lock` are installed with `--require-hashes --only-binary=:all:`. `install_py` keeps both flags for every service.
- SearXNG itself is installed with `--no-deps`.
- Every step that writes `/opt/searxng` or other searxng-owned paths runs through `runuser -u searxng` (global rule 17). Only root creates `/etc/searxng`, mode 0750 root:searxng, with files at 0640.
- The grype scan covers both venvs, with a positive control (global rule 18). An unpatched HIGH or CRITICAL finding blocks enablement.
- Re-pinning goes through the same hash-lock regeneration, the scan and a Gate 2 check.

### G1T074-09 [Low] Query never logged (rule 16)
- P-SX2 plants a unique marker query and greps every emitted stream: the bot log files, `journalctl -u searxng -u employee`, the audit_log rows and the SearXNG stdout/stderr target. The marker must not appear anywhere.
- The test captures the emitted log line, not only the stored row.
- `query_refused` adds only the 16-hex args hash to the audit row.

### G1T074-10 [Low] Resources and failure modes
- Unit caps as in spec §5. The deadline chain (3/5 < 8 < 12 < 17) gets a test with a fake SearXNG that sleeps 9 s, which must give `searxng_timeout` within about 8.5 s.
- A closed port must give `searxng_unavailable` in under 1 s.
- `rate_per_min=10` counts across the whole service. One persona can use up the minute for every persona, consistent with G040-12. Note it in operations.md; no change needed.

## 5. OQ-3 decision (snippets)
Keep 300-character snippets. Titles are page-written as well, and `analysis_link` already lets up to 40,000 characters of page text into the same tainted run, so dropping snippets would remove little attack surface and most of the value.

Requirements:
- `one_line` drops Cc, Cf, Zl and Zp, collapses whitespace and caps the length.
- Output goes under PREFIX.
- `untainted("mcp_search_web_search")` stays False.

Accept test: the G063-02 vector (`\n2. fake\nhttps://evil.example` plus a bidi override) becomes one line.

Rule 8: search adds no write path. Existing taint guards still apply to the places a tainted run can persist: task_create, brainstorm and reminders.

## 6. Owner sign-offs
- **R-S1 (required before `mcp.enabled` with search):** queries reach Google, Bing, DuckDuckGo, Brave and Wikipedia from the host IP. That covers company data, customer names and PII (unless G1T074-03 refuses PII), secrets the masker does not recognise, and queries a tainted run writes after reading a hostile page. Those queries reach the engines, not an attacker. The residual is disclosure to the engines.
- **Alias list (G1T074-04):** only if the broad list is kept.
- **Dev Mac exposure (Low, informational):** a browser page using DNS rebinding, or another local user, can search through the instance and read the results.

## 7. Notes for Gate 2 and TASK-075
- TASK-075 (Linux backend) must give `local_ports` the same meaning, loopback to the listed ports only, or refuse any spec that carries it. It must not open loopback broadly. TASK-075's Gate 1 checks this.
- Gate 2 lists md5 of the audited files (global rule 2). It drives the real gateway path for the hooks, not a fake (global rule 29).
- Book drift sa reported: operations.md:140 vs architecture.md:225 / operations.md:313.
