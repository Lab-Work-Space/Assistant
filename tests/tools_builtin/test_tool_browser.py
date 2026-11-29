"""browser_chrome host logic with a fake child (TASK-062-B): provenance, https upgrade, token handling, results, refusals."""
import importlib.util
import json
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr

spec = importlib.util.spec_from_file_location("browser_tool_ut", PROJECT_ROOT / "tools/browser/chrome/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


class Sink:
    def __init__(self): self.sent = []
    async def send_file(self, name, data, content=""):
        self.sent.append((name, data, content))
        return 77


class Log:
    def __init__(self): self.rows = []
    def write_log(self, *a, **k): self.rows.append((a, k))


@pytest.fixture
def rig(tmp_path, monkeypatch):
    st = NS(calls=[], reply={"ok": True, "status": 200, "final_url": "https://example.com/", "title": "Example Domain", "text": "hello",
                             "total": 5, "end": 5, "links": ["https://example.org/a", "https://10.0.0.1/x", "http://plain.example/"],
                             "shot": "", "shot_v": ""}, files={})

    class Svc:
        url_ok = staticmethod(lambda t, u: service.BuiltinTools.url_ok(None, t, u))

        def rundir(self, work=False):
            import contextlib
            d = tmp_path / "rd"
            for k in ("work", "home", "tmp", "dl"):
                (d / k).mkdir(parents=True, exist_ok=True)
            return contextlib.nullcontext(NS(root=str(d), dl=str(d / "dl"), home=str(d / "home"), tmp=str(d / "tmp"), work=str(d / "work"),
                                             writes=()))

    async def child(be, rd, label, cmd, args, env, **kw):
        st.calls.append(NS(label=label, args=args, env=env, kw=kw))
        for n, b in st.files.items():
            (tmp_path / "rd" / "work" / n).write_bytes(b)
        return NS(out=(json.dumps(st.reply) + "\n").encode(), timed_out=False, memory=False, rc=0)

    monkeypatch.setattr(trun, "child", child)
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: f"/x/.tools/ms-playwright/chromium_headless_shell-1/dir/{n}")
    monkeypatch.setattr("core.sandbox.runtime_reads", lambda c: (), raising=False)
    sink, log = Sink(), Log()
    tctx = NS(urls={"https://example.com/", "http://old.example.com/p", "https://10.0.0.1/", "file:///etc/hosts"}, sink=sink)
    env = NS(svc=Svc(), tctx=tctx, app=NS(log=log))
    return st, env, sink, log


async def test_read_wraps_and_collects_links(rig):
    st, env, _, log = rig
    r = await tool.run({"url": "https://example.com/"}, env)
    assert r.ok and "hello" in r.content and "title: Example Domain" in r.content and "web_page" in r.content
    assert "https://example.org/a" in env.tctx.urls and not any("10.0.0.1/x" in u for u in env.tctx.urls)
    assert "http://plain.example/" not in r.content
    c = st.calls[0]
    assert c.kw["public_web"] and c.kw["rules"] == "chromium" and c.kw["tunnels"] == 32 and c.kw["fsize_mb"] == 64 and c.kw["nofile"] == 2048
    assert c.kw["cpu_s"] == 60 and c.kw["rss_mb"] == 1536 and c.kw["timeout"] == 85 and c.args == ["-I", "-B", tool.CHILD]
    assert set(c.env) == {"PATH", "HOME", "TMPDIR", "LANG", "PYTHONDONTWRITEBYTECODE", "PLAYWRIGHT_BROWSERS_PATH", "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"}
    assert log.rows[-1][1]["action"] == "read" and "Example" not in json.dumps(log.rows[-1][1])


async def test_token_only_on_stdin(rig):
    st, env, *_ = rig
    await tool.run({"url": "https://example.com/"}, env)
    c = st.calls[0]
    tok = c.kw["proxy_token"]
    cfg = json.loads(c.kw["stdin"])
    assert cfg["token"] == tok and len(tok) >= 24
    assert tok not in " ".join(c.args) and all(tok not in str(v) for v in c.env.values())
    assert tok not in json.dumps(c.kw["read"])


async def test_http_upgraded_and_failure_is_https_only(rig):
    st, env, *_ = rig
    await tool.run({"url": "http://old.example.com/p"}, env)
    assert json.loads(st.calls[0].kw["stdin"])["url"] == "https://old.example.com/p"
    st.reply = {"ok": False, "error": "nav_failed"}
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": "http://old.example.com/p"}, env)
    assert e.value.token == "https_only"
    with pytest.raises(ToolErr) as e:  # https origin keeps nav_failed
        await tool.run({"url": "https://example.com/"}, env)
    assert e.value.token == "nav_failed"


@pytest.mark.parametrize("url,tok", [("file:///etc/hosts", "bad_url"), ("https://10.0.0.1/", "ip_literal_refused"),
                                     ("https://other.example.net/", "url_not_in_chat"), ("https://localhost/", "host_refused")])
async def test_refused_before_launch(rig, url, tok):
    st, env, *_ = rig
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": url}, env)
    assert e.value.token == tok and st.calls == []


async def test_not_installed_and_child_errors(rig, monkeypatch):
    st, env, *_ = rig

    def no(n):
        raise ToolErr(f"not_installed:{n}")
    monkeypatch.setattr(pins, "require", no)
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": "https://example.com/"}, env)
    assert e.value.token == "not_installed:browser" and st.calls == []
    monkeypatch.setattr(pins, "require", lambda n: "/a/b/c")
    st.reply = {"ok": False, "error": "weird <token>"}
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": "https://example.com/"}, env)
    assert e.value.token == "browser_crashed"


async def test_screenshot_posts_file_with_empty_content(rig):
    st, env, sink, _ = rig
    st.reply = {**st.reply, "shot": "shot.png", "text": ""}
    st.files = {"shot.png": PNG}
    r = await tool.run({"url": "https://example.com/", "action": "screenshot"}, env)
    assert sink.sent == [("screenshot.png", PNG, "")] and r.data["message_id"] == 77
    assert "screenshot posted to chat" in r.content and "Example Domain" not in sink.sent[0][0]


async def test_screenshot_not_an_image_is_refused(rig):
    st, env, sink, _ = rig
    st.reply = {**st.reply, "shot": "shot.png"}
    st.files = {"shot.png": b"<html>not an image</html>"}
    with pytest.raises(ToolErr):
        await tool.run({"url": "https://example.com/", "action": "screenshot"}, env)
    assert sink.sent == []
    st.reply = {**st.reply, "shot": "../../etc/passwd"}
    with pytest.raises(ToolErr):
        await tool.run({"url": "https://example.com/", "action": "screenshot"}, env)


async def test_describe_uses_vision_copy(rig, monkeypatch):
    st, env, *_ = rig
    seen = []

    async def desc(app, tctx, image, q=""):
        seen.append((image, q))
        return NS(ok=True, content="a page", error=None)
    monkeypatch.setattr(tool.vision, "describe", desc)
    st.reply = {**st.reply, "shot": "shot.png", "shot_v": "shot_v.jpg"}
    st.files = {"shot.png": PNG, "shot_v.jpg": b"\xff\xd8\xff" + b"y" * 20}
    r = await tool.run({"url": "https://example.com/", "action": "screenshot", "describe": True, "question": "q?"}, env)
    assert seen == [(b"\xff\xd8\xff" + b"y" * 20, "q?")] and "[description a page]" in r.content
