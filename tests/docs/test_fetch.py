import asyncio
import contextlib
import gzip
import hashlib
import json
import os
import tracemalloc
from types import SimpleNamespace

import pytest

from core.docs import fetch as F
from core.tools_builtin import fetch_child, net, run
from core.tools_builtin.service import ToolErr
from tests.tools_builtin._toolkit import child
from tests.tools_builtin.conftest import sbx  # noqa: F401  (fixture)

BODY = b"# Guide\n\ntext"
URL = "https://docs.example.com/guide.md"


class Tools:
    """BuiltinTools for the host side: the real run dir, the real child without the sandbox."""

    def __init__(self, package: bytes | None = None):
        self._sem = {"read": asyncio.Semaphore(4)}
        self.package, self.parsed = package, []

    def rundir(self, work=False):
        return run.rundir(work)

    async def parse(self, rd, tool_dir, kind, inp, extra=None, read=None, **kw):
        self.parsed.append({"read": read, **kw})
        if self.package is not None:
            with open(os.path.join(rd.work, "pkg.jsonl.gz"), "wb") as f:
                f.write(self.package)
            return {"ok": True}
        out = child(tool_dir, kind, extra)
        if not out["ok"]:
            raise ToolErr(out["error"])
        return out


class Library:
    @contextlib.asynccontextmanager
    async def reserve(self, n):
        self.reserved = n
        yield n


@pytest.fixture
def files(tmp_path):
    run.root(tmp_path)
    for d in ("data", "knowledge"):
        (tmp_path / d).mkdir()

    def make(tools=None):
        return F.DocsFiles(tmp_path / "data", tmp_path / "knowledge", tools or Tools(), Library())
    return make


def fake_net(monkeypatch, body=BODY, **result):
    calls = []

    async def fetch(url, root, **kw):
        calls.append((url, kw))
        with open(os.path.join(root, "dl", "body"), "wb") as f:
            f.write(body)
        return {"ok": True, "final_url": url, "content_type": "text/markdown", "charset": "utf-8", **result}
    monkeypatch.setattr(F.net, "fetch", fetch)
    return calls


def lines(*rows):
    return b"".join((json.dumps(r, ensure_ascii=False) + "\n").encode() for r in rows)


def row(**kw):
    return {"k": "1", "u": URL, "t": "T", "b": "body", **kw}


async def test_fetch_page_keep_and_read(files, tmp_path, monkeypatch):
    calls = fake_net(monkeypatch)
    tools = Tools()
    f = files(tools)
    got = await f.fetch("page", url=URL)
    assert (got.address, got.host, got.title, got.pages, got.text_bytes, got.orig_tmp) == (URL, "docs.example.com", "Guide", 1, len(BODY), None)
    assert f.library.reserved == 75 << 20
    kw = calls[0][1]
    assert kw["extra"] == {"https_only": True} and kw["max_redirects"] == 5 and "urls" not in kw and kw["cpu_s"] == 15
    f.keep(got, 7)
    pages = f.read_package(7, got.sha256, "page", URL)
    assert pages == [F.Page("1", URL, "Guide", BODY.decode())]
    stored = tmp_path / "data" / "docs" / "pkg" / "7.jsonl.gz"
    assert hashlib.sha256(gzip.decompress(stored.read_bytes())).hexdigest() == got.sha256 and stored.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ToolErr, match="package_changed"):
        f.read_package(7, "0" * 64, "page", URL)
    f.delete_package(7)
    with pytest.raises(ToolErr, match="package_changed"):
        f.read_package(7, got.sha256, "page", URL)


async def test_card_address_is_the_final_one(files, monkeypatch):
    fake_net(monkeypatch, final_url="https://Other.Example.com/long/page#x")
    assert (await files().fetch("page", url="https://sho.example.com/a")).address == "https://other.example.com/long/page"


async def test_collection_limits_and_redirects(files, monkeypatch):
    calls = fake_net(monkeypatch, ok=False, error="too_large")
    for kind in ("owasp", "claude"):
        with pytest.raises(ToolErr, match="too_large"):
            await files().fetch(kind, url="https://evil.example.com/x")  # a collection's address is fixed
    assert [(u, k["allow_hosts"], k["max_redirects"], k["cpu_s"], k["timeout_s"]) for u, k in calls] == [
        (F.SOURCES["owasp"].url, ("codeload.github.com",), 2, 15, 180), (F.SOURCES["claude"].url, ("platform.claude.com",), 2, 60, 180)]


async def test_refresh_redirect_is_address_moved(files, monkeypatch):
    fake_net(monkeypatch, ok=False, error="too_many_redirects")
    with pytest.raises(ToolErr, match="address_moved"):
        await files().fetch("page", url=URL, redirects=0)


@pytest.mark.parametrize("url,token", [
    ("http://docs.example.com/x", "https_only"),
    ("https://docs.example.com/x?key=AIza" + "a" * 35, "invalid_source"),
    ("https://docs.example.com/" + "a" * 600, "invalid_source"),
    ("https://127.0.0.1/x", "ip_literal_refused"),
])
async def test_signed_link_refused(files, monkeypatch, url, token):
    calls = fake_net(monkeypatch)
    with pytest.raises(ToolErr, match=token):
        await files().fetch("page", url=url)
    assert not calls
    fake_net(monkeypatch, final_url=url)  # and as the end of a redirect
    with pytest.raises(ToolErr, match=token):
        await files().fetch("page", url=URL)


async def test_upload_original_kept_and_parsed_again(files, tmp_path, monkeypatch):
    calls = fake_net(monkeypatch)
    att = SimpleNamespace(url="https://cdn.discordapp.com/a/guide.md", size=len(BODY), filename="guide.md")
    f = files()
    got = await f.fetch("file", attachment=att)
    assert calls[0][1]["max_redirects"] == 0 and calls[0][1]["allow_hosts"] == net.DISCORD_CDN
    assert (got.address, got.orig_bytes, got.orig_sha256) == (None, len(BODY), hashlib.sha256(BODY).hexdigest())
    f.keep(got, 3, 9)
    assert (tmp_path / "knowledge" / ".docs" / "D9.bin").read_bytes() == BODY
    again = await f.fetch("file", original=9)
    assert again.sha256 == got.sha256 and again.orig_tmp is None
    monkeypatch.setattr(F, "ORIGINALS_CAP", len(BODY) + 1)
    with pytest.raises(ToolErr, match="originals_full"):
        await f.fetch("file", attachment=att)
    f.sweep([3])
    assert os.listdir(tmp_path / "data" / "docs" / "pkg") == ["3.jsonl.gz"] and os.listdir(tmp_path / "knowledge" / ".docs") == ["D9.bin"]
    f.delete_original(9)
    f.sweep([])
    assert os.listdir(tmp_path / "data" / "docs" / "pkg") == []


async def test_saved_library_file(files, monkeypatch):
    f = files()

    async def stage(tctx, ref, rd, max_bytes):
        assert (tctx, ref, max_bytes) == ("tctx", "F00001", 20 << 20)
        with open(os.path.join(rd.dl, "body"), "wb") as fh:
            fh.write(BODY)
        return {"ok": True, "content_type": "text/markdown", "bytes": len(BODY), "final_url": ""}
    f.library.stage = stage
    assert (await f.fetch("file", saved=("tctx", "F00001"))).title == "Guide"


@pytest.mark.parametrize("package", [
    gzip.compress(b" " * (200 << 20), 9),                                      # one huge line
    gzip.compress(lines(row(b="\n" * (1 << 20))) * 20),                        # many lines over the file cap, text under its own
    b"not gzip", gzip.compress(b"[" * 100_000), gzip.compress(lines(row(x=1))), gzip.compress(lines(row(b=5))),
    gzip.compress(lines(row(u="https://evil.example.com/"))),
    gzip.compress(lines(row(), row())), gzip.compress(lines(row(k="a\nb"))),
], ids=["line", "total", "raw", "nested", "keys", "type", "address", "repeated", "key"])
async def test_package_bomb_stops_early(files, monkeypatch, package):
    fake_net(monkeypatch)
    f = files(Tools(package))
    tracemalloc.start()
    try:
        with pytest.raises(ToolErr, match="parse_failed"):
            await f.fetch("page", url=URL)
        assert tracemalloc.get_traced_memory()[1] < 200 << 20
    finally:
        tracemalloc.stop()
    assert os.listdir(os.path.join(f.data, "docs", "pkg")) == []


@pytest.mark.parametrize("package", [gzip.compress(b" " * (65 << 20)), gzip.compress(lines(row(b="\n" * (1 << 20))) * 20)],
                         ids=["line", "total"])
async def test_package_over_cap_is_never_loaded(files, monkeypatch, package):
    fake_net(monkeypatch)
    real = json.loads

    def loads(s, *a, **k):
        assert len(s) < 3 << 20 and loads.total < 32 << 20, "a line past the cap reached json.loads"
        loads.total += len(s)
        return real(s, *a, **k)
    loads.total = 0
    monkeypatch.setattr(F.json, "loads", loads)
    with pytest.raises(ToolErr, match="parse_failed"):
        await files(Tools(package)).fetch("page", url=URL)


async def test_stored_package_with_a_second_link_refused(files, tmp_path, monkeypatch):
    fake_net(monkeypatch)
    f = files()
    got = await f.fetch("page", url=URL)
    f.keep(got, 1)
    os.link(tmp_path / "data" / "docs" / "pkg" / "1.jsonl.gz", tmp_path / "second")
    with pytest.raises(ToolErr, match="package_changed"):
        f.read_package(1, got.sha256, "page", URL)


@pytest.mark.parametrize("data", [b"<!-- saved -->\n<!DOCTYPE html><h1>T</h1><p>x</p>", b"<h1>T</h1><p>a fragment</p>"], ids=["page", "fragment"])
async def test_upload_parsed_again_gives_the_same_text(files, monkeypatch, data):
    fake_net(monkeypatch, body=data, content_type="text/html", charset="tis-620")
    f = files()
    got = await f.fetch("file", attachment=SimpleNamespace(url="https://cdn.discordapp.com/a/note.html", size=len(data), filename="note.html"))
    f.keep(got, 1, 2)
    assert (await f.fetch("file", original=2)).sha256 == got.sha256


async def test_package_link_refused(files, tmp_path, monkeypatch):
    fake_net(monkeypatch)
    real = tmp_path / "real.gz"
    real.write_bytes(gzip.compress(lines(row())))
    for link in (os.symlink, os.link):
        class Linked(Tools):
            async def parse(self, rd, *a, **k):
                link(real, os.path.join(rd.work, "pkg.jsonl.gz"))
        with pytest.raises(ToolErr, match="parse_failed"):
            await files(Linked()).fetch("page", url=URL)


async def test_docs_child_limits_are_passed(files, monkeypatch):
    fake_net(monkeypatch)
    tools = Tools(gzip.compress(lines(row())))
    await files(tools).fetch("page", url=URL)
    k = tools.parsed[0]
    assert (k["timeout"], k["cpu_s"], k["rss_mb"], k["fsize_mb"]) == (60, 40, 512, 130) and k["read"][1] == F.PYPDF_DIR
    assert (F.SOURCES["claude"].parse_s, F.SOURCES["claude"].parse_cpu_s) == (180, 120)
    tools._sem["read"] = asyncio.Semaphore(0)
    monkeypatch.setattr(F, "SLOT_WAIT_S", 0.01)
    with pytest.raises(ToolErr, match="busy"):
        await files(tools).fetch("page", url=URL)


async def test_builtin_parse_passes_the_memory_limit(tmp_path, monkeypatch):
    from core.tools_builtin import service
    seen = []

    async def fake(be, rd, label, cmd, args, env, **kw):
        seen.append(kw)
        return SimpleNamespace(timed_out=False, memory=False, out=b'{"ok": true}')
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(service.run, "child", fake)
    run.root(tmp_path)
    svc = SimpleNamespace(_log=lambda *a, **k: None)
    with run.rundir(work=True) as rd:
        await service.BuiltinTools.parse(svc, rd, F.PARSE_DIR, "page", "", rss_mb=512)
        await service.BuiltinTools.parse(svc, rd, F.PARSE_DIR, "page", "")
    assert seen[0]["rss_mb"] == 512 and "rss_mb" not in seen[1]


async def test_real_sandbox_parse(files, sbx, monkeypatch):
    from core.tools_builtin import service
    fake_net(monkeypatch)
    svc = SimpleNamespace(_log=lambda *a, **k: None)

    class Real(Tools):
        async def parse(self, *a, **k):
            return await service.BuiltinTools.parse(svc, *a, **k)
    assert (await files(Real()).fetch("page", url=URL)).pages == 1


# ---- the guarded download (spec 5.1)
class Conn:
    def __init__(self, seen, location):
        self.seen, self.location = seen, location

    def __call__(self, *a, **k):
        return self

    def set_tunnel(self, host, port, headers):
        self.seen.append((host, port))

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return SimpleNamespace(status=302, getheader=lambda k: self.location if k == "Location" else None)

    def close(self):
        pass


def test_http_hop_refused_before_connect(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setattr(fetch_child.http.client, "HTTPSConnection", Conn(seen, "http://b.example.com/x"))

    def plain(*a, **k):
        raise AssertionError("a connection over http")
    monkeypatch.setattr(fetch_child.http.client, "HTTPConnection", plain)
    cfg = {"url": "https://a.example.com/", "out": str(tmp_path / "body"), "token": "t", "accept": "*/*", "max_redirects": 5,
           "max_bytes": 10, "extra": ["https_only"]}
    with pytest.raises(fetch_child.Fail, match="bad_redirect"):
        fetch_child.run(cfg)
    assert seen == [("a.example.com", 443)]


@pytest.mark.parametrize("kw,want", [({}, (25, 15)), ({"timeout_s": 180, "cpu_s": 60, "extra": {"https_only": True}}, (180, 60))])
async def test_fetch_defaults_unchanged(monkeypatch, kw, want):
    import core.jobs.kinds.artifact_build as ab
    seen = []

    async def sh(be, spec, cmd, args, env, **k):
        seen.append((k["timeout"], spec.cpu_s, json.loads(k["stdin"])["extra"]))
        return SimpleNamespace(timed_out=True, out=b"")
    monkeypatch.setattr(net, "get_backend", lambda: SimpleNamespace(name="x"))
    monkeypatch.setattr(net, "runtime_reads", lambda c: ())
    monkeypatch.setattr(ab, "_sh", sh)
    await net.fetch("https://a.example.com/", "/r", max_bytes=1, max_redirects=0, **kw)
    assert seen == [(*want, ["https_only"] if kw else [])]
