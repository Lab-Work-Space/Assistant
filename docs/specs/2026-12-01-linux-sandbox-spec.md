# Linux sandbox backend — specification (TASK-075)

Source: sa Specification Handoff Brief, 2026-12-01. Design: docs/specs/2026-12-01-linux-sandbox-design.md (D1-D6). Requires security Gate 1.

## Contents
- 1 Module · 2 Actors and boundaries
- 3 Logic: 3.1 caller contract · 3.2 build_argv · 3.3 launch.py · 3.4 network · 3.5 limits · 3.6 seccomp · 3.7 detection · 3.8 other caller changes
- 4 Sequence diagram · 5 Contracts (unit, install, errors) · 6 Security notes · 7 Test plan and VPS probes · 8 Open questions · 9 Book chapters

## 1 Module
TASK-075: the Linux backend in core/sandbox/linux.py (+ new core/sandbox/fwd.py). No new dependency.

## 2 Actors and boundaries
Bot (uid employee, hardened unit) → launch.py (rlimits, pgid) → /usr/bin/bwrap (not setuid) → [fwd.py] → cmd. Boundary: bwrap user/mount/pid/ipc/uts/net namespaces. The only ways out are unix sockets bind-mounted from host relays, each connecting to a host 127.0.0.1:p (EgressProxy, ApiForward, or an owner `local_port`).

## 3 Logic

### 3.1 Caller contract unchanged (D1)
- `LinuxBackend(paths: SandboxPaths, _proxy_kw=None)`: `name="linux"`, `.paths`, `available()`, `wrap()`. `Wrapped` as on macOS: `cmd=sys.executable`, `args=["-I","-S",LAUNCH,cpu,fsize,nofile,"--",BWRAP,...]`, `env`, `close`, `meter`, `attach`. Proxy env identical (HTTPS_PROXY/HTTP_PROXY both cases, NO_PROXY, NODE_USE_ENV_PROXY, ANTHROPIC_BASE_URL, placeholder key; `*_PROXY` stripped from input). Refusals identical: `sandbox_label_invalid|sandbox_path_invalid|sandbox_path_forbidden|sandbox_spec_invalid|sandbox_unavailable`.
- No-behaviour-change refactor in macos.py: the checks in `MacosBackend.wrap` (from `if not LABEL_RE.match` through `extra = EXTRA.get`, incl. the G1T074-05 local_ports rule) move to `check_spec(spec, cmd) -> extra`, called by both backends. Reuse `SandboxPaths`, `_under`, `BAD_CHARS`, `MacosBackend._check_paths`, `MacosBackend._deny`.
- Linux adds in `_check_paths`: equal-or-ancestor refused `/etc/employee /etc/searxng /var/lib /var/log /run /proc /sys /dev /etc /usr`; whole tree refused (equal, ancestor or descendant) `/etc/employee /etc/searxng /proc /sys /run /dev /home /root`.
- `rules`: "chromium" → /dev/shm 64 MiB; "deno" nothing; unknown → ValueError.

### 3.2 `linux.build_argv(read, write, masks, sock_dir, ports, shm_mb, cmd, args) -> list[str]` (pure; order matters)
```
/usr/bin/bwrap --unshare-user --unshare-ipc --unshare-pid --unshare-net --unshare-uts
 --disable-userns --die-with-parent --cap-drop ALL
 --ro-bind /usr /usr ; for d in bin sbin lib lib64: --symlink <readlink /d> /d if a symlink, else --ro-bind-try
 --ro-bind-try each ETC_RO=(/etc/ssl /etc/ca-certificates /etc/alternatives /etc/localtime /etc/ld.so.cache
   /etc/passwd /etc/group /etc/nsswitch.conf /etc/hosts /etc/fonts /etc/mime.types)
 --proc /proc --dev /dev --size <shm_mb MiB> --tmpfs /dev/shm      (default 1 MiB)
 --ro-bind p p   each read path, sorted by length
 --bind w w      each write path, sorted by length (after reads, as on macOS)
 [ports] --ro-bind <sock_dir> /run/sbx --ro-bind FWD FWD
 masks: dir → --tmpfs m ; file → --ro-bind /dev/null m   (only _deny entries under a bound source)
 --remount-ro /
 -- [ <base_python> -I -S FWD <p>=/run/sbx/<p>.sock ... -- ] cmd args
```
Never `--new-session` (run.py `_group_rss_kb` sums RSS by pgid and close() killpg; no controlling tty under systemd), never `--ro-bind /proc`, `--share-net`, `--hostname`, or a cgroup unshare. No /tmp, no writable root (callers set TMPDIR to a write root). No env or token in argv.

### 3.3 launch.py
Rlimits unchanged (inherited through bwrap). Linux only, before exec: write `1000` to /proc/self/oom_score_adj (MemoryMax=1G equals RSS_MB, so the cgroup OOM killer must prefer the child); if `cmd[0]==BWRAP`, insert `--chdir os.getcwd()` after it (an unmapped cwd makes bwrap exit 1, fail closed). All current callers' cwds are mapped (run dirs, rd.tmp, rd.root, ws, src, cand, `cfg.root` from host.py `prepare`).

### 3.4 Network (D3): `--unshare-net` + unix-socket relays
- Host side per allowed port p (proxy, api, each local_port): `wrap()` runs `asyncio.start_unix_server` at `<mkdtemp(prefix="sbx")>/<p>.sock` (dir 0700, path < 108 bytes); on accept `asyncio.open_connection("127.0.0.1", p)` and pipe both ways with `EgressProxy._pipe`; ≤ 64 concurrent per relay; target down → unix connection closed.
- EgressProxy and ApiForward unchanged; token end to end; G061-02 unchanged (stronger: a leftover child cannot reach a later spec's port).
- core/sandbox/fwd.py (stdlib): parses `p=/run/sbx/p.sock` (p 1-65535, path under /run/sbx/), binds/listens 127.0.0.1:p BEFORE forking (no race); the forked child relays TCP → unix (thread per connection, same pgid); the parent closes listeners and `os.execvp(cmd)`. When cmd exits, bwrap's init exits and the pid namespace dies with the relay.
- Inside: `HTTPS_PROXY`, `ANTHROPIC_BASE_URL`, `SEARXNG_URL=http://127.0.0.1:18888` byte-identical. local_ports need no extra rule (only listed ports get a relay).
- Rejected: nftables by uid (same kernel uid as the bot); nftables by cgroup (root rules + Delegate=yes, abstract sockets stay shared); slirp4netns/pasta (extra package, userspace TCP stack on hostile packets, harder to prove).

### 3.5 Limits and timeouts (D5)
As macOS: CPU, FSIZE, NOFILE, CORE=0 from launch.py; no memory rlimit; RSS watchdog counts sandboxed processes (pgid inherited across the pid namespace); timeouts/killpg in callers, pid-namespace teardown also kills setsid processes; fwd relay inherits RLIMIT_CPU (hitting it fails network closed, probe R1b); unit CPUQuota=60% / MemoryMax=1G cover children. Caller fix core/tools_builtin/run.py `_group_rss_kb`: `"-axo"` → `"-Ao"` (works on BSD ps and procps).

### 3.6 Seccomp: skipped in v1
The unit filter (@system-service minus @privileged plus @mount and capset) is inherited and cannot be removed; the re-added calls are useless inside (no capabilities; `--disable-userns`); unshare returns EPERM; TIOCSTI inert without a tty. A custom BPF needs libseccomp (not locked) or unreviewable hand BPF. Follow-up: `bwrap --seccomp FD` with an install-time blob.

### 3.7 Detection and fail-closed (D6)
`get_backend()` on Linux → `LinuxBackend(SandboxPaths.from_config(cfg))` when `available()` passes, else None. `available()` runs synchronously inside the real unit (timeout 20 s each, env=_PLAIN_ENV), logging `sandbox.unavailable reason=<r>` on failure: (1) /usr/bin/bwrap exists, executable, not setuid (`bwrap_missing`, `bwrap_setuid`); (2) `bwrap --version` ≥ 0.11.0 (`bwrap_too_old`; trixie ships 0.12.0); (3) real `build_argv` runs `/usr/bin/true` rc 0 (`bwrap_refused`); (4) one base-python child confirms unbound sentinel unreadable (`probe_read_allowed`), host 127.0.0.1:<ephemeral> unreachable (`probe_net_allowed`), `/proc/<bot pid>` absent when bot pid ≥ 100 (`probe_proc_leak`), write root writable and `/` not (`probe_write`). New in __init__.py: `backend_for(paths: dict)` (platform backend from a job payload's `sandbox_paths`, None if unavailable); `runtime_reads` dispatches to macos.runtime_reads on Linux too (off darwin: no otool; drop roots under /usr except /usr/local).

### 3.8 Other caller changes
- core/artifacts/toolhost.py and core/mcp/host.py `SSL_CERT`: `/etc/ssl/certs/ca-certificates.crt` off darwin.
- core/jobs/kinds/artifact_build.py `_backend`: always `backend_for(p["sandbox_paths"])` (today off darwin it rebuilds paths from the job env: a D4 hole that also crashes without DATABASE_PATH).

## 4 Sequence diagram
```mermaid
sequenceDiagram
    participant C as Caller
    participant B as LinuxBackend.wrap
    participant P as EgressProxy 127.0.0.1:p
    participant R as Host relay unix→tcp
    participant L as launch.py
    participant W as bwrap
    participant F as fwd.py (netns)
    participant X as cmd
    C->>B: wrap(spec, cmd, args, env)
    B->>B: check_spec + _check_paths
    B->>P: start() → p
    B->>R: start_unix_server(sbxdir/p.sock)
    B-->>C: Wrapped(args=[launch, limits, bwrap argv], env HTTPS_PROXY=127.0.0.1:p)
    C->>L: spawn, attach(pid)
    L->>L: setrlimit, setpgid, oom_score_adj=1000, --chdir cwd
    L->>W: execve(bwrap argv)
    W->>F: namespaces, binds, --remount-ro /, exec fwd
    F->>F: bind 127.0.0.1:p, fork relay
    F->>X: execvp(cmd)
    X->>F: CONNECT host:443 + token (token via stdin)
    F->>R: /run/sbx/p.sock
    R->>P: tcp 127.0.0.1:p
    P-->>X: 200 / 407
    C->>B: close(): killpg, pid ns dies, stop relays and proxy, rmtree sbxdir
```

## 5 Contracts
No DB change. New file core/sandbox/fwd.py.

deploy/employee.service (replaces matching lines; order matters):
```
TasksMax=256
RestrictNamespaces=user mnt pid ipc uts net
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
SystemCallFilter=@system-service
SystemCallFilter=~@privileged
# TASK-075: bwrap (unprivileged, in its own userns) needs these; must stay after the ~@privileged line
SystemCallFilter=@mount capset
```
Delete `ProtectKernelTunables=yes`, `ProtectKernelLogs=yes`, `ProcSubset=pid` (assumed: locked /proc overmounts make `--proc` fail; probe P0 restores each that still passes). Keep NoNewPrivileges, empty CapabilityBoundingSet, ProtectProc=invisible, PrivateDevices, PrivateTmp. Do NOT add PrivateUsers. AF_NETLINK: bwrap brings up `lo` via rtnetlink.

deploy/install.sh: `BWRAP=/usr/bin/bwrap; PROCSYS=/proc/sys` next to `SNAP=`; test hook `BWRAP="$EMPLOYEE_INSTALL_TEST_DIR/bwrap"; PROCSYS="$EMPLOYEE_INSTALL_TEST_DIR/procsys"`; PKGS += `bubblewrap procps` (spec 11.20.2 package-list amendment); after the apt install line:
```
# TASK-075: sandbox backend (read-only checks; sysctls are never written)
[ ! -u "$BWRAP" ] || { echo "bwrap_setuid" >&2; exit 1; }
BWV="$("$BWRAP" --version | awk '{print $2}')"
printf '%s\n' 0.11.0 "$BWV" | sort -V -C || { echo "bwrap_too_old:$BWV" >&2; exit 1; }
[ "$(cat "$PROCSYS/user/max_user_namespaces")" -gt 0 ] || { echo "userns_disabled" >&2; exit 1; }
[ ! -r "$PROCSYS/kernel/unprivileged_userns_clone" ] || [ "$(cat "$PROCSYS/kernel/unprivileged_userns_clone")" = 1 ] || { echo "userns_unprivileged_disabled" >&2; exit 1; }
[ ! -r "$PROCSYS/kernel/apparmor_restrict_unprivileged_userns" ] || [ "$(cat "$PROCSYS/kernel/apparmor_restrict_unprivileged_userns")" = 0 ] || { echo "userns_apparmor_restricted" >&2; exit 1; }
```
After step 2 (user exists):
```
runuser -u employee -- "$BWRAP" --unshare-user --unshare-pid --unshare-net --disable-userns --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 --proc /proc --dev /dev -- /usr/bin/true || { echo "bwrap_probe_failed" >&2; exit 1; }
```
Errors: spec refusals → ValueError (3.1 strings) → callers map to NotConfigured / `sandbox_*`; unavailable → `sandbox_unavailable`; bwrap runtime error → child exit 1 with `bwrap:` on stderr (ordinary child failure).

## 6 Security notes
- Escape surface: kernel userns code and the inherited syscall filter; Debian bwrap not setuid (install refuses a setuid copy). Residual: kernel patching relies on unattended security upgrades with automatic reboot, which install.sh configures only in `--dedicated-host` mode (owner decision S2: deploy the VPS with `--dedicated-host`).
- uid-level residual: the unit changes apply to the bot itself (can create userns, use netlink, mount in its own ns; lost ProtectKernelTunables/Logs and ProcSubset) — larger kernel attack surface for escalation, though the bot already holds every secret.
- Reachable from inside: files /usr, ETC_RO, read binds, write binds; network its own `lo` + relays (proxy with host policy and token, ApiForward, listed local_ports); abstract unix sockets only in its own netns; no host pids (cannot signal/ptrace the bot or read its /proc); own IPC ns, /dev/shm 1 or 64 MiB, new devpts.
- Secrets: MCP secret env only inside that server's pid ns; bwrap/launch host processes carry them, visible to same-uid processes (as on macOS); token stdin only (P-E3); /etc/passwd, /etc/group, /etc/hosts readable (non-secret); /etc/shadow, /etc/employee, /etc/searxng never.
- Resources: fwd.py sets RLIMIT_NPROC=128 per sandbox (G1T075-02); one fork bomb stays below TasksMax=256, but two hostile sandboxes at once can still starve the bot (G2T075-01; macOS does not limit it either).

## 7 Test plan and VPS probes
- Pure tests (run on macOS): `build_argv` golden (order, required/forbidden flags, masks, `--remount-ro` last); Linux `_check_paths` refusals; `check_spec` local_ports over both backends; masks only under bound sources; `wrap()` with `available` patched (env equals macOS for the same spec, token absent from argv/env, `close()` idempotent); runtime_reads on Linux with a fake venv (no otool, /usr dropped); fwd.py + host relay end to end over a temp unix socket; launch.py `--chdir` and oom_score_adj (platform patched); `backend_for` dispatch; install plan has bubblewrap and the checks.
- Linux-only: marker `sandbox_linux` in tests/sandbox/conftest.py (skipped off Linux or without bwrap), reusing the macOS allow/deny assertions with a backend fixture.
- Invalidated assertions: tests/sandbox/test_profile.py `test_linux_stub_and_get_backend_none` (now: `LinuxBackend(paths)`; bwrap missing → `available()` False and `get_backend()` None); tests/test_install_plan.py STUBS need a `bwrap` stub and a `procsys` tree; tests/sandbox/conftest.py adds the Linux fixture.
- VPS probes (under `systemd-run --uid=employee --gid=employee --wait --pipe --collect` with the new unit's hardening, then inside the running bot): P0 bwrap runs (restore removed options one at a time; extend syscall add-back if needed). Files: F1 env file, F2 DB/-wal, F3 logs, F4 /proc/<botpid>, F8 / and /tmp, F10 other mcp dir empty, F11 /etc/shadow /home, F12 symlink to the env file → deny; F5 read path, F6 write root → allow; F7 write to read path EROFS; F9 rename write root EBUSY. Network: N1 1.1.1.1:443 ENETUNREACH; N2 other host 127.0.0.1 port refused; N3 HTTPS via proxy with token allow; N4 no/wrong token 407; N5 CONNECT to 127.0.0.1 / 10/8 / 169.254.169.254 refused; N6 DNS fails; N7 host abstract and /run/systemd sockets unreachable; N8 ::1 refused; N9 connect via read-only-bound socket works. local_ports: L1 search reaches 18888; L2 18889 refused; L3 end-to-end query. Env: E1 child env = passed env + proxy vars; E2 no bot vars; E3 token in no /proc/*/cmdline or environ. Rlimits: R1 CPU kill; R1b heavy download within cpu_s incl. forwarder; R2 SIGXFSZ; R3 EMFILE; R4 RSS watchdog (ps -A); R5 timeout kills the whole tree incl. setsid grandchild; R6 no bwrap left after close(); R7 no core; R8 oom_score_adj 1000; R9 tasks with all MCP servers within TasksMax. Kernel: K1 `unshare -U` EPERM; K2 mount EPERM. End to end: all 5 MCP servers, net.fetch/analysis_link, code/doc/data/compression/security children, artifact build/test/run.

## 8 Open questions (defaults are what the spec does)
- OQ1 install.sh refuses the deploy when bwrap/userns checks fail (alternative: warn and stay sandbox_unavailable). Default: refuse.
- OQ2 TasksMax 100 → 256 (confirmed by R9). Default: 256.
- OQ3 install.sh installs neither node nor ffmpeg, so node MCP servers and music transcode cannot run on the VPS regardless of the sandbox. Default: separate task.

## 9 Book chapters affected
~/.claude/team/knowledge/employee/architecture.md §11, operations.md, modules/tools-and-extensions.md; docs/development/architecture.md §11; docs/helper/setup.md; spec 11.20.2 package list.

## 10 Gate 1 conditions and owner sign-offs (2026-12-01)
Gate 1: docs/security/2026-12-01-gate1-linux-sandbox.md, CONDITIONAL_APPROVE. The build MUST meet G1T075-01..06 exactly as written in that report's Conditions section (it overrides §3/§5 where they differ). Summary:
- G1T075-01 the syscall add-back lists only what bwrap calls (`mount umount2 pivot_root capset`, extended only on P0 evidence), never `@mount` (no fsopen/fsconfig/fsmount/fspick/open_tree/move_mount/mount_setattr).
- G1T075-02 one sandbox cannot exhaust TasksMax: fwd is single-threaded (selectors loop, no thread per connection), and RLIMIT_NPROC is set per sandbox as the report specifies (VPS probe R9 under attack load). Sign-off S3 is NOT taken: the fix is required.
- G1T075-03 relay connection cap per wrap, sized against the bot's real RLIMIT_NOFILE (set `LimitNOFILE` in the unit as the report says).
- G1T075-04 every macOS deny has a Linux equivalent (incl. `<project_root>/.env*`); file masks only on existing paths (never create host files); bind sources are realpaths.
- G1T075-05 every mount besides `/` that stays writable (/dev, tmpfs masks) is made ro or size-limited as the report says.
- G1T075-06 available() also proves nested userns creation fails and that pid/net namespace inodes differ from the bot's.
- G1T075-07..11 are Gate 2 checks (probes through the real wrap() path with a VPS log; the golden argv test is an allowlist; P0 restores removed options; F13 inherited fds; §6 wording, fixed above).

Owner sign-offs (2026-12-01, in chat): S1 bot-wide unit relaxation ACCEPTED. S2 kernel patching: deploy with `--dedicated-host` (unattended security upgrades + 04:30 auto reboot). S3 not needed (G1T075-02 fixed). S4 seccomp skipped in v1 ACCEPTED (follow-up `bwrap --seccomp`). S5 child can lower oom_score_adj ACCEPTED (RSS watchdog + MemoryMax remain the control).
