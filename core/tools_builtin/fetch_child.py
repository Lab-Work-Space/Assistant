"""Sandboxed fetch child, stdlib only (spec 3.4.3). Run as `python -I -S -B fetch_child.py`; config is one JSON line on stdin.
Every hop is a fresh CONNECT through the public-mode EgressProxy (authoritative); checks here are advisory."""
import http.client
import json
import os
import re
import socket
import ssl
import sys
import zlib
from urllib.parse import urljoin, urlsplit

UA = "Mozilla/5.0 (compatible; EmployeeBot/1.0)"
BAD_SUFFIX = ("localhost", ".local", ".internal", ".arpa", ".home", ".lan")
PORTS = {"https": 443, "http": 80}


OUT_RE = re.compile(r"^[a-z0-9_][a-z0-9_.]{0,31}$")  # G062-06


class Fail(Exception):
    pass


def _cert(sock):
    """Subject CN, issuer O/CN, validity, <= 20 SAN DNS names, TLS version and cipher (G062-06)."""
    c = sock.getpeercert() or {}
    rdn = lambda k, n: next((v for r in c.get(k, ()) for a, v in r if a == n), None)  # noqa: E731
    return {"subject_cn": rdn("subject", "commonName"), "issuer_o": rdn("issuer", "organizationName"),
            "issuer_cn": rdn("issuer", "commonName"), "not_before": c.get("notBefore"), "not_after": c.get("notAfter"),
            "san": [v for k, v in c.get("subjectAltName", ()) if k == "DNS"][:20], "version": sock.version(), "cipher": (sock.cipher() or [None])[0]}


def _headers(resp):
    """[name, value] pairs; Set-Cookie keeps attribute names only (never a cookie name or value)."""
    out = []
    for k, v in resp.getheaders():
        k = k.lower()
        if k == "set-cookie":
            v = ",".join(sorted({a.split("=", 1)[0].strip().lower() for a in v.split(";")[1:] if a.strip()}))
        out.append([k[:64], v[:512]])
    return out[:64]


def hop_check(u, allow):
    s = urlsplit(u)
    try:
        host, port = (s.hostname or "").encode("idna").decode().lower().rstrip("."), s.port
    except (UnicodeError, ValueError):
        raise Fail("bad_url")
    if s.scheme not in PORTS or s.username or s.password or not host:
        raise Fail("bad_url")
    if "." not in host or host[-1].isdigit() or any(host.endswith(x) for x in BAD_SUFFIX) or ":" in host:
        raise Fail("host_refused")
    if port not in (None, PORTS[s.scheme]):
        raise Fail("bad_port")
    if allow and host not in allow:
        raise Fail("host_refused")
    return s.scheme, host


def body_stream(resp, limit):
    enc = (resp.getheader("Content-Encoding") or "identity").lower()
    if enc not in ("gzip", "identity"):
        raise Fail("unsupported_encoding")
    cl = resp.getheader("Content-Length")
    if cl and cl.isdigit() and int(cl) > limit and enc == "identity":
        raise Fail("too_large")
    d = zlib.decompressobj(16 + zlib.MAX_WBITS) if enc == "gzip" else None
    total = 0
    while chunk := resp.read(65536):
        if d is None:
            total += len(chunk)
            if total > limit:
                raise Fail("too_large")
            yield chunk
            continue
        while chunk:
            try:
                out = d.decompress(chunk, limit - total + 1)
            except zlib.error:
                raise Fail("fetch_failed")
            total += len(out)
            if total > limit:
                raise Fail("too_large")
            if out:
                yield out
            chunk = d.unconsumed_tail
    if d is not None:
        try:
            out = d.flush()
        except zlib.error:
            raise Fail("fetch_failed")
        total += len(out)
        if total > limit:
            raise Fail("too_large")
        if out:
            yield out


def run(cfg):
    if not OUT_RE.match(os.path.basename(cfg["out"])):
        raise Fail("fetch_failed")
    pp = urlsplit(os.environ.get("HTTPS_PROXY", "")).port
    if not pp:
        raise Fail("fetch_failed")
    ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE"))
    hdr = {"User-Agent": UA, "Accept": cfg["accept"], "Accept-Encoding": "gzip", "Accept-Language": "th,en;q=0.8", "Connection": "close"}
    tun = {"Proxy-Authorization": "Bearer " + cfg["token"]}
    want = set(cfg.get("extra") or ())
    any_status, chain, cert = "any_status" in want, [], None
    url, hops = cfg["url"], 0
    while True:
        scheme, host = hop_check(url, cfg.get("allow_hosts"))
        if "https_only" in want and scheme != "https":
            raise Fail("bad_redirect")  # before the connection: no hop leaves over http
        conn = (http.client.HTTPSConnection("127.0.0.1", pp, timeout=10, context=ctx) if scheme == "https"
                else http.client.HTTPConnection("127.0.0.1", pp, timeout=10))
        conn.set_tunnel(host, PORTS[scheme], headers=tun)
        try:
            if "cert" in want and scheme == "https":
                conn.connect()  # explicit: getresponse() may close the socket before we can read the certificate
                cert = _cert(conn.sock)
            s = urlsplit(url)
            conn.request("GET", (s.path or "/") + ("?" + s.query if s.query else ""), headers=hdr)
            resp = conn.getresponse()
            chain.append({"status": resp.status, "scheme": scheme, "host": host})
            extra = {}
            if "chain" in want:
                extra["chain"] = chain
            if "cert" in want:
                extra["cert"] = cert
            if "headers" in want:
                extra["headers"] = _headers(resp)
            if any_status and (not 200 <= resp.status < 300) and (resp.status not in (301, 302, 303, 307, 308) or cfg["max_redirects"] == 0):
                fd = os.open(cfg["out"], os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                os.close(fd)  # an empty body keeps the "always writes out" contract
                return {"ok": True, "status": resp.status, "final_url": url, "content_type": resp.headers.get_content_type(),
                        "charset": resp.headers.get_content_charset(), "bytes": 0, "redirects": hops, **extra}
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc or len(loc) > 2048:
                    raise Fail("bad_redirect")
                hops += 1
                if hops > cfg["max_redirects"]:
                    raise Fail("too_many_redirects")
                url = urljoin(url, loc)
                continue
            if not 200 <= resp.status < 300:
                if (resp.getheader("cf-mitigated") or "").strip().lower() == "challenge":
                    raise Fail("blocked_by_bot_check")  # Cloudflare bot check: never solved or bypassed
                raise Fail("http_error:%03d" % resp.status)
            fd = os.open(cfg["out"], os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            n = 0
            with os.fdopen(fd, "wb") as f:
                for b in body_stream(resp, cfg["max_bytes"]):
                    f.write(b)
                    n += len(b)
            return {"ok": True, "status": resp.status, "final_url": url, "content_type": resp.headers.get_content_type(),
                    "charset": resp.headers.get_content_charset(), "bytes": n, "redirects": hops, **extra}
        finally:
            conn.close()


def main():
    try:
        r = run(json.loads(sys.stdin.readline()))
    except Fail as e:
        r = {"ok": False, "error": str(e)}
    except (TimeoutError, socket.timeout):
        r = {"ok": False, "error": "fetch_timeout"}
    except ssl.SSLError:
        r = {"ok": False, "error": "tls_error"}
    except OSError as e:
        t = str(e)
        r = {"ok": False, "error": "fetch_blocked" if "403" in t else "fetch_failed"}
    except Exception:
        r = {"ok": False, "error": "fetch_failed"}
    sys.stdout.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
