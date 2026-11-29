"""TASK-062 wave 2: compression host side (fake fetch/sink) plus a real-sandbox run of child.py through svc.parse."""
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.interfaces import AttachmentRef
from core.tools_builtin import net, service
from tests.tools_builtin._archives import zipb
from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx

CDN = "https://cdn.discordapp.com/attachments/1/2/f"


class Sink:
    def __init__(self): self.files = []

    async def send_file(self, name, data, content=""):
        self.files.append((name, data))
        return 1


@pytest.fixture
def S(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: object())  # overridden by `sbx` when a test asks for the real one
    svc, ctx = mk(tmp_path)
    t = tctx(P("dev1", DEV), sink=Sink(), urls={"https://x.example/a.zip"})
    served = {"a1": b"hello", "a2": b"world", "body": zipb([("a.txt", b"hi\n"), ("b.bin", b"\xff\xfe\x00")])}
    calls = []

    async def fake_fetch(url, root, **kw):
        calls.append((url, kw))
        Path(root, "dl", kw.get("out_name", "body")).write_bytes(served[kw.get("out_name", "body")])
        return {"ok": True, "final_url": url, "content_type": "application/zip", "bytes": 1}

    monkeypatch.setattr(net, "fetch", fake_fetch)
    return svc, ctx, t, served, calls


def go(S, **a):
    return S[0]._specs["compression"].handler(S[2], a)


def atts(t, *specs):
    t.attachments = tuple(AttachmentRef(i, n, "x/y", s, CDN) for i, n, s in specs)


async def test_list_url_and_extract_text_paged(S, sbx):
    r = await go(S, action="list", url="https://x.example/a.zip")
    assert r.ok and 'source="file_text"' in r.content and "f 3 a.txt" in r.content and "members 2" in r.content
    assert S[4][0][1]["max_redirects"] == 5 and S[4][0][1]["urls"] == S[2].urls
    r = await go(S, action="extract", url="https://x.example/a.zip", member="a.txt")
    assert r.ok and "hi" in r.content
    r = await go(S, action="extract", url="https://x.example/a.zip", member="a.txt", offset=0, max_chars=1000)
    assert r.ok and "truncated" not in r.content


async def test_extract_binary_posts_file(S, sbx):
    r = await go(S, action="extract", url="https://x.example/a.zip", member="b.bin")
    assert r.ok and S[2].sink.files == [("b.bin", b"\xff\xfe\x00")] and "posted file b.bin" in r.content


async def test_extract_binary_from_workspace_refused(S, sbx, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "certs.zip").write_bytes(zipb([("k.p12", b"\xff\xfe\x00"), ("a.txt", b"hi\n")]))

    async def tree(tctx, code):
        return str(wt)

    S[0].workspace_tree = tree
    r = await go(S, action="extract", workspace="CT-DEV-0001", path="certs.zip", member="k.p12")
    assert r.error == "binary_member" and S[2].sink.files == []
    assert "hi" in (await go(S, action="extract", workspace="CT-DEV-0001", path="certs.zip", member="a.txt")).content


async def test_extract_refusals(S, sbx):
    assert (await go(S, action="extract", url="https://x.example/a.zip", member="nope")).error == "member_not_found"
    assert (await go(S, action="extract", url="https://x.example/a.zip")).error == "invalid_arguments"
    assert (await go(S, action="list", url="https://evil.example/a.zip")).error == "url_not_in_chat"
    assert (await go(S, action="list")).error == "invalid_source"
    assert (await go(S, action="list", url="https://x.example/a.zip", attachments=["a1"])).error == "invalid_source"
    S[3]["body"] = b"Rar!\x1a\x07\x00junk"
    assert (await go(S, action="list", url="https://x.example/a.zip")).error == "unsupported_type"


async def test_create_zip_and_targz_from_attachments(S, sbx):
    atts(S[2], ("a1", "r/../x.txt", 5), ("a2", "y.txt", 5))
    r = await go(S, action="create", attachments=["a1", "a2"])
    assert r.ok and S[2].sink.files[0][0] == "archive.zip"
    z = zipfile.ZipFile(io.BytesIO(S[2].sink.files[0][1]))
    assert sorted(z.namelist()) == ["x.txt", "y.txt"] and z.read("x.txt") == b"hello"
    assert [c[1]["out_name"] for c in S[4]] == ["a1", "a2"] and all(c[1]["max_redirects"] == 0 and c[1]["allow_hosts"] for c in S[4])
    r = await go(S, action="create", attachments=["a1"], format="tar.gz")
    assert r.ok and S[2].sink.files[1][0] == "archive.tar.gz" and S[2].sink.files[1][1][:2] == b"\x1f\x8b"


async def test_create_rules(S):
    atts(S[2], ("a1", "x.txt", 5), ("a2", "y.txt", 30 << 20))
    for extra in ({}, {"workspace": "CT-DEV-0001", "path": "x"}, {"url": "https://x.example/a.zip"}, {"attachment": "a1"}):
        assert (await go(S, action="create", **({"attachments": ["a1"]} if extra else {}), **extra)).error == "invalid_source"
    assert (await go(S, action="create", attachments=["a9"])).error == "attachment_not_found"
    assert (await go(S, action="create", attachments=["a1", "a2"])).error == "too_large"
    assert S[2].sink.files == []


async def test_logs_have_no_names(S, sbx):
    atts(S[2], ("a1", "secret-name.txt", 5))
    await go(S, action="create", attachments=["a1"])
    await go(S, action="extract", url="https://x.example/a.zip", member="a.txt")
    recs = [r for r in S[1].log.recs if r[0] == "tools.compress"]
    assert len(recs) == 2 and all(set(r[2]) == {"action", "members", "real_bytes", "flags_n", "error"} for r in recs)
    assert "secret-name" not in str(S[1].log.recs)


async def test_fetch_error_token_and_log(S, monkeypatch):
    async def bad(url, root, **kw): return {"ok": False, "error": "fetch_blocked"}
    monkeypatch.setattr(net, "fetch", bad)
    atts(S[2], ("a1", "x.txt", 5))
    assert (await go(S, action="create", attachments=["a1"])).error == "fetch_blocked"
    assert S[1].log.ev("tools.compress")[-1][2]["error"] == "fetch_blocked"
