# Self-change pipeline — design (TASK-088)

Owner request 2026-12-13 (translated): the bot can change its own code to grow, and develop its own harness so it covers every situation it is used in; the system runs smoothly and on its own, end to end. Owner decisions: "narrowed B" (split by file), limited write on its own repo (push branches and open PRs, never master), and on 2026-12-20 the fork + fine-grained tokens direction below (the builder check later split it into three tokens plus an org GitHub App; see D1, D2). Status: design approved by the owner 2026-12-20; needs the sa spec, then Security Gate 1.

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (accounts and tokens, repository rules, tiers, the classifier, the self-tool zone, the flow, kill switches) · Constraints · Owner prerequisites · Probes · Left to the sa spec

## Facts (2026-12-20)
- Repository `Lab-Work-Space/Assistant` is **public**. Every branch, PR and diff the bot writes is world-readable.
- Ruleset `master-protection` (id 28761333): PR required, status check `test` required, **0 approvals**, no bypass actors, `dismiss_stale_reviews_on_push` false, `require_last_push_approval` false. Repo: `allow_auto_merge` false. Actions setting `can_approve_pull_request_reviews` false. Admin collaborators: `bhubadinn`, `Pakawat-Tan`, `Labworkspace309`.
- The bot's GitHub identity is `Labworkspace309`. The local `.env.local` `MCP_GITHUB_TOKEN` is a **classic PAT** with no expiry and scopes `repo, workflow, admin:repo_hook, admin:org_hook, audit_log, codespace, project, write:packages`. This contradicts `mcp/github/server.toml` lines 2–4 (fine-grained, org only, ≤ 90 days, no Workflows) and TASK-085 Gate 1 item 4 (the token must not include `Assistant`). The VPS token was not checked.
- Auto-deploy (TASK-085, `deploy/autodeploy.py`): the VPS deploys a `master` commit whose `ci.yml` run passed, unless the diff from the running commit touches a held path (`deploy/`, `.github/`, `core/migration/versions/`, `scripts/*install*.sh`, `constraints/tools.*`, `constraints/artifact-worker.*`, `mcp/**` except `mcp/*/policy.toml` and `mcp/access.toml`): then it stops with `manual_required`. A failed health check rolls back.
- Code tasks (Phase 3A, `core/code/`): `code_task` → sandboxed worker → host-side push (`core/code/git.py:303`, token `MCP_GITHUB_TOKEN`, refuses anything but `<sha>:refs/heads/ai/...`) → PR through the MCP gateway (`create_pull_request`, `core/code/service.py:399`). Repo scope is `[scopes.DEV] github_repos` in `mcp/access.toml` (today `["ai-sandbox"]`); Praw may target any repo id (`core/code/service.py:157`). Off: `code.enabled` seeds `off`; owner checklist `docs/helper/setup.md` §12.1 not signed. The VPS has git 2.56.1 in `/usr/local` (setup.md 8.2.1).
- Built-in tools (`tools/<group>/<name>/tool.py`) are listed in a hardcoded manifest (`core/tools_builtin/loader.py` `MODULES`) and run **in the bot process**. A new built-in is a core change.
- Tool artifacts (Phase 2B, `core/artifacts/`) run **one sandboxed child per call** (`core/artifacts/toolhost.py`, `core/sandbox/pyrun.py`), manifest keys `name, description, language, class, timeout_s, hosts, secrets, allow, input_schema` (`core/artifacts/manifest.py`). Each exact content hash needs a human HQ approval. (Correction 2026-12-20, sa: `constraints/artifact-worker.toml:10` now has a `linux_x86_64` value; the Book's "empty pin, builds fail closed" note is stale. The self-tool zone does not depend on it.)

## Intent
The team can add the tools and fixes it finds it needs, with the owner reviewing only what can hurt: low-risk, sandboxed additions land on their own within minutes; anything that touches the bot's core, prompts, permissions or deploy path waits for a Founder's click on GitHub. The bot can propose, never approve itself.

## Goals
- The bot opens PRs against its own repo from its own fork, through the existing code-task flow.
- A classifier on GitHub decides each PR's tier from the real diff: **auto** (approve and merge after CI) or **founder** (a Founder approves on GitHub).
- A new **self-tool zone** (`tools/self/<name>/`) where bot-written tools live as reviewed repo files and run only in the sandbox, with no secrets and no network.
- After merge, the existing auto-deploy ships the change; held paths still stop for a manual deploy.
- Every self-change is traceable: Discord thread, code task row, PR, classifier verdict, merge, deploy.

## Non-goals
- The bot changing ruleset, Actions settings, secrets, tokens, workflows or deploy units (never, any tier).
- Capability-gap logging and proposing self-changes on its own (TASK-089, next).
- Linux artifact builds (separate item; the self-tool zone does not use the artifact build worker).
- New dependencies in the auto tier (lock files are founder tier).

## Anti-goals (failure even if it works)
- Any path by which the bot's credentials can merge, approve, or change the rules that decide merging.
- A PR that edits the classifier, its workflow, or CI being judged by that edited version.
- A self-built tool that runs outside the sandbox, reads a secret, or reaches the network while classified auto.
- Content from untrusted input (web pages, files, other users' messages) reaching master without a human, via the auto tier.
- Secrets or internal data in a public PR.

## Approaches
1. **Bot pushes branches to `Assistant` directly** (write role, ruleset needs 1 approval). Rejected: a same-repo PR runs its own edited workflows on `pull_request` with a write token, so the bot could rewrite the classifier it is judged by; a Contents-write token also enables merge once any approval exists.
2. **Fork + fine-grained tokens + base-branch classifier (chosen, owner 2026-12-20).** The bot can write only its fork; on `Assistant` it can open PRs but not push or merge. The classifier runs from master (`pull_request_target`) and never executes PR code. Cost: three tokens to rotate, one org GitHub App, a ruleset change.
3. **New machine-user account.** Same safety as 2, plus a separate identity. Not needed: fine-grained tokens on `Labworkspace309` reach the same limits, and the owner chose to keep the account.
4. **Extend tool artifacts (drop per-hash approval for safe tools) instead of repo PRs.** Rejected for this task: artifact builds do not run on Linux, artifacts bypass git review and CI, and the owner asked for repo changes ("edit its own code").

## Decisions

### D1. Accounts and tokens
- **Token A, fork push** (`SELF_FORK_TOKEN`): fine-grained PAT, resource owner `Labworkspace309`, repository only `Labworkspace309/Assistant` (the fork), Contents RW, Metadata R. No Workflows. Expiry ≤ 90 days. Used only by host code in `core/code/git.py` for push; never handed to the MCP gateway, the worker or a model.
- **Token B, org** (`MCP_GITHUB_TOKEN`, replaces the classic PAT): fine-grained PAT, resource owner `Lab-Work-Space`, permissions exactly as `mcp/github/server.toml` lines 2–4 state, repository list **excludes `Assistant`** (TASK-085 Gate 1 item 4). A fine-grained PAT has one permission set for all its repos, so `Assistant` cannot get narrower rights inside this token. Expiry ≤ 90 days. Unchanged role: MCP tools and today's code-task pushes to `ai-sandbox`.
- **Token C, self PR** (`SELF_PR_TOKEN`): fine-grained PAT, resource owner `Lab-Work-Space`, repository only `Assistant`: Pull requests RW, Contents R, Metadata R; **no** Administration, Workflows, Secrets, Actions. Expiry ≤ 90 days. Used only by host code to open and update the self PR through the GitHub REST API directly, **not** through the MCP gateway (builder check: the gateway serves the host and the model through the same `call_for` entry, `core/code/service.py:405`). Because token B excludes `Assistant`, no model tool can reach `Assistant` at all.
- No token the bot holds can push to `Assistant`, merge, approve, or change settings. `Labworkspace309`'s repo role is lowered from admin to write (D2).

### D2. Repository rules (owner applies once)
- Ruleset `master-protection`: required approvals **1**, `dismiss_stale_reviews_on_push` **true**, `require_last_push_approval` **true**, status check `test` stays required, no bypass actors. The PR author's own approval never counts, so the bot cannot satisfy the rule.
- Repo setting `allow_auto_merge` **true**.
- A **GitHub App** owned by the org ("Employee self-merge"), installed on `Assistant` only, permissions Contents RW and Pull requests RW, no other. Its app id and private key are Actions secrets readable only by the classifier workflow. The classifier approves and enables auto-merge **with the App's installation token, never `GITHUB_TOKEN`**: GitHub starts no workflow for events caused by `GITHUB_TOKEN`, so a `GITHUB_TOKEN` merge would get no `ci.yml` push run on master and auto-deploy (`deploy/autodeploy.py:80-101`, push run on the exact sha) would never ship it. The Actions approval setting stays off.
- `Labworkspace309` lowered from admin to write (owner kept write after Gate 1 G1T088-04; see Owner decisions). Existing ruleset fields stay: `require_extra_approval_for_unattributed_changes` true, merge methods squash and merge.
- The classifier refuses (founder tier) any PR touching `.github/**`; GitHub runs `pull_request_target` from the base branch, so a PR cannot change the classifier that judges it.
- Human PRs (owner decision 2026-12-20, Q1 = b): the repository **admin** role is a bypass actor on `master-protection`, so a Founder can merge their own PR without a second approval. Safe only because `Labworkspace309` is lowered to write first (bypass follows the account's role); the ruleset change and the role change happen in that order.

### D3. Tiers (first match wins, decided on the changed path list only)
| Tier | Rule |
|---|---|
| founder | PR not from the bot's fork, or author not `Labworkspace309` |
| founder | PR body lacks a valid host marker, or the marker says `tainted` (D5) |
| founder | any path outside the auto list below, any deletion or rename outside it, any symlink or executable-bit file, any file over 64 KiB, more than 20 files |
| auto | every path is under `tools/self/<name>/` (D4) and the manifest passes D4's auto rules |

Everything else is founder: `core/**`, `prompts/**`, `tools/**` outside `tools/self/`, `mcp/**`, `constraints/**`, `deploy/**`, `.github/**`, `scripts/**`, `tests/**`, `knowledge/**`, `docs/**`, config, migrations, the classifier. `docs/**` is founder because setup and ops docs are instructions humans follow as root. `knowledge/**` is founder and gives no gain in auto: the bot reads knowledge from `/var/lib/employee/knowledge`, seeded with `cp -r --update=none` (`deploy/autodeploy.py:454`, `deploy/install.sh:126`), so a merged edit to an existing file never reaches the running bot.

### D4. The self-tool zone
- Layout: `tools/self/<name>/manifest.toml`, `tools/self/<name>/tool.py`, `tools/self/<name>/cases.json` (input/expected-output pairs, data only). `<name>` follows the artifact rule `^[a-z][a-z0-9]{1,15}$` (`core/artifacts/manifest.py:11`) and must not shadow a built-in or MCP tool name.
- Manifest keys reuse the tool-artifact manifest (`core/artifacts/manifest.py:202`). Auto tier requires `class = "read"`, `hosts = []`, `secrets = []`, `allow = []`, `language = "python"`, `timeout_s ≤ 30`; any other value is founder tier (the classifier parses the manifest as data, never imports the tool).
- No bot-written Python test files: `pytest` collects any `test_*.py` (no `testpaths` in `pyproject.toml`), so a Founder running `pytest` locally would run bot code unsandboxed. Instead one core test (human-written) runs every `tools/self/*/cases.json` through the sandbox runner, in CI and locally.
- Discovery: at start the bot scans `tools/self/*/manifest.toml`, validates each, and registers the valid ones as tools named `self_<name>`. Invalid ones are skipped and logged. Never imported into the bot process.
- Execution: every call runs `tool.py` through the same sandbox runner as tool artifacts (`core/sandbox/pyrun.py`, `SandboxSpec`), with Python `-I`, no site-packages, no network, no secrets, read-only code, a fresh temp dir, the output cap of ToolHost. Results are untrusted tool output (wrapped like other tool results).
- Offered only to personas that list `self_*` or a specific `self_<name>` in their tools, plus Praw. Switch: `tools.self.enabled` (seeds `off`).
- CI needs no `ci.yml` change: plain `pytest` already collects the core test above.

### D5. The flow
1. A Founder (or Praw on a Founder's request) starts a code task with target `self` and a goal. Only Praw may call it. Off unless `code.self_enabled` is `on` (seeds `off`) and `code.enabled` is `on`.
2. The worker edits a clone of `Assistant` master in the sandbox (existing Phase 3A worker), runs the tests it can.
3. Host checks (existing: secret scan, path rules) run, then host pushes `ai/...` to the fork with token A.
4. Host opens the PR on `Assistant` (head `Labworkspace309:ai/...`) with token C through the GitHub REST API (D1). The PR body ends with a host-written marker: task code, run id, `taint=clean|tainted`, and the head commit sha. The model never writes the marker. Taint (decided after the builder check; nothing under `core/code/` tracks it today): the task is `tainted` if the Praw run that called `code_task` (or any later run that continued the task) was tainted by untrusted input at that moment (the engine's existing run taint state), stored on the `code_tasks` row and never cleared. The worker's own reads of the `Assistant` clone and its test output do not taint (master content is reviewed).
5. The classifier workflow (D6) labels the PR `self:auto` or `self:founder`.
   - auto: it approves and enables auto-merge with the App token (D2); GitHub merges after `test` passes; the merge is App-attributed, so the `ci.yml` push run starts on master and auto-deploy ships it after that run passes (~5 minutes plus CI time).
   - founder: the bot posts an HQ card in Discord with the PR link, tier reason and changed paths. A Founder reviews and approves on GitHub (the bot has no button that approves).
6. The bot reports the merge and deploy result in the task thread. A failed deploy rolls back (existing auto-deploy health check); the bot reports it.

No model tool can open a PR on `Assistant`: token B excludes it (D1) and token C never enters the gateway. This stops a model from opening a PR with a forged marker. The classifier also checks the marker's head sha equals the PR head.

### D6. The classifier
- File `.github/workflows/self-classify.yml`, event `pull_request_target` (types opened, synchronize, reopened, edited), permissions `contents: read`, `pull-requests: write`. No `actions/checkout` of the PR head; no step runs PR code.
- It reads the PR via the API (author, head repo, changed files with status, body marker; sizes and modes from the git trees API because the files API has no size, spec §5.7), applies D3, writes a label and a short comment with the verdict and the reasons.
- auto: approves and enables auto-merge (squash) with the App installation token (`actions/create-github-app-token`, pinned by sha). `GITHUB_TOKEN` only reads. On a later push the approval is dismissed (D2) and the workflow runs again.
- founder: removes any earlier `self:auto` label and approval.
- The classifier is a held path (`.github/**`), so changing it always needs a manual deploy and a human-merged PR.

### D7. Kill switches and limits
- `code.self_enabled` off stops new self tasks; `tools.self.enabled` off stops all self tools at once (no deploy needed).
- At most 3 open self PRs; at most 10 self tasks per day; each counts against the existing budget guard.
- Owner emergency stops on GitHub (G1T088-05): turn off `allow_auto_merge`, disable the self-classify workflow, or suspend the App installation. The classifier reads `allow_auto_merge` before approving and treats a missing value as off.

## Constraints
- Public repo: the existing secret scan runs on every push; the PR body carries no internal data beyond the goal text the requester wrote.
- The worker and model never see tokens A, B or C, or the App key.
- No change to auto-deploy logic; held paths stay manual.
- Step 4 of the owner prerequisites: lower `Labworkspace309` to write **before** adding the admin bypass.
- Existing tests and the `test` check stay required on every PR.

## Owner prerequisites (before the feature is switched on)
1. Create tokens A, B and C (D1); put them in `.env.local` and `/etc/employee/employee.env`; revoke the classic PAT.
2. Fork `Assistant` to `Labworkspace309`.
3. Create the org GitHub App (D2), install it on `Assistant` only, store its id and key as Actions secrets.
4. Apply D2 (ruleset, auto-merge, lower `Labworkspace309` to write).
5. Merge and manually deploy the classifier workflow (held path `.github/**`).
6. Sign `docs/helper/setup.md` §12.1 for code tasks.

## Probes (run before Gate 2; results recorded in the test report)
- P-SC1: token C (Pull requests RW, Contents R on `Assistant`) can open a PR whose head is `Labworkspace309:<branch>`. If not, stop and re-plan with security (no fallback is pre-approved).
- P-SC2: the App's approval counts toward the 1 required approval, auto-merge fires after `test`, the squash commit gets a `ci.yml` push run on master, and auto-deploy ships it (end to end, on a throwaway self tool).
- P-SC3: tokens A, B and C each cannot merge, approve, push to `Assistant` master or edit the ruleset; token B gets 404 on `Assistant` writes (each call refused).
- P-SC4: a PR that edits `self-classify.yml` is judged by master's version and gets `self:founder`.
- P-SC5: a self tool cannot reach the network, read `/etc/employee`, or write outside its temp dir on the VPS (bwrap) and on macOS.

## Left to the sa spec
- Exact marker format and its verification in the classifier (D5 step 4).
- Where the run taint is read from in the engine and how it reaches `code_tasks` (D5 step 4).
- Whether the self-tool runner reuses `ToolHost` directly or a thin sibling (same sandbox spec either way).
- Schema changes for `code_tasks` (target `self`, fork owner), if any, with every CHECK listed (sa rule 18).
- Strings (Thai/English) for the HQ card and thread messages.
- Reverse operations for every grant (sa rule 19): turning a tool off, closing a self PR, reverting a merged self tool.

## Owner decisions
- 2026-12-20: design approved. Q1 (human PRs under the 1-approval rule): (b) admin role bypasses, after `Labworkspace309` is lowered to write. Option (a), every human PR needs the other Founder, was not chosen.

- 2026-12-20, after Security Gate 1 (`docs/security/2026-12-20-gate1-task088-self-change.md`):
  - G1T088-01 accepted: a tainted run cannot start or continue a self task (`tainted_run`); no PR is published. Narrows D5.
  - G1T088-02 accepted: self tasks and self tools run on Linux only; macOS returns `not_configured` / `sandbox_unavailable`.
  - G1T088-04 **not accepted**: `Labworkspace309` keeps the **write** role (owner choice). Accepted risk: with write and token C (Pull requests RW), the account can approve PRs it did not author and that approval counts. Compensating control (main thread, to be confirmed at Gate 2): a `pull_request_review` workflow in which the App dismisses any review by `Labworkspace309` on any PR, plus probe P-SC3b showing the dismissal happens before merge.
  - OQ-1: the deployer writes a short status file of fixed tokens that the bot may read; the bot never reads `deploy.jsonl`.
  - OQ-2: (a) a human clicks "Sync fork" when needed; token A never gets Workflows.
  - G1T088-05: D7's stop list is replaced by: `allow_auto_merge` off, disable the self-classify workflow, suspend the App installation (the Actions approval setting does not stop App approvals).

## Builder check (2026-12-20)
A fresh reviewer read this design against the repository. Fixed from its findings: merge via App token instead of `GITHUB_TOKEN` (no push CI run otherwise); token C split out of token B (one permission set per fine-grained PAT); host opens the self PR outside the gateway; taint source defined; `knowledge/**` moved to founder tier (seeding never updates existing files); tool name rule aligned with the artifact rule; `class = "read"` required for auto; bot-written tests replaced by data-only `cases.json`.
