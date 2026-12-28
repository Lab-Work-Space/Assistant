"""URL guard and the host side of the sandboxed fetch (spec 3.4.1, 3.4.3). The proxy stays authoritative."""
import asyncio
import json
import logging
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from core.artifacts.toolhost import CA_BUNDLE as SSL_CERT, base_python
from core.discord.attachments import DISCORD_CDN, PREVIEW_HOSTS  # noqa: F401  (spec 1 names them here; one definition)
from core.functions.logs.masking import mask_secrets
from core.sandbox import SandboxSpec, get_backend, runtime_reads
from core.sandbox.proxy import is_ip_literal

log = logging.getLogger(__name__)
BAD_SUFFIX = ("localhost", ".local", ".internal", ".arpa", ".home", ".lan")
_URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
_PORTS = {"https": 443, "http": 80}
FETCH_ERRORS = frozenset({"fetch_blocked", "fetch_failed", "fetch_timeout", "tls_error", "too_large", "too_many_redirects",
                          "bad_redirect", "unsupported_encoding", "bad_url", "ip_literal_refused", "host_refused", "bad_port",
                          "blocked_by_bot_check"})
OUT_RE = re.compile(r"^[a-z0-9_][a-z0-9_.]{0,31}$")
EXTRA_OK = frozenset({"chain", "headers", "cert", "any_status", "https_only"})
# G062-06(2): stdout cap; covers 64 header pairs of \xff-escaped JSON plus chain and cert. Bigger output fails closed (fetch_failed)
OUT_CAP = 512 << 10
FETCH_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch_child.py")


def check_url(u: str) -> tuple[str, str, int, str]:
    """-> (normalized, host, port, scheme). Raises ValueError(<error token>)."""
    if not isinstance(u, str) or len(u) > 2048:
        raise ValueError("bad_url")
    try:
        s = urlsplit(u)
        port = s.port
        scheme = s.scheme.lower()
        host = s.hostname
    except ValueError:
        raise ValueError("bad_url") from None
    if scheme not in _PORTS or s.username is not None or s.password is not None or not host:
        raise ValueError("bad_url")
    try:
        host = host.encode("idna").decode().lower().rstrip(".")
    except UnicodeError:
        raise ValueError("bad_url") from None
    if not host or is_ip_literal(host):
        raise ValueError("ip_literal_refused" if host else "bad_url")
    if "." not in host or any(host.endswith(x) for x in BAD_SUFFIX):
        raise ValueError("host_refused")
    if port is not None and port != _PORTS[scheme]:
        raise ValueError("bad_port")
    path = s.path or "/"
    return f"{scheme}://{host}{path}{'?' + s.query if s.query else ''}", host, _PORTS[scheme], scheme


def urls_in(*texts: str) -> set[str]:
    out = set()
    for t in texts:
        for m in _URL_RE.findall(t or ""):
            try:
                out.add(check_url(m.rstrip(".,;:!?)]}'\""))[0])
            except ValueError:
                pass
    return out


def _s(v, n):
    if v is not None and not isinstance(v, str):
        raise ValueError
    return None if v is None else mask_secrets(v)[:n]


def _clean(r: dict) -> dict:
    """Type/length-check and mask the optional child fields (G062-06). Raises ValueError on a bad shape."""
    if "chain" in r:
        r["chain"] = [{"status": int(h["status"]), "scheme": _s(h["scheme"], 5), "host": _s(h["host"], 253)} for h in r["chain"][:16]]
    if "headers" in r:
        r["headers"] = [[_s(k, 64), _s(v, 512)] for k, v in r["headers"][:64]]
    if r.get("cert") is not None and "cert" in r:
        c = r["cert"]
        r["cert"] = {k: _s(c[k], 64) for k in ("subject_cn", "issuer_o", "issuer_cn", "not_before", "not_after", "version", "cipher")}
        r["cert"]["subject_cn"] = _s(c["subject_cn"], 253)
        r["cert"]["san"] = [_s(x, 253) for x in c["san"][:20]]
    return r


async def fetch(url: str, root: str, *, max_bytes: int, max_redirects: int, accept: str = "*/*",
                allow_hosts: tuple[str, ...] | None = None, urls: set | None = None, out_name: str = "body",
                extra: dict | None = None, timeout_s: float = 25, cpu_s: int = 15) -> dict:
    """Run fetch_child. `root` (R) holds dl/, home/, tmp/ already created 0700; the body lands in R/dl/<out_name>.
    `extra` (G062-06) is whitelisted to {chain, headers, cert, any_status, https_only} (truthy = on); chain hosts never join `urls`.
    Returns {"ok": True, ...child fields} or {"ok": False, "error": token}."""
    from core.jobs.kinds.artifact_build import _sh  # late: artifact_build imports the sandbox stack
    t0 = time.monotonic()
    try:
        norm, host0, _, _ = check_url(url)
        if not isinstance(out_name, str) or not OUT_RE.match(out_name) or not set(extra or ()) <= EXTRA_OK:
            raise ValueError("fetch_failed")
        be = get_backend()
        if be is None:
            return {"ok": False, "error": "sandbox_unavailable"}
        token = secrets.token_urlsafe(24)  # G061-02: stdin only, never env or argv
        spec = SandboxSpec(label="tool.fetch", read=runtime_reads(base_python()) + (FETCH_SCRIPT, SSL_CERT),
                           write=tuple(os.path.join(root, d) for d in ("dl", "home", "tmp")), public_web=True,
                           proxy_token=token, cpu_s=cpu_s, fsize_mb=max_bytes // (1 << 20) + 1, nofile=64)
        env = {"PATH": "/usr/bin:/bin", "HOME": os.path.join(root, "home"), "TMPDIR": os.path.join(root, "tmp"),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "SSL_CERT_FILE": SSL_CERT}
        cfg = {"url": norm, "max_bytes": max_bytes, "max_redirects": max_redirects, "allow_hosts": list(allow_hosts) if allow_hosts else None,
               "accept": accept, "out": os.path.join(root, "dl", out_name), "token": token,
               "extra": sorted(k for k, v in (extra or {}).items() if v)}
        st = await _sh(be, spec, base_python(), ["-I", "-S", "-B", FETCH_SCRIPT], env, cwd=root, timeout=timeout_s,
                       stdin=(json.dumps(cfg) + "\n").encode(), cap=OUT_CAP)
        if st.timed_out:
            r = {"ok": False, "error": "fetch_timeout"}
        else:
            try:
                r = json.loads(st.out.decode().strip().splitlines()[-1])
                if not isinstance(r, dict) or not isinstance(r.get("ok"), bool):
                    raise ValueError
                if not r["ok"] and r.get("error") not in FETCH_ERRORS and not str(r.get("error")).startswith("http_error:"):
                    r = {"ok": False, "error": "fetch_failed"}
                if r["ok"]:
                    r = _clean(r)
            except (ValueError, IndexError, UnicodeDecodeError, KeyError, TypeError):
                r = {"ok": False, "error": "fetch_failed"}
    except ValueError as e:
        r, host0 = {"ok": False, "error": str(e) if str(e) in FETCH_ERRORS else "fetch_failed"}, ""
    if r["ok"] and urls is not None:
        try:
            urls.add(check_url(r.get("final_url", ""))[0])
        except ValueError:
            pass
    log.info("tools.fetch host=%s status=%s bytes=%s ms=%d redirects=%s error=%s", mask_secrets(host0)[:253], r.get("status"),
             r.get("bytes"), (time.monotonic() - t0) * 1000, r.get("redirects"), r.get("error"))
    return r
