---
title: "Gate 2 - TASK-085 auto-deploy (code audit)"
date: 2026-12-04
status: "CONDITIONAL_APPROVE (G2T085-03 and -04 block enable; P-AD0 and G1T085-02 owner checklist pending)"
scope: "commit e29a0e7 plus audit fixes (uncommitted): .github/workflows/ci.yml, deploy/autodeploy.py, deploy/employee-autodeploy.{service,timer}, tests/test_autodeploy.py, mcp/github/policy.toml vs core/mcp/policy.py, docs/helper/setup.md 8.2.2"
---

# Gate 2 - TASK-085 auto-deploy

## Contents
- Verdict
- Gate 1 amendments check
- Findings (G2T085-01..13)
- Unit hardening: expected P-AD0 results
- Fixed in this audit
- Audited files (md5)

## Verdict
CONDITIONAL_APPROVE. I1 holds: root runs only the installed copy, every subprocess is an argv list (one `sh -c` with constant paths), git is hardened, repo code and wheel code run only as `employee`. The CI workflow is least-privilege and pinned (both SHAs checked against the upstream tags: checkout v7.0.1 = `3d3c42e5`, setup-python v7.1.0 = `6d4fd22b`). The policy block covers every write-class GitHub tool with a `repo` id.

Before the first `systemctl enable --now employee-autodeploy.timer`:
1. Backend fixes G2T085-03 and G2T085-04, test-first.
2. The main thread runs P-AD0, including the G2T085-10 checks.
3. The owner signs the G1T085-02 checklist (setup.md 8.2.2).

## Gate 1 amendments check
| ID | Code | Note |
| :--- | :--- | :--- |
| G1T085-01 | Implemented | `build_venv`: mkdir as root, venv/pip/rmpip/imports via `runuser -u employee`, then `chown -R -h root:root`, `chmod -R go-w`, `find -perm /6000`; `lock_ok` secondary check; pip tail 200 chars; `rmtree` asserts constants. install.sh L116 still runs pip as root (deferred to devops, as Gate 1 allowed). |
| G1T085-03 | Implemented | 57 rules; every write/irreversible tool with a `repo` id is covered; tools without a rule are class `settings` or `payment`, which the gateway refuses anyway. AT20 passes. Residual: G2T085-11. |
| G1T085-04 | Implemented | `counts`: `runuser ... sqlite3 -init /dev/null -readonly`; `scan`: `O_NOFOLLOW|O_NONBLOCK`, fstat regular/uid/nlink, last 4 MiB; `CODE_RE`. `app.jsonl.1` not read (documented shortcut). |
| G1T085-05 | Implemented | `-c core.quotePath=false diff --no-renames -z`. AT-6 has the rename case but no non-ASCII case (G2T085-13). |
| G1T085-06 | Implemented, one gap fixed | `GIT_FLAGS`, no `safe.directory`, `GIT_TERMINAL_PROMPT=0`, `tree_ok`. The recovery path skipped `tree_ok` (G2T085-08, fixed). |
| G1T085-07 | Implemented | Lock is `STATE/deploy.lock`. The spec still says `/run/lock` (G2T085-13). |
| G1T085-08 | Code: no secret read | The spec still has the webhook text (G2T085-13). |
| G1T085-02 | Owner | The checklist is in setup.md 8.2.2. The optional ruleset API check was not built (it was optional). |

## Findings

**G2T085-01 [Medium, FIXED] Root wrote through links that employee code could plant in `VENV.new`.** (`build_venv`, writes of `requirements.lock` and `.lock-sha256`)
- Scenario A: the import checks run wheel code as employee while `VENV.new` is still employee-owned. A pusher-chosen wheel ships a `.pth` that creates `VENV.new/.lock-sha256 -> /opt/employee/app/.git/config` (or `state.json`, or any file under /var, /opt, /srv, /run). `chown -h` keeps the link, and root's `open(..., "w")` then truncates and writes the target.
- Scenario B: employee's HOME is `/var/lib/employee`, which the bot can write. A compromised bot plants a user-site `.pth` that runs during `python3.13 -m venv` and links `VENV.new/requirements.lock`.
- Fix (done): `Deployer.put` opens with `O_CREAT|O_EXCL|O_NOFOLLOW`, and a failure becomes `venv_failed step=perms`. Every employee python call now passes `-I`. Test: `test_g2t085_01_...`.

**G2T085-02 [High, FIXED] `runuser` was not on the unit's PATH.** (`employee-autodeploy.service` `Environment=PATH=/usr/local/bin:/usr/bin:/bin`)
- On Debian, `runuser` lives in `/usr/sbin`. Every `emp()` call would return OSError (124), so the busy check would fail closed forever (`deferred jobs=unknown`) and no deploy would ever run.
- Fix (done): PATH is now `/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`.

**G2T085-03 [High, blocking, backend] A crash-looping commit makes the rollback fail, and the bot stays down.** (`rollback`, `deploy`: `systemctl start` with no `reset-failed`)
- `employee.service` has `Restart=on-failure`, `RestartSec=5s` and `StartLimitBurst=5` per 300 s. A commit that crashes at start reaches the limit inside the 180 s health window. `rollback()` then calls `systemctl start`, which systemd refuses (start-limit-hit). Result: `rollback_failed`, PAUSE, and the bot is down until the owner acts, even though the previous SHA is fine.
- Fix: run `systemctl reset-failed employee.service` before each `systemctl start` (deploy and rollback). Add a test in which the fake start fails until reset-failed is called.

**G2T085-04 [Medium, blocking, backend] The rollback ignores the checkout result.** (`rollback`: `self.g("checkout", "--detach", prev)`, return code unused)
- Scenario: a git process killed by `TimeoutStartSec` leaves `.git/index.lock`, or the disk is full. The checkout to prev fails, the service starts on T, the health check passes, and the deployer logs `rolled_back` and marks T bad while T keeps running.
- Fix: require `rc == 0 and self.head() == prev and self.clean()`. Otherwise do not start: emit `rollback_failed reason=checkout`, write PAUSE, exit 1. Still revert the venv. Add a test with `w.fail = {"checkout --detach " + A}`.

**G2T085-05 [Low, backend] Employee steps run inside the root unit, with no per-step kill and no hard-link check.** (`build_venv`, `emp`)
- Wheel code started by import1/import2 can fork a process that lives until the oneshot ends. Before the `chown -R` it can (a) hard-link employee-owned files on the same filesystem (for example `/var/log/employee/app.jsonl`) into `VENV.new`, so root chowns them to root (a DoS on the bot's logs, which then fails the `scan` uid check), and (b) keep write fds into `VENV.new` after the chown. The code here runs outside the bot's sandbox (no `ProtectSystem=strict`, `ProtectProc`, or seccomp).
- Impact stays at the employee level: venv code only ever runs as employee, and `fs.protected_hardlinks` stops links to root files.
- Fix: run each employee step as `systemd-run --wait --pipe --collect --uid=employee -p ProtectSystem=strict -p ReadWritePaths=/opt/employee/venv.new ...`, so stray processes die with the step. Then refuse `find VENV.new ! -type d -links +1` before the chown.

**G2T085-06 [Low, FIXED] An env marker could smuggle a single-dash pip option past `lock_ok`.**
- `x==1 ; python_version > "3" -r lib \` plus a `--hash` line passed the check. pip's `break_args_options` starts options at the first token that begins with `-`. Only the secondary check was affected, and pip runs as employee.
- Fix (done): reject a marker that has a `-` at the start or after whitespace. The real lock still passes. Test added.

**G2T085-07 [Low, FIXED] `ls-remote` used only the first line.**
- A branch named `a/refs/heads/master` also matches the pattern and sorts first. Any collaborator could cause `remote_failed` forever.
- Fix (done): match the exact ref on any line. Test added.

**G2T085-08 [Low, FIXED] Recovery ran root git before `tree_ok`.**
- Fix (done): `tree_ok` now runs first. Test added.

**G2T085-09 [Low, FIXED] `autodeploy.py` had no shebang.**
- The setup.md P-AD2 command `/usr/local/sbin/employee-autodeploy --once --fail-health` would fail with ENOEXEC, or be run by sh.
- Fix (done): `#!/usr/bin/python3.13 -IS`.

**G2T085-10 [Low, P-AD0] Timer and timeout behaviour to probe.**
- (a) `OnUnitInactiveSec=5min` together with `ConditionPathExists=!PAUSE`: a run skipped by the condition may not re-arm the timer, which would make "rm PAUSE resumes" false.
  - Probe: touch PAUSE, wait two intervals, rm PAUSE, then check `systemctl list-timers`.
  - Fallback: drop the Condition (`tick` already checks PAUSE), or use `OnCalendar=*:0/5`.
- (b) `TimeoutStartSec=40min` is shorter than the worst case: fetch 600 s + pip 1500 s + stop/start + two health windows of about 240 s each, roughly 50 min. A kill in the stop window leaves the bot down until the next tick recovers it.
  - Fix: raise the timeout to 60 min, or lower the pip timeout.

**G2T085-11 [Low] The policy rule matches `assistant` exactly.**
- `gh_repo` allows dots, so `Assistant.git`, and any old name GitHub redirects after a rename, are not matched. Whether the GitHub API accepts these forms is unverified (no network probes were run).
- Fix: `in = ["assistant", "assistant.git"]`, or select AT20's tools from `ids` containing `repo` rather than from `scope`.
- Owner action 4 (the PAT excludes Assistant) remains the real wall.

**G2T085-12 [Info]**
- `git show T:constraints/requirements.lock` is read in full before the 256 KiB cap (blob up to the GitHub 100 MB limit, held in root memory); `git cat-file -s` first would avoid that.
- The `deployer_stale` hash opens `APP/deploy/autodeploy.py` with symlinks followed (deploy/ is held, so only a commit the owner deploys by hand can change it).
- P-AD2 (`--fail-health`) marks a green T bad and adds 1 to `consecutive_rollbacks`. setup.md should tell the operator to remove T from `bad_shas` afterwards.
- The CI step runs `apt-get install` with no `apt-get update` first, which can fail on a stale runner index.

**G2T085-13 [Info, docs]**
- The spec was not amended as Gate 1 required:
  - §3.3 step 8 still shows root pip;
  - step 7 still shows root sqlite;
  - §3.2 P2 and §3.6 still say `/run/lock`;
  - §6.1 T1 still says "Mitigations: org 2FA required";
  - the webhook text is still in §5 and §6.2.
- AT-6 lacks the non-ASCII held-path case.
- Owner: sa/document.

## Unit hardening: expected P-AD0 results
- No directive is expected to break git, pip, runuser, sqlite3 or `systemctl stop/start` once the PATH fix is in.
  - `ProtectSystem=full` leaves `/opt`, `/var` and `/run` writable.
  - `ProtectHome=yes` is harmless, because employee's home is `/var/lib/employee`.
  - `NoNewPrivileges` does not affect root's `runuser` (no setuid gain).
  - `ProtectClock` adds a device policy that still allows the standard pseudo devices.
- P-AD0 must also cover:
  - a rollback (`--fail-health`), after G2T085-03 is fixed;
  - the PAUSE re-arm probe (G2T085-10a);
  - `deploy.jsonl` written and `state.json` 0600.

## Fixed in this audit (uncommitted)
- `deploy/autodeploy.py`:
  - shebang;
  - `lock_ok` marker check;
  - `ls-remote` exact-line match;
  - `tree_ok` before recovery;
  - `-I` on the employee python calls;
  - `Deployer.put` (`O_EXCL|O_NOFOLLOW`) for `requirements.lock` and `.lock-sha256`.
- `deploy/employee-autodeploy.service`: PATH now includes `/usr/sbin` and `/sbin`.
- `tests/test_autodeploy.py`: 4 new tests; the at9 needle is now `python3.13 -I -m venv`. `tests/test_autodeploy.py`: 71 passed (the full suite was not re-run).

## Audited files (md5, at review end)
```text
ceba0d8685dbe285593f4104846f927b .github/workflows/ci.yml
9b30d4b28e68e10269827563f2421ebe deploy/autodeploy.py
ee559361156ff0ee098032b716ee681c deploy/employee-autodeploy.service
dab28bbc1820a578f677053ac10e17a6 deploy/employee-autodeploy.timer
71909ce7ae4cc71cee99dd7ce9c02348 tests/test_autodeploy.py
c10f8dc026d25d3327c8197c4625f027 mcp/github/policy.toml
5639f32afae0b8154fc9eadb0bf2cf09 core/mcp/policy.py
c3854361842d7f9dc10e2b2c9296019d docs/helper/setup.md
```
