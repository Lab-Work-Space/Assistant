"""Job kind `code_task` (spec 3.3 step 5, 3.7, 3.8, 5.2; Gate 1 G060-01/05/06/10). Runs in the job subprocess with NO GitHub token.

Payload (built by CodeService): code, dept, requested_by, persona_name, commit_email, model, timeout_s, max_turns,
  ws_max_mb, root, worker_venv, sandbox_paths, goal, repo, owner, base, branch, followup, review.
Result: {status: committed|no_changes|checks_failed|failed, error, head_sha, files, summary, test_tail, flags, usage}.
The worker key comes only from SECRETS (stdin line 1). Pre-flight problems raise JobError; after the worker starts the kind never raises.
"""
import asyncio
import contextlib
import json
import os
import re
import stat
import sys
from types import SimpleNamespace

from core.artifacts import manifest as M
from core.code import checks as K, fix_checks as FC, git as G, prompts, workspace as W
from core.code.proof_main import prove
from core.jobs.kinds import SECRETS, JobError
from core.jobs.kinds.artifact_build import (NPM_HOSTS, PIN_FILE, PY_HOSTS, WORKER_MAIN, ZERO, _backend, _node, _sh, _term_cleanup,
                                            py_reads, runtime_reads, verify_pin, worker_env)
from core.sandbox import ApiForwardCfg, SandboxSpec
_CODE = re.compile(r"^CT-[A-Z]{2,4}-[0-9]{4,}$")


def _fix_ok(f) -> bool:
    """TASK-099 (spec 6.3): the fix part of a payload, exactly as CodeService writes it."""
    if not isinstance(f, dict) or any(type(f.get(k)) is not int for k in ("group", "attempt", "seq")):
        return False
    shas, note, values = (f.get("base_sha"), f.get("onto")), f.get("note"), f.get("values")
    return (f.get("test_path") == f"tests/fixes/test_fg{f['group']}_{f['seq']}.py" and all(isinstance(s, str)
            and re.fullmatch(r"[0-9a-f]{40}", s) for s in shas) and isinstance(note, str) and len(note) <= 4000
            and isinstance(f.get("auto_open"), bool) and isinstance(values, list) and len(values) <= 100
            and all(isinstance(x, str) and len(x) <= 90 for x in values))


def _validate(p: dict) -> SimpleNamespace:
    try:
        v = SimpleNamespace(
            code=p["code"], persona_name=str(p["persona_name"]), requested_by=str(p["requested_by"]), email=str(p["commit_email"]),
            model=p.get("model"), timeout_s=int(p["timeout_s"]), max_turns=int(p["max_turns"]),
            ws_max_mb=int(p["ws_max_mb"]), root=p["root"], venv=p.get("worker_venv"), goal=str(p["goal"]), repo=str(p["repo"]),
            base=str(p["base"]), branch=p["branch"], followup=bool(p.get("followup")), self_target=p.get("self_target") is True, review=p.get("review") or None,
            grow=p.get("grow") is True, fix=p.get("fix"), locked=tuple(x for x in (p.get("locked") if isinstance(p.get("locked"), (list, tuple)) else ())
                                                      if isinstance(x, str) and M.NAME_RE.fullmatch(x)))
    except (KeyError, TypeError, ValueError):
        raise JobError("payload_invalid")
    if not (isinstance(v.code, str) and _CODE.fullmatch(v.code) and isinstance(v.branch, str) and G.BRANCH_RE.fullmatch(v.branch)
            and len(v.branch) <= 80 and isinstance(v.root, str) and os.path.isabs(v.root) and v.email
            and (v.fix is None or v.self_target and _fix_ok(v.fix))):
        raise JobError("payload_invalid")
    return v


def _result(x, status, *, error=None, **kw) -> dict:
    m = x.meter
    u = ZERO if m is None else {"input_tokens": m.usage().input_tokens, "output_tokens": m.usage().output_tokens,
                                "cost_micro_usd": m.cost_micro_usd, "calls": m.calls}
    return {"status": status, "error": error, "head_sha": None, "files": 0, "summary": {}, "test_tail": "", "flags": [],
            "usage": u, **kw}


async def _real_worker(x) -> dict:
    cli = verify_pin(x.venv, x.pin_file)
    py = os.path.join(x.venv, "bin", "python")
    nd = _node()
    try:
        reads = list(runtime_reads(py)) + list(py_reads(py)) + ([*runtime_reads("node")] if nd else []) + [WORKER_MAIN]
        if x.fix:  # the worker runs its own test with the bot's interpreter
            reads += [*runtime_reads(sys.executable), *py_reads(sys.executable)]
    except (RuntimeError, ValueError):
        return {"ok": False, "error": "sandbox_unavailable"}
    spec = SandboxSpec(label="code-task", read=tuple(dict.fromkeys(reads)), write=(x.src, x.ws + "/home", x.ws + "/tmp"), hosts=() if x.self_target else PY_HOSTS + NPM_HOSTS,
                       api=ApiForwardCfg(x.key, x.model, x.usage_path),
                       cpu_s=max(60, x.deadline), nofile=1024, fsize_mb=256)
    review = x.review
    note = x.fix["note"] if x.fix else prompts.SELF_NOTE if x.self_target else ""  # SELF_NOTE forbids the test a fix must write
    req = {"system": prompts.SYSTEM_PROMPT + ("\n" + note if note else ""),
           "prompt": prompts.build_prompt(x.goal, x.repo, x.base, x.branch, x.followup, x.conventions, review),
           "model": x.model, "max_turns": x.max_turns, "cwd": x.src, "cli_path": cli}
    env = {**worker_env(x.ws, x.venv, nd.prefix if nd else None), "SETUPTOOLS_SCM_PRETEND_VERSION": "0.0.0", "PYTHONDONTWRITEBYTECODE": "1"}
    r = await _sh(x.be, spec, py, ["-I", WORKER_MAIN], env, cwd=x.src, timeout=x.deadline,
                  stdin=(json.dumps(req) + "\n").encode(), watch=x.ws, limit=x.ws_max_mb << 20)
    x.meter = r.meter
    if r.oversize:
        return {"ok": False, "error": "workspace_too_large"}
    if r.timed_out:
        return {"ok": False, "error": "worker_timeout"}
    for line in reversed(r.out.decode("utf-8", "replace").splitlines()):
        with contextlib.suppress(ValueError):
            o = json.loads(line)
            if isinstance(o, dict) and o.get("type") == "result":
                good = o.get("ok") is True and r.rc == 0
                return {"ok": good, "error": None if good else "worker_failed"}
    return {"ok": False, "error": "worker_failed"}


async def acode(p: dict, progress, *, worker=None, env=None, backend=None, pin_file: str = PIN_FILE) -> dict:
    env = SECRETS if env is None else env
    v = _validate(p)
    progress("preparing")
    be = backend or _backend(p)
    key = env.get("ARTIFACT_WORKER_ANTHROPIC_KEY") or env.get("ANTHROPIC_API_KEY")
    if worker is None and not (key and v.model and v.venv):
        raise JobError("worker_not_configured")
    root = W.root(be.paths.data_dir)
    if os.path.realpath(v.root) != root:
        raise JobError("payload_invalid")
    pth = W.paths(v.code)
    try:
        wt = W.park(v.code)  # host phases (before and after the worker) run on <CODE>.wt; src exists only while the worker runs
    except (OSError, ValueError):
        raise JobError("payload_invalid")
    if worker is None:
        verify_pin(v.venv, pin_file)
    try:
        W._rm_child(pth.usage, root, v.code)
        ai = os.path.join(wt, ".ai")
        if os.path.lexists(ai):  # stale worker output from an earlier run; a TRACKED .ai/ is repo content and stays (DEFECT-2)
            tracked = set((await G._local(v.code, ["ls-files", "-z", "--", ".ai"])).decode(errors="replace").split("\0")) - {""}
            if not tracked:
                W._rm_child(ai, wt, ".ai")
            else:
                for n in ("summary.md", "test-output.txt"):
                    if ".ai/" + n not in tracked:
                        with contextlib.suppress(FileNotFoundError):
                            W._rm_child(os.path.join(ai, n), ai, n)
    except (OSError, ValueError, RuntimeError, G.GitError):
        raise JobError("rm_refused")
    st = os.lstat(wt)
    if not stat.S_ISDIR(st.st_mode):
        raise JobError("payload_invalid")
    x = SimpleNamespace(src_id=(st.st_dev, st.st_ino), be=be, key=key, model=v.model, venv=v.venv, ws=pth.ws, src=pth.src, wt=wt, usage_path=pth.usage,
                        max_turns=v.max_turns, ws_max_mb=v.ws_max_mb, meter=None, deadline=max(60, v.timeout_s - 300), pin_file=pin_file,
                        goal=v.goal, repo=v.repo, base=v.base, branch=v.branch, followup=v.followup, review=v.review, self_target=v.self_target,
                        conventions=K.read_conventions(wt), fix=v.fix)
    try:
        W.unpark(v.code)
    except (OSError, ValueError):
        raise JobError("payload_invalid")
    progress("working")
    try:
        r = worker(x) if worker else _real_worker(x)
        wr = (await r if asyncio.iscoroutine(r) else r) or {"ok": True}
    except JobError:
        raise
    except Exception:
        wr = {"ok": False, "error": "worker_failed"}
    try:  # from here the kind never raises: usage must always reach the caller
        return await _after(x, v, wr, progress, env)
    except Exception:
        return _result(x, "failed", error="internal_error")


def _lstat(src):
    def f(p):
        try:
            return os.lstat(os.path.join(src, p))
        except OSError:
            return None
    return f


async def _after(x, v, wr, progress, env) -> dict:
    if not wr.get("ok", True):
        return _result(x, "failed", error=str(wr.get("error") or "worker_failed")[:60])
    progress("checking")
    code, src = v.code, x.wt
    try:  # G2T060-01: the worker is dead; move src out of every write root, then require the directory the bot made (dev/ino)
        W.park(code, x.src_id)
    except (OSError, ValueError):
        return _result(x, "failed", error="src_replaced")
    summary = K.parse_summary(K.read_nofollow(src, "summary.md", 8192))  # before restore_tracked_ai: a tracked .ai may be overwritten
    tail = K.output_tail(K.read_nofollow(src, "test-output.txt", 16384))
    try:
        await G.restore_tracked_ai(code)
        st = await G._local(code, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], cap=8 << 20)
        paths = K.parse_status(st)
        gk = {"grow": True, "locked": v.locked} if v.grow else {"locked": v.locked} if v.locked else {}  # grow rows (3.7); gap_build rows lock only trusted tools (G2T089-02)
        K.prefilter(paths, _lstat(src), lambda p: os.readlink(os.path.join(src, p)), *([True] if v.self_target else []), **gk)  # repo rows keep the 3-arg call
        await asyncio.to_thread(K.walk_git, src, paths)
        await G.add_all_except_ai(code)
        entries = K.parse_raw(await G._local(code, ["diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev"], cap=8 << 20))
        if not entries:
            raise K.Refused("no_changes")
        blobs = {e[2] for e in entries if e[3] != "D"}
        sizes = await G.blob_sizes(code, blobs)
        cache = {}
        for sha in {e[2] for e in entries if e[1] == "120000" and e[3] != "D"}:  # symlink targets, read once
            cache[sha] = await G.blob(code, sha)
        # check_index's read_blob is synchronous and also scans new blobs for NUL bytes: pre-read the small ones
        for sha in blobs:
            if sha not in cache and sizes.get(sha, 1 << 62) <= K.MAX_FILE:
                cache[sha] = await G.blob(code, sha, K.MAX_FILE)
        flags = K.check_index(entries, lambda s: cache.get(s, b""), sizes, v.self_target, **gk)
        diff = await G._local(code, ["diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "--no-textconv"], cap=8 << 20)
        raw = [cache[e[2]] for e in entries if e[3] == "A" and e[2] in cache and b"\0" in cache[e[2]]]
        if K.secret_found(K.added_lines(diff), raw, x.key or ""):
            raise K.Refused("secret_found")
        if f := v.fix:  # TASK-099 (spec 7): the proof runs model code, so only on a diff the checks accepted
            token = FC.check_fix(await G.fix_diff(code, f["base_sha"], f["values"]), f["test_path"], f["auto_open"])
            if token := token or await prove(x.be, code, f["base_sha"], f["test_path"]):
                raise K.Refused(token)
    except K.Refused as e:
        return _result(x, "no_changes" if e.args[0] == "no_changes" else "checks_failed", error=e.args[0])
    except G.GitError as e:
        return _result(x, "failed", error=e.token)
    # a fix is named by the host, never by the worker (spec 7.4)
    title = f"Fix FG-{v.fix['group']}" if v.fix else summary["title"] or K.clean_title(v.goal.split("\n")[0]) or "Code task"
    progress("committing")
    try:
        head = await G.commit(code, f"{v.persona_name} (AI)", v.email, f"{title}\n\nCode-Task: {code}\nRequested-By: {v.requested_by}\n", self_row=v.self_target,
                              onto=v.fix and v.fix["onto"])
    except G.GitError as e:
        return _result(x, "failed", error=e.token)
    progress("done")
    return _result(x, "committed", head_sha=head, files=len(entries), summary={**summary, "title": title}, test_tail=tail, flags=flags)


def run(payload, progress):
    with _term_cleanup():
        return asyncio.run(acode(payload, progress))
