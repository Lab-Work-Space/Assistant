---
title: "Security Gate 2 — TASK-075 Linux sandbox backend (bubblewrap)"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-01-linux-sandbox-spec.md
gate1: docs/security/2026-12-01-gate1-linux-sandbox.md
---

# Security Gate 2 — TASK-075 Linux sandbox backend

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. New findings](#3-new-findings)
- [4. Fixes applied in this audit](#4-fixes-applied-in-this-audit)
- [5. What code reading proves](#5-what-code-reading-proves)
- [6. Pre-deploy VPS probes (owner)](#6-pre-deploy-vps-probes-owner)
- [7. Audited files (md5)](#7-audited-files-md5)

## 1. Verdict
**CONDITIONAL_APPROVE for macOS.** The macOS path changed only by refactoring: `check_spec` was extracted, `runtime_reads` gained a non-darwin branch, and `artifact_build._backend` now calls `backend_for`. Release on macOS is fine. No High or Critical findings.

**Linux stays disabled** until the owner runs the VPS probe log in section 6 (G1T075-07). The audit was code-only because no Linux host was available. G1T075-01..06, -08 and -11 are MET in code. -07, -09 and the runtime half of -10 are OPEN, as VPS-only checks. Two Low findings were fixed here (G2T075-02, -04). Two Low findings go to backend and the owner (G2T075-01, -03).

Tests after fixes: `tests/sandbox/test_fwd.py tests/sandbox/test_linux.py tests/test_secret_scrub.py` gave 86 passed. Then `tests/test_docs_index.py tests/sandbox tests/test_secret_scrub.py tests/test_install_plan.py` gave `392 passed, 4 skipped in 30.32s`.

## 2. Gate 1 conditions
| ID | Status | Evidence (content anchors) |
| :--- | :--- | :--- |
| 01 syscall add-back | MET (code); P0 confirms | `employee.service`: `SystemCallFilter=mount umount2 pivot_root capset` comes after `~@privileged`, with no `@mount`. `test_unit_file_meets_g1t075_01_03_05` asserts that none of the seven new-mount-API calls appear. This is consistent with upstream bwrap `main`, where no new-mount-API call was found. It was not checked against Debian's 0.11 build; P0 strace (probe 1) is the evidence. |
| 02 TasksMax | MET (code); R9/R10 open | fwd.py `relay()` is a single `selectors` loop; `test_fwd_is_single_threaded_and_capped`. fwd `main()` sets `RLIMIT_NPROC` before fork and exec. `build_argv` always ends in `FWD, f"nproc={NPROC}"`, even with no ports (`test_wrap_without_ports_still_enters_through_fwd_with_nproc`). Residual: G2T075-01. |
| 03 fd budget | MET (code); N10 open | `_Relays` `await self._sem.acquire()` runs before `sock_accept`, so the relay stops accepting at the cap. Cap is `max(4, min(64, soft // 64))`. Unit sets `LimitNOFILE=4096`, giving 64 conns, about 256 fds, 6% per wrap. Idle timeout is `EgressProxy._pipe` `IDLE_S`, and fwd has `IDLE_S = 300`. |
| 04 macOS deny parity | MET | `.env*` is refused on the first component under `project_root`, in `LinuxBackend._check_paths`. `pick_masks` emits only `os.path.lexists` paths. Binds use `_check_paths` realpaths. Tests cover `.env`, `.env.local`, `.envrc`, a symlink to `.env`, and realpath binds. DB `-journal`/`-wal` files created later are not masked, but they cannot be reached: their directory is `data_dir`, which `forbidden()` refuses equal-or-ancestor. |
| 05 writable mounts | MET (code); F14 open | `build_argv` puts `--size` before every `--tmpfs`. Dir masks get `--remount-ro m`, and `--remount-ro /dev` comes after `/dev/shm`. All three are asserted in the golden test. The oom_score_adj residual is S5; see G2T075-03. |
| 06 detection | MET | `_PROBE` checks `probe_userns_allowed` (`os.unshare(CLONE_NEWUSER)`) and `probe_ns_shared` (pid/net ns links compared with the bot's). `available()` fails closed on any result other than `"ok"`. `test_available_false_and_logged_for_each_probe_failure`. |
| 07 real-path probes | OPEN | `test_linux_real.py` drives the real `wrap()` → launch.py → bwrap → fwd path. The `lbackend` fixture runs a real, unpatched `available()`. It has not run anywhere yet, so there is no VPS log. |
| 08 golden allowlist | MET | `opts()` asserts every flag is in `ALLOWED_OPTS`. `REQUIRED` and `--cap-drop ALL` are present. `binds == [w]`. `--remount-ro /` is last. `build_argv` does not depend on `rules` except for shm size. |
| 09 P0 restore | OPEN | The unit comment records the three removed options. Each still needs its single-option P0 result in the spec and the unit. |
| 10 inherited fds | PARTIAL | fwd closes its listeners before `execvp`. Python sockets are CLOEXEC. The relay dup2s devnull over 0-2. F13 is still to run. |
| 11 spec §6 wording | MET | §6 states dedicated-host only (S2). The stale "no RLIMIT_NPROC" Resources line was fixed in this audit. |

Gate 1 notes: the lib-dynload walk is skipped off darwin (`runtime_reads` `if sys.platform != "darwin"` early return), so this is MET. Spawns happen on the loop thread: no `to_thread`/executor wraps `wrap()` or `create_subprocess_exec` in run.py, host.py, toolhost.py, artifact_build.py or code_task.py, so this is MET. A later-created mcp dir is not masked, the same as macOS (accepted).

## 3. New findings
- **G2T075-01 [Low] Two concurrent hostile sandboxes can still exhaust TasksMax.**
  - Evidence: `NPROC = 128` in linux.py, with `TasksMax=256`.
  - Impact: two sandboxes at the cap (a code child plus a compromised MCP server, or two children) leave the bot no tasks. Long-running MCP servers have no timeout.
  - Remedy:
    - Size so that `NPROC × concurrent sandboxes + bot baseline + 32 ≤ TasksMax`, either by raising TasksMax (MemoryMax and CPUQuota still bound the host) or by lowering NPROC.
    - Decide from R9/R10 with two bombs.
    - Chromium under 128 tasks must also be probed.
  - Owner: backend + devops.
- **G2T075-02 [Low] fwd relay died on EMFILE from `socket(AF_UNIX)` in `accept()`.** FIXED.
  - Children with `nofile=64` (net.py, imgconv, audioconv) hit it below MAXC. The uncaught OSError ended `relay()` and stopped their own egress.
  - It was self-DoS only, not a containment issue.
- **G2T075-03 [Low] The RSS watchdog undercounts setsid children (affects S5).**
  - Evidence: `_group_rss_kb` sums by launch pgid only.
  - Impact: a child can `setsid`, spread allocation over up to 128 tasks and write `0` to `oom_score_adj`. The cgroup OOM killer then picks the bot, which restarts and kills the child. macOS has the same blind spot.
  - Remedy:
    - On Linux, sum RSS over processes whose `/proc/<pid>/ns/pid` equals the wrap's pid ns, using probe R4b.
    - Or the owner re-signs S5 with this gap stated.
  - Owner: backend.
- **G2T075-04 [Low] The secret-scrub `_ALLOW` was keyed by call text only.** FIXED.
  - Any future file containing `os.execvp(cmd[0], cmd)` would have been exempt (global rule 5).
  - It is now keyed by (path, call text).
- Info:
  - No `--new-session`. The service has no controlling tty (MCP is spawned with setsid; other children have no tty), so TIOCSTI is not reachable. Revisit if the bot is ever run from a terminal.
  - `/usr/local` is bound as part of `/usr`. It is empty on the target.

## 4. Fixes applied in this audit
- `core/sandbox/fwd.py` `accept()`: `u = socket.socket(socket.AF_UNIX)` moved inside the `try`, with `t` closed on failure. New test: `test_fd_exhaustion_on_the_unix_side_drops_one_connection_and_relay_survives`.
- `tests/test_secret_scrub.py`: `_ALLOW` is keyed by `(relative path, call text)`.
- `docs/specs/2026-12-01-linux-sandbox-spec.md` §6 Resources line: NPROC=128 recorded, with residual G2T075-01. The spec md5 now differs from Gate 1's.

## 5. What code reading proves
- **fwd parsing.** `parse()` reads only the head before the first `--`, which `build_argv` emits. Caller args after it are never parsed. Ports are digits in 1-65535. Paths must start with `/run/sbx/`, with no `..` and no NUL. A wrong value exits 2 (fail closed). Ports come from `int()` in `build_argv`.
- **Relay bypass.**
  - Each host listener connects only to `127.0.0.1:<its port>`.
  - There are sockets only for listed ports, in a 0700 `mkdtemp` dir that is ro-bound at `/run/sbx`.
  - No caller binds `/tmp` (run dirs live under `toolruns/`, MCP dirs under `svc_data`), so other wraps' socket dirs are invisible.
  - The relay is a child of the exec'd cmd in the same userns with no caps. Killing or ptracing it gains nothing beyond direct `connect` to the same sockets.
- **Tokens.** The proxy token stays in stdin. `*_PROXY` is stripped from the env and the API key placeholder is set. `test_proxy_token_never_in_argv_or_env_and_close_is_idempotent`.
- **Fail closed.** Each of these makes `available()` return False: missing, setuid or too-old bwrap; bwrap refusing `/usr/bin/true`; a probe that is not `"ok"`. `wrap()` re-probes when it is not yet available. `get_backend` returns None on an unknown platform. `backend_for(None)` is None.
- **install.sh.** Refuses setuid bwrap, bwrap below 0.11, `max_user_namespaces=0`, a disabled unprivileged clone, and the AppArmor userns restriction. Runs a runuser bwrap probe. Writes no sysctls. The test hook applies only to non-root runs.

## 6. Pre-deploy VPS probes (owner)
Run with `--dedicated-host`, first under `systemd-run` with the unit's hardening, then inside the running bot. Log each probe ID, command and output in the spec.
1. P0 under `strace -f -e trace=%process,mount,umount2,pivot_root,chroot,capset,fsopen,open_tree,mount_setattr`; record the syscall list against 01. Then `systemctl show employee -p SystemCallFilter`.
2. P0 restore (09): re-add ProtectKernelTunables, ProtectKernelLogs and ProcSubset=pid one at a time, and keep each one bwrap still runs with.
3. `pytest -m sandbox_linux tests/sandbox/test_linux_real.py` (07).
4. Every spec §7 probe through real `wrap()`: F1-F12, N1-N9, L1-L3, E1-E3, R1-R8, K1-K2.
5. F13 (fds in each child: MCP stdio, run.py, artifact_build), F14 (50 MiB into `/dev/x` and into a mask dir fails).
6. N10: 500 connections per relay; bot fd count below 50% of 4096; a DB write and an MCP spawn still succeed.
7. R9 under attack load, with ≥32 tasks of headroom. R10 with one fork bomb, then two concurrent ones (G2T075-01). This also confirms that per-userns ucounts apply.
8. R4b: a setsid allocator child (G2T075-03).
9. Chromium path under NPROC=128 and shm 64 MiB.

## 7. Audited files (md5)
Taken at review end:
```
3695f7926858ecbeceeae47a4a9de0f5  core/sandbox/linux.py
eef059095ae1e5a481c401fda7b124e7  core/sandbox/fwd.py
18845554479651a15550dbe267b56419  core/sandbox/launch.py
2214dd4b642dae5a9cdaee3e5373ba6a  core/sandbox/macos.py
65b88108709935feb02f6a747fad345c  core/sandbox/__init__.py
c7e9d96c9a7aa3e847840320ef7d8185  core/sandbox/proxy.py
ed4eb385f261e47da4fa5af58deef8e5  core/tools_builtin/run.py
bbce230110fc6697b54cb7dfb3bffb97  core/artifacts/toolhost.py
503718bdd182cce30523064eb1f58351  core/mcp/host.py
c89fbdc05411106a2d510dac89413698  core/jobs/kinds/artifact_build.py
57d229ae48e548b389c08c6a5cf7e310  deploy/employee.service
f7845c9fa2a5f4252cebe9197667c408  deploy/install.sh
4bbd203a63811629f50141b95e5097a0  tests/sandbox/test_fwd.py
e6bbe878a12647dcf059a9873ff65352  tests/sandbox/test_linux.py
0ebf8492991292c6e1a41154849699a0  tests/sandbox/test_linux_real.py
ac9290606ce23110dcfb3f9ae6311d51  tests/sandbox/conftest.py
d6b617b3714c3f93f66e7a2c4912a33c  tests/test_secret_scrub.py
c58925ee83b374a171bf86c2152f6c6b  docs/specs/2026-12-01-linux-sandbox-spec.md
```

## Post-audit fix (main, 2026-12-02)
- G2T075-03 FIXED: core/tools_builtin/run.py `_sum_rss` also counts every process in a non-bot pid namespace that a group member runs in (procps `pidns`), so setsid descendants inside bwrap count. Tests: tests/test_run_rss.py. Probe R4b on the VPS still confirms.
- G2T075-01 stays open until R9/R10 on the VPS (NPROC × concurrent sandboxes + bot baseline + 32 ≤ TasksMax).
