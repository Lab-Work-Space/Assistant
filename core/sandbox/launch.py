"""Stdlib-only launcher: argv = cpu_s fsize_mb nofile -- cmd... Sets limits and a new process group, then execve (spec 3.10, G050-01a)."""
import os
import resource
import signal
import sys


def main(argv: list[str]) -> None:
    cpu_s, fsize_mb, nofile = int(argv[0]), int(argv[1]), int(argv[2])
    if argv[3] != "--" or len(argv) < 5:
        sys.exit(2)
    cmd = argv[4:]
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
