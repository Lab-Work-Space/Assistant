"""Round 2-3 shared framework (TASK-062-F): loader slots, fetch extensions, pins, run.child passthrough."""
import asyncio
import hashlib
import sys
from types import SimpleNamespace

import pytest

import test_net  # sibling test module: origin fixture and the in-process child runner
from core.settings.service import _TOOL_SEEDS
from core.tools_builtin import fetch_child, loader, net, pins, run
from core.tools_builtin.service import BuiltinTools, ToolErr

origin = test_net.origin
go = test_net.go
SIX = ("browser_chrome", "compression", "discord_music", "analysis_security", "security_code", "security_site")


def _spec(**kw):
    return {"name": "x", "description": "d", "parameters": {}, "class": "read", "timeout_s": 5, "setting": "tools.link.enabled", **kw}


@pytest.mark.parametrize("slots,bad", [(1, None), (4, None), (0, "bad_slots"), (5, "bad_slots"), (True, "bad_slots"), ("1", "bad_slots")])
def test_loader_slots(slots, bad):
    assert loader._check("x", _spec(slots=slots), SimpleNamespace(run=lambda: 0)) == bad


def test_six_new_tools_load_with_slots_and_seeds_off():
    tools, failed = loader.load()
    assert failed == {} and all(n in tools for n in SIX)
    assert [tools[n][0].get("slots") for n in SIX] == [1, None, 2, None, 1, None]
    assert all(_TOOL_SEEDS[tools[n][0]["setting"]] == "off" for n in SIX)
    assert not any(m in sys.modules for m in ("playwright", "yt_dlp", "bandit"))


async def test_slots_semaphore_busy(monkeypatch):
    monkeypatch.setattr("core.tools_builtin.service.SLOT_WAIT_S", 0.1)
    b = BuiltinTools.__new__(BuiltinTools)
    ev = asyncio.Event()

    async def slow(args, env):
        await ev.wait()
        return SimpleNamespace(ok=True)
    sp = _spec(slots=1)
    b.tools = {"x": (sp, SimpleNamespace(run=slow))}
    b._sem = {"read": asyncio.Semaphore(4)}
    b._slots = {"x": asyncio.Semaphore(1)}
    b.access = {}
    b.allowed = lambda p, n: True
    b.audit = None
    b.ctx = SimpleNamespace(settings=SimpleNamespace(tool_enabled=lambda k: asyncio.sleep(0, True)), log=None)
    import core.tools_builtin.service as S
    monkeypatch.setattr(S, "get_backend", lambda: object())
    h = b._handler("x")
    t = SimpleNamespace(agent=None, tainted=False)
    first = asyncio.create_task(h(t, {}))
    await asyncio.sleep(0.05)
    r = await h(t, {})
    assert r.error == "busy"
    ev.set()
    assert (await first).ok and b._sem["read"]._value == 4 and b._slots["x"]._value == 1


# ---- fetch child extensions
def test_chain_headers_any_status(origin, tmp_path):
    r = go(origin, "/redir-ok", tmp_path, extra=["chain", "headers"])
    assert [h["status"] for h in r["chain"]] == [301, 200] and all(set(h) == {"status", "scheme", "host"} for h in r["chain"])
    assert ["content-type", "text/plain; charset=utf-8"] in r["headers"]
    (tmp_path / "o").mkdir()
    r = go(origin, "/redir-ok", tmp_path / "o", extra=["any_status", "chain"], max_redirects=0)
    assert r["ok"] and r["status"] == 301 and r["bytes"] == 0 and (tmp_path / "o" / "body").read_bytes() == b""
    (tmp_path / "p").mkdir()
    r = go(origin, "/404", tmp_path / "p", extra=["any_status"])
    assert r["ok"] and r["status"] == 404


def test_without_any_status_404_still_errors(origin, tmp_path):
    assert go(origin, "/404", tmp_path)["error"] == "http_error:404"


def test_set_cookie_attribute_names_only():
    class R:
        def getheaders(self):
            return [("Set-Cookie", "sid=SECRET123; Path=/; Secure; HttpOnly; SameSite=Lax"), ("X-A", "v" * 600)]
    h = fetch_child._headers(R())
    assert h[0] == ["set-cookie", "httponly,path,samesite,secure"] and "SECRET" not in str(h) and len(h[1][1]) == 512


def test_cert_fields():
    class S:
        def getpeercert(self):
            return {"subject": ((("commonName", "a.test"),),), "issuer": ((("organizationName", "CA"),), (("commonName", "CA1"),)),
                    "notBefore": "x", "notAfter": "y", "subjectAltName": tuple(("DNS", f"h{i}.test") for i in range(30)) + (("IP Address", "1.1.1.1"),)}
        def version(self): return "TLSv1.3"
        def cipher(self): return ("TLS_AES_128_GCM_SHA256", "", 0)
    c = fetch_child._cert(S())
    assert c["subject_cn"] == "a.test" and c["issuer_o"] == "CA" and len(c["san"]) == 20 and c["cipher"] == "TLS_AES_128_GCM_SHA256"


def test_out_name_regex_child_and_host(tmp_path):
    for bad in ("", ".x", "A", "a/b", "a" * 33, "a b", "../x"):
        assert not net.OUT_RE.match(bad)
    for ok in ("body", "dl_1.json", "_x", "a" * 32):
        assert net.OUT_RE.match(ok)
    with pytest.raises(fetch_child.Fail):
        fetch_child.run({"url": "http://a.test/", "out": str(tmp_path / ".hid"), "max_redirects": 0})


async def test_net_fetch_rejects_bad_out_name_and_extra():
    for kw in ({"out_name": "../x"}, {"extra": {"evil": True}}):
        r = await net.fetch("https://example.com/", "/nonexistent", max_bytes=10, max_redirects=0, **kw)
        assert r == {"ok": False, "error": "fetch_failed"} or r["error"] == "sandbox_unavailable"


def test_clean_masks_and_shapes():
    r = net._clean({"ok": True, "chain": [{"status": 200, "scheme": "https", "host": "a.test"}], "headers": [["x", "sk-ant-api03-" + "a" * 40]],
                    "cert": {"subject_cn": "a.test", "issuer_o": None, "issuer_cn": "c", "not_before": "n", "not_after": "m", "version": "v",
                             "cipher": "c", "san": ["a.test"] * 25}})
    assert "sk-ant" not in str(r["headers"]) and len(r["cert"]["san"]) == 20
    with pytest.raises(ValueError):
        net._clean({"chain": [{"status": 1, "scheme": 5, "host": "a"}]})


async def test_chain_hosts_not_in_urls(monkeypatch):
    class B: name = "x"
    monkeypatch.setattr(net, "get_backend", lambda: B())
    monkeypatch.setattr(net, "runtime_reads", lambda c: ())
    import core.jobs.kinds.artifact_build as ab
    out = b'{"ok": true, "status": 200, "final_url": "https://b.test/p", "chain": [{"status": 301, "scheme": "https", "host": "hop.test"}]}\n'
    async def sh(*a, **k): return SimpleNamespace(timed_out=False, out=out)
    monkeypatch.setattr(ab, "_sh", sh)
    urls = set()
    r = await net.fetch("https://a.test/", "/r", max_bytes=1, max_redirects=0, urls=urls, extra={"chain": True})
    assert r["ok"] and urls == {"https://b.test/p"} and r["chain"][0]["host"] == "hop.test"


# ---- pins
def _root(tmp_path, exe: bytes, sha=None):
    (tmp_path / "constraints").mkdir()
    (tmp_path / ".tools" / "bin").mkdir(parents=True)
    (tmp_path / ".tools" / "bin" / "deno").write_bytes(exe)
    sha = sha or hashlib.sha256(b"good").hexdigest()
    (tmp_path / "constraints" / "tools.toml").write_text(f'[deno]\nversion = "1"\n[deno.exe_sha256]\n"{pins._plat()}" = "{sha}"\n')
    return tmp_path


def test_pins_ok_cached_mismatch_missing(tmp_path, caplog):
    pins._CACHE.clear()
    assert pins.verify("deno", tmp_path) is None  # no toml
    root = _root(tmp_path, b"good")
    assert pins.verify("deno", root) == str(root / ".tools" / "bin" / "deno")
    assert pins.verify("deno", root) and "deno" in pins._CACHE
    (root / ".tools" / "bin" / "deno").write_bytes(b"evil!")  # size changes -> re-hash
    caplog.set_level("ERROR")
    assert pins.verify("deno", root) is None and "tools.pin_mismatch" in caplog.text
    with pytest.raises(ToolErr) as e:
        pins.require("ffmpeg", root)
    assert e.value.token == "not_installed:ffmpeg"
    assert pins.verify("ytdlp", root) is None


# ---- run.child passthrough
async def test_run_child_passes_spec_fields(tmp_path, monkeypatch):
    seen = {}

    async def sh(be, spec, cmd, args, env, **k):
        seen["spec"] = spec
        return SimpleNamespace()
    monkeypatch.setattr(run, "_sh", sh)
    rd = SimpleNamespace(root=str(tmp_path), writes=())
    be = SimpleNamespace(name="x")
    await run.child(be, rd, "tool.t", "/bin/x", [], {}, read=(), timeout=1, cpu_s=1, public_web=True, proxy_token="T", tunnels=32, rules="chromium")
    s = seen["spec"]
    assert (s.public_web, s.proxy_token, s.tunnels, s.rules) == (True, "T", 32, "chromium")


def test_out_cap_covers_the_largest_legal_child_line():  # G062-06(2): a full header set must not truncate to fetch_failed
    import json
    x = "\xff"  # http.client decodes headers as latin-1; ensure_ascii makes each char 6 bytes
    r = {"ok": True, "status": 308, "final_url": "https://" + "a" * 2040, "content_type": x * 64, "charset": x * 64, "bytes": 0, "redirects": 16,
         "chain": [{"status": 308, "scheme": "https", "host": x * 253}] * 17,
         "headers": [[x * 64, x * 512]] * 64,
         "cert": {**{k: x * 253 for k in ("subject_cn", "issuer_o", "issuer_cn", "not_before", "not_after", "version", "cipher")}, "san": [x * 253] * 20}}
    assert len(json.dumps(r)) + 1 < net.OUT_CAP
