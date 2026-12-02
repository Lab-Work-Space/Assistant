"""Stdlib-only launcher: argv = cpu_s fsize_mb nofile -- cmd... Sets limits and a new process group, then execve (spec 3.10, G050-01a)."""
import os
import resource
import signal
import sys


BWRAP = "/usr/bin/bwrap"  # same value as linux.BWRAP (this file is stdlib-only and never imports core)
OOM = "/proc/self/oom_score_adj"


def prepare(cmd: list[str]) -> list[str]:
    """Linux only (spec 3.3): prefer the child for the cgroup OOM killer (MemoryMax equals RSS_MB) and pin bwrap's cwd (an
    unmapped cwd makes bwrap exit 1, which fails closed)."""
    if not sys.platform.startswith("linux"):
        return cmd
    with open(OOM, "w") as f:
        f.write("1000")
    return [cmd[0], "--chdir", os.getcwd(), *cmd[1:]] if cmd[0] == BWRAP else cmd


def main(argv: list[str]) -> None:
    cpu_s, fsize_mb, nofile = int(argv[0]), int(argv[1]), int(argv[2])
    if argv[3] != "--" or len(argv) < 5:
        sys.exit(2)
    cmd = prepare(argv[4:])
    if os.getpgrp() != os.getpid():  # the MCP SDK spawns with setsid, so we already lead our group (setpgid would EPERM)
        os.setpgid(0, 0)  # own group so close() can killpg; never setsid
    if cpu_s > 0:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
    fs = fsize_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (fs, fs))
    resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    for sig in (signal.SIGXFSZ, signal.SIGPIPE):  # Python ignores these and exec inherits it; limits must kill
        signal.signal(sig, signal.SIG_DFL)
    os.execve(cmd[0], cmd, dict(os.environ))  # no RLIMIT_NPROC (counts all of the owner's processes on macOS)


if __name__ == "__main__":
    main(sys.argv[1:])
