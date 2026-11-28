"""Sandboxed worker entry (spec 3.6) and the sandboxed candidate copier (G050-01c). Stdlib only at import time: it runs
under `python -I` (worker venv) or `python -I -S` (copier) with no project on sys.path.

  worker:  worker_main.py            stdin one JSON line {system,prompt,model,max_turns,max_budget_usd,cwd,cli_path}
                                     stdout one line {"type":"result","ok":bool,"turns":int,"subtype":str} (never model text)
  copier:  worker_main.py --copy <outdir> <name> <dest>   stdout `copy_error:<token>` + exit 3 on refusal
"""
import json
import os
import posixpath
import stat
import sys

TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]  # no WebSearch (server-side, bypasses the proxy), WebFetch, Task, NotebookEdit


def build_options(req: dict, options_cls):
    """Options exactly as the spec pastes them. sandbox= stays unset: the SDK's own seatbelt must stay off (nested sandbox-exec is refused; P-SBX5)."""
    return options_cls(
        tools=TOOLS, allowed_tools=TOOLS, permission_mode="dontAsk",
        setting_sources=[], strict_mcp_config=True, mcp_servers={}, plugins=[],
        system_prompt={"type": "preset", "preset": "claude_code", "append": req["system"]},
        model=req["model"], max_turns=req["max_turns"], max_budget_usd=req["max_budget_usd"],
        cwd=req["cwd"], cli_path=req["cli_path"], env={})


async def _work(req: dict) -> dict:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
    res = {"type": "result", "ok": False, "turns": 0, "subtype": "no_result"}
    async for msg in query(prompt=req["prompt"], options=build_options(req, ClaudeAgentOptions)):
        if isinstance(msg, ResultMessage):
            res.update(ok=not msg.is_error, turns=int(msg.num_turns or 0), subtype=str(msg.subtype)[:40])
    return res


def worker() -> None:
    import asyncio
    req = json.loads(sys.stdin.readline())
    try:
        res = asyncio.run(_work(req))
    except Exception as e:  # nothing but the class name leaves the process
        res = {"type": "result", "ok": False, "turns": 0, "subtype": type(e).__name__[:40]}
    sys.stdout.write(json.dumps(res) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- candidate copier

SKIP_DIRS = {"vendor", "node_modules", ".venv", "__pycache__"}
MAX_ENTRIES, MAX_BYTES = 5000, 64 << 20


class CopyRefused(Exception):
    pass


def _copy_dir(sfd: int, dfd: int, rel: str, n: dict) -> None:
    with os.scandir(sfd) as it:
        entries = sorted(it, key=lambda e: e.name)
    for e in entries:
        name = e.name
        st = os.lstat(name, dir_fd=sfd)
        if stat.S_ISDIR(st.st_mode) and name in SKIP_DIRS:
            continue
        n["n"] += 1
        if n["n"] > MAX_ENTRIES:
            raise CopyRefused("too_large:total")
        if stat.S_ISLNK(st.st_mode):
            t = os.readlink(name, dir_fd=sfd)
            if posixpath.isabs(t) or posixpath.normpath(posixpath.join(rel, t)).split("/")[0] == "..":
                raise CopyRefused("symlink_escape")
            os.symlink(t, name, dir_fd=dfd)
        elif stat.S_ISDIR(st.st_mode):
            sub = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=sfd)
            try:
                os.mkdir(name, 0o700, dir_fd=dfd)
                dsub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                try:
                    _copy_dir(sub, dsub, posixpath.join(rel, name), n)
                finally:
                    os.close(dsub)
            finally:
                os.close(sub)
        elif stat.S_ISREG(st.st_mode):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=sfd)  # NONBLOCK: a swapped-in fifo cannot hang us
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode):
                    raise CopyRefused("special_file")
                out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                try:
                    while chunk := os.read(fd, 1 << 20):
                        n["bytes"] += len(chunk)
                        if n["bytes"] > MAX_BYTES:
                            raise CopyRefused("too_large:total")
                        os.write(out, chunk)
                    os.fchmod(out, 0o755 if fst.st_mode & 0o111 else 0o644)
                finally:
                    os.close(out)
            finally:
                os.close(fd)
        else:
            raise CopyRefused("special_file")


def copy_candidate(outdir: str, name: str, dest: str) -> None:
    """Copy outdir/name to dest (must exist) without following any link: every component is opened with O_NOFOLLOW."""
    base = os.open(outdir, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=base)
    finally:
        os.close(base)
    dst = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _copy_dir(src, dst, "", {"n": 0, "bytes": 0})
    finally:
        os.close(src)
        os.close(dst)


def copier(argv: list[str]) -> int:
    try:
        copy_candidate(*argv)
    except CopyRefused as e:
        print(f"copy_error:{e}")
        return 3
    except OSError:
        print("copy_error:no_output")
        return 3
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--copy"] and len(sys.argv) == 5:
        sys.exit(copier(sys.argv[2:]))
    worker()
