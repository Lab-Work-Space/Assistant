---
title: "Phase 3 — the Dev team reads, writes and ships code (design)"
date: 2026-11-28
status: approved by owner 2026-11-28
prd: docs/prd/2026-11-23-ai-team-prd.md (§1 phase table row 3, §6.6 sandbox, §6.10 approvals)
---

# Phase 3 — code tasks (design)

## Contents
- 1. Intent
- 2. Goals, non-goals, anti-goals
- 3. Approaches
- 4. Design
- 5. Safety rules
- 6. Settings and limits
- 7. Left to the builder
- 8. Calls made by the main thread

## 1. Intent

In Phase 1 the Dev team (Tech Lead Tek; Bank backend, Fon frontend, Qin QA, Dew DevOps, Anan security) could only talk, plan and review. Phase 3 lets them do the work: read a company repo, change files, run the tests, and hand a pull request to a human. The owner asked for the recommended approach ("เอาตามที่แนะนำได้เลย"), so every choice below is the main thread's call.

## 2. Goals, non-goals, anti-goals

Goals:
- A Dev member (or Praw) starts a **code task** on a company GitHub repo from a Discord conversation or a coded task.
- A worker edits the code in a sandboxed workspace, runs the repo's tests, and the result is a **pull request on a new branch**, linked in the task thread with a summary and the test output.
- Follow-ups ("fix the review comments") continue on the same branch and workspace.
- Every task has a cost cap, a time limit and a daily limit per department.

Non-goals (this phase):
- Merging or deploying. A human merges every PR.
- Sending files to Discord as attachments (PRD phase 4).
- Repos outside GitHub, or local folders on the owner's machine.
- The Linux sandbox (comes with the VPS phase).

Anti-goals (failure even if it works):
- Code or a commit reaches the default branch without a human.
- A token or secret is readable inside the sandbox, or ends up in a commit, log or Discord message.
- The worker can write anywhere outside its workspace.

## 3. Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Reuse the Phase 2B Agent SDK worker and macOS sandbox. The host clones the repo into a per-task workspace, the worker edits and runs tests inside the sandbox, and the host commits, pushes a branch and opens the PR through the existing GitHub MCP gateway. | Real edits with tests; reuses tested parts (worker pin, sandbox, egress proxy, API forwarder, gateway, approvals, budget). Needs a new job kind and workspace store. |
| B | Agents write files straight through GitHub MCP (`create_or_update_file`, `push_files`). | Cheapest, but nothing builds or runs tests; large changes are blind. |
| C | Agents edit a checkout on the host. | Fast, but breaks the PRD sandbox rule and exposes secrets. Rejected. |

## 4. Design

Flow:

1. **Request.** A new agent tool `code_task` (offered to Tek, the Dev members and Praw, override-only) takes `repo` (name under `github_default_owner`), `goal` (text), optional `base` branch, optional `task` code to continue. The repo must be inside the requester's GitHub write scope (`mcp/access.toml`); Praw has every repo.
2. **Workspace.** The host creates `<data>/workspaces/<CODE>/` (CODE = `CT-<DEPT>-NNNN`), clones the repo there with the GitHub token **outside the sandbox**, checks out a new branch `ai/<code-lower>-<slug>`, and removes the credential from `.git/config`.
3. **Worker.** Job kind `code_task` runs the pinned Agent SDK worker in the sandbox: read+write only the workspace, egress only to the API forwarder and package registries (pypi, files.pythonhosted.org, registry.npmjs.org), no secrets in env. The system prompt carries the goal (as untrusted data), the repo's own conventions file if present, and the rule: change code, run the tests, write `.ai/summary.md` (what changed, test command and result).
4. **Checks (host, after the worker).** Diff is non-empty; no file over the size cap; no secret pattern in the diff; no change under `.github/workflows/` unless the task says so (then the PR is marked for human attention); `.ai/` is not committed.
5. **Ship.** The host commits as the persona (author name = persona, central bot account), pushes the branch, and opens a PR through the GitHub gateway (`create_pull_request`, write class, attributed). The task thread gets the PR link, the summary and the last lines of the test output.
6. **Follow-up.** `code_task` with `task=<CODE>` reuses the workspace and branch, pulls the latest PR comments into the prompt, and pushes new commits to the same PR.
7. **Cleanup.** A workspace is deleted when its PR is merged or closed, or after 7 days idle.

Commands: `/code list`, `/code show <CODE>`, `/code cancel <CODE>` (approver role).

## 5. Safety rules

- Push only to `ai/*` branches; never force-push; never the default branch. The host refuses anything else, whatever the worker writes.
- The token never enters the sandbox; clone and push run in the host.
- Merging stays human. `merge_pull_request` moves from `write` to `irreversible` (HQ card) in `mcp/github/policy.toml`, so an agent cannot merge its own PR.
- Changes to CI files or dependency manifests are flagged in the PR body for review.
- Repo text (code, README, comments) is untrusted data in the prompt.

## 6. Settings and limits

| Setting | Default |
|---|---|
| `code.enabled` | on |
| `code.tasks_per_day` (per department) | 5 |
| `code.task_cap_cents` | 300 |
| `code.task_timeout_s` | 2400 |
| `code.worker_max_turns` | 80 |
| `code.workspace_max_mb` | 500 |

Spend counts against the requester's daily budget, like artifact builds.

## 7. Left to the builder

- Exact workspace store layout and sweep schedule.
- How the test command is found (conventions file, `package.json` scripts, `pytest`), with a fallback of "no tests found" in the summary.
- PR body template.
- Migration for the `code_tasks` table and the `CT` code kind.

## 8. Calls made by the main thread

All of these were the main thread's calls under the owner's "use the recommendation":
- Output is a PR; humans merge (no auto-merge, no deploy).
- One workspace per task, kept for follow-ups, deleted on merge/close or 7 days.
- Who can start a task: Tek, the Dev members and Praw.
- `merge_pull_request` becomes irreversible (card).
- macOS sandbox only for now; Linux with the VPS phase.
- Default limits in §6.
