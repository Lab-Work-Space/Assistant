---
title: "Phase 3B — built-in tools in tools/ (design)"
date: 2026-11-29
status: approved by owner 2026-11-29
prd: docs/prd/2026-11-23-ai-team-prd.md (§1 phase table rows 3–4, §6 tool registry, §145 tools/CMD)
---

# Phase 3B — built-in tools (design)

## Contents
- 1. Intent
- 2. Goals, non-goals, anti-goals
- 3. Approaches
- 4. Design
- 5. Access by role
- 6. Safety rules
- 7. Rounds
- 8. Left to the builder
- 9. Calls made by the main thread

## 1. Intent

The owner created `tools/` as the base for the team's built-in tools (`CMD`, `analysis/{PDF,code,docs,image,link}`, `browser/chrome`, `compression`, `discord/music`). No phase built them: 2A wired external services through MCP, 2B stores AI-built artifacts in the data dir, and Phase 3A built code tasks. Phase 3B builds these tools so every persona can use them according to its role (owner: "ทุกคนตามตำแหน่งหน้าที่"). The owner also decided that `link` and `browser` are open to everyone, because personas must read links people send in chat.

## 2. Goals, non-goals, anti-goals

Goals:
- Each tool is trusted repo code under `tools/<category>/`, registered in the tool registry, with one manifest (name, description, input schema, class, limits).
- Access by department in one file, `tools/access.toml` (same shape as `mcp/access.toml`); Praw has every tool.
- Every tool that touches untrusted bytes (files, pages, shell) runs in the macOS sandbox with time, size and output caps; outputs go back to the model as untrusted text.

Non-goals (3B):
- Writing to company systems (that is 2A MCP and 3A code tasks).
- Logging into websites, filling forms or clicking through flows in the browser.
- Music sources and copyright decisions (round 3 has its own short design).

Anti-goals:
- A link or page reaches an internal address (localhost, private ranges, link-local, cloud metadata) — SSRF.
- Text inside a file or page changes what the agent is allowed to do.
- A shell command writes outside its workspace or reaches a secret.

## 3. Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Built-in tools as trusted Python in `tools/`, each untrusted-input step in the existing sandbox (`core/sandbox`), offered through the registry like other tools, access from `tools/access.toml`. | Reuses the tested sandbox, egress proxy, registry and approvals; matches the owner's folder layout. |
| B | Build them as 2B artifacts (AI-written, approved per hash). | Slower, costs model money per tool, and these are core features the owner already scoped. |
| C | Third-party MCP servers for each (fetch, puppeteer, filesystem). | Fast, but adds unpinned supply chain and env-token exposure (R-0) for basic features. |

## 4. Design

- `tools/<category>/<tool>.py` exports `SPEC` (name, description, JSON schema, class, timeout, caps) and `run(args, ctx)`; `core/tools_builtin/` (or the builder's chosen name) loads them at start, registers `ToolSpec`s, and filters by `tools/access.toml`.
- Inputs: a URL, a Discord attachment of the current message/thread, or a path inside the caller's code-task workspace. Never an arbitrary host path.
- Fetching (link, browser, attachments) goes through the egress proxy with a resolver guard: public unicast addresses only, re-checked after every redirect and on the connected IP.
- Parsing (PDF, docs, image metadata, archives) runs in the sandbox child with no network and a scratch dir.
- `image` uses the vision-capable model already configured (provider adapter), not a new dependency.
- `analysis/code` reads from a code-task workspace or a GitHub repo through the existing gateway (read class).
- `CMD` runs one command line in the sandbox, in the caller's workspace (`<data>/workspaces/<CODE>` parked `.wt` excluded) or a fresh scratch workspace, egress to package registries only, no secrets in env.
- `browser/chrome`: headless Chromium (pinned, hash-checked install like the worker venv) in the sandbox; actions: open URL, read text, screenshot; no login, no form submit.
- `compression`: zip/unzip/tar inside a workspace, with zip-slip, symlink and size-bomb guards.
- `discord/music`: round 3, own design.

## 5. Access by role (`tools/access.toml`, owner may change)

| Tool | Departments |
|---|---|
| `analysis.link`, `browser.chrome` | everyone (owner decision) |
| `analysis.pdf`, `analysis.docs`, `analysis.image` | everyone |
| `compression` | everyone |
| `analysis.code` | DEV, IT, DAT |
| `cmd` | DEV, IT |
| `discord.music` | everyone (round 3) |

## 6. Safety rules

- SSRF guard on every fetch and redirect; scheme `https`/`http` only; size and time caps; no cookies or credentials sent.
- Page and file text is wrapped as untrusted; the tool returns text and metadata only.
- Sandbox children get no secrets (stdin-only secrets rule) and every spawn passes `env=`.
- `cmd` class `write` (workspace only); anything that would leave the workspace is impossible by profile, not by allowlist.
- Usage counts against the caller's budget where a model is used (`image`).

## 7. Rounds

1. `analysis` (link, pdf, docs, image, code) and `cmd`.
2. `browser.chrome` and `compression`.
3. `discord.music` (short design first: sources, copyright, voice behaviour).

## 8. Left to the builder

- Parser libraries (prefer stdlib; any new dependency hash-pinned and scanned at Gate 2).
- Exact caps (page bytes, PDF pages, command time).
- Loader module name and manifest format details.

## 9. Calls made by the main thread

- Approach A; tools are trusted repo code, not artifacts.
- The access table in §5 except the owner's `link`/`browser` = everyone decision.
- The SSRF guard stays even though link/browser are open to everyone: it blocks only internal addresses, never public sites.
- Music deferred to round 3 with its own design.

## 10. Rounds 2–3 decisions (owner, 2026-11-29)

- **browser.chrome:** install headless Chromium (Playwright, pinned and hash-checked like the worker venv). Open a URL sent in chat, read the rendered text, take a screenshot; no login, no form submit. Everyone may use it (owner decision in §1). It runs in the sandbox behind the public-web proxy with the per-proxy token and the same SSRF guard as `analysis_link`.
- **compression:** zip, unzip and tar inside a per-call run dir or a code-task tree copy, with zip-slip, symlink, member-count and size-bomb guards. Everyone.
- **discord.music:** play audio in a voice channel from every source the owner listed: files the company owns (a `music/` folder), files attached in chat, and links including YouTube and other sites that yt-dlp supports. Owner: "ใช้ฟังกันเอง ไม่ได้นำไปขายหรือโปรโมท" — the owner accepts the third-party terms-of-service and copyright risk for internal listening. Everyone in the voice channel may queue, skip and stop. Download and transcode run in the sandbox (public-web proxy, size and duration caps); the bot streams Opus to voice.
- **Quality bar:** the owner asked for no errors and no warnings: the test suite and the bot's startup log must be clean (warnings fixed at the source, not hidden), and the new tools ship with the same rule.
- **analysis.security (owner added `tools/analysis/security/`, 2026-11-29):** three modes.
  1. Code and dependencies (DEV, IT, Anan/security): scan a code-task tree or a GitHub repo for committed secrets, known-vulnerable dependencies (OSV / pip-audit / npm audit style) and static-analysis findings (bandit/semgrep style), read-only.
  2. Links and files sent in chat (everyone): flag phishing/malware signs for a URL (passive: domain age/lookalike, redirects, TLS) and risky files (Office macros, executables disguised by extension, archives with traversal), without executing anything.
  3. Company web and servers (IT, Anan/security): passive checks of company domains only (security headers, TLS/certificate, DNS SPF/DMARC/DKIM); never active scanning or exploitation, and only for domains on an owner allowlist.
