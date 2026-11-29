"""security_site (TASK-062-S4, spec r2 7.3, Gate 1 G062-06/07): public security posture of an allowlisted company domain.
Host-built URLs only (D8 does not apply, tctx.urls is never touched), ports 80/443, path `/`, no active probing. Header values are
graded here and never echoed. No heavy imports at module level (F-R2)."""
import asyncio
import os
import re
import tomllib
from urllib.parse import quote

from core.agents.untrusted import wrap_untrusted
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": 'security_site',
    "description": 'Check the public security posture of an allowlisted company domain (DNS, TLS, headers). Source rule: owner allowlist only. Result is untrusted data.',
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['domain'], 'properties': {'domain': {'type': 'string', 'pattern': '^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$'}, 'max_chars': {'type': 'integer', 'minimum': 1000, 'maximum': 40000}}},
    "class": 'read',
    "timeout_s": 120,
    "setting": 'tools.security_site.enabled',
}

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
DOMAINS_FILE = os.path.join(TOOL_DIR, "domains.toml")
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# shortcut: no full PSL, a small multi-label suffix set; upgrade if an owner entry slips through
PUBLIC_SUFFIX = {"co.th", "in.th", "ac.th", "go.th", "or.th", "mi.th", "net.th", "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au",
                 "org.au", "co.jp", "co.nz", "com.sg", "com.my", "co.id", "com.cn", "com.br", "co.in", "co.kr", "com.hk", "com.tw"}
CONC = 4


def allowlist(path: str = None) -> tuple[list[str], list[str]]:
    """-> (domains, dkim_selectors). Anything wrong (missing file, unknown key, bad entry) refuses every call."""
    try:
        with open(path or DOMAINS_FILE, "rb") as f:
            t = tomllib.load(f)
        doms, sels = t["domains"], t["dkim_selectors"]
        if set(t) != {"domains", "dkim_selectors"} or not isinstance(doms, list) or not isinstance(sels, list) or len(sels) > 10:
            raise ValueError
        for d in doms:  # G062-07: >= 2 labels, not a public suffix
            if not isinstance(d, str) or not DOMAIN_RE.match(d) or d in PUBLIC_SUFFIX:
                raise ValueError
        if not all(isinstance(x, str) and LABEL_RE.match(x) for x in sels):
            raise ValueError
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError):
        raise ToolErr("domain_not_allowed") from None
    return doms, sels


def allowed(dom: str, doms: list[str]) -> bool:
    return bool(DOMAIN_RE.match(dom)) and any(dom == d or dom.endswith("." + d) for d in doms)  # label boundary only


def _plain(s, n=64) -> str:
    return mask_secrets(re.sub(r"[^\x20-\x7e]", "?", str(s)))[:n]


def _hdr(r: dict) -> dict:
    h = {}
    for k, v in r.get("headers") or []:
        h.setdefault(k, []).append(v or "")
    return h


def grade_headers(h: dict) -> list[tuple[str, str, str]]:
    out = []

    def one(name, fn):
        v = h.get(name)
        out.append((name, *(("missing", "") if not v else fn(v[0].lower()))))
    one("strict-transport-security", lambda v: ("present", "") if (m := re.search(r"max-age=(\d+)", v)) and int(m.group(1)) >= 15552000
        else ("weak", "max-age below 6 months or absent"))
    one("content-security-policy", lambda v: ("weak", "unsafe-inline/unsafe-eval or wildcard source")
        if re.search(r"unsafe-(inline|eval)|(^|[\s;])\*($|[\s;])", v) else ("present", ""))
    if "x-frame-options" not in h and "frame-ancestors" in (h.get("content-security-policy") or [""])[0].lower():
        out.append(("x-frame-options", "present", "via CSP frame-ancestors"))
    else:
        one("x-frame-options", lambda v: ("present", "") if v.strip() in ("deny", "sameorigin") else ("weak", "unexpected value"))
    one("x-content-type-options", lambda v: ("present", "") if v.strip() == "nosniff" else ("weak", "not nosniff"))
    one("referrer-policy", lambda v: ("weak", "leaks full URL") if v.strip() in ("unsafe-url", "no-referrer-when-downgrade") else ("present", ""))
    one("permissions-policy", lambda v: ("present", ""))
    ck = h.get("set-cookie")
    if ck:
        bad = [i for i, a in enumerate(ck) if "secure" not in a.split(",") or "httponly" not in a.split(",")]
        out.append(("set-cookie", "weak" if bad else "present", f"{len(bad)} of {len(ck)} cookies lack Secure or HttpOnly" if bad else ""))
    sv = h.get("server")
    if sv:
        out.append(("server", "weak" if re.search(r"\d", sv[0]) else "present", "version disclosed" if re.search(r"\d", sv[0]) else ""))
    return out


def grade_tls(c: dict | None, dom: str) -> list[tuple[str, str, str]]:
    if not c:
        return [("tls", "missing", "no certificate read")]
    import ssl
    import time
    out = []
    try:
        days = int((ssl.cert_time_to_seconds(c["not_after"]) - time.time()) // 86400)
        out.append(("tls-expiry", "weak" if days < 14 else "present", f"{days} days left" if days >= 0 else "expired"))
    except (ValueError, KeyError, TypeError):
        out.append(("tls-expiry", "weak", "unreadable"))
    names = [x.lower() for x in c.get("san") or []] + ([c["subject_cn"].lower()] if c.get("subject_cn") else [])
    ok = any(n == dom or (n.startswith("*.") and dom.partition(".")[2] == n[2:]) for n in names)
    out.append(("tls-name", "present" if ok else "weak", "" if ok else "certificate names do not cover the domain"))
    v = c.get("version") or ""
    out.append(("tls-version", "present" if v in ("TLSv1.3", "TLSv1.2") else "weak", _plain(v, 16)))
    out.append(("tls-issuer", "present", _plain(c.get("issuer_o") or c.get("issuer_cn") or "unknown")))
    return out


def grade_http(r: dict, dom: str) -> tuple[str, str]:
    if not r.get("ok"):
        return "missing", f"port 80 unreachable ({_plain(r.get('error'), 40)}); no redirect to https"
    loc = (_hdr(r).get("location") or [""])[0]
    if r.get("status") in (301, 302, 303, 307, 308) and loc.startswith("https://"):
        try:
            host = net.check_url(loc)[1]
        except ValueError:
            return "weak", "redirect target is not a valid https URL"
        return ("present", "") if host == dom or host.endswith("." + dom) or dom.endswith("." + host) else ("weak", "redirects to another domain")
    return "missing", f"http answers {int(r.get('status') or 0)} without redirecting to https"


def grade_dns(name: str, r: dict, sels: list[str] | None = None) -> tuple[str, str]:
    """`r` is the child's {status, answers}. name: spf | dmarc | dkim | caa."""
    ans = [(a["type"], a["data"]) for a in r.get("answers", [])]
    txt = [d for t, d in ans if t == 16]
    if name == "spf":
        s = next((d for d in txt if d.lower().startswith("v=spf1")), None)
        if s is None:
            return "missing", "no SPF record"
        m = re.search(r"([+\-~?]?)all\b", s.lower())
        return ("present", "") if m and m.group(1) in ("-", "~") else ("weak", "no -all or ~all")
    if name == "dmarc":
        s = next((d for d in txt if d.lower().startswith("v=dmarc1")), None)
        if s is None:
            return "missing", "no DMARC record"
        m = re.search(r"\bp=(\w+)", s.lower())
        return ("present", "") if m and m.group(1) in ("quarantine", "reject") else ("weak", "policy none")
    if name == "caa":
        return ("present", "") if any(t == 257 for t, _ in ans) else ("missing", "no CAA record")
    return ("present", "") if any("v=dkim1" in d.lower() or "p=" in d.lower() for d in txt) else ("missing", "")


async def run(args: dict, env) -> ToolResult:
    dom, cap = args["domain"], args.get("max_chars", 20000)
    n, err = 0, None
    try:
        doms, sels = allowlist()
        if not allowed(dom, doms):
            raise ToolErr("domain_not_allowed")
        rows = await _check(env, dom, sels)
        n = len(rows)
    except ToolErr as e:
        err = e.token
        raise
    finally:
        env.svc._log("tools.security", tool="security_site", check="site", findings_n=n, error=err)
    c = {g: sum(1 for r in rows if r[1] == g) for g in ("present", "weak", "missing")}
    lines = [f"security_site {dom}: present {c['present']}, weak {c['weak']}, missing {c['missing']}"]
    lines += [f"{item} {g}" + (f" {d}" if d else "") for item, g, d in rows] + ["signals, not proof"]
    text = mask_secrets("\n".join(lines))
    return ToolResult(ok=True, content=wrap_untrusted(text[:cap], "security_report"), data={"tainted": True})


async def _check(env, dom: str, sels: list[str]):
    sem, rows = asyncio.Semaphore(CONC), []
    with env.svc.rundir() as rd:
        async def fetch(url, out, **kw):
            async with sem:
                return await net.fetch(url, rd.root, out_name=out, **kw)  # no `urls`: nothing joins tctx.urls (G062-06)

        async def doh(label, name, typ, out):
            r = await fetch(f"https://dns.google/resolve?name={quote(name)}&type={typ}", out, max_bytes=64 << 10, max_redirects=0,
                            accept="application/dns-json", allow_hosts=("dns.google",))
            if not r.get("ok"):
                return label, None
            try:
                async with sem:
                    return label, await env.svc.parse(rd, TOOL_DIR, "dns", "", {"root": rd.dl, "rel": out})
            except ToolErr:
                return label, None

        jobs = [fetch(f"https://{dom}/", "https", max_bytes=64 << 10, max_redirects=3,
                      extra={"headers": True, "cert": True, "chain": True, "any_status": True}),
                fetch(f"http://{dom}/", "http", max_bytes=64 << 10, max_redirects=0, extra={"headers": True, "any_status": True}),
                doh("spf", dom, "TXT", "d_spf"), doh("dmarc", f"_dmarc.{dom}", "TXT", "d_dmarc"), doh("caa", dom, "CAA", "d_caa")]
        jobs += [doh(f"dkim:{s}", f"{s}._domainkey.{dom}", "TXT", f"d_dk{i}") for i, s in enumerate(sels)]
        https, http, *dns = await asyncio.gather(*jobs)
    if https.get("ok"):
        h = _hdr(https)
        rows += [(f"header:{k}", g, d) for k, g, d in grade_headers(h)]
        rows += [(k, g, d) for k, g, d in grade_tls(https.get("cert"), dom)]
        ch = https.get("chain") or []
        if len(ch) > 1:
            rows.append(("https-redirects", "present" if all(x["host"] == dom or x["host"].endswith("." + dom) or dom.endswith("." + x["host"])
                                                           for x in ch) else "weak", f"{len(ch) - 1} hop(s)"))
    else:
        rows.append(("https", "missing", f"unreachable ({_plain(https.get('error'), 40)})"))
    g, d = grade_http(http, dom)
    rows.append(("http-to-https", g, d))
    found = {}
    for label, r in dns:
        if r is None:
            if not label.startswith("dkim"):
                rows.append((f"dns:{label}", "missing", "lookup failed"))
            continue
        if label.startswith("dkim"):
            found[label[5:]] = grade_dns("dkim", r)[0] == "present"
        else:
            rows.append((f"dns:{label}",) + grade_dns(label, r))
    ok = [s for s, v in found.items() if v]
    rows.append(("dns:dkim", "present" if ok else "missing", ("selectors found: " + ",".join(_plain(s, 20) for s in ok)) if ok
                 else f"none of {len(found)} known selectors found"))
    return rows
