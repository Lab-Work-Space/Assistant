"""browser_chrome under the REAL sandbox (live_net, run with -m live_net): example.com read and screenshot, refusals before launch,
page JS cannot reach loopback, the proxy token never shows in ps."""
import asyncio
import json
import os
import socket
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.sandbox import runtime_reads
from core.tools_builtin import pins, run as trun, service, vision
from core.tools_builtin.service import ToolErr
from tests.tools_builtin.test_tb_framework import mk
import importlib.util

spec = importlib.util.spec_from_file_location("browser_tool_e2e", PROJECT_ROOT / "tools/browser/chrome/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
PY = str(PROJECT_ROOT / ".venv-tools/bin/python")


class Sink:
    def __init__(self): self.sent = []
    async def send_file(self, name, data, content=""):
        self.sent.append((name, data, content))
        return 1


def rig(tmp_path):
    for n in ("browser", "playwright"):
        if pins.verify(n) is None:
            pytest.skip(f"{n} not installed")
    svc, _ = mk(tmp_path)
    sink = Sink()
    return NS(svc=svc, tctx=NS(urls={"https://example.com/", "https://10.0.0.1/"}, sink=sink), app=NS(log=NS(write_log=lambda *a, **k: None))), sink


@pytest.mark.live_net
async def test_read_and_screenshot_example_com(tmp_path, sbx):
    env, sink = rig(tmp_path)
    r = await tool.run({"url": "https://example.com/"}, env)
    assert r.ok and "Example Domain" in r.content
    r = await tool.run({"url": "https://example.com/", "action": "screenshot"}, env)
    name, data, content = sink.sent[0]
    assert vision.sniff(data) in ("image/png", "image/jpeg") and content == "" and name.startswith("screenshot.")
    assert "Example Domain" not in r.content.split("---")[1]


async def test_refusals_before_launch(tmp_path, sbx):
    env, _ = rig(tmp_path)
    env.tctx.urls.add("file:///etc/hosts")
    for u in ("file:///etc/hosts", "https://10.0.0.1/"):
        with pytest.raises(ToolErr):
            await tool.run({"url": u}, env)


PROBE = r'''
import importlib.util, json, sys, time
sys.stdin.readline()
cfg = json.loads(sys.stdin.readline())
import os
from urllib.parse import urlsplit
cfg["port"] = urlsplit(os.environ["HTTPS_PROXY"]).port
sp = importlib.util.spec_from_file_location("c", cfg["child"]); c = importlib.util.module_from_spec(sp); sp.loader.exec_module(c)
from playwright.sync_api import sync_playwright
env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "PLAYWRIGHT_BROWSERS_PATH", "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD")}
with sync_playwright() as pw:
    b, page = c.launch(pw, cfg, env)
    page.goto("https://example.com/", wait_until="domcontentloaded", timeout=30000)
    js = "u => fetch(u).then(r => 'reached:' + r.status).catch(e => 'blocked')"
    out = [page.evaluate(js, u) for u in cfg["targets"]]
    print(json.dumps(out), flush=True)
    time.sleep(6)  # window for the host-side ps check
    b.close()
'''


@pytest.mark.live_net
async def test_page_js_cannot_reach_loopback_and_token_not_in_ps(tmp_path, sbx):
    rig(tmp_path)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    srv.setblocking(False)
    port = srv.getsockname()[1]
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    token = "TOKEN" + "q" * 30
    targets = [f"http://127.0.0.1:{port}/", f"https://127.0.0.1:{port}/", "http://localhost:%d/" % port]
    cfg = {"child": tool.CHILD, "token": token, "targets": targets, "out_dir": ""}
    be = service.get_backend()
    with service.run.rundir(work=True) as rd:
        env = tool._child_env(rd)
        cfg["out_dir"] = rd.work
        cfgj = (json.dumps({"x": 0}) + "\n" + json.dumps(cfg) + "\n").encode()
        exe = pins.require("browser")
        task = asyncio.create_task(trun.child(be, rd, "tool.browser", PY, ["-I", "-B", str(probe)], env, read=runtime_reads(PY) + (str(probe), tool.CHILD, os.path.dirname(os.path.dirname(exe)), "/Library/Fonts"),
                                              timeout=85, cpu_s=60, cwd=rd.tmp, cap=1 << 20, stdin=cfgj, public_web=True, proxy_token=token,
                                              tunnels=32, rules="chromium", fsize_mb=64, nofile=2048))
        seen = ""
        for _ in range(60):
            await asyncio.sleep(1)
            ps = subprocess.run(["/bin/ps", "-axww", "-E", "-o", "command="], capture_output=True, text=True).stdout
            if "chrome-headless-shell" in ps:
                seen += ps
            if task.done():
                break
        st = await task
    assert "chrome-headless-shell" in seen, "browser never visible in ps"
    assert token not in seen
    res = json.loads(st.out.decode().strip().splitlines()[-1])
    assert all(x == "blocked" for x in res), res
    with pytest.raises(BlockingIOError):
        srv.accept()
    srv.close()
