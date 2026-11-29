"""cmd (TASK-061, spec 3.5.6): one command line in a per-call sandbox. Approver gate and concurrency are in the wrapper."""
import hashlib
import os
import time

from core.agents.untrusted import wrap_untrusted
from core.artifacts.toolhost import CA_BUNDLE as SSL_CERT, base_python
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult
from core.jobs.kinds.artifact_build import PY_HOSTS, _node, py_reads
from core.sandbox import runtime_reads
from core.tools_builtin import run as _run
from core.tools_builtin import service
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "cmd",
    "description": (
        "Run one shell command line in a throw-away sandbox (no secrets, egress to package indexes only). Needs a human approver in the chat. Optional code = a CT-.. tree, readable as $CODE_TREE. Returns exit code, stdout and stderr as untrusted text."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["command"], "properties": {
    "command": {"type": "string", "minLength": 1, "maxLength": 4000},
    "timeout_s": {"type": "integer", "minimum": 5, "maximum": 120},
    "code": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    }},
    "class": "write",
    "timeout_s": 130,
    "setting": "tools.cmd.enabled",
    "needs_human_trigger": True,
}


def build_env(rd, code_tree: str | None = None) -> dict:
    """Exactly the keys of spec 3.5.6; nothing is inherited from os.environ."""
    py, nd = base_python(), _node()
    path = ":".join([os.path.dirname(py)] + ([nd.prefix + "/bin"] if nd else []) + ["/usr/bin", "/bin"])
    env = {"PATH": path, "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
           "npm_config_cache": rd.tmp + "/npm", "SSL_CERT_FILE": SSL_CERT}
    if code_tree:
        env["CODE_TREE"] = code_tree
    return env


def _pip_ca(py: str) -> tuple[str, ...]:
    """pip loads its vendored cacert.pem (a symlink into the Homebrew Cellar on this host): add the real file to the read set."""
    c = [os.path.realpath(os.path.join(p, "pip/_vendor/certifi/cacert.pem")) for p in py_reads(py)]
    return tuple(dict.fromkeys(q for q in c if os.path.isfile(q)))


def _tail(b: bytes, n: int) -> str:
    return mask_secrets(b.decode("utf-8", "replace")[-n:])


async def run(args: dict, env) -> ToolResult:
    t, svc = env.tctx, env.svc
    cmdline, tmo = args["command"], args.get("timeout_s", 60)
    try:
        if t.tainted:
            raise ToolErr("tainted_run")
        if any(c in cmdline for c in "\n\r\x00"):
            raise ToolErr("invalid_command")
        wt = await svc.workspace_tree(t, args["code"]) if args.get("code") else None
    except ToolErr as e:
        await svc.audit(t, "cmd", "refuse", "token", e.token)
        raise
    # hash and length only: the command text may carry secrets (spec 5.8)
    await svc.audit(t, "cmd", "call", "command", f"sha256:{hashlib.sha256(cmdline.encode()).hexdigest()[:16]} len:{len(cmdline)}")
    py, nd = base_python(), _node()
    be = service.get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    t0 = time.monotonic()
    with svc.rundir(work=True) as rd:
        reads = runtime_reads(py) + py_reads(py) + (runtime_reads("node") if nd else ()) + (SSL_CERT,) + _pip_ca(py) + ((wt,) if wt else ())
        try:
            st = await _run.child(be, rd, "tool.cmd", "/bin/bash", ["--noprofile", "--norc", "-c", cmdline], build_env(rd, wt),
                                  read=tuple(dict.fromkeys(reads)), timeout=tmo, cpu_s=tmo + 5, hosts=PY_HOSTS, fsize_mb=256,
                                  nofile=1024, cwd=rd.work, watch=rd.root, limit=500 << 20, cap=65536)
        except ToolErr:
            raise
        except Exception as e:
            svc._log("tools.spawn_failed", "ERROR", name="cmd", error=type(e).__name__)
            raise ToolErr("sandbox_unavailable") from None
    body = (f"exit_code: {st.rc}\nduration_ms: {int((time.monotonic() - t0) * 1000)}\n--- stdout (last 6000 chars) ---\n"
            f"{_tail(st.out, 6000)}\n--- stderr (last 3000 chars) ---\n{_tail(st.err, 3000)}")
    err = "cmd_timeout" if st.timed_out else "cmd_memory" if st.memory else "cmd_workspace_limit" if st.oversize else None
    return ToolResult(ok=err is None, content=wrap_untrusted(body, "cmd_output"), error=err)
