---
title: "Security Gate 1 — Linux sandbox backend (TASK-075)"
gate: 1
task: TASK-075
date: 2026-12-01
status: CONDITIONAL_APPROVE
---

# Security Gate 1 — Linux sandbox backend (TASK-075)

## Contents
- [Verdict](#verdict)
- [Scope](#scope)
- [What passes](#what-passes)
- [Conditions](#conditions) — build-blocking G1T075-01..06, Gate 2 G1T075-07..11
- [Owner sign-offs](#owner-sign-offs)
- [Open questions](#open-questions)
- [Notes for Gate 2](#notes-for-gate-2)
- [Audited files](#audited-files)

## Verdict
**CONDITIONAL_APPROVE.** The design is sound. It uses bwrap without setuid, all six namespaces, `--unshare-net` with per-wrap unix-socket relays, `--disable-userns`, and detection that fails closed. The spec must take in G1T075-01..06 before the build starts. G1T075-07..11 are checked at Gate 2. The bot-wide unit relaxation needs owner sign-off S1.

## Scope
- Spec §1-§8 and design D1-D6.
- `core/sandbox/{__init__,macos,launch,linux,pyrun,proxy}.py`.
- Callers: `core/mcp/host.py` `_wrap`, `core/tools_builtin/run.py` `_group_rss_kb`, `core/jobs/kinds/artifact_build.py` `_backend`.
- Deploy: `deploy/employee.service`, `deploy/install.sh`.
- Earlier reports: G061-02 (docs/security/2026-11-29-gate1-task061.md), §11 gates.

Not covered: no Linux host was available, so every runtime claim below depends on the probes in spec §7.

## What passes
- **Network.** The netns has no route out. The only exits are relays for the listed ports. Abstract sockets are confined to the netns. Relay sockets sit in a 0700 dir in the bot's PrivateTmp and are bound read-only. Each wrap has its own relays, so G061-02 gets stronger: a survivor cannot reach a later spec's port, and pid-ns teardown kills setsid processes. The proxy token stays in stdin and never enters argv (fwd args carry only ports and paths). EgressProxy and `addr_ok` are unchanged.
- **Files.**
  - `/etc` is reduced to an allowlist (ETC_RO). No resolv.conf, `/sys`, `/run`, `/home` or `/etc/employee` is bound.
  - Linux `_check_paths` refuses whole trees under `/proc`, `/sys`, `/dev`, `/run` and `/etc/{employee,searxng}`.
  - `/var/lib` and `/var/log` are refused as equal-or-ancestor. The data dir, DB and backups are already refused that way through `SandboxPaths.forbidden()`. Home is `/var/lib/employee` (equal to data_dir).
- **Process.**
  - No host pids are visible, so a child cannot signal, ptrace or read the bot's `/proc`.
  - `--cap-drop ALL`, and the child runs as non-root in its userns.
  - `NoNewPrivileges` is kept. `RestrictAddressFamilies` is inherited, so AF_PACKET, AF_ALG and AF_VSOCK stay blocked inside.
  - Child stderr goes to devnull or a pipe (host.py `errlog=errlog` devnull, run.py `stderr=DEVNULL`), so a child cannot write to the journald socket.
- **Detection.** Every failure gives `None` / `sandbox_unavailable`. Install refuses a setuid bwrap, a bwrap older than 0.11 and disabled userns, and it never writes sysctls.
- **Callers.** The artifact_build `_backend` fix (always `backend_for(p["sandbox_paths"])`) closes a real D4 hole. The `-Ao` change and the `SSL_CERT` path are correct.

## Conditions

### Build-blocking (spec edits before build)

**G1T075-01 [Medium] Syscall add-back limited to what bwrap calls.** `SystemCallFilter=@mount capset` re-enables the whole new mount API for the bot uid: fsopen, fsconfig, fsmount, fspick, open_tree, move_mount and mount_setattr. The bot can now hold CAP_SYS_ADMIN in its own userns. The fsconfig CVE-2022-0185 class is reachable exactly that way.
- Remedy: add back only the calls P0 proves are needed, expected `mount umount2 pivot_root capset` (plus `chroot` if P0 shows it). Widen only with P0 strace evidence recorded in the spec.
- Accept: `systemctl show employee -p SystemCallFilter` lists none of the seven new-mount-API calls, or the spec cites the P0 strace line that needs each one. P0 passes.

**G1T075-02 [Medium] One sandbox cannot exhaust TasksMax.** fwd starts one thread per connection, and each thread is a task. Up to 3 relays × 64 connections, capped near 126 by nofile 256, comes to about 126 tasks from one child with no fork bomb. Add the bot's threads and 5 MCP servers and the total nears 256. A fork bomb inside any sandbox has no limit at all, so the bot cannot start a thread or a subprocess until the caller timeout fires. Long-running MCP servers (`cpu_s=0`) have no timeout.
- Remedy:
  - (a) fwd uses one thread (`selectors`), or a hard thread cap equal to the relay cap.
  - (b) A per-sandbox task cap: RLIMIT_NPROC set inside the sandbox after the userns exists. Since 5.14, ucounts make this count only that userns's tasks; verify this on the VPS. That means fwd.py becomes the entry for every wrap, including one with zero ports. Setting the cap in launch.py before bwrap would count every task of the bot uid.
  - Or the owner signs off S3 for (b).
- Accept:
  - Probe R10: a fork bomb in a code child; while it runs, the bot spawns a subprocess and starts a thread; the caller timeout clears it.
  - R9 is re-run under attack load (every relay at its cap, all 5 MCP servers up) and stays within TasksMax with ≥ 32 tasks of headroom.

**G1T075-03 [Medium] Relay connection and fd budget.** The unit sets no `LimitNOFILE`, and no code raises it (no `RLIMIT_NOFILE` in core outside launch.py), so the bot's soft limit is likely 1024. Each relayed connection costs the bot about 4 fds: unix and tcp at the relay, plus accept and upstream at the proxy. One wrap with 3 relays × 64 connections × 4 ≈ 768 fds. Two hostile children exhaust the bot's fds, and the DB and Discord fail.
- Remedy:
  - A total cap per wrap across its relays (suggest 64). At the cap, stop accepting; do not accept-and-close in a loop.
  - Size the cap against the real soft limit, or set `LimitNOFILE=` in the unit.
  - Idle timeout as `EgressProxy._pipe` (`IDLE_S`).
- Accept: probe N10: a child opens 500 connections to each relay; the bot's `/proc/<pid>/fd` count stays below 50% of its soft limit, and a DB write and a new MCP spawn both succeed.

**G1T075-04 [Medium] Every macOS deny must have a Linux equivalent.**
- `MacosBackend._deny` ends with a regex deny `^<project_root>/\.env`. bwrap masks are paths, so the regex has no mask, and a read or write path such as `<project_root>/.env.local` would be bound.
- File masks (`--ro-bind /dev/null m`) on a path that does not exist make bwrap create a mount point. Under a write bind that creates the file on the host, for example an empty `employee.db-journal`; under a ro bind the sandbox fails.
- Remedy:
  - Linux `_check_paths` refuses any path whose realpath is under project_root and whose first component after it starts with `.env`.
  - Masks are emitted only for paths that exist (`os.path.lexists`) at wrap time.
  - Bind sources are the realpaths that `_check_paths` returns, never the raw spec strings.
- Accept: pure tests for (i) `<project_root>/.env`, `.env.local` and `.envrc` refused for read and write; (ii) a missing deny file produces no mask; (iii) a symlinked spec path is bound by its realpath.

**G1T075-05 [Medium] Writable mounts that `--remount-ro /` does not cover.** `--remount-ro` is not recursive.
- `--dev /dev` (tmpfs) and every dir mask (`--tmpfs m`, no `--size`) stay writable, with no size limit.
- tmpfs pages are charged to the unit's cgroup but are invisible to the RSS watchdog. They are not freed when the child is OOM-killed, so the OOM killer then picks the bot.
- `--proc` is rw. The child can lower `/proc/self/oom_score_adj` back to the inherited `oom_score_adj_min` (usually 0), undoing launch.py's `1000`.
- Remedy: each dir mask becomes `--size 1024 --tmpfs m --remount-ro m` (or a ro-bind of an empty dir); `--remount-ro /dev` after the `/dev/shm` tmpfs; the `/dev/shm` size stays as specified.
- Accept:
  - Golden: every `--tmpfs` is preceded by `--size`, every mask dir is followed by `--remount-ro`, and `/dev` is remounted ro.
  - Probe F14: writing 50 MiB to `/dev/x` and into a mask dir fails.
  - Writing `0` to `/proc/self/oom_score_adj` is listed as residual S5, because `--proc` cannot be made ro without breaking runtimes.

**G1T075-06 [Low] Detection proves the controls the unit no longer enforces.** The unit now allows `user` namespaces for every process, so `--disable-userns` is the only barrier inside. The "bot pid ≥ 100" heuristic is weak.
- Remedy: the `available()` probe child also asserts:
  - `os.unshare(os.CLONE_NEWUSER)` fails (`probe_userns_allowed`);
  - the `/proc/self/ns/pid` and `/proc/self/ns/net` inodes differ from the bot's (`probe_ns_shared`), replacing the pid ≥ 100 rule.
- Accept: a pure test with the probe patched to return each failure gives `available() is False` and logs the reason.

### Gate 2 checks

**G1T075-07 [Medium] Real-path probes (rules 6 and 29).** The pure tests run on macOS and prove nothing about namespaces.
- F, N, E, R, K, F13 and F14 run through the real `LinuxBackend.wrap()` → launch.py → bwrap path, both in `systemd-run` with the new hardening and inside the running bot. Only P0 and the install probe may use hand-built argv.
- Gate 2 gets a VPS probe log with probe ID, exact command and observed output.
- Any tool path whose probes did not run stays disabled.

**G1T075-08 [Low] Golden test is an allowlist.** `build_argv` output contains only options from a fixed allowlist of bwrap options. `--unshare-{user,ipc,pid,net,uts}`, `--disable-userns`, `--die-with-parent` and `--cap-drop ALL` are present for every `rules` value, chromium included. Every `--bind` source is in the write set. `--remount-ro /` comes last before `--`.

**G1T075-09 [Low] P0 restores what it can.**
- Each removed option is tested alone, with the result recorded in the spec and as a unit comment: ProtectKernelTunables, ProtectKernelLogs, ProcSubset=pid.
- Any option bwrap still runs with is restored.
- `ProtectProc=invisible` is confirmed to stay.

**G1T075-10 [Low] Inherited fds.** Probe F13: inside each sandboxed child, `/proc/self/fd` holds only 0-2 plus fwd's own sockets. This covers MCP stdio, run.py and artifact_build.

**G1T075-11 [Low] Spec §6 wording is stale.** It says "no unattended-upgrades configured". In fact `install.sh` step 8 enables security upgrades with an auto reboot on dedicated hosts; only `--shared-host` has none. State both cases.

## Owner sign-offs
- **S1 (required): bot-wide unit relaxation.**
  - What changes for the bot uid itself (not only for children): it can create user, mnt, pid, ipc, uts and net namespaces; open AF_NETLINK; call the mount syscalls; and it loses ProtectKernelTunables, ProtectKernelLogs and ProcSubset.
  - What that means: code running as the bot reaches kernel paths that need userns, such as nf_tables, which is a known local-privilege-escalation class. The bot already holds every secret, so the gain is root and host persistence.
  - What limits it: dedicated-host unattended security upgrades with auto reboot, G1T075-01, and the fact that sandboxed children have no caps and cannot nest a userns.
- **S2 (required if `--shared-host`):** no automatic kernel patching, with the S1 surface open.
- **S3 (only if G1T075-02(b) is declined):** a fork bomb in any sandbox can starve the bot until the caller timeout, and indefinitely for a long-running MCP server.
- **S4: seccomp skipped in v1.** Acceptable: the inherited filter blocks the rest of @privileged, @debug, @raw-io, @module and @reboot; the address families are restricted; there are no caps; nested userns is blocked. Follow-up: `bwrap --seccomp`.
- **S5:** a child can lower its own oom_score_adj (G1T075-05). The RSS watchdog remains the control.

## Open questions
- **OQ1 refuse:** agree. Fail-closed either way; refusing makes the failure loud.
- **OQ2 TasksMax 256:** agree, subject to G1T075-02 (R9 under attack load).
- **OQ3 node and ffmpeg as a separate task:** agree. Those paths stay `not_configured`, which fails closed.

## Notes for Gate 2
- `runtime_reads` off darwin must also skip the `**/lib-dynload` glob. Otherwise it walks all of `/usr` on 1 vCPU.
- `--die-with-parent` fires when the spawning thread exits. Spawn only from the event-loop thread.
- Masks are computed at wrap time. An mcp dir created later is not masked; this is the same as macOS `listdir`.

## Audited files
md5 at review end:
```
7712c9aed694046462c04026b68c0a2e  docs/specs/2026-12-01-linux-sandbox-spec.md
2b48eec06b925ffebcccbb98f202cd26  docs/specs/2026-12-01-linux-sandbox-design.md
6d0da51beca192653cce021b198b3d4e  deploy/employee.service
05554ddb6b3b9f95a588042def8fb658  deploy/install.sh
7ec92311424c5be571a1fd9d1642d2cf  core/sandbox/macos.py
c7e9d96c9a7aa3e847840320ef7d8185  core/sandbox/proxy.py
df3e21b12733ec1440f7fc15292f6db5  core/sandbox/launch.py
220095197e3ec49f1801cfb96e8e4a0a  core/sandbox/__init__.py
c3f2f0a0b1b7081d3b4ffe15a6caebf6  core/mcp/host.py
60d5ea7e0f342a78b0bc59405a776299  core/tools_builtin/run.py
258af8ae169094db57eb08ab628d7779  core/jobs/kinds/artifact_build.py
```
