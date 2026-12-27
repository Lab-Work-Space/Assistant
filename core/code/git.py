"""Host git for code tasks (spec 3.6; Gate 1 G060-02/04/06/09). The only module that builds a git argv.

The token reaches git only through a 0600 credential file in a fresh 0700 temp dir. Every spawn passes env= explicitly.
Failures raise GitError(token); stderr is never logged raw.
"""
import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import urllib.parse

from core.artifacts.checks import _forms
from core.code import fix_checks as FC, workspace as W
from core.functions.logs.masking import mask_secrets
from core.mcp.policy import ID_KINDS

log = logging.getLogger("core.code.git")
BIN_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin"
ENV = {
    "PATH": "/usr/bin:/bin", "HOME": "/var/empty", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_ATTR_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
}
_PROTO = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]  # tests widen this (file:// is otherwise refused)
FLAGS = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-c", "http.followRedirects=false",
         "-c", "commit.gpgsign=false", "-c", "diff.external=", "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true"]
UPSTREAM = ("Lab-Work-Space", "Assistant")
FORK_OWNER = "Labworkspace309"
TIMEOUT = {"ls-remote": 30, "clone": 300, "fetch": 120, "push": 120}
LOCAL_T = 60
CAP = 1 << 16
BRANCH_RE = re.compile(r"^ai/ct-[a-z]{2,4}-[0-9]{4,}(-[a-z0-9]{1,20}){1,4}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_CRED_RE = re.compile(r"^/[A-Za-z0-9/._-]+$")
_FIX_TEST_RE = re.compile(r"^tests/fixes/test_fg[0-9]+_[0-9]+\.py$")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# G060-02: refuse < 2.50; inside a serviced series require the fixed patch; a newer series is fine.
_FIXED = {(2, 50): 2, (2, 51): 3, (2, 52): 1, (2, 53): 1, (2, 54): 1, (2, 55): 1, (2, 56): 1}
_BIN: list = []


class GitError(Exception):
    def __init__(self, token: str):
        super().__init__(token)
        self.token = token


# ---------------------------------------------------------------- binary and version
# Untracked build/test junk never enters a commit, even when the repo has no .gitignore (live smoke: __pycache__ was committed).
# info/exclude only affects untracked paths, so files the repo already tracks are unaffected.
EXCLUDE = ".ai/\n__pycache__/\n*.py[cod]\n.pytest_cache/\n.mypy_cache/\n.ruff_cache/\n.coverage\nnode_modules/\n.venv/\nvenv/\n.DS_Store\n"

def parse_version(s: str):
    m = re.search(r"git version (\d+)\.(\d+)\.(\d+)", s or "")
    return tuple(int(x) for x in m.groups()) if m else None


def version_accepted(s: str) -> bool:
    v = parse_version(s)
    if not v or v[:2] < (2, 50):
        return False
    need = _FIXED.get(v[:2])
    return need is None or v[2] >= need


def binary() -> str | None:
    if not _BIN:
        _BIN.append(shutil.which("git", path=BIN_PATH))
    return _BIN[0]


def version_ok() -> bool:
    b = binary()
    if not b:
        return False
    try:
        r = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=10, env=ENV)
    except (OSError, subprocess.SubprocessError):
        return False
    ok = r.returncode == 0 and version_accepted(r.stdout)
    if not ok:
        log.error("code.git_unsupported")
    return ok


# ---------------------------------------------------------------- credential file (G060-09)
@contextlib.contextmanager
def _cred(token: str):
    d = tempfile.mkdtemp(prefix="emp-cred-")
    try:
        path = os.path.join(d, "cred")
        if not _CRED_RE.fullmatch(path):
            raise GitError("not_configured")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"https://x-access-token:{urllib.parse.quote(token, safe='')}@github.com\n")
        yield ["-c", "credential.helper=", "-c", f"credential.helper=store --file={path}"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def recover_cred_dirs() -> None:
    """Restart: stale `emp-cred-*` dirs directly under the temp dir, through the single deleter."""
    t = tempfile.gettempdir()
    for n in os.listdir(t):
        if n.startswith("emp-cred-"):
            with contextlib.suppress(OSError, ValueError):
                W._rm_child(os.path.join(t, n), t, "emp-cred-")


# ---------------------------------------------------------------- process
def url(owner: str, repo: str) -> str:
    if not (ID_KINDS["gh_owner"](owner) and ID_KINDS["gh_repo"](repo)):
        raise GitError("invalid_args")
    return f"https://github.com/{owner}/{repo}.git"


def _ref(r: str) -> str:
    if not _REF_RE.fullmatch(r or "") or ".." in r or r.endswith((".lock", "/", ".")):
        raise GitError("invalid_args")
    return r


def _argv(code, sub, cred=None, tree=True):
    a = [binary() or "git"]
    if code and tree:
        p = W.paths(code)
        a += [f"--git-dir={p.git}", f"--work-tree={p.wt}"]
    return a + _PROTO + FLAGS + (cred or []) + sub


async def _run(argv, *, timeout, cwd="/", stdin=None, cap=CAP, watch=None, env=None):
    """Spawn in its own session; killed on timeout, size overrun or cancel. Returns (rc, out, err) or raises GitError."""
    proc = await asyncio.create_subprocess_exec(
        *argv, env=dict(env or ENV), cwd=cwd, start_new_session=True, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    bufs, over = (bytearray(), bytearray()), []

    async def rd(s, b):
        while c := await s.read(65536):
            b += c[: max(0, cap - len(b))]

    async def feed():
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(stdin)
            await proc.stdin.drain()
            proc.stdin.close()

    async def dog():
        limit, dirs = watch
        while True:
            await asyncio.sleep(2)
            if await asyncio.to_thread(W.size, *dirs) > limit:
                over.append(1)
                _kill(proc)
                return

    async def go():
        ts = [asyncio.ensure_future(rd(proc.stdout, bufs[0])), asyncio.ensure_future(rd(proc.stderr, bufs[1]))]
        if stdin is not None:
            ts.append(asyncio.ensure_future(feed()))
        await asyncio.gather(*ts)
        await proc.wait()

    wd = asyncio.ensure_future(dog()) if watch else None
    try:
        await asyncio.wait_for(go(), timeout)
    except asyncio.TimeoutError:
        _kill(proc)
        raise GitError("clone_timeout" if "clone" in argv else "git_timeout")
    finally:
        _kill(proc)
        if wd:
            wd.cancel()
        if proc.returncode is None:
            await proc.wait()  # reap the killed child so its transports close with the loop (no unraisable GC warnings)
    if over:
        raise GitError("workspace_too_large")
    log.debug("git rc=%s err=%s", proc.returncode, mask_secrets(bufs[1].decode(errors="replace"))[:200])
    return proc.returncode, bytes(bufs[0]), bytes(bufs[1])


def _kill(proc):
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


def _tree(code) -> str:
    """The single choke point (G2T060-01/02): park the worktree host-side and check it before any host git touches it."""
    try:
        return W.park(code)
    except (OSError, ValueError):
        raise GitError("src_replaced")


async def _net(code, owner, repo, token, sub, kind, *, tree=True, cwd="/", **kw):
    if code and tree:
        cwd = _tree(code)
    with _cred(token) as c:
        return await _run(_argv(code, sub, c, tree), timeout=TIMEOUT[kind], cwd=cwd, **kw)


async def _local(code, sub, *, stdin=None, cap=CAP, ok=(0,), token="git_failed", pre=(), env=None):
    cwd = _tree(code)
    argv = _argv(code, sub)
    if pre:
        i = argv.index(sub[0])
        argv = argv[:i] + list(pre) + argv[i:]
    rc, out, err = await _run(argv, timeout=LOCAL_T, cwd=cwd, stdin=stdin, cap=cap, env=env)
    if rc not in ok:
        raise GitError(token)
    return out


# ---------------------------------------------------------------- network (bot only, holds the token)
async def ls_remote_head(owner, repo, token) -> str:
    u = url(owner, repo)
    rc, out, _ = await _net(None, owner, repo, token, ["ls-remote", "--symref", u, "HEAD"], "ls-remote", tree=False)
    m = re.search(r"^ref: refs/heads/(\S+)\tHEAD$", out.decode(errors="replace"), re.M)
    if rc != 0 or not m or not _REF_RE.fullmatch(m.group(1)):
        raise GitError("clone_failed")
    return m.group(1)


async def ref_exists(owner, repo, token, branch) -> bool:
    rc, out, _ = await _net(None, owner, repo, token, ["ls-remote", url(owner, repo), "refs/heads/" + _ref(branch)], "ls-remote", tree=False)
    if rc != 0:
        raise GitError("clone_failed")
    return bool(out.strip())


async def clone(code, owner, repo, base, token, branch=None, max_bytes=None) -> None:
    """Depth-1 single-branch clone into `<CODE>.git` + `<CODE>/src`; `branch` (swept follow-up) is checked out instead of `base`."""
    p = W.make(code)
    sub = ["clone", "--depth=1", "--no-tags", "--single-branch", "--branch", _ref(branch or base), "--no-recurse-submodules",
           f"--separate-git-dir={p.git}", url(owner, repo), p.src]
    watch = (max_bytes, [p.ws, p.git]) if max_bytes else None
    try:
        rc, _, _ = await _net(None, owner, repo, token, sub, "clone", tree=False, watch=watch)
        if rc != 0:
            raise GitError("clone_failed")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(p.src, ".git"))
        os.makedirs(os.path.join(p.git, "info"), exist_ok=True)
        with open(os.path.join(p.git, "info", "exclude"), "w") as f:
            f.write(EXCLUDE)
        with open(os.path.join(p.git, "config"), "rb") as f:
            cfg = f.read()
        if any(x in cfg for x in _forms(token)):
            raise GitError("clone_failed")
    except BaseException:
        W.rm(code)
        raise


async def switch_new(code, branch) -> None:
    if not BRANCH_RE.fullmatch(branch) or len(branch) > 80:
        raise GitError("invalid_args")
    await _local(code, ["switch", "-c", branch], token="clone_failed")


async def fetch_branch(code, owner, repo, branch, token) -> str | None:
    """Tip of the remote branch as a sha (kept in FETCH_HEAD), None if the remote branch is gone."""
    sub = ["fetch", "--no-tags",  # no --depth: a depth-1 fetch would graft the tip and break `is-ancestor pushed_sha`
            "--no-recurse-submodules", url(owner, repo), "refs/heads/" + _ref(branch)]
    rc, _, err = await _net(code, owner, repo, token, sub, "fetch")
    if rc != 0:
        if b"find remote ref" in err:
            return None
        raise GitError("clone_failed")
    return await rev_parse(code, "FETCH_HEAD")


async def fetch_commit(code, owner, repo, sha, token) -> None:
    """One commit of the remote and its parents, by id (TASK-099 spec 10.4: the merge that a revert undoes)."""
    if not _SHA_RE.fullmatch(sha or ""):
        raise GitError("invalid_args")
    sub = ["fetch", "--no-tags", "--depth=2", "--no-recurse-submodules", url(owner, repo), sha]
    rc, _, _ = await _net(code, owner, repo, token, sub, "fetch")
    if rc != 0:
        raise GitError("clone_failed")


async def is_ancestor(code, a, b) -> bool:
    if not _SHA_RE.fullmatch(a):
        raise GitError("invalid_args")
    rc, _, _ = await _run(_argv(code, ["merge-base", "--is-ancestor", a, b]), timeout=LOCAL_T, cwd=_tree(code))
    return rc == 0


async def ff_to(code, sha) -> None:
    if not _SHA_RE.fullmatch(sha):
        raise GitError("invalid_args")
    await _local(code, ["merge", "--ff-only", "-q", sha], token="branch_diverged")


async def checkout_head(code) -> None:
    """G060-04: refill the empty `src/` from the host-only git dir (after workspace.recreate_src)."""
    await _local(code, ["checkout", "-f", "-q", "HEAD"], token="clone_failed")


def push_argv(row) -> list[str]:
    """The only push argv. Refuses (push_refused) anything but `<head_sha>:refs/heads/<branch>` on a non-default ai/ branch."""
    branch, sha, dflt = row["branch"], row["head_sha"], row["default_branch"] or ""
    if (not isinstance(branch, str) or not BRANCH_RE.fullmatch(branch) or len(branch) > 80 or not dflt
            or branch.casefold() == dflt.casefold() or not isinstance(sha, str) or not _SHA_RE.fullmatch(sha)):
        raise GitError("push_refused")
    owner, repo = row["owner"], row["repo"]
    if row.get("target") == "self":
        if row.get("fork_owner") != FORK_OWNER or (owner, repo) != UPSTREAM:
            raise GitError("push_refused")
        owner = FORK_OWNER  # self rows push to the fork only
    elif (str(owner).casefold(), str(repo).casefold()) == tuple(x.casefold() for x in UPSTREAM):
        raise GitError("push_refused")
    return ["push", "--porcelain", "--no-follow-tags", url(owner, repo), f"{sha}:refs/heads/{branch}"]


async def push(row, token) -> None:
    sub = push_argv(row)
    rc, out, err = await _net(row["code"], row["owner"], row["repo"], token, sub, "push")
    if rc == 0:
        return
    raise GitError("push_rejected" if re.search(rb"(?m)^!|rejected|protected branch|denied", out + err) else "push_failed")


# ---------------------------------------------------------------- local (job: no token)
async def rev_parse(code, ref) -> str:
    s = (await _local(code, ["rev-parse", "--verify", ref])).decode().strip()
    if not _SHA_RE.fullmatch(s):
        raise GitError("git_failed")
    return s


async def rev_parse_head(code) -> str:
    return await rev_parse(code, "HEAD")


async def add_all_except_ai(code) -> None:
    # `.ai/` is in info/exclude (an explicit exclude pathspec makes add fail on the ignored dir); a tracked `.ai` is caught by the ai_dir_committed check
    await _local(code, ["add", "-A"], token="commit_failed")


async def restore_tracked_ai(code) -> None:
    """A tracked `.ai/` is repo content: undo whatever the worker did to it so it never shows up in the index (DEFECT-2)."""
    if await _local(code, ["ls-files", "-z", "--", ".ai"]):
        await _local(code, ["checkout", "HEAD", "--", ".ai"], token="commit_failed")


async def diff_raw(code, base=None) -> list[tuple]:
    """Staged changes vs HEAD (or the commit `base`) as (status, old_mode, new_mode, old_sha, new_sha, path); every letter incl. D (G060-05)."""
    return _raw(await _local(code, ["diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", *([base] if base else [])], cap=8 << 20))


def _raw(out: bytes) -> list[tuple]:
    parts, res = out.split(b"\0"), []
    for i in range(0, len(parts) - 1, 2):
        m = re.fullmatch(rb":(\d+) (\d+) ([0-9a-f]+) ([0-9a-f]+) (\w)", parts[i])
        if m:
            om, nm, os_, ns, st = (x.decode() for x in m.groups())
            res.append((st, om, nm, os_, ns, parts[i + 1].decode(errors="surrogateescape")))
    return res


async def range_raw(code, base_sha, head_sha) -> list[tuple]:
    """diff_raw between two commits (TASK-099 spec 8.1: what a fix push would publish)."""
    if not (_SHA_RE.fullmatch(base_sha or "") and _SHA_RE.fullmatch(head_sha or "")):
        raise GitError("invalid_args")
    return _raw(await _local(code, ["diff", "--raw", "-z", "--no-renames", "--no-abbrev", base_sha, head_sha], cap=8 << 20))


async def tree_entries(code, ref) -> dict[str, tuple[str, str]]:
    """path -> (mode, sha) of every file of `ref`."""
    out = await _local(code, ["ls-tree", "-r", "-z", "--full-tree", ref], cap=8 << 20)
    res = {}
    for e in filter(None, out.split(b"\0")):
        meta, path = e.split(b"\t", 1)
        mode, _, sha = meta.decode().split()
        res[path.decode(errors="surrogateescape")] = (mode, sha)
    return res


async def set_index(code, entries) -> None:
    """(mode, sha, path) straight into the index, mode "000000" removes: no worktree, attribute or filter touches a byte."""
    data = b"".join(f"{m} {s}\t{p}".encode(errors="surrogateescape") + b"\0" for m, s, p in entries)
    await _local(code, ["update-index", "-z", "--index-info"], stdin=data, token="commit_failed")


async def range_patch(code, base_sha, head_sha) -> str:
    """The patch a reviewer reads (spec 8.2). A patch over the cap is cut far above any size a reviewer is given."""
    if not (_SHA_RE.fullmatch(base_sha or "") and _SHA_RE.fullmatch(head_sha or "")):
        raise GitError("invalid_args")
    out = await _local(code, ["diff", "-U3", "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", base_sha, head_sha], cap=8 << 20)
    return out.decode("utf-8", "replace")


async def fix_diff(code, base_sha, values=()) -> FC.FixDiff:
    """What fix_checks.check_fix judges: the staged index against `base_sha` (spec 7.2)."""
    if not _SHA_RE.fullmatch(base_sha):
        raise GitError("invalid_args")
    entries = await diff_raw(code, base_sha)
    patch = (await _local(code, ["diff", "--cached", "-U3", "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", base_sha],
                          cap=8 << 20)).decode("utf-8", "replace")

    async def text(mode, sha):  # a side that is absent (added, deleted) or no plain file is empty
        return (await blob(code, sha, 5 << 20)).decode("utf-8", "replace") if mode.startswith("100") else ""

    texts = {path: (await text(om, os_), await text(nm, ns)) for _, om, nm, os_, ns, path in entries if path.endswith(".py")}
    try:
        held = FC.held_values(patch, values)
    except ValueError:
        held = []  # check_fix refuses the same patch
    # G1T099-20: grep exits 1 when it finds nothing; empty output means the value is not public yet
    private = [v for v in held if not (await _local(code, ["grep", "-l", "-F", "-e", v, base_sha], ok=(0, 1))).strip()]
    return FC.FixDiff(entries, patch, texts, private)


@contextlib.asynccontextmanager
async def export_trees(code, base_sha, test_path):
    """Spec 7.3 step 1 (G1T099-09): yields (new, old), both made from git objects, never from the worktree; removed on leaving.
    new = the staged index; old = `base_sha` plus the staged test file."""
    if not _SHA_RE.fullmatch(base_sha) or not _FIX_TEST_RE.fullmatch(test_path):
        raise GitError("invalid_args")
    p = W.paths(code)
    env = {**ENV, "GIT_ATTR_SOURCE": EMPTY_TREE}  # no .gitattributes of the worktree may rewrite what is checked out
    old_env = {**env, "GIT_INDEX_FILE": p.index}

    async def checkout(dest, *what, env=env):
        await _local(code, ["checkout-index", "-f", f"--prefix={dest}/", *what], env=env, pre=["-c", "core.symlinks=false"])

    W.rm_trees(code)
    try:
        for d in (p.new, p.old):
            os.mkdir(d, 0o700)
        await checkout(p.new, "-a")
        await _local(code, ["read-tree", base_sha], env=old_env)
        await checkout(p.old, "-a", env=old_env)
        await checkout(p.old, "--", test_path)
        yield p.new, p.old
    finally:
        W.rm_trees(code)


async def diff_numstat(code) -> list[tuple[int | None, int | None, str]]:
    """(added, deleted, path); None/None for binary files."""
    out = await _local(code, ["diff", "--cached", "--numstat", "-z", "--no-renames"], cap=8 << 20)
    res = []
    for e in out.split(b"\0"):
        m = re.fullmatch(rb"(\d+|-)\t(\d+|-)\t(.*)", e, re.S)
        if m:
            a, d, pth = m.groups()
            res.append((None if a == b"-" else int(a), None if d == b"-" else int(d), pth.decode(errors="surrogateescape")))
    return res


async def blob_sizes(code, shas) -> dict[str, int]:
    shas = [s for s in shas if _SHA_RE.fullmatch(s)]
    if not shas:
        return {}
    out = await _local(code, ["cat-file", "--batch-check"], stdin=("\n".join(shas) + "\n").encode(), cap=8 << 20)
    return {l.split()[0]: int(l.split()[2]) for l in out.decode().splitlines() if len(l.split()) == 3 and l.split()[1] == "blob"}


async def blob(code, sha, limit=4096) -> bytes:
    if not _SHA_RE.fullmatch(sha):
        raise GitError("invalid_args")
    return (await _local(code, ["cat-file", "blob", sha], cap=limit))[:limit]


async def commit(code, name, email, message, self_row=False, onto=None) -> str:
    """Commit the index; author = committer. Returns the new HEAD sha. `onto`: the commit becomes its only child, so what an earlier
    round committed after it (a fix that a reviewer refused) is in no history that a push publishes."""
    if onto is not None:
        if not _SHA_RE.fullmatch(onto):
            raise GitError("invalid_args")
        await _local(code, ["reset", "--soft", "-q", onto], token="commit_failed")
    clean = lambda s: re.sub(r"[\x00-\x1f\x7f<>]", " ", str(s)).strip()
    await _local(code, ["commit", "--no-verify", "-q", "-F", "-"], stdin=message.encode(), token="commit_failed",
                 env={**ENV, "TZ": "UTC"} if self_row else None,  # public repo: no local offset in commit dates
                 pre=["-c", f"user.name={clean(name)}", "-c", f"user.email={clean(email)}"])
    return await rev_parse_head(code)
