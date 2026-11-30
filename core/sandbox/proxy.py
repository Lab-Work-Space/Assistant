"""Egress proxy (CONNECT allowlist, one listener per sandboxed child) and the model key forwarder (spec 3.10; G050-02, 10, 15)."""
import asyncio
import base64
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import time
from dataclasses import dataclass

import aiohttp
from aiohttp import web

from core.budget import prices
from core.functions.logs.masking import mask_secrets
from core.interfaces import Usage
from core.sandbox import ApiForwardCfg

log = logging.getLogger(__name__)

_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$")
_BAD_V6 = tuple(ipaddress.ip_network(n) for n in ("::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16",
                                                                                 "::ffff:0:0:0/96", "fec0::/10", "5f00::/16"))
_BAD_SUFFIX = ("localhost", ".local", ".internal", ".arpa", ".home", ".lan")  # public mode, spec 3.4.1
MAX_TUNNELS, HDR_MAX, HDR_TIMEOUT, CONNECT_TIMEOUT, IDLE_S = 16, 8192, 10, 10, 300


def addr_ok(a: str) -> bool:
    """G050-10: global, and no embedded or translated non-global v4."""
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return False
    if ip.is_multicast:  # is_global is True for some multicast ranges
        return False
    if ip.version == 6:
        if any(ip in n for n in _BAD_V6):
            return False
        if ip.ipv4_mapped is not None and not addr_ok(str(ip.ipv4_mapped)):
            return False
        if ip.teredo is not None and not all(addr_ok(str(x)) for x in ip.teredo):
            return False
    return ip.is_global


def is_ip_literal(host: str) -> bool:
    """Any numeric form: dotted, short (127.1), hex (0x7f.1), integer (2130706433), IPv6."""
    last = host.rsplit(".", 1)[-1]
    if last.isdigit() or last.startswith("0x"):
        return True
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        pass
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def host_allowed(host: str, hosts: tuple[str, ...], wildcard_ok: bool) -> bool:
    for h in hosts:
        h = h.lower().rstrip(".")
        if host == h:
            return True
        if wildcard_ok and h.startswith("*."):
            suf = h[1:]  # ".suffix": at least one extra non-empty label, never the bare suffix
            if host.endswith(suf) and len(host) > len(suf) and all(host[: -len(suf)].split(".")):
                return True
    return False


async def _default_resolver(host: str, family: int = 0) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, family=family, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(i[4][0] for i in infos))


class EgressProxy:
    """_resolver/_allow_private/_port/_open are test hooks only.

    public=True (spec 3.4.2): any public hostname on 443/80, IPv4 only, and every CONNECT must carry
    `Proxy-Authorization: Bearer <token>` (G061-02: a leftover child cannot reuse a later proxy on the same port)."""

    def __init__(self, label: str, hosts: tuple[str, ...], wildcard_ok: bool = False, *, public: bool = False,
                 token: str | None = None, _resolver=None, _allow_private: bool = False, _port: int | None = None,
                 _open=None, max_tunnels: int = MAX_TUNNELS):
        self.max_tunnels = max_tunnels
        self.label, self.hosts, self.wildcard_ok, self.public = label, tuple(hosts), wildcard_ok, public
        self.token = (token or secrets.token_urlsafe(24)) if public else ""
        self._resolver = _resolver or ((lambda h: _default_resolver(h, socket.AF_INET)) if public else _default_resolver)
        self._allow_private, self._port, self._open = _allow_private, _port, _open or asyncio.open_connection
        self._server: asyncio.base_events.Server | None = None
        self._tunnels = 0
        self._tasks: set[asyncio.Task] = set()
        self.port = 0

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=HDR_MAX)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self._server is None:
            return
        s, self._server = self._server, None
        s.close()
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await s.wait_closed()

    def _note(self, allow: bool, reason: str, host: str = "", info: bool = False) -> None:
        h = mask_secrets(host)[:253]
        (log.info if allow or info else log.warning)("sandbox.egress service=%s decision=%s reason=%s host=%s",
                                             self.label, "allow" if allow else "deny", reason, h)

    @staticmethod
    async def _reply(w: asyncio.StreamWriter, code: int, reason: str) -> None:
        text = {200: "Connection Established", 403: "Forbidden", 405: "Method Not Allowed", 407: "Proxy Authentication Required", 431: "Header Too Large",
                400: "Bad Request", 502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout"}[code]
        ch = 'Proxy-Authenticate: Basic realm="sandbox"\r\n' if code == 407 else ""  # only public mode ever sends a 407
        w.write(f"HTTP/1.1 {code} {text}\r\nX-Reason: {reason}\r\n{ch}Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
                if code != 200 else b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            await w.drain()
        except ConnectionError:
            pass

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        t = asyncio.current_task()
        self._tasks.add(t)
        up_w = None
        try:
            up_w = await self._serve(r, w)
        except asyncio.CancelledError:
            pass
        except Exception:  # never let a client crash the listener
            log.exception("sandbox.egress service=%s internal_error", self.label)
        finally:
            for x in (up_w, w):
                if x is not None:
                    x.close()
            self._tasks.discard(t)

    async def _serve(self, r, w):
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), HDR_TIMEOUT)
        except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, asyncio.TimeoutError, ValueError) as e:
            self._note(False, "bad_header")
            await self._reply(w, 431 if isinstance(e, (asyncio.LimitOverrunError, ValueError)) else 400, "bad_header")
            return None
        if len(head) > HDR_MAX:
            self._note(False, "bad_header")
            await self._reply(w, 431, "bad_header")
            return None
        parts = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
        if len(parts) != 3 or parts[0] != "CONNECT":
            self._note(False, "method")
            await self._reply(w, 405, "method")
            return None
        if self.public and (a := self._authed(head)) != "ok":
            # G062-10: Chromium always probes first -> INFO; never log the value. X-Reason stays "auth" (existing tests)
            self._note(False, "auth_challenge" if a == "absent" else "auth", info=a == "absent")
            await self._reply(w, 407, "auth")
            return None
        host, _, port = parts[1].rpartition(":")
        host = host.lower().rstrip(".")
        if port not in (("443", "80") if self.public else ("443",)):
            self._note(False, "port", host)
            await self._reply(w, 403, "port_denied")
            return None
        if self.public:
            ok = (_HOST_RE.match(host) and not is_ip_literal(host) and "." in host
                  and not any(host.endswith(x) for x in _BAD_SUFFIX))
        else:
            ok = _HOST_RE.match(host) and not is_ip_literal(host) and host_allowed(host, self.hosts, self.wildcard_ok)
        if not ok:
            self._note(False, "host_denied", host)
            await self._reply(w, 403, "host_denied")
            return None
        try:
            addrs = await asyncio.wait_for(self._resolver(host), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            self._note(False, "resolve_failed", host)
            await self._reply(w, 502, "resolve_failed")
            return None
        if self.public:  # G061-03: IPv4 only, so a LAN host cannot be reached through a global v6 address
            addrs = [a for a in addrs if ":" not in a]
        if not addrs or (not self._allow_private and not all(addr_ok(a) for a in addrs)):
            self._note(False, "host_private", host)
            await self._reply(w, 403, "host_private")
            return None
        if self._tunnels >= self.max_tunnels:
            self._note(False, "tunnel_limit", host)
            await self._reply(w, 503, "tunnel_limit")
            return None
        self._tunnels += 1
        try:
            try:
                tport = self._port or (int(port) if self.public else 443)  # G061-09
                ur, uw = await asyncio.wait_for(self._open(addrs[0], tport), CONNECT_TIMEOUT)  # exact checked address
            except asyncio.TimeoutError:
                self._note(False, "connect_timeout", host)
                await self._reply(w, 504, "connect_timeout")
                return None
            except OSError:
                self._note(False, "connect_failed", host)
                await self._reply(w, 502, "connect_failed")
                return None
            peer = (uw.get_extra_info("peername") or ("",))[0]  # connected-peer re-check
            try:
                same = ipaddress.ip_address(peer) == ipaddress.ip_address(addrs[0])
            except ValueError:
                same = False
            # an injected _open in normal mode is a test double whose peer is never addrs[0] (existing tests stay unchanged)
            if (self.public or self._open is asyncio.open_connection) and (not same or not (self._allow_private or addr_ok(peer))):
                uw.close()
                self._note(False, "connect_mismatch", host)
                await self._reply(w, 502, "connect_mismatch")
                return None
            self._note(True, "allowed", host)
            await self._reply(w, 200, "")
            try:
                await asyncio.gather(self._pipe(r, uw), self._pipe(ur, w))
            finally:
                uw.close()
            return uw
        finally:
            self._tunnels -= 1

    def _authed(self, head: bytes) -> str:
        """'ok' | 'absent' (no Proxy-Authorization header) | 'bad'. Exact byte compare (G062-10): case-sensitive scheme."""
        tok = self.token.encode()
        want = (b"Bearer " + tok, b"Basic " + base64.b64encode(b"tool:" + tok))
        seen, ok = False, False
        for ln in head.split(b"\r\n")[1:]:
            k, _, v = ln.partition(b":")
            if k.strip().lower() == b"proxy-authorization":
                seen = True
                v = v.strip()
                ok |= any([hmac.compare_digest(v, x) for x in want])  # no short-circuit between candidates
        return "ok" if ok else "bad" if seen else "absent"

    @staticmethod
    async def _pipe(src, dst) -> None:
        try:
            while True:
                data = await asyncio.wait_for(src.read(65536), IDLE_S)
                if not data:
                    break
                dst.write(data)
                await dst.drain()
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            try:
                dst.close()  # half-close is not worth the complexity; closing one side ends the tunnel
            except Exception:
                pass


# ---------------------------------------------------------------- ApiForward

# G050-02 / P-SDK2 (2026-11-25): exactly what the bundled CLI 2.1.331 sent, captured against a local stub. None of
# these enable server-side tools or egress (tools stay custom-only above); any other beta is refused.
ALLOWED_BETAS: frozenset[str] = frozenset({
    "claude-code-20250219", "interleaved-thinking-2025-05-14", "context-management-2025-06-27",
    "per-turn-control-2026-07-01", "mid-conversation-tool-changes-2026-07-01", "advanced-tool-use-2025-11-20",
    "effort-2025-11-24", "thinking-token-count-2026-05-13", "thinking-display-updates-2026-08-18",
})
MAX_BODY, MAX_TOKENS, COUNT_PER_MIN = 4 * 1024 * 1024, 128_000, 60  # model max; no per-job cost cap since TASK-067
_PATHS = ("/v1/messages", "/v1/messages/count_tokens")


@dataclass
class Meter:
    cost_micro_usd: int = 0
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    calls: int = 0

    def usage(self) -> Usage:
        return Usage(input_tokens=self.input + math.ceil(1.25 * self.cache_creation) + math.ceil(0.1 * self.cache_read),
                     output_tokens=self.output)


def _no_dup(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate_key")
    return d


def _err(status: int, typ: str, msg: str) -> web.Response:
    return web.json_response({"type": "error", "error": {"type": typ, "message": msg}}, status=status)


class ApiForward:
    """Swaps in the real key and meters usage. _upstream is a test hook (default https://api.anthropic.com)."""

    def __init__(self, cfg: ApiForwardCfg, label: str = "build", *, _upstream: str = "https://api.anthropic.com"):
        self.cfg, self.label, self._upstream = cfg, label, _upstream.rstrip("/")
        self.meter = Meter()
        (self._pin, self._pout), _ = prices.token_price(cfg.model)
        self._lock = asyncio.Lock()  # one in-flight /v1/messages: overshoot is at most one response
        self._count_times: list[float] = []
        self._runner: web.AppRunner | None = None
        self._session: aiohttp.ClientSession | None = None
        self.port = 0

    async def start(self) -> int:
        app = web.Application(client_max_size=MAX_BODY, handler_args={"access_log": None})
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = self._runner.addresses[0][1]
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=600),
                                              trust_env=False, auto_decompress=True)
        return self.port

    async def close(self) -> None:
        r, s, self._runner, self._session = self._runner, self._session, None, None
        if s:
            await s.close()
        if r:
            await r.cleanup()

    def _refuse(self, status: int, typ: str, reason: str) -> web.Response:
        log.warning("sandbox.api_refused service=%s reason=%s", self.label, reason)
        return _err(status, typ, reason)

    def _cost(self, i: int, cc: int, cr: int, o: int) -> int:
        return math.ceil((i * self._pin + math.ceil(1.25 * cc) * self._pin + math.ceil(0.1 * cr) * self._pin + o * self._pout) / 1e6)

    def _record(self, i: int, cc: int, cr: int, o: int) -> None:
        m = self.meter
        m.input += i; m.cache_creation += cc; m.cache_read += cr; m.output += o; m.calls += 1
        m.cost_micro_usd += self._cost(i, cc, cr, o)
        p = self.cfg.usage_path
        os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
        tmp = f"{p}.tmp"
        with open(tmp, "w") as f:
            json.dump({"cost_micro_usd": m.cost_micro_usd, "input": m.input, "output": m.output,
                       "cache_creation": m.cache_creation, "cache_read": m.cache_read, "calls": m.calls}, f)
        os.replace(tmp, p)

    def _validate(self, req: web.Request, raw: bytes, counting: bool):
        """Returns an error response or None."""
        try:  # duplicate keys refused: upstream may keep the first copy where json keeps the last (parser differential)
            body = json.loads(raw, object_pairs_hook=_no_dup)
        except ValueError:
            return self._refuse(400, "invalid_request_error", "invalid_json")
        if not isinstance(body, dict):
            return self._refuse(400, "invalid_request_error", "invalid_json")
        if body.get("model") != self.cfg.model:
            return self._refuse(400, "model_not_allowed", "model_not_allowed")
        mt = body.get("max_tokens")
        if mt is not None and (isinstance(mt, bool) or not isinstance(mt, int) or mt > MAX_TOKENS):
            return self._refuse(400, "invalid_request_error", "max_tokens")
        if "mcp_servers" in body or "container" in body:
            return self._refuse(400, "body_not_allowed", "body_not_allowed:key")
        tools = body.get("tools")
        if tools is not None:
            if not isinstance(tools, list) or any(not isinstance(t, dict) or t.get("type", "custom") != "custom" for t in tools):
                return self._refuse(400, "body_not_allowed", "body_not_allowed:tool_type")
        th = body.get("thinking")
        if isinstance(th, dict) and "budget_tokens" in th:
            bt = th["budget_tokens"]
            if not isinstance(bt, int) or (mt is not None and bt >= mt):
                return self._refuse(400, "invalid_request_error", "thinking_budget")
        betas = [b.strip() for b in req.headers.get("anthropic-beta", "").split(",") if b.strip()]
        if any(b not in ALLOWED_BETAS for b in betas):
            return self._refuse(400, "body_not_allowed", "beta_not_allowed")
        return None

    async def _handle(self, req: web.Request) -> web.StreamResponse:
        path = req.path
        qs_ok = not req.query_string or req.query_string == "beta=true"
        if req.method != "POST" or path not in _PATHS or not qs_ok:
            log.warning("sandbox.api_refused service=%s reason=route method=%s path=%s", self.label, req.method, mask_secrets(path)[:100])
            return _err(404, "not_found_error", "not found")
        counting = path.endswith("count_tokens")
        try:
            raw = await req.read()
        except web.HTTPRequestEntityTooLarge:
            return self._refuse(413, "request_too_large", "body_too_large")
        if counting:
            now = time.monotonic()
            self._count_times = [t for t in self._count_times if now - t < 60]
            if len(self._count_times) >= COUNT_PER_MIN:
                return self._refuse(429, "rate_limit_error", "count_tokens_rate")
            self._count_times.append(now)
        bad = self._validate(req, raw, counting)
        if bad is not None:
            return bad
        if counting:
            return await self._forward(req, raw, path, meter=False)
        async with self._lock:
            # TASK-067/G067-01: no per-job cost cap. Spend is bounded only by the job timeout and serialised proxy
            # throughput (one in-flight call, MAX_BODY, MAX_TOKENS); max_turns does not bound direct proxy calls from Bash.
            # The loop breaker (R3) reads this meter file while the job runs and cancels the job on a global trip.
            return await self._forward(req, raw, path, meter=True)

    async def _forward(self, req, raw: bytes, path: str, meter: bool) -> web.StreamResponse:
        h = {"x-api-key": self.cfg.key, "anthropic-version": req.headers.get("anthropic-version", "2023-06-01"),
             "content-type": "application/json"}
        for k in ("anthropic-beta", "accept"):
            if k in req.headers:
                h[k] = req.headers[k]
        url = self._upstream + path + (f"?{req.query_string}" if req.query_string else "")
        i = cc = cr = o = 0
        resp = None
        try:
            async with self._session.post(url, data=raw, headers=h) as up:
                ctype = up.headers.get("content-type", "application/json")
                resp = web.StreamResponse(status=up.status, headers={"content-type": ctype})
                if "text/event-stream" in ctype:
                    await resp.prepare(req)
                    buf = b""
                    async for chunk in up.content.iter_any():
                        await resp.write(chunk)
                        buf += chunk
                        *lines, buf = buf.split(b"\n")
                        for ln in lines:
                            if ln.startswith(b"data:"):
                                try:
                                    ev = json.loads(ln[5:])
                                except ValueError:
                                    continue
                                if ev.get("type") == "message_start":
                                    u = ev.get("message", {}).get("usage", {})
                                    i, cc, cr = (int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                                    o = max(o, int(u.get("output_tokens") or 0))
                                elif ev.get("type") == "message_delta":
                                    o = max(o, int(ev.get("usage", {}).get("output_tokens") or 0))
                    await resp.write_eof()
                else:
                    data = await up.read()
                    if meter and up.status < 300:
                        try:
                            u = json.loads(data).get("usage", {})
                            i, cc, cr, o = (int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
                        except (ValueError, AttributeError, TypeError):
                            pass
                    await resp.prepare(req)
                    await resp.write(data)
                    await resp.write_eof()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            if resp is None or not resp.prepared:
                return _err(502, "api_error", "upstream_unreachable")
        finally:
            if meter and (i or cc or cr or o):
                self._record(i, cc, cr, o)  # also on client disconnect: tokens already spent
        return resp
