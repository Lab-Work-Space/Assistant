"""macOS backend: sandbox-exec with a generated deny-default SBPL profile (spec 3.10; G050-01, 06, 10, 15)."""
import asyncio
import fnmatch
import glob
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.sandbox import ApiForwardCfg, SandboxSpec, SandboxUnavailable, Wrapped  # noqa: F401
from core.sandbox.proxy import ApiForward, EgressProxy

log = logging.getLogger(__name__)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
LAUNCH = str(Path(__file__).with_name("launch.py"))
LABEL_RE = re.compile(r"^[a-z0-9_.-]{1,40}$")
BAD_CHARS = re.compile(r'["\\\x00-\x1f\x7f]')

MACH_ALLOW = ("com.apple.system.opendirectoryd.libinfo", "com.apple.system.logger", "com.apple.trustd", "com.apple.trustd.agent")
# G050-06c: services that break the sandbox (keychain, pasteboard, LaunchServices, TCC, window server, launchd)
MACH_DENY = ("com.apple.SecurityServer", "com.apple.securityd*", "com.apple.pasteboard*", "com.apple.coreservices.launchservicesd",
             "com.apple.lsd*", "com.apple.tccd*", "com.apple.windowserver*", "com.apple.FSEvents", "com.apple.xpc.launchd*",
             "com.apple.dnssd*", "com.apple.mDNSResponder*", "com.apple.audio.*", "com.apple.cmio*")  # G062-01
_UNFILTERED_OK = {"process-fork", "process-exec", "sysctl-read", "file-read-metadata"}


def check_mach(names) -> None:
    for n in names:
        if any(fnmatch.fnmatchcase(n, p) or fnmatch.fnmatchcase(p, n) for p in MACH_DENY):
            raise ValueError(f"sandbox_mach_forbidden:{n}")


check_mach(MACH_ALLOW)

# G062-01: typed extra rule sets, filled only from probe results (P-BR1 chromium, P-MU1 deno) after a Gate 1 addendum.
# mach: literal lookup names (check_mach); register / lookup_re: anchored regexes `^a\.b$` or `^a\.b\.[0-9]+$` (pid suffix) for
# mach-register / mach-lookup; reads: paths (_check_paths); shm: optional POSIX shm name prefix.
_RDV = r"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$"  # P-BR1: the only grant chrome-headless-shell needs
EXTRA: dict[str, dict] = {"chromium": {"mach": (), "register": (_RDV,), "lookup_re": (_RDV,), "reads": (), "shm": ""},
                          "deno": {"mach": (), "register": (), "lookup_re": (), "reads": (), "shm": ""}}
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
# two or more literal labels, optionally one final `\.[0-9]+` pid token; nothing else
_REG_RE = re.compile(r"^\^[A-Za-z0-9_-]+(?:\\\.[A-Za-z0-9_-]+)+(?:\\\.\[0-9\]\+)?\$$")
_SHM_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_OPS_OK = {"process-fork", "process-exec", "signal", "process-info*", "sysctl-read", "file-read-metadata", "mach-lookup", "mach-register",
           "file-read*", "file-write-data", "file-write*", "network-outbound", "ipc-posix-shm*"}
_DENY_MARK = "(deny file-read* file-write*"


def check_extra(extra: dict | None) -> dict:
    """Typed fields only; unknown key, wrong type or a refused value raises ValueError. Returns a normalised dict."""
    e = dict(extra or {})
    if not set(e) <= {"mach", "register", "lookup_re", "reads", "shm"} or not all(isinstance(e.get(k, ()), (tuple, list)) for k in ("mach", "register", "lookup_re", "reads")):
        raise ValueError("sandbox_extra_invalid")
    mach, reg, lre, reads = (tuple(e.get(k, ())) for k in ("mach", "register", "lookup_re", "reads"))
    shm = e.get("shm", "")
    if (not all(isinstance(x, str) for x in mach + reg + lre + reads) or not isinstance(shm, str)
            or not all(x.startswith("/") and not BAD_CHARS.search(x) for x in reads) or not all(_NAME_RE.match(x) for x in mach)
            or not all(_REG_RE.match(x) for x in reg + lre) or (shm and not _SHM_RE.match(shm))):
        raise ValueError("sandbox_extra_invalid")
    # the pid token becomes `*` so the two-way fnmatch against MACH_DENY covers every name the regex can match
    check_mach(mach + tuple(x[1:-1].replace("\\.[0-9]+", ".*").replace("\\.", ".") for x in reg + lre))
    return {"mach": mach, "register": reg, "lookup_re": lre, "reads": reads, "shm": shm}

_TEMPLATE = """(version 1)
(deny default)
(allow process-fork)
(allow process-exec)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
(allow sysctl-read)
(allow file-read-metadata)
(allow mach-lookup
{MACH})
{XMACH}(allow file-read*
  (literal "/") (subpath "/System") (subpath "/usr/lib") (subpath "/usr/share")
  (subpath "/bin") (subpath "/usr/bin") (subpath "/private/etc/ssl")
  (subpath "/private/var/db/timezone") (literal "/private/etc/localtime")
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom")
  (literal "/dev/dtracehelper") (subpath "/dev/fd")
{READ})
(allow file-write-data (literal "/dev/null") (literal "/dev/dtracehelper") (subpath "/dev/fd"))
{WRITE_RULE}
{NET}
(deny file-read* file-write*
{DENY})
"""


def _under(a: str, b: str) -> bool:
    """a equals b or is below b."""
    return a == b or a.startswith(b.rstrip("/") + "/")


@dataclass(frozen=True)
class SandboxPaths:
    home: str
    project_root: str
    data_dir: str
    db_path: str
    knowledge_dir: str
    log_dir: str

    @classmethod
    def from_config(cls, cfg=None) -> "SandboxPaths":
        if cfg is None:
            from core.config import Config
            cfg = Config.load(os.environ)
        from core.config import PROJECT_ROOT
        rp = os.path.realpath
        return cls(rp(os.path.expanduser("~")), rp(str(PROJECT_ROOT)), rp(os.path.dirname(cfg.database_path)),
                   rp(cfg.database_path), rp(cfg.knowledge_dir), rp(cfg.log_dir))

    def forbidden(self) -> tuple[str, ...]:
        """Refused when a read/write path equals or is an ancestor of one of these."""
        return ("/", self.home, self.project_root, self.data_dir, self.db_path, self.data_dir + "/backups", self.knowledge_dir,
                self.log_dir, self.home + "/.ssh", "/opt/homebrew", "/usr/local", "/opt", "/Library", "/Applications")

    def forbidden_tree(self) -> tuple[str, ...]:
        """Refused when equal, ancestor or descendant."""
        h = self.home
        return (h + "/Library", h + "/.ssh", h + "/.config", h + "/.aws", h + "/.netrc", self.knowledge_dir, self.log_dir,
                self.data_dir + "/backups")


def _lit(kind: str, p: str) -> str:
    return f'({kind} "{p}")'


def _rx(p: str) -> str:
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", p.rstrip("/"))


def build_profile(read, write, ports, deny, *, mach=MACH_ALLOW, extra: dict | None = None) -> str:
    """read: [(kind, path)], write: [path], ports: [int], deny: [(kind, path)] or ("regex", pattern). Pure; validates its output."""
    check_mach(mach)
    x = check_extra(extra)
    read = list(read) + [("subpath" if os.path.isdir(p) else "literal", p) for p in x["reads"]]
    for _, p in list(read) + [("subpath", w) for w in write] + list(deny):
        if (BAD_CHARS.search(p) and not p.startswith("^")) or (p.startswith("^") and re.search(r'["\x00-\x1f\x7f]', p)):
            raise ValueError("sandbox_path_invalid")
    rd = "\n".join("  " + _lit(k, p) for k, p in read)
    # G2T060-01: children-only write roots (the root entry itself can be neither renamed nor replaced); the root is only readable
    wr = ("(allow file-read* file-write*\n" + "\n".join(f'  (regex #"^{_rx(p)}/")' for p in write) + ")\n(allow file-read*\n"
          + "\n".join("  " + _lit("literal", p) for p in write) + ")") if write else ""
    net = "\n".join(f'(allow network-outbound (remote ip "localhost:{int(p)}"))' for p in ports)
    dn = "\n".join("  " + (f'(regex #"{p}")' if k == "regex" else _lit(k, p)) for k, p in deny)
    xm = "".join(f'(allow mach-lookup (global-name "{m}"))\n' for m in x["mach"])
    xm += "".join(f'(allow mach-lookup (global-name-regex #"{r}"))\n' for r in x["lookup_re"])
    xm += "".join(f'(allow mach-register (global-name-regex #"{r}"))\n' for r in x["register"])
    xm += f'(allow ipc-posix-shm* (ipc-posix-name-prefix "{x["shm"]}"))\n' if x["shm"] else ""
    out = _TEMPLATE.format(MACH="\n".join(f'  (global-name "{m}")' for m in mach), XMACH=xm, READ=rd, WRITE_RULE=wr, NET=net, DENY=dn)
    # G050-06d: no unfiltered allow beyond the fixed safe ones, no appleevent or iokit
    for m in re.finditer(r"\(allow\s+([^()\s]+)[^()]*\)", out):
        if m.group(1) not in _UNFILTERED_OK:
            raise ValueError(f"sandbox_profile_unfiltered:{m.group(1)}")
    if "appleevent-send" in out or "iokit-open" in out:
        raise ValueError("sandbox_profile_forbidden_op")
    # G062-01: only whitelisted operations, and nothing may allow after the DENY block (last match wins)
    for m in re.finditer(r"\(allow\s+([^()\s]+)", out):
        if m.group(1) not in _OPS_OK:
            raise ValueError(f"sandbox_profile_forbidden_op:{m.group(1)}")
    if "(allow" in out[out.index(_DENY_MARK):]:
        raise ValueError("sandbox_profile_allow_after_deny")
    return out


_PLAIN_ENV = {"PATH": "/usr/bin:/bin"}  # G060-01: probes never inherit the bot env

# ------------------------------------------------------------------ runtime reads (G050-06a)

def _otool(path: str) -> list[str]:
    try:
        r = subprocess.run(["/usr/bin/otool", "-L", path], capture_output=True, text=True, timeout=20, env=_PLAIN_ENV)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError("sandbox_unavailable: otool failed") from e
    if r.returncode != 0:
        raise RuntimeError("sandbox_unavailable: otool failed")
    return [ln.split(" (", 1)[0].strip() for ln in r.stdout.splitlines()[1:] if ln.startswith("\t")]


def _narrow(p: str) -> str:
    parts = p.split("/")
    if "Cellar" in parts:
        i = parts.index("Cellar")
        if len(parts) > i + 3:
            return "/".join(parts[: i + 3])
    return os.path.dirname(p)


_SHARED_PREFIXES = ("/usr/local", "/opt/homebrew", "/opt", "/usr")


def runtime_reads(cmd: str) -> tuple[str, ...]:
    exe = cmd if os.path.isabs(cmd) else (shutil.which(cmd) or cmd)
    name = os.path.basename(exe)
    root = os.path.dirname(os.path.dirname(exe))
    cfg = os.path.join(root, "pyvenv.cfg")
    roots: list[str]
    if os.path.isfile(cfg):
        home = next((ln.split("=", 1)[1].strip() for ln in Path(cfg).read_text().splitlines() if ln.split("=", 1)[0].strip() == "home"), "")
        if not home:
            raise RuntimeError("sandbox_unavailable: pyvenv.cfg")
        roots = [os.path.realpath(root), os.path.realpath(os.path.join(home, ".."))]
    elif name.startswith("python") or name == "node":
        roots = [os.path.dirname(os.path.dirname(os.path.realpath(exe)))]
        if name == "node" and roots[0] in _SHARED_PREFIXES:
            # official pkg installs node straight into /usr/local (or /opt/homebrew for bottles linked flat): never read the
            # whole shared prefix (G050-06), only the binary and node's own module tree
            nm = os.path.join(roots[0], "lib", "node_modules")
            roots = [os.path.realpath(exe)] + ([nm] if os.path.isdir(nm) else [])
    else:
        return ()
    if sys.platform != "darwin":  # no otool, no lib-dynload walk (it would crawl /usr); /usr is bound by the Linux backend itself
        return tuple(dict.fromkeys(r for r in roots if not (_under(r, "/usr") and not _under(r, "/usr/local"))))
    bins = [os.path.realpath(exe)]
    if not name == "node":
        bins += glob.glob(os.path.join(roots[-1], "**", "lib-dynload", "*.so"), recursive=True)
    found: list[str] = []
    seen: set[str] = set()
    todo = bins
    for _ in range(3):  # one level of dependencies of dependencies is enough for openssl
        nxt = []
        for b in todo:
            if b in seen:
                continue
            seen.add(b)
            for d in _otool(b):
                if d.startswith(("@", "/usr/lib", "/System")):
                    continue
                d = os.path.realpath(d)
                if any(_under(d, r) for r in roots + found):
                    continue
                found.append(_narrow(d))
                nxt.append(d)
        todo = nxt
    return tuple(dict.fromkeys(roots + found))


# ------------------------------------------------------------------ backend

def check_spec(spec: SandboxSpec, cmd: str) -> dict | None:
    """Spec validation shared by both backends; returns the typed extra rule set for spec.rules."""
    if not LABEL_RE.match(spec.label):
        raise ValueError("sandbox_label_invalid")
    if BAD_CHARS.search(cmd):
        raise ValueError("sandbox_path_invalid")
    if spec.hosts and spec.public_web:
        raise ValueError("sandbox_spec_invalid")
    if spec.local_ports and (not spec.wildcard_ok or spec.public_web or len(spec.local_ports) > 2  # G1T074-05
                             or not all(type(p) is int and 1024 <= p <= 32767 for p in spec.local_ports)):
        raise ValueError("sandbox_spec_invalid")
    if spec.rules and spec.rules not in EXTRA:
        raise ValueError("sandbox_spec_invalid")
    return EXTRA.get(spec.rules)



class MacosBackend:
    name = "macos"

    def __init__(self, paths: SandboxPaths, _proxy_kw: dict | None = None):
        self.paths = paths
        self._proxy_kw = _proxy_kw or {}  # test hooks for EgressProxy (resolver, _allow_private, _port)

    def available(self) -> bool:
        try:
            if sys.platform != "darwin" or not os.access(SANDBOX_EXEC, os.X_OK):
                raise SandboxUnavailable("no sandbox-exec")
            if subprocess.run([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"], timeout=20, env=_PLAIN_ENV).returncode != 0:
                raise SandboxUnavailable("sandbox-exec refused")
            with tempfile.TemporaryDirectory() as d:
                d = os.path.realpath(d)
                s = os.path.join(d, "sentinel")
                Path(s).write_text("x")
                prof = build_profile([], [], [], [])
                if subprocess.run([SANDBOX_EXEC, "-p", prof, "/usr/bin/true"], timeout=20, env=_PLAIN_ENV).returncode != 0:
                    raise SandboxUnavailable("deny-default profile does not run")
                if subprocess.run([SANDBOX_EXEC, "-p", prof, "/bin/cat", s], capture_output=True, timeout=20, env=_PLAIN_ENV).returncode == 0:
                    raise SandboxUnavailable("denial self-probe read a forbidden file")
            runtime_reads(sys.executable)  # otool must work (G050-06a)
            return True
        except Exception as e:  # any failure fails closed
            log.error("sandbox.unavailable reason=%s", e)
            return False

    def _check_paths(self, kind: str, paths) -> list[str]:
        P = self.paths
        out = []
        for p in paths:
            if not isinstance(p, str) or not os.path.isabs(p) or BAD_CHARS.search(p):
                raise ValueError("sandbox_path_invalid")
            rp = os.path.realpath(p)
            if BAD_CHARS.search(rp):
                raise ValueError("sandbox_path_invalid")
            if any(_under(f, rp) for f in P.forbidden()):  # equal or ancestor
                raise ValueError("sandbox_path_forbidden")
            if any(_under(rp, t) or _under(t, rp) for t in P.forbidden_tree()):
                raise ValueError("sandbox_path_forbidden")
            # G062-05(5): the pinned tool trees are never writable (a child could swap a pinned binary or the venv)
            if kind == "write" and any(_under(rp, t) or _under(t, rp) for t in (P.project_root + "/.tools", P.project_root + "/.venv-tools")):
                raise ValueError("sandbox_path_forbidden")
            out.append(rp)
        return out

    def _deny(self, label: str) -> list[tuple[str, str]]:
        P = self.paths
        d = [("literal", P.db_path + s) for s in ("", "-wal", "-shm", "-journal")]
        d += [("subpath", P.data_dir + "/backups"), ("subpath", P.knowledge_dir), ("subpath", P.log_dir),
              ("subpath", P.home + "/.ssh"), ("subpath", P.home + "/Library")]
        mcp = P.data_dir + "/mcp"
        label = label.removeprefix("mcp.")  # host labels are mcp.<name>; the dir is <name>
        if os.path.isdir(mcp):
            d += [("subpath", os.path.join(mcp, n)) for n in sorted(os.listdir(mcp)) if n != label and not BAD_CHARS.search(n)]
        d.append(("regex", "^" + re.escape(P.project_root) + r"/\.env"))
        return d

    async def wrap(self, spec: SandboxSpec, cmd: str, args: list[str], env: dict[str, str]) -> Wrapped:
        extra = check_spec(spec, cmd)
        if extra:  # extra reads pass the same path checks as spec.read
            extra = {**extra, "reads": tuple(self._check_paths("read", extra["reads"]))}
        rd = self._check_paths("read", spec.read)
        wr = self._check_paths("write", spec.write)
        read = [("subpath" if os.path.isdir(p) else "literal", p) for p in rd]
        deny = self._deny(spec.label)
        build_profile(read, wr, list(spec.local_ports), deny, extra=extra)  # validate before opening any listener
        proxy = api = None
        ports: list[int] = list(spec.local_ports)
        env = {k: v for k, v in env.items() if not k.upper().endswith("_PROXY")}
        try:
            if spec.hosts or spec.public_web:
                proxy = EgressProxy(spec.label, spec.hosts, spec.wildcard_ok, public=spec.public_web,
                                    token=spec.proxy_token or None, max_tunnels=spec.tunnels, **self._proxy_kw)
                p = await proxy.start()
                ports.append(p)
                u = f"http://127.0.0.1:{p}"
                env.update(HTTPS_PROXY=u, HTTP_PROXY=u, https_proxy=u, http_proxy=u, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
                if os.path.basename(cmd) == "node":
                    env["NODE_USE_ENV_PROXY"] = "1"
            if spec.api:
                api = ApiForward(spec.api, spec.label)
                p = await api.start()
                ports.append(p)
                env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{p}"
                env["ANTHROPIC_API_KEY"] = "sk-ant-sandbox-placeholder"
            profile = build_profile(read, wr, ports, deny, extra=extra)
        except BaseException:
            for x in (proxy, api):
                if x:
                    await x.close()
            raise
        argv = ["-I", "-S", LAUNCH, str(int(spec.cpu_s)), str(int(spec.fsize_mb)), str(int(spec.nofile)), "--",
                SANDBOX_EXEC, "-p", profile, cmd, *args]
        w = Wrapped(cmd=sys.executable, args=argv, env=env, close=None, meter=api.meter if api else None)  # type: ignore[arg-type]
        closed = False

        async def close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            if w.pgid > 1:  # G050-01b: kill the whole group, then stop listeners
                try:
                    os.killpg(w.pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        os.kill(w.pgid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
            for x in (proxy, api):
                if x:
                    await x.close()

        w.close = close
        return w
