# Web search MCP — design (TASK-074)

Owner request 2026-12-01: "build an MCP so the AI team can reach real-time data and the whole internet". Owner opted out of detailed questions ("เริ่มเลย"); main chose the default below. Earlier owner constraint (2026-12-01, voice work): avoid paid APIs and dependence on third-party APIs that cost money or break; the bot moves to the VPS (Hostinger KVM 1: 1 vCPU, 4 GB RAM, no GPU, Debian 13).

## Contents
- Intent · Decisions (main's defaults) · Constraints · Non-goals · Left to the sa spec

## Intent
Personas can search the open web and read pages on demand, with current results, without a paid search API.

## Decisions (main's defaults; owner may change)
- D1 Search backend: a self-hosted SearXNG instance (metasearch, no API key), reached by URL from config (`SEARXNG_URL`). Dev: run locally; production: on the VPS next to the bot. No paid search API.
- D2 A new MCP server `search` in `mcp/search/` (stdio, Python), registered in the existing MCP host the same way as the other servers, exposing read-only tools: `web_search(query, ...)` → title/url/snippet/engine/published list from SearXNG JSON; `fetch_page(url)` → readable text of one page (size-capped).
- D3 `fetch_page` reuses the project's existing safe fetch path (sandbox/proxy, SSRF guard: no private, loopback, link-local or metadata addresses; redirect re-check; size and time caps) rather than a new HTTP client, if the MCP process can use it; otherwise it must implement the same guards and be tested the same way.
- D4 Policy: read-only class; all output is untrusted and taints the run (existing MCP rule); rate limits per minute; queries are logged without text (ids/counts only) unless the project's existing rules say otherwise.
- D5 Access: available to every persona (search is read-only), via mcp/access.toml like other services.
- D6 The existing `web_search` built-in tool (Gemini grounding) stays as is and off; this MCP does not replace or remove it.

## Constraints
- Must run on 1 vCPU / 4 GB next to the bot (SearXNG + MCP process footprint and request concurrency bounded).
- No secrets in queries leaving the system: mask_secrets on queries; refuse queries that contain detected secrets.
- Existing taint / tainted_run rules, MCP gateway policy, and logging masking apply unchanged.

## Non-goals
- Scheduled monitoring of sites, price feeds or alerts (a different system).
- Weather MCP (mcp/weather/ is an empty placeholder; out of scope).
- Logging into sites or executing page JavaScript (a headless browser exists separately and stays VPS-gated).

## Left to the sa spec
- How SearXNG is installed and run in dev and on the VPS (packaging, settings.yml: JSON format enabled, engines, limiter, no public exposure — bind to localhost only), and health checks.
- Exact MCP tool schemas, result caps, timeouts, rate limits, error tokens.
- Whether fetch_page can call the existing fetch helper in-process or needs a sandboxed child.
- How the MCP host starts/stops the server and handles SearXNG being down (clear error token, no hang).
