---
title: "Auto-deploy from GitHub master — spec (TASK-085)"
date: 2026-12-04
status: "Built; Gate 1 and Gate 2 CONDITIONAL_APPROVE; timer not enabled (owner checklist G1T085-02, live probes P-AD0..4)"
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
| OQ-4 | Discord failure notices through a webhook in #bot-log? | **NOT in this build.** No webhook code, file or design is kept; a new spec is needed if it is wanted later. |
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
`REPO_URL=https://github.com/Lab-Work-Space/Assistant.git`, `API=https://api.github.com/repos/Lab-Work-Space/Assistant`, `WORKFLOW=ci.yml`, `APP=/opt/employee/app`, `VENV=/opt/employee/venv`, `STATE=/var/lib/employee-deploy` (root 0700), `GIT=/usr/local/bin/git`. Git is called with fixed flags (`core.hooksPath=/dev/null`, `core.fsmonitor=false`, `submodule.recurse=false`, `protocol.allow=never`, `protocol.https.allow=always`) and NO `safe.directory` (G1T085-06). `tree_ok` runs before any root git call (including recovery): `APP`, `APP/.git` and `APP/.git/config` must be root-owned and not group- or other-writable, else `deploy.tree_owner`, exit 1. `LOCK=STATE/deploy.lock` (G1T085-07). Employee steps run as transient units: `systemd-run --uid=employee --gid=employee --pipe --wait --collect --quiet -- <argv>` (G2T085-05).

### 3.2 Pre-conditions
Any failure ends the tick and logs the event named in brackets.
- **P1.** `STATE/PAUSE` absent. The unit also carries `ConditionPathExists=!` for it.
- **P2.** Non-blocking `fcntl.flock` on `STATE/deploy.lock` (root-only state dir). If the lock is held, exit 0 silently.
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
6. Hold paths: `git -c core.quotePath=false diff --no-renames -z --name-only HEAD T`, NUL-separated. The diff is cumulative, so a change anywhere in the range counts; `--no-renames` lists both sides of a rename. If any path matches, log [`deploy.manual_required paths=[<=20]`], exit 1, alert. Held patterns:
   - `deploy/**`
   - `.github/**` (a change there changes the gate itself)
   - `core/migration/versions/**` (OQ-1)
   - `scripts/*install*.sh`
   - `constraints/tools.*`
   - `constraints/artifact-worker.*`
   - `mcp/**`, except `mcp/*/policy.toml` and `mcp/access.toml`
7. Busy check, run as `employee` (`systemd-run`, `sqlite3 -init /dev/null -readonly /var/lib/employee/employee.db`), because the DB is employee-writable (G1T085-04). Any error counts as unknown and defers:
   - `SELECT count(*) FROM jobs WHERE status IN ('running','queued')`
   - `SELECT count(*) FROM code_tasks WHERE status IN ('cloning','running','shipping')` (`code/service.py` `LIVE`).
   - If either is above 0: [`deploy.deferred jobs= code=`], keep `busy_since`. If busy for 60 min or more: one [`deploy.busy_long`] alert. The deployer never forces (OQ-2).
   - Why wait: a restart turns running jobs into failed rows (`core/jobs/repo.py` `orphan_running`).
8. Venv, only if `sha256(git show T:constraints/requirements.lock)` differs from `VENV/.lock-sha256` (a missing marker counts as different). The bot keeps running during this step. The lock is read with `cat-file -s` first and capped at 256 KiB, must be ASCII, and must pass `lock_ok` (only `name==ver` lines, `--hash=` lines, an env marker with no leading `-`, and `\` continuations). Build (G1T085-01, G2T085-01/05):
   - remove `VENV.new` (root), then `install -d -o employee` `VENV.new` and `python3.13 -I -m venv VENV.new`, both as `employee`
   - root writes `VENV.new/requirements.lock` (the copy lives inside `VENV.new`, because STATE is 0700 and employee cannot read it), with `O_CREAT|O_EXCL|O_NOFOLLOW`
   - `pip install --no-cache-dir --only-binary=:all: --require-hashes -r VENV.new/requirements.lock` as `employee` (timeout 1500 s)
   - remove pip as `employee`, then the `DISCORD_CHECK` and `OPUS_CHECK` import checks as `employee` with `python -I`
   - root: `find VENV.new ! -type d -links +1` must be empty (no hard link planted by wheel code); then `chown -R -h root:root` and `chmod -R go-w`; then `find -perm /6000` must be empty (no setuid or setgid)
   - root writes `.lock-sha256` (`O_EXCL|O_NOFOLLOW`)
   - any failure: [`deploy.venv_failed step=`], T goes into `bad_shas`, the service is not touched.
9. Stop window:
   - Re-run step 7. If busy, stop here.
   - Write `inflight.json {prev_sha, target, venv_swapped, t0}`.
   - `systemctl stop employee`.
   - `checkout --detach T`, then check that HEAD==T and the tree is clean.
   - If the venv was built: `rm -rf VENV.prev; mv VENV VENV.prev; mv VENV.new VENV`.
   - Run the MIN_SQLITE check (`SQLITE_CHECK`, mirrors `install.sh` L119) as `employee` through `systemd-run`, with `PYTHONDONTWRITEBYTECODE=1` and `python -I`.
   - Knowledge seed (`install.sh` L126 equivalent, `cp -r --update=none`) as `employee`.
   - Record `NRestarts` and the wall clock T0 in UTC.
   - `systemctl reset-failed employee.service`, then `systemctl start employee` (G2T085-03: a crash-loop leaves start-limit-hit, which refuses a start). The migration runs in ExecStartPre; with migrations held it is a no-op.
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
- Stop; `checkout --detach prev_sha`, then require rc 0, HEAD==prev_sha and a clean tree (G2T085-04). If the checkout cannot be verified, do not start: [`deploy.rollback_failed reason=checkout`], write PAUSE, exit 1. Otherwise: if `venv_swapped`, `rm -rf VENV; mv VENV.prev VENV`; `reset-failed` and start; run the step 10 health check.
- If healthy: [`deploy.rolled_back sha prev reason`], T goes into `bad_shas` (keep the last 50), `consecutive_rollbacks+=1`. At 2, write PAUSE with reason [`deploy.paused`].
- If the rollback is unhealthy too: [`deploy.rollback_failed`] at CRITICAL, write PAUSE, exit 1. The unit keeps `Restart=on-failure`. This also catches an environment fault such as a Discord outage, so a good SHA is not marked bad forever.

### 3.5 Schema caveat
Code behind the DB: `core/migration/runner.py` raises `schema_ahead`, ExecStartPre exits 2, and the unit stays failed (`RestartPreventExitStatus=2`). Holding migration commits (OQ-1) makes every automatic rollback schema-compatible.

### 3.6 Recovery and controls
- **Recovery** (`inflight` exists, e.g. a crash or reboot mid-deploy): if HEAD==target and the health check passes, finalize as success; otherwise roll back to `prev_sha` as in §3.4. Log [`deploy.recovered`].
- **Kill switch:** `touch /var/lib/employee-deploy/PAUSE` pauses; `rm` resumes (the service's `ConditionPathExists` and the tick both check it). The hard switch is `systemctl disable --now employee-autodeploy.timer`. PAUSE is written by `paused` (two rollbacks) and `rollback_failed`.
- **Manual deploys** (install.sh, migrations, held paths) run under `flock /var/lib/employee-deploy/deploy.lock <command>` (the same lock file as `LOCK`, §3.2 P2). The deployer then adopts the new HEAD as its baseline, because the baseline is always the real HEAD.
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
  - `Environment=PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/var/lib/employee-deploy LANG=C.UTF-8` (G2T085-02: `/usr/sbin` and `/sbin` were missing)
  - `StateDirectory=employee-deploy`, `StateDirectoryMode=0700`, `UMask=0022`
  - `TimeoutStartSec=40min`, `Nice=10`, `IOSchedulingClass=idle`
  - `ConditionPathExists=!/var/lib/employee-deploy/PAUSE`
  - Hardening: `PrivateTmp ProtectHome NoNewPrivileges ProtectKernelModules ProtectControlGroups ProtectClock LockPersonality RestrictRealtime SystemCallArchitectures=native RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK ProtectSystem=full`
  - Do not use `ProtectSystem=strict`: root writes `/opt/employee/app` and the venv. No `CapabilityBoundingSet`: root needs chown, git and systemctl.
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
| tree_owner | ERROR | 1 |
| git_failed | ERROR | 1 |
| bad_sha | INFO | 0 |

- **No webhook in this build** (OQ-4). The deployer reads no secret and sends nothing outside the journal, `deploy.jsonl` and GitHub reads.

## 6 Security and privacy (requires Security Gate 1)

### 6.1 Threat model
- **T1.** GitHub account or push compromise: code runs as `employee`, which exposes all bot secrets. CI green is a quality gate, NOT a security gate: a pusher can write malicious code that passes the tests. `.github/**` changes are held, so the gate cannot be edited silently. Mitigations: 2FA on the owner and org accounts (owner checklist G1T085-02, not checkable from code); a master ruleset that blocks force-push and deletion; I1; held paths; kill switch. Signed commits are off (OQ-5).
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
- No secrets are read by the deployer (no webhook in this build).
- Never log API bodies or commit messages.
- The root state dir (`STATE`, 0700, root-owned) holds `state.json` (0600), `deploy.lock`, `inflight.json` and `history.jsonl`; `employee` cannot read it.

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
- **P-AD0.** Full `[Service]` block probe. Required before anything else is added to the units. It must show, under the unit's directives:
  - `systemd-run --uid=employee --pipe --wait --collect --quiet -- id` returns the employee uid;
  - git fetch; the venv build as employee and the pip step (`--require-hashes`) and the import checks;
  - `systemctl reset-failed`, stop and start;
  - a rollback (`--fail-health`) after the G2T085-03 and -04 fixes;
  - the PAUSE re-arm probe: touch PAUSE, wait two intervals, `rm` it, then `systemctl list-timers` shows the timer re-armed (G2T085-10a);
  - `deploy.jsonl` is written and `state.json` is 0600.
  - Open (G2T085-10b): `TimeoutStartSec=40min` is below the worst case of about 50 min; raise it to 60 min or lower the pip timeout.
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
  - runtime-lock smoke: a venv, `pip install --only-binary=:all: --require-hashes -r constraints/requirements.lock`, then the `install.sh` import checks
  - "Install runtime + dev locks into .venv": `python -m venv .venv`, then `.venv/bin/pip install --only-binary=:all: --require-hashes -r constraints/requirements.lock -r constraints/dev.lock` (repo-root `.venv`, same layout as a dev machine; the tests run `.venv/bin/python` scripts)
  - `.venv/bin/python -m pytest -q -rs -p no:cacheprovider` (`-rs` prints each skip reason)
- Known gap: `constraints/dev.lock` lacks about 12 runtime pins (mcp, httpx, ...), so both locks are installed together. Regenerate `dev.lock` with uv later (owner or devops task).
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
- Live probes P-AD0 to P-AD4 (§8) and the owner checklist G1T085-02 (`docs/helper/setup.md` §8.2.2) must pass before `systemctl enable --now employee-autodeploy.timer`. The timer is not enabled.
- G2T085-10b (`TimeoutStartSec=40min`), G2T085-05 residual (`systemd-run` without extra sandbox directives), G2T085-12 notes, and the CI `apt-get update` gap are open.
- `constraints/dev.lock` regeneration (§9).
- The CHANGELOG Unreleased entry is not written.

## 12 Book
Chapters updated with this build: `operations.md` (deploy units, kill switch, state: built, not enabled), `architecture.md` (deploy decision, CI gate), and `00-INDEX.md` (status and Docs Map).
