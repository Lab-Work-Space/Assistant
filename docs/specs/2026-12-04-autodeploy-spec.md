---
title: "Auto-deploy from GitHub master — spec (TASK-085)"
date: 2026-12-04
status: "Gate 1 pending"
---

# Auto-deploy from GitHub master — spec (TASK-085)

## Contents
- 0 Owner decisions · 1 Module · 2 Actors and boundaries · 3 Logic · 4 Diagrams · 5 Contracts · 6 Security · 7 Tests · 8 Live probes · 9 CI workflow · 10 Stays manual · 11 Assumptions and open items · 12 Book

## 0 Owner decisions (adopted defaults)
Status: the owner's answers below are adopted as defaults for Gate 1. The "recommended default" of each open question is the one recorded here, except OQ-4.

| OQ | Question | Adopted decision |
| :--- | :--- | :--- |
| OQ-1 | Auto-deploy commits that add migrations? | **Hold for manual.** Migration commits are never auto-deployed. Option B (pre-deploy backup and restore) is not in this build. |
| OQ-2 | Busy policy | **Defer** while `jobs` or `code_tasks` are live. **Never force.** Alert once at 60 min busy (`deploy.busy_long`). |
| OQ-3 | Deploy window | **Any time.** |
| OQ-4 | Discord failure notices through a webhook in #bot-log? | **NOT in this build.** Optional later. The webhook design in §5 is recorded but not built. |
| OQ-5 | Verify signed commits on the VPS? | **Off.** Rely on 2FA, and on the ruleset that blocks force-push and deletion. |
| OQ-6 | Auto-rebuild the venv when `requirements.lock` changes? | **Yes.** |
| OQ-7 | Interval | **5 min.** |
| OQ-8 | Run the Linux bwrap tests in CI (bubblewrap plus the AppArmor sysctl)? | **Yes**, with a skip fallback: if the sysctl or bubblewrap is absent, the tests are skipped with a reason, not deleted. |

## 1 Module
Pull-based deploy from GitHub `master`. A commit is deployed only when its CI run is green.

New files:
- `deploy/autodeploy.py`: the deployer. A source copy only; installed by root as `/usr/local/sbin/employee-autodeploy` (stdlib Python).
- `deploy/employee-autodeploy.service` and `deploy/employee-autodeploy.timer`: root oneshot and timer (manual install, §10).
- `.github/workflows/ci.yml`: the CI gate (§9).
- `tests/test_autodeploy.py`: unit tests with a fake runner, fake HTTP and a fake clock (§7).

Edits:
- `tests/code/test_workspace.py`: `test_rm_clears_uchg_and_mode_000` gets `@pytest.mark.skipif(not hasattr(os, "chflags"), reason="BSD file flags")`.

No DB schema change. No migration. `install.sh` and `tests/test_install_plan.py` are unchanged.

## 2 Actors and boundaries
- **GitHub** (untrusted transport, trusted for identity). Repo `Lab-Work-Space/Assistant` (public). Actions workflow `ci.yml`.
- **VPS root**, through `employee-autodeploy.service`, a root oneshot run by a timer. It runs ONLY the installed copy `/usr/local/sbin/employee-autodeploy`, git, and the stdlib pip that `python3.13 -m venv` puts in each new venv.
- **VPS `employee`** (the bot, hardened, unprivileged). Repo code runs only as this user: the migration (ExecStartPre), the checks, and the knowledge seed.

Invariant **I1**: root never runs code from the repo. The checkout's `deploy/autodeploy.py` is a source copy only. Why: S11-05 (`install.sh` L6, "bash must not run a file that changes under it"), and it keeps "push to master" from becoming "root on the VPS".

Trust boundary: anyone who can push to master can run code as `employee` (and so reach every secret in `/etc/employee/employee.env`) within about 5 min plus CI time.

## 3 Logic

### 3.1 Constants
`REPO_URL=https://github.com/Lab-Work-Space/Assistant.git`, `API=https://api.github.com/repos/Lab-Work-Space/Assistant`, `WORKFLOW=ci.yml`, `APP=/opt/employee/app`, `VENV=/opt/employee/venv`, `STATE=/var/lib/employee-deploy` (root 0700), `GIT=/usr/local/bin/git`. Git is always called as `git -c safe.directory=/opt/employee/app`. `SETTLE_TIMEOUT_S=120` (client.py).

### 3.2 Pre-conditions
Any failure ends the tick and logs the event named in brackets.
- **P1.** `STATE/PAUSE` absent. The unit also carries `ConditionPathExists=!` for it.
- **P2.** Non-blocking `fcntl.flock` on `/run/lock/employee-deploy.lock`. If the lock is held, exit 0 silently.
- **P3.** If `STATE/inflight.json` exists, run Recovery (§3.6) first.
- **P4.** Tree clean: `status --porcelain --untracked-files=all` is empty [`deploy.tree_dirty`, exit 1].
- **P5.** If sha256 of `APP/deploy/autodeploy.py` differs from the installed copy, log [`deploy.deployer_stale`] once per HEAD and continue.

### 3.3 Happy path, one tick
1. `git ls-remote REPO_URL refs/heads/master` gives T. This is not an API call. A failure logs [`deploy.remote_failed`].
2. If T == HEAD: no-op, no log. If T is in `state.bad_shas`: no-op, logged once.
3. One API call: `GET {API}/actions/workflows/ci.yml/runs?head_sha=T&event=push&branch=master&per_page=20`. Headers: `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: employee-autodeploy`. Timeout 15 s; body capped at 1 MiB. T is deployable only if some run has ALL of: `head_sha==T`, `path==".github/workflows/ci.yml"`, `event=="push"`, `head_branch=="master"`, `repository.full_name=="Lab-Work-Space/Assistant"`, `status=="completed"`, `conclusion=="success"`.
   - No run yet, or a run still in progress: [`deploy.ci_pending`], exit 0.
   - Every completed run failed: [`deploy.ci_failed`]. T is NOT added to `bad_shas`, because a re-run may pass.
   - HTTP error, timeout or schema error: [`deploy.ci_unknown status=`], fail closed.
   - Rate: at most one call per tick, and only when T changed. That is at most 12 per hour against the unauthenticated limit of 60 per hour per IP.
4. `git fetch --no-tags REPO_URL +refs/heads/master:refs/remotes/autodeploy/master`. The fetch uses the URL, never the configured remote. The fetched ref must equal T [else `deploy.sha_moved`, retry next tick].
5. Ancestry:
   - `merge-base --is-ancestor T HEAD` holds: [`deploy.head_ahead`] once, no-op (a manual deploy is ahead of master).
   - `merge-base --is-ancestor HEAD T` fails: [`deploy.not_descendant`] (force push or divergence), exit 1, alert.
6. Hold paths: `git diff --name-only HEAD T`. The diff is cumulative, so a change anywhere in the range counts. If any path matches, log [`deploy.manual_required paths=[<=20]`], exit 1, alert. Held patterns:
   - `deploy/**`
   - `.github/**` (a change there changes the gate itself)
   - `core/migration/versions/**` (OQ-1)
   - `scripts/*install*.sh`
   - `constraints/tools.*`
   - `constraints/artifact-worker.*`
   - `mcp/**`, except `mcp/*/policy.toml` and `mcp/access.toml`
7. Busy check, read-only as root with `sqlite3 -readonly /var/lib/employee/employee.db`:
   - `SELECT count(*) FROM jobs WHERE status IN ('running','queued')`
   - `SELECT count(*) FROM code_tasks WHERE status IN ('cloning','running','shipping')` (`code/service.py` `LIVE`).
   - If either is above 0: [`deploy.deferred jobs= code=`], keep `busy_since`. If busy for 60 min or more: one [`deploy.busy_long`] alert. The deployer never forces (OQ-2).
   - Why wait: a restart turns running jobs into failed rows (`core/jobs/repo.py` `orphan_running`).
8. Venv, only if `sha256(git show T:constraints/requirements.lock)` differs from `VENV/.lock-sha256` (a missing marker counts as different). The bot keeps running during this step. Commands mirror `install.sh` L115–122:
   - `rm -rf VENV.new && python3.13 -m venv VENV.new`
   - `VENV.new/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r STATE/requirements.lock`
   - remove pip as in L117
   - write `.lock-sha256`
   - run the L121 and L122 import checks as `employee` with the VENV.new python
   - any failure: [`deploy.venv_failed step=`], T goes into `bad_shas`, the service is not touched.
9. Stop window:
   - Re-run step 7. If busy, stop here.
   - Write `inflight.json {prev_sha, target, venv_swapped, t0}`.
   - `systemctl stop employee`.
   - `checkout --detach T`, then check that HEAD==T and the tree is clean.
   - If the venv was built: `rm -rf VENV.prev; mv VENV VENV.prev; mv VENV.new VENV`.
   - Run the MIN_SQLITE check (`install.sh` L119) as `employee` with `PYTHONDONTWRITEBYTECODE=1`.
   - Knowledge seed (`install.sh` L126) as `employee`.
   - Record `NRestarts` and the wall clock T0 in UTC.
   - `systemctl start employee`. The migration runs in ExecStartPre; with migrations held it is a no-op.
   - Log [`deploy.started sha prev venv_rebuilt`].
10. Health. HEALTHY when, within 180 s:
    - `/var/log/employee/app.jsonl` has a line with `ts>=T0` (`ts` is a UTC isoformat string, `logsystem.py` `_render`) and `system=="discord"`, `event=="gate.allowlist_applied"` (emitted in `_intake_ready` just before `ready.set()`);
    - AND there is no `event=="startup.refused"` with `ts >= T0`;
    - AND after a further 60 s, `systemctl show -p ActiveState,NRestarts,MainPID` gives `active`, NRestarts equal to the baseline, and the same MainPID.
    - Code comment for devops: `shortcut: reads app.jsonl only; if the inode changed since T0, also read app.jsonl.1`.
11. Success:
    - Log [`deploy.succeeded sha prev duration_s`].
    - Delete `inflight`; set `state.last_ok=T`, `consecutive_rollbacks=0`; append one line to `STATE/history.jsonl`.
    - Keep `VENV.prev` until the next success.
    - User-visible: the bot posts `online: <host> <version> clients=n/m` to #bot-log (`client.py` `_summary`).

### 3.4 Rollback
Triggered by any of: inactive, restarted, `refused:<code>`, `no_ready`.
- Stop; `checkout --detach prev_sha`; if `venv_swapped`, `rm -rf VENV; mv VENV.prev VENV`; start; run the step 10 health check.
- If healthy: [`deploy.rolled_back sha prev reason`], T goes into `bad_shas` (keep the last 50), `consecutive_rollbacks+=1`. At 2, write PAUSE with reason [`deploy.paused`].
- If the rollback is unhealthy too: [`deploy.rollback_failed`] at CRITICAL, write PAUSE, exit 1. The unit keeps `Restart=on-failure`. This also catches an environment fault such as a Discord outage, so a good SHA is not marked bad forever.

### 3.5 Schema caveat
Code behind the DB: `core/migration/runner.py` raises `schema_ahead`, ExecStartPre exits 2, and the unit stays failed (`RestartPreventExitStatus=2`). Holding migration commits (OQ-1) makes every automatic rollback schema-compatible.

### 3.6 Recovery and controls
- **Recovery** (`inflight` exists, e.g. a crash or reboot mid-deploy): if HEAD==target and the health check passes, finalize as success; otherwise roll back to `prev_sha` as in §3.4. Log [`deploy.recovered`].
- **Kill switch:** `touch /var/lib/employee-deploy/PAUSE` pauses; `rm` resumes. The hard switch is `systemctl disable --now employee-autodeploy.timer`.
- **Manual deploys** (install.sh, migrations, held paths) run under `flock /run/lock/employee-deploy.lock <command>`. The deployer then adopts the new HEAD as its baseline, because the baseline is always the real HEAD.
- **Log noise:** an event is written only when `(event, sha)` differs from `state.last_event`.
- **Exit codes:** 0 for no-op, pending, deferred or success; 1 for refusals, rollbacks and rollback_failed. Exit 1 makes the unit show in `systemctl --failed`.

## 4 Diagrams

```mermaid
flowchart TD
    Tick["timer tick"] --> Pause{"PAUSE or lock held?"}
    Pause -- yes --> End0["exit 0"]
    Pause -- no --> Ls["ls-remote master = T"]
    Ls --> Same{"T == HEAD or T bad?"}
    Same -- yes --> End0
    Same -- no --> Api["GET ci.yml runs head_sha=T"]
    Api --> Green{"push/master/success?"}
    Green -- no --> End0
    Green -- yes --> Fetch["fetch; T matches; HEAD ancestor of T"]
    Fetch --> Hold{"held paths in diff?"}
    Hold -- yes --> Alert["manual_required, exit 1"]
    Hold -- no --> Busy{"jobs or code tasks live?"}
    Busy -- yes --> End0
    Busy -- no --> Venv["build venv.new if lock changed"]
    Venv --> Swap["stop, checkout T, swap venv, start"]
    Swap --> Health{"healthy in 180s + 60s?"}
    Health -- yes --> Ok["succeeded"]
    Health -- no --> Rb["rollback prev SHA and venv.prev"]
    Rb --> Rh{"healthy?"}
    Rh -- yes --> Bad["bad_shas += T; 2 in a row -> PAUSE"]
    Rh -- no --> Crit["rollback_failed, PAUSE"]
```

```mermaid
sequenceDiagram
    participant Tm as "Timer"
    participant D as "autodeploy (root)"
    participant GH as "GitHub"
    participant S as "employee.service"
    Tm->>D: start oneshot
    D->>GH: git ls-remote refs/heads/master
    GH-->>D: T
    D->>GH: GET workflows/ci.yml/runs?head_sha=T&event=push&branch=master
    GH-->>D: workflow_runs[] (validated fields)
    D->>GH: git fetch URL master
    D->>S: systemctl stop
    D->>D: checkout T, swap venv, checks as employee
    D->>S: systemctl start (migration ExecStartPre)
    S-->>D: app.jsonl gate.allowlist_applied, NRestarts stable
    D->>D: history.jsonl, state.json
```

## 5 Data, API and error contracts
- **Timer** `employee-autodeploy.timer`: `OnBootSec=5min`, `OnUnitInactiveSec=5min`, `RandomizedDelaySec=30s`, `AccuracySec=30s`, `WantedBy=timers.target`. `OnUnitInactiveSec` means ticks never overlap.
- **Service** `employee-autodeploy.service`:
  - `Type=oneshot`
  - `ExecStart=/usr/bin/python3.13 -I -S /usr/local/sbin/employee-autodeploy`
  - `Environment=PATH=/usr/local/bin:/usr/bin:/bin HOME=/var/lib/employee-deploy LANG=C.UTF-8`
  - `StateDirectory=employee-deploy`, `StateDirectoryMode=0700`, `UMask=0022`
  - `TimeoutStartSec=40min`, `Nice=10`, `IOSchedulingClass=idle`
  - `ConditionPathExists=!/var/lib/employee-deploy/PAUSE`
  - Hardening: `PrivateTmp ProtectHome NoNewPrivileges ProtectKernelModules ProtectControlGroups ProtectClock LockPersonality RestrictRealtime SystemCallArchitectures=native RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK ProtectSystem=full`
  - Do not use `ProtectSystem=strict`: runuser writes `/var/lib/employee/knowledge`. No `CapabilityBoundingSet`: runuser, chown and systemctl need root.
  - Probe P-AD0 (§8) is required before adding anything else (global rule).
- **`STATE/state.json`**: `{last_ok:str40, bad_shas:[str40] (<=50), consecutive_rollbacks:int, busy_since:iso|null, last_event:[event, sha]}`.
- **`STATE/inflight.json`**: `{prev_sha, target, venv_swapped:bool, t0:iso}`.
- **`history.jsonl`**: one line per started, succeeded, rolled_back or rollback_failed: `{ts, event, sha, prev, reason?, duration_s?}`. Append only, not rotated.
- **Log line**, to journald and `/var/log/employee-deploy/deploy.jsonl` (`LogsDirectory=employee-deploy`): `{ts, level, system:"deploy", event, fields}`, the same shape as `app.jsonl`.

Events and levels:

| Event | Level | Exit |
| :--- | :--- | :--- |
| ci_pending | INFO | 0 |
| ci_failed | WARNING | 0 |
| ci_unknown | WARNING | 0 |
| remote_failed | WARNING | 0 |
| sha_moved | INFO | 0 |
| head_ahead | INFO | 0 |
| deferred | INFO | 0 |
| busy_long | WARNING | 0 |
| not_descendant | ERROR | 1 |
| manual_required | WARNING | 1 |
| tree_dirty | ERROR | 1 |
| venv_failed | ERROR | 1 |
| started | INFO | 0 |
| succeeded | INFO | 0 |
| rolled_back | ERROR | 1 |
| paused | ERROR | 1 |
| rollback_failed | CRITICAL | 1 |
| recovered | WARNING | 0 |
| deployer_stale | WARNING | 0 |

- **Webhook (OQ-4): NOT in this build.** Recorded for later. If built: root 0600 file `/etc/employee/deploy-webhook`; sends only not_descendant, manual_required, busy_long, venv_failed, rolled_back, rollback_failed and paused; body is a fixed template with event, 12-character SHA and reason token; `allowed_mentions: {parse: []}`; never sends commit messages or file contents (untrusted text).

## 6 Security and privacy (requires Security Gate 1)

### 6.1 Threat model
- **T1.** GitHub account or push compromise: code runs as `employee`, which exposes all bot secrets. CI green is a quality gate, NOT a security gate: a pusher can write malicious code that passes the tests. `.github/**` changes are held, so the gate cannot be edited silently. Mitigations: org 2FA required; a master ruleset that blocks force-push and deletion; I1; held paths; kill switch. Signed commits are off (OQ-5).
- **T2.** Compromise of Actions or a third-party action: it can only change the verdict, not push (`contents: read`, `persist-credentials: false`, no secrets, actions pinned by SHA).
- **T3.** Spoofed status: not possible through the workflow-runs endpoint. The filter on path, event, branch, head_sha and repo replaces an app-id check. If check-runs is ever used instead, require `app.slug=="github-actions"` (app id 15368 is assumed and must be verified).
- **T4.** MITM: TLS only, system CA store, no TLS opt-out.
- **T5.** Lock change: hash-pinned wheels with `--only-binary` (no install-time code); the code runs as `employee`.
- **T6.** Bot-authored PRs (code tasks, prompt injection): the human merge stays the gate, but deploy now follows within minutes.
- **T7.** A compromised bot can forge or poison `app.jsonl` and force a rollback or fake health. Low risk: it is already compromised.

### 6.2 Validation points
- T and HEAD match `^[0-9a-f]{40}$`.
- API body capped at 1 MiB, with strict field checks.
- Paths from `git diff` are only matched, never executed.
- Subprocess argv lists only (no shell).
- No secrets are read by the deployer (the OQ-4 webhook is not built).
- Never log API bodies or commit messages.
- Mask in logs: a webhook URL, if ever built, is never logged.

## 7 Tests

### 7.1 Unit tests, `tests/test_autodeploy.py`
Fake runner, fake HTTP and fake clock.
- AT-1: no change, so no API call and no log.
- AT-2: CI pending.
- AT-3: CI failed, and T is not marked bad.
- AT-4: a green run with the wrong path, event, branch, head_sha or repo is not deployable.
- AT-5: `not_descendant` and `head_ahead`.
- AT-6: each held path pattern, including `policy.toml` allowed.
- AT-7: deferred, then `busy_long` once.
- AT-8: happy path; command order exact; venv untouched.
- AT-9: lock change; venv.new built before stop; swap; venv.prev kept.
- AT-10: `startup.refused` leads to rollback; the bad SHA is skipped next tick; a newer SHA is tried.
- AT-11: 2 rollbacks lead to PAUSE.
- AT-12: rollback unhealthy leads to CRITICAL plus PAUSE.
- AT-13: PAUSE present.
- AT-14: inflight recovery in both directions.
- AT-15: API 403, 5xx, timeout, oversize.
- AT-16: `sha_moved`.
- AT-17: `tree_dirty`.
- AT-18: lock held.
- AT-19: log dedupe.

### 7.2 Linux CI (§9)
One Linux-only skip is added (`test_workspace.py`, as in §1). Each further Linux-only skip needs a reason that names the platform dependency; the count is recorded in the Stage 6 report. No deletions.

## 8 Live probes (not yet run)
- **P-AD0.** Full `[Service]` block probe (fetch, pip, runuser, stop/start). Required before anything else is added to the units.
- **P-AD1.** Doc-only push is deployed; the online line shows the new version.
- **P-AD2.** Rollback through the operator flag `--once --fail-health` (root CLI only).
- **P-AD3.** The first green CI run on `master`.
- **P-AD4.** PAUSE stops a tick (the journal shows the condition failed).

## 9 CI workflow `.github/workflows/ci.yml`
- Triggers: `on: push: branches [master]` and `pull_request: branches [master]`.
- `permissions: contents: read`, no secrets.
- Concurrency `ci-${{ github.ref }}`, with `cancel-in-progress` true only for pull_request.
- One job `test` on `ubuntu-24.04`, `timeout-minutes: 30`. Ubuntu is chosen over a debian:trixie container: the container runs as root, which breaks the mode-000 permission tests, and Debian's git 2.47 is below the code-tool floor.
- Steps:
  - `actions/checkout@<full SHA> # vX` with `persist-credentials: false`
  - `actions/setup-python@<full SHA> # vX` with python 3.13, `cache: pip`, `cache-dependency-path: constraints/dev.lock`
  - `sudo apt-get install -y --no-install-recommends libopus0 bubblewrap` and `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` (OQ-8)
  - runtime-lock smoke: a venv, `pip install --only-binary=:all: --require-hashes -r constraints/requirements.lock`, then the `install.sh` L121/L122 import checks
  - `pip install --only-binary=:all: --require-hashes -r constraints/dev.lock` (already compiled for 3.13 and linux, `dev.lock` L2–3)
  - `python -m pytest -q -p no:cacheprovider`
- Action SHAs are resolved at build time from the latest release tags. They are not invented in this spec.
- Making it pass on Linux:
  - Known failure: `tests/code/test_workspace.py` `test_rm_clears_uchg_and_mode_000` calls `os.chflags` unconditionally. Fixed by the skipif in §1.
  - The darwin skips that already exist are in the sandbox, acceptance_code, acceptance_tools and tools_builtin conftests.
  - `sandbox_linux` tests ASSERT `available()` once bwrap exists (`sandbox/conftest.py` `lbackend`). Without the sysctl they would fail, not skip.
  - `filterwarnings="error"` (pyproject) turns any Linux-only warning into a failure.
  - Stage 5 runs the workflow on a branch first.

## 10 Stays manual
Installed or changed by hand, never by the deployer:
- Node, git and the binary pins (`scripts/node-install.sh`, the git source build).
- MCP installs (`scripts/mcp-install.sh`) and the SearXNG PIN.
- Every unit file, logrotate, ufw, sshd and apt.
- The env file.
- The deployer itself: `install -o root -m 0755 deploy/autodeploy.py /usr/local/sbin/employee-autodeploy`.
- Migrations (OQ-1).
- The first enable. The units and deployer are a one-time manual install, `docs/helper/setup.md` §8.2.2.

## 11 Assumptions and open items
Assumed and not verified (the suite was not run on Linux, and the systemd hardening was not probed):
- A venv still works after `mv` (the check runs it as `python -m`).
- Ubuntu runners allow the AppArmor userns sysctl (OQ-8).
- The `github-actions` app id 15368 (not used by this design).

Open items:
- P-AD0 to P-AD4 (§8).
- `docs/helper/setup.md` §8.2.2 (unit and deployer install) and the CHANGELOG Unreleased entry are still to be written (brief §8).

## 12 Book
Chapters affected once built: `operations.md` (deploy units, timers, auto-deploy, kill switch), `architecture.md` (deploy decision, CI), and the index status. The Book is updated after Stage 5, not by this spec.
