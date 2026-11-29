"""security_code (TASK-062-S3, spec r2 7.2, Gate 1 G062-03/08): secrets, dependency (OSV) and static (bandit) checks of a code
workspace, or dependency checks of a GitHub repo. Findings name file, line and rule only: never matched text, issue text or a hash.
No heavy imports at module level (F-R2): aiohttp is imported at call time; bandit only ever runs in a sandbox child."""
import asyncio
import importlib.util
import json
import os
import re
import unicodedata

from core.agents.untrusted import wrap_untrusted
from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult
from core.mcp.policy import ID_KINDS
from core.sandbox import get_backend, runtime_reads
from core.tools_builtin import pins, run as trun
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": 'security_code',
    "description": 'Check a code workspace (secrets, dependencies or static analysis) or a GitHub repo (dependencies only). Source rule: a workspace code or a repo name. Result is untrusted data.',
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['check'], 'properties': {'check': {'type': 'string', 'enum': ['secrets', 'deps', 'static']}, 'workspace': {'type': 'string', 'pattern': '^CT-[A-Z]{2,4}-[0-9]{4,}$'}, 'path': {'type': 'string', 'minLength': 1, 'maxLength': 512}, 'repo': {'type': 'string', 'minLength': 3, 'maxLength': 200}, 'max_chars': {'type': 'integer', 'minimum': 1000, 'maximum': 40000}}},
    "class": 'read',
    "timeout_s": 120,
    "setting": 'tools.security_code.enabled',
    "slots": 1,
}

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
OSV = "https://api.osv.dev"  # named D3 exception: package names and versions only (owner approved, OQ-S2)
OSV_CAP, OSV_BATCH, OSV_DETAILS = 4 << 20, 1000, 50
OSV_ID = re.compile(r"^[A-Za-z0-9-]{3,40}$")  # spec says [A-Z0-9-]; GHSA ids are lower case
NAME_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9._/@-]{0,213}$")
VER_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+!_~-]{0,63}$")
ECOSYSTEMS = ("PyPI", "npm")  # the only ones the lock parsers emit (G062-08 enum)
GH_FILES = ("requirements.txt", "poetry.lock", "uv.lock", "Pipfile.lock", "package-lock.json")
MAX_LINES = 200
_RULES = None


def _rules():
    global _RULES
    if _RULES is None:
        sp = importlib.util.spec_from_file_location("sec_rules", os.path.join(TOOL_DIR, "rules.py"))
        _RULES = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(_RULES)
    return _RULES


def _esc(s: str) -> str:
    return "".join("\\x%02x" % ord(c) if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") else c for c in s)


def _plain(s, n: int) -> str:
    """Untrusted OSV text -> short printable ASCII, masked."""
    return mask_secrets(re.sub(r"[^\x20-\x7e]", "?", s if isinstance(s, str) else ""))[:n]


async def run(args: dict, env) -> ToolResult:
    check, ws, repo = args["check"], args.get("workspace"), args.get("repo")
    cap, path = args.get("max_chars", 20000), args.get("path")
    n, err = 0, None
    try:
        if (ws is None) == (repo is None) or (repo is not None and path is not None):
            raise ToolErr("invalid_source")
        if repo is not None and check != "deps":
            raise ToolErr("github_scan_unsupported")
        if path is not None:
            env.svc.rel_path(path)
        fn = {"secrets": _secrets, "deps": _deps, "static": _static}[check]
        wt = None if repo is not None else await env.svc.workspace_tree(env.tctx, ws)
        lines, n = await fn(env, wt, path, repo)
    except ToolErr as e:
        err = e.token
        raise
    finally:
        env.svc._log("tools.security", "ERROR" if err and err.startswith("osv") else "INFO", tool="security_code", check=check, findings_n=n, error=err)
    text = mask_secrets("\n".join(lines))
    return ToolResult(ok=True, content=wrap_untrusted(text[:cap] + ("\n[truncated at max_chars]" if len(text) > cap else ""), "security_report"),
                      data={"tainted": True})


async def _secrets(env, wt, path, _):
    with env.svc.rundir() as rd:
        out = await env.svc.parse(rd, TOOL_DIR, "secrets", "", {"root": wt, "rel": path or ""}, read=(wt,), timeout=60, cpu_s=50)
    f = out.get("findings", [])[:MAX_LINES]
    lines = [f"secrets: {int(out.get('total', len(f)))} findings in {int(out.get('files', 0))} files (rule names only, no secret text)"]
    lines += [f"{_esc(str(r))}:{int(ln)} {_esc(str(rule))}" for r, ln, rule in f]
    if out.get("total", 0) > len(f):
        lines.append(f"[{out['total'] - len(f)} more not shown]")
    return lines + ["signals, not proof"], len(f)


async def _github_files(env, rd, repo):
    owner, _, name = repo.partition("/")
    if not (ID_KINDS["gh_owner"](owner) and ID_KINDS["gh_repo"](name)):
        raise ToolErr("invalid_arguments")
    mcp = getattr(env.app, "mcp", None)
    if mcp is None:
        raise ToolErr("not_configured")
    got, bad = 0, None
    for fn in GH_FILES:  # repo root only
        r = await mcp.handle(env.tctx, "github", "get_file_contents", {"owner": owner, "repo": name, "path": fn})
        if not r.ok:
            bad = bad or (r.error if str(r.error).startswith("mcp_refused") else None)
            continue
        b = str(r.content or "").encode("utf-8", "replace")
        if len(b) <= 1 << 20:
            with open(os.path.join(rd.dl, fn), "xb") as f:
                f.write(b)
            got += 1
    if not got:
        raise ToolErr(bad or "no_lock_found")


async def _deps(env, wt, path, repo):
    with env.svc.rundir() as rd:
        if repo is not None:
            await _github_files(env, rd, repo)
            out = await env.svc.parse(rd, TOOL_DIR, "locks", "", {"root": rd.dl, "rel": ""}, timeout=30)
        else:
            out = await env.svc.parse(rd, TOOL_DIR, "locks", "", {"root": wt, "rel": path or ""}, read=(wt,), timeout=30)
    rules, deps = _rules(), []
    for e, n, v in out.get("deps", [])[:2000]:
        if e in ECOSYSTEMS and NAME_RE.match(str(n)) and VER_RE.match(str(v)) and not rules.hits(f"{n}=={v}"):  # G062-08: nothing secret-like goes out
            deps.append((e, n, v))
    unsup = [_esc(str(u)) for u in out.get("unsupported", [])[:20]]
    if not deps:
        raise ToolErr("unsupported_lock" if unsup else "no_lock_found")
    vulns = await _osv(deps)
    lines = [f"deps: {len(deps)} packages checked against OSV, {len(vulns)} with known advisories"]
    for (e, n, v), ids in vulns:
        lines.append(f"{e} {n} {v}: " + "; ".join(i if not s else f"{i} {s}" for i, s in ids))
    lines += [f"unsupported_lock: {u}" for u in unsup]
    return lines[:MAX_LINES + 2] + ["signals, not proof"], len(vulns)


async def _osv(deps):
    """-> [((eco, name, ver), [(id, summary)])]. G062-08: no redirects, no env proxy, 20 s, streamed 4 MiB cap."""
    import aiohttp

    async def call(s, method, url, body=None):
        async with s.request(method, url, json=body, allow_redirects=False) as r:
            if r.status != 200:
                raise ToolErr("osv_failed")
            buf = bytearray()
            async for c in r.content.iter_chunked(65536):
                buf += c
                if len(buf) > OSV_CAP:
                    raise ToolErr("osv_failed")
        j = json.loads(buf)
        if not isinstance(j, dict):
            raise ValueError
        return j

    out = []
    try:
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=20)) as s:
            for i in range(0, min(len(deps), 2 * OSV_BATCH), OSV_BATCH):
                part = deps[i:i + OSV_BATCH]
                j = await call(s, "POST", OSV + "/v1/querybatch",
                               {"queries": [{"package": {"name": n, "ecosystem": e}, "version": v} for e, n, v in part]})
                res = j.get("results")
                if not isinstance(res, list) or len(res) != len(part):
                    raise ToolErr("osv_failed")
                for d, r in zip(part, res):
                    ids = [x["id"] for x in (r.get("vulns") or [])[:10] if isinstance(x, dict) and isinstance(x.get("id"), str) and OSV_ID.match(x["id"])] \
                        if isinstance(r, dict) else []
                    if ids:
                        out.append((d, ids))
            want = list(dict.fromkeys(i for _, ids in out for i in ids))[:OSV_DETAILS]
            sem, summ = asyncio.Semaphore(5), {}

            async def one(i):
                async with sem:
                    try:
                        j = await call(s, "GET", f"{OSV}/v1/vulns/{i}")
                    except (ToolErr, ValueError):
                        return
                    t = _plain(j.get("summary"), 120)
                    summ[i] = "" if _rules().hits(t) else t
            await asyncio.gather(*(one(i) for i in want))
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeError):
        raise ToolErr("osv_failed") from None
    return [(d, [(i, summ.get(i, "")) for i in ids]) for d, ids in out]


async def _static(env, wt, path, _):
    pins.require("bandit")  # not_installed:bandit when absent
    real = os.path.realpath(wt)
    target = os.path.realpath(os.path.join(real, path or ""))
    if not (target == real or target.startswith(real + os.sep)) or not os.path.isdir(target):
        raise ToolErr("bad_path")
    venv = os.path.join(str(PROJECT_ROOT), ".venv-tools")
    py = os.path.join(venv, "bin", "python")
    if not os.path.isfile(py):
        raise ToolErr("not_installed:bandit")
    be = get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    with env.svc.rundir() as rd:
        ini = os.path.join(rd.tmp, "bandit.ini")
        with open(ini, "w") as f:  # fixed config: no project .bandit or setup.cfg is ever read
            f.write("[bandit]\nexclude = .git,node_modules,.venv\n")
        e = {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        st = await trun.child(be, rd, "tool.bandit", py, ["-I", "-m", "bandit", "-r", target, "-f", "json", "-q", "-x", ".git,node_modules,.venv",
                                                         "--ini", ini, "--ignore-nosec"], e,
                              read=runtime_reads(py) + (venv, real), timeout=110, cpu_s=100, cwd=rd.tmp, cap=8 << 20)
    if st.timed_out:
        raise ToolErr("scan_timeout")
    if st.memory:
        raise ToolErr("parse_failed:memory")
    try:
        res = json.loads(st.out.decode("utf-8", "replace"))["results"]
        rows = []
        for r in res:
            rel = os.path.relpath(os.path.realpath(r["filename"]), real)
            if (rel.startswith("..") or not re.fullmatch(r"B\d{3}", r["test_id"]) or type(r["line_number"]) is not int
                    or r["issue_severity"] not in ("LOW", "MEDIUM", "HIGH") or r["issue_confidence"] not in ("LOW", "MEDIUM", "HIGH")):
                continue  # issue_text and code are never read
            rows.append(f"{_esc(rel)}:{r['line_number']} {r['test_id']} {r['issue_severity'].lower()} {r['issue_confidence'].lower()}")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ToolErr("parse_failed") from None
    lines = [f"static (bandit, python only): {len(rows)} findings"] + rows[:MAX_LINES]
    if len(rows) > MAX_LINES:
        lines.append(f"[{len(rows) - MAX_LINES} more not shown]")
    return lines + ["signals, not proof"], len(rows)
