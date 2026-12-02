# Linux sandbox backend — design (TASK-075)

Owner decision 2026-12-01: build the Linux sandbox first, as the first task of the VPS phase.

## Contents
- Intent · Facts · Decisions (main's defaults) · Constraints · Non-goals · Left to the sa spec

## Intent
Every sandboxed path that works on macOS today works on the VPS with the same guarantees: MCP servers (search, google, github, hostinger, clickup), net.fetch / analysis_link, music download and transcode, code/doc/data/compression/security children, artifacts.

## Facts
- core/sandbox/linux.py is a stub: `get_backend()` returns None on Linux, so MCP servers are `not_configured: sandbox_unavailable` and every sandboxed tool refuses.
- core/sandbox/macos.py implements the contract on macOS (sandbox-exec profiles: read/write path allowlists, network only to the egress proxy port on localhost and owner-configured `local_ports`, no other network; plus rlimits/timeouts from the runner).
- Target: Hostinger KVM 1, Debian 13, 1 vCPU, 4 GB RAM, the bot runs as user `employee` under systemd (deploy/employee.service with hardening).

## Decisions (main's defaults)
- D1 Same contract as the macOS backend (core/sandbox/__init__.py SandboxSpec and the runner), so callers do not change.
- D2 Use a standard, packaged Debian tool for isolation (bubblewrap is the expected choice: unprivileged user/mount/pid/ipc/uts namespaces) plus a seccomp filter if practical; no setuid helpers written by us.
- D3 Network: no network except the egress proxy (public_web) and owner-configured `local_ports` on loopback — same as macOS. The spec decides how (e.g. a network namespace with only a proxied path in, or nftables per-uid rules); the result must be testable with allow/deny probes.
- D4 Filesystem: read-only binds of the paths the spec allows today on macOS (runtime, venvs, tool files), writable only the per-run dir; no access to /etc/employee (env file), the DB, logs, or other users' data.
- D5 Resource limits as on macOS (cpu, memory, file size, nofile, time) — via rlimits and/or systemd scopes; must fit 1 vCPU.
- D6 Fails closed: if the tool or kernel feature is missing, `get_backend()` stays None and the bot reports `sandbox_unavailable` as today; deploy/install.sh installs the package and checks the kernel feature.

## Constraints
- Must work under the bot's own systemd hardening (deploy/employee.service): the unit may need adjusted options (e.g. user namespaces allowed) — the spec states exactly which, and Gate 1 reviews them.
- Test on Linux: unit tests run on macOS for pure logic; a Linux CI or VPS probe list covers the real backend (allow/deny for files and network, rlimits).

## Non-goals
- Containers/Docker; GPU; changing any tool's behaviour.

## Left to the sa spec
- Exact bwrap argv mapping from SandboxSpec, network approach, seccomp policy, systemd unit changes, install/checks, probe list, test plan.
