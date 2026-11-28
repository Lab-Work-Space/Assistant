---
title: "Phase 2B Plan: self-built skills, tools, MCP servers and plugins"
status: Completed
date: 2026-11-25
task: TASK-050
spec_design: docs/specs/2026-11-24-phase2b-self-built-design.md
spec: TBD (sa writes it under TASK-050-01; main thread maps tasks to its file list)
---

# Phase 2B Plan

## Contents
- 1. Scope and rules
- 2. Pipeline overview
- 3. WBS
  - 3.1 Spec and Gate 1
  - 3.2 Owner tasks (OWN)
  - 3.3 Build
  - 3.4 Test and Gate 2
  - 3.5 Live build smoke (per artifact type)
  - 3.6 Docs, release v0.5.0
  - 3.7 Final PM DoD: all of Phase 2
- 4. Dependency graph
- 5. Parallelism
- 6. Risks
- 7. Out of scope

## 1. Scope and rules

- Source: owner-approved design (O1, B1-B7). Pipeline: spec -> Security Gate 1 -> build -> test -> Security Gate 2 -> release v0.5.0 -> Phase 2 sign-off.
- Dev Mac only: the macOS `sandbox-exec` backend is built and tested. The Linux backend (Phase 1 §11.12.3 DynamicUser unit) is specified in the spec but built with the later VPS work. No Docker.
- Out of scope: shell commands (`tools/CMD`), editing company repos (Phase 3), VPS deploy.
- No build task (TASK-050-04 to -13) starts before TASK-050-03 (Gate 1) is Approved. Build tasks cite the numbered Gate 1 conditions.
- Backend tasks are at component level. The main thread maps each to the spec's file list when briefing.
- Secrets: values live only in `.env.local`, by name. No agent reads or prints values. Smoke runs use the environment only.
- Anti-goals from the design §3 each need a test that proves it (see TASK-050-15, -16).
- The worker key must never reach a built artifact (design §3, B6); proven in TASK-050-16.

## 2. Pipeline overview

```mermaid
flowchart TD
    S[050-01 SA spec] --> G1[050-03 Security Gate 1]
    S --> D[050-02 Document brief docs]
    G1 --> B[050-04..13 Build]
    G1 --> O[OWN-01..05]
    B --> T[050-14..16 Tests]
    T --> G2[050-17 Security Gate 2]
    O --> SM[050-18..22 Live smoke]
    T --> SM
    SM --> G2
    G2 --> DOC[050-23 Docs]
    DOC --> R[050-24 Release v0.5.0]
    R --> SO[050-25 PM Phase 2 DoD]
```

## 3. WBS

Status per task: Todo | In Progress | Blocked | Done. All start Todo.

### 3.1 Spec and Gate 1

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-01 | sa | Write Phase 2B spec from the design §8: Claude Agent SDK package and pinned version, worker driving and tool permissions; manifest schemas per type and plugin bundling; SBPL profile and macOS probes; Linux §11.12.3 unit (specified only); egress proxy design and pip/npm install through it with hash checks; card layout under Discord limits and approve-with-narrowing; versioning and rollback; settings keys for limits; test plan; file list | none | 1. Every §8 item is answered. 2. Lists settings keys and env names only (no values). 3. Lists files to create or change per component. 4. States how the 4 anti-goals are enforced and tested. 5. States the macOS `sandbox-exec` deprecation fallback (code artifacts disabled, skills still work). |
| TASK-050-02 | document | Official docs from the spec brief: artifact lifecycle guide, `/artifact` commands, owner setup (`ARTIFACT_WORKER_ANTHROPIC_KEY`, `ART_<NAME>_<KEY>`) | 050-01 | 1. Guide covers request to disable. 2. Setup names env vars, no values. 3. Docs index and Contents updated. |
| TASK-050-03 | security | Gate 1 review of the spec | 050-01 | 1. Report in `docs/security/` with verdict Approved or Rejected. 2. Covers all 5 anti-goals (unapproved code run, secret or host escape, change without re-approval, self-granted class, worker key leak). 3. Checks `sandbox-exec` works on the current macOS and the proxy design. 4. Reviews that Phase 2A `MCP_*` tokens are refused for artifacts (B2). 5. Conditions are numbered; build tasks cite them. |

### 3.2 Owner tasks (human owner; agents do not do these)

| ID | Owner | Task | Depends | Done when |
| :--- | :--- | :--- | :--- | :--- |
| OWN-01 | owner | Optional: set `ARTIFACT_WORKER_ANTHROPIC_KEY` in `.env.local` (a separate key with its own spend limit). If unset, the main Anthropic key is used (B6) | 050-02 | Owner tells PM "set" or "using main key" (name only; never the value) |
| OWN-02 | owner | Confirm build limits: per-build cap and builds per day per department (settings values) | 050-01 | Values delivered to PM; backend places them as settings defaults (050-11) |
| OWN-03 | owner | Confirm `.env.local` is git-ignored and a model key is available for live smoke | OWN-01 | `git check-ignore .env.local` passes |
| OWN-04 | owner | If a smoke artifact needs a secret, add `ART_<NAME>_<KEY>` to `.env.local` (name only reported) | 050-18 request ids | Name set, or owner states smoke artifacts need none |
| OWN-05 | owner | In HQ, approve or reject the smoke cards (humans only decide, design §7) and report outcome | 050-18..21 card posted | Each smoke card has a recorded human decision |

### 3.3 Build

All backend unless noted. Each task: unit tests written with it, using the fake worker where a model would be called.

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-04 | backend | Sandbox layer `core/sandbox/` (one interface, macOS `sandbox-exec` backend with generated profile, limits, minimal env, secrets injected only per artifact) and the egress proxy (`core/sandbox/proxy.py`, HTTP CONNECT, per-artifact hostname allowlist). Linux backend is interface stub only, raising "not built" | 050-03 | 1. A real sandboxed process cannot read the repo, `.env*`, DB, `~/.ssh` or home. 2. It cannot write outside its run dir. 3. A direct network call fails; a call via the proxy to an approved host succeeds; to an unapproved host is refused. 4. Env contains no core secret. 5. If the backend is unavailable, code artifacts are refused and logged. |
| TASK-050-05 | backend | Worker and `artifact_build` job: Agent SDK driver in a sandbox, fresh workspace `<data_dir>/artifacts/build/<id>/`, network only to model API and package registries, time/budget/size limits, worker key only in worker process, spend recorded through the budget module | 050-04, 050-09 | 1. Fake-worker run produces a workspace and a result. 2. Key is absent from the workspace and the artifact runtime env. 3. Limit breach stops the job with a clear error. 4. Spend is booked against the requesting persona. |
| TASK-050-06 | ai-prompt | Worker prompt templates per artifact type (skill, tool, mcp, plugin): manifest rules, classes are proposed only, no settings/payment class, Python only for tools, tests required, no secrets | 050-01 | 1. One template per type, in English. 2. Each states the forbidden items from design §3. 3. Output format matches the spec manifest schemas. 4. Token size noted. |
| TASK-050-07 | backend | Static checks (code only): manifest schema, name rules, no settings/payment class, plain hostnames, pinned and hash-locked dependencies, size caps, secret scan with existing masking patterns, refusal of `MCP_*`/core secret names, forbidden imports (best effort), run worker tests in the sandbox | 050-04, 050-03 | 1. Each check has a pass and a fail test. 2. A manifest declaring a settings or payment class fails. 3. Wildcard hosts fail for agent-built artifacts. 4. Unpinned dependency fails. 5. Result is a structured report used by the card. |
| TASK-050-08 | backend | Artifacts store: folders per type, content hash (per part for plugins), pinned version, copy on enable, archive on delete (soft), version history and rollback, hash re-check at load | 050-09 | 1. Approved content is stored with its hash. 2. Any byte change disables the artifact until re-approval. 3. Rollback restores a previous approved version. 4. Delete archives, never removes. |
| TASK-050-09 | database | Migration: artifacts, artifact versions, build jobs, allowlists, audit link; add job kind `artifact_build` and approvals kind `artifact`; task code `ART-<DEPT>-NNNN` | 050-03 | 1. Migration applies and re-applies idempotently on a copy of the dev DB. 2. Tables hold hash, type, status, allowlist, classes. 3. Existing tests still pass. 4. Rollback or down-path documented. |
| TASK-050-10 | backend | Approvals kind `artifact` and HQ card: type, name, purpose, every tool with class, hosts, secret names, access summary, dependencies, content hash, full text for skills; build output as attachment or thread; approve, reject, approve narrowed (lower classes, fewer hosts, allowlist); humans only, never a department AI head | 050-09, 050-07 | 1. Card shows all listed fields. 2. Card stays within Discord limits via attachment or thread. 3. A department AI head cannot decide it. 4. Narrowed approval changes the stored classes/hosts. 5. Approval binds to the exact hash. |
| TASK-050-11 | backend | Tool `artifact_request(type, name, purpose, needs)` (Praw and heads only), task creation, settings keys for limits (per-build cap, builds per day per dept, timeouts, sizes) | 050-05, 050-10 | 1. Non-eligible personas are refused. 2. Request starts a build within limits; over limit is refused with a message. 3. Settings keys have defaults from OWN-02. |
| TASK-050-12 | backend | Enable, registry, MCP host and skill index: enable on approval, allowlist keyed by role (Praw id plus current head of each listed dept, resolved at call time), scope kind `artifact`, tools registered through the registry with every call via the 2A gateway, `skill_use(name)` as untrusted advisory text, self-built MCP under the 2A MCP host, plugin parts each with own hash, System bot logs to `#bot-log` | 050-08, 050-10, 050-04 | 1. A call to an unapproved or hash-changed artifact is refused. 2. `/move` or `/fire` changes access at once. 3. `skill_use` adds text only, never tools or permissions. 4. Each call is audited and attributed to the acting persona. 5. A tool cannot raise its own class. |
| TASK-050-13 | backend | Commands `/artifact disable|enable|list|show` in the settings channel (AI-Admin), audit of every change | 050-12 | 1. Each command works and is audited. 2. Disable takes effect on the next call. 3. Only AI-Admin may run them. |
| TASK-050-13A | backend | 2A wrapping: run all four Phase 2A servers (GitHub, Google, ClickUp, Hostinger) under the sandbox, each allowed only its own vendor host; owner-written configs may grant a per-server write dir and wildcard hosts; `python -m core.mcp google-auth` stays outside the sandbox | 050-04, 050-12 | 1. Each of the four servers starts and lists tools under the sandbox. 2. A server cannot reach a host other than its own (real test). 3. Google credentials write dir works; no other writes. 4. Agent-built artifacts still get plain hostnames only. 5. Gate 2 TASK-040 residual is closed. |

### 3.4 Test and Gate 2

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-14 | tester | Pipeline tests with fake worker: request to build to checks to card to enable to use to change to disable, for all 4 types | 050-05..13A | 1. Real test output shown. 2. Covers each type. 3. Change after enable disables it. 4. Full suite passes. |
| TASK-050-15 | tester | Sandbox denial tests (design §6): real sandboxed process, forbidden reads, writes and network all fail; allowed host passes through proxy; resource limits trip | 050-04, 050-13A | 1. Real process, not argv checks. 2. Covers repo, `.env*`, DB, `~/.ssh`, home, other hosts, direct sockets. 3. Covers the 2A servers under the sandbox. |
| TASK-050-16 | tester | Anti-goal tests: unapproved hash never runs, self-granted settings/payment class refused, `MCP_*` and core secrets refused and not injected, worker key not in artifact env, department boundary via allowlist, skill text cannot add tools | 050-14, 050-15 | 1. One test per anti-goal in design §3 plus B2 and B3. 2. All pass with output shown. |
| TASK-050-17 | security | Gate 2 code audit (sandbox, proxy, static checks, store, card, enable, 2A wrapping) | 050-14..16, 050-18..22 | 1. Report in `docs/security/` with verdict. 2. Confirms each Gate 1 condition is met in code. 3. Confirms the 2A residual is closed. 4. Findings numbered; blockers fixed and re-checked before release. |

### 3.5 Live build smoke (per artifact type)

Run on the dev Mac with a real model key, after OWN-01/03 and tests pass. One run per type, spend within the per-build cap. Each run goes through a real HQ card, with a human decision (OWN-05). Hand to tester.

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-18 | tester | Live smoke, skill: request a small skill, build, card shows full text, approve, `skill_use` works for an allowed persona and is refused for another | 050-14, 050-16, OWN-01, OWN-03, OWN-05 | 1. Real output shown. 2. Skill adds advisory text only. 3. Audit row exists. 4. Spend recorded. |
| TASK-050-19 | tester | Live smoke, tool: request a small Python tool (declares one host or none), build, checks and sandboxed tests pass, card, approve, call through the gateway, then edit one byte and confirm it is disabled | 050-14, 050-16, OWN-01, OWN-03, OWN-05 | 1. Call succeeds only for the allowlist. 2. Undeclared host call fails. 3. Byte change disables it. |
| TASK-050-20 | tester | Live smoke, mcp: request a small stdio MCP server with draft policy, build, card (classes set by human), approve, tool call via `mcp_use` under the sandbox | 050-14, 050-16, OWN-01, OWN-03, OWN-05 | 1. Classes come from the card, not the worker. 2. Call runs under the sandbox. 3. Audit and attribution present. |
| TASK-050-21 | tester | Live smoke, plugin: request a small bundle (skill plus tool), one card listing every part, approve, both parts work, each with its own hash | 050-14, 050-16, OWN-01, OWN-03, OWN-05 | 1. Card lists all parts. 2. Each part works. 3. Changing one part disables only that part (or per spec, stated in report). |
| TASK-050-22 | tester | Live smoke, 2A servers under the sandbox: one read call per configured 2A service (skip any without a token, report as skipped) | 050-13A, owner tokens from Phase 2A | 1. Each run service answers a read call under the sandbox. 2. Skips are listed. 3. No secret value printed. |

### 3.6 Docs, release v0.5.0

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-23 | document | Update Project Book, README, CHANGELOG (v0.5.0 entry), docs index and Contents, plan index; record Linux backend as deferred | 050-17 | 1. Changelog lists every shipped component and the closed 2A residual. 2. README matches commands. 3. Docs index and `docs/plans/_index.md` include this plan. |
| TASK-050-24 | devops, git | devops: build/CI readiness check (tests, lint, version bump to 0.5.0, no secrets in tree). git: commit (no co-author, no links in message) and tag v0.5.0 | 050-17, 050-23 | 1. Full test suite output shown. 2. Version is 0.5.0 in all version files. 3. Tag v0.5.0 exists. 4. `git grep` finds no secret values. |

### 3.7 Final PM DoD: all of Phase 2

| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| TASK-050-25 | pm | Phase 2 sign-off covering TASK-040 (2A) and TASK-050 (2B). Written as a note in this plan under a new section "Sign-off" (or `docs/plans/2026-11-25-phase2-dod.md`) citing evidence | 050-24 | See checklist below |

Phase 2 DoD checklist (each item needs cited evidence from the responsible agent; a bare "pass" does not count):

1. TASK-040: plan status Completed; Gate 1 and Gate 2 reports Approved; fake-MCP tests output; live smoke per service (or recorded skip with owner reason); v0.4.0 and v0.4.1 tags exist.
2. TASK-050: Gate 1 and Gate 2 reports Approved with all numbered conditions closed; pipeline tests (050-14), sandbox denial tests (050-15) and anti-goal tests (050-16) output; four live smokes (skill, tool, mcp, plugin) with HQ decisions; 2A servers under the sandbox (050-13A, 050-22).
3. The 2A Gate 2 residual is closed, cited to the Gate 2 report.
4. No Phase 3 item shipped (no shell, no repo editing).
5. CHANGELOG and README match delivered work; v0.5.0 tag exists.
6. PRD §1 Phase 2 row is marked done or updated; Linux backend recorded as deferred with its pointer (Phase 1 §11.12.3).
7. Open owner items (OWN) are closed or listed as accepted.
8. Plan frontmatter set to `Completed` for both plan files.

## 4. Dependency graph

- 01 -> 02, 03, 06. 03 gates 04 to 13A and OWN.
- 04 -> 05, 07, 12, 13A. 09 -> 05, 08, 10. 07 -> 10. 08, 10 -> 12. 12 -> 13, 13A.
- 05..13A -> 14. 04, 13A -> 15. 14, 15 -> 16.
- 14, 16, OWN-01, OWN-03 -> 18..21. 13A -> 22.
- 14..16 and 18..22 -> 17 (Gate 2) -> 23 -> 24 -> 25.
- 050-09 (database) has no dependency on 04, so it can start right after Gate 1.

## 5. Parallelism

- After Gate 1: 04, 06, 09 in parallel. Then 05, 07, 08, 10 in parallel (different components; main thread assigns file scopes from the spec to avoid overlap).
- 12 then 13 and 13A. 18 to 22 in parallel (separate smoke runs; share the single model key budget).
- Gate 2 starts after tests and smokes finish; fixes return to the owning agent, then a re-check.

## 6. Risks

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| `sandbox-exec` is deprecated by Apple | Code artifacts could stop working on a newer macOS | Gate 1 checks it (050-03); fallback: code artifacts disabled, skills still work; Linux backend deferred but specified |
| Sandbox profile gaps (reads or network leak) | Anti-goal failure | Real denial tests (050-15); Gate 2 review |
| Package installs during build need network | Egress allowlist too wide or builds fail | Proxy allows only named registries; hashes locked (050-01, 050-07) |
| Live smoke spend | Cost | Per-build cap (OWN-02); separate worker key (OWN-01) |
| 2A servers break under the sandbox (Node runtimes, credentials dir) | Phase 2A regression | 050-13A tests each server; owner configs may grant write dir and wildcard hosts |
| Card too large for Discord | Humans cannot review | Attachment or thread (050-10) |
| Worker key leak into an artifact | Anti-goal failure | Key only in worker process; test 050-16 |
| Linux not covered | Code artifacts cannot be enabled on the VPS | Recorded as a deferred item in 050-23 and 050-25 |

## 7. Out of scope

- Linux backend build (VPS work), Docker, VPS deploy.
- Shell commands (`tools/CMD`) and editing company repos (Phase 3).
- Pre-build approval card (B7; owner may add later).
- Changes to `core/` by agents, and to agents' own main prompts.
