"""browser_chrome action design under the REAL sandbox (live_net, run with -m live_net): the fixture page as a data: URL (no network needed
beyond the proxy start), a page script that loops forever (G1T077-09), and example.com through the whole tool."""
import base64
import importlib.util
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import pins, service
from core.tools_builtin.service import ToolErr
from tests.acceptance_tools.test_e2e_browser import rig
from tests.video.test_video_tool import Ad, Budget

spec = importlib.util.spec_from_file_location("browser_tool_e2e_design", PROJECT_ROOT / "tools/browser/chrome/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
F1 = (PROJECT_ROOT / "tests/fixtures/design/page.html").read_text()
LOOP = F1.replace("</head>", "<script>Array.from = () => { for (;;) {} }</script></head>")


def data_url(html: str) -> str:
    return "data:text/html;base64," + base64.b64encode(html.encode()).decode()


async def browse(url: str):
    exe = pins.require("browser")
    with service.run.rundir(work=True) as rd:
        o = await tool._browse(rd, exe, {"url": url, "action": "design", "wait_ms": 500, "full_page": False, "offset": 0, "max_chars": 1000, "describe": False})
        return o, tool._design_checked(o), tool._read_shot(rd, "sheet.jpg")


@pytest.mark.live_net
async def test_design_child_in_the_seatbelt_sandbox(tmp_path, sbx):
    rig(tmp_path)
    o, design, sheet = await browse(data_url(F1))
    assert design["v"] == 1 and any(c["display"] == "grid" and c["cols"] == 3 for c in design["layout"]["containers"])
    assert design["layout"]["mobile"] is not None and sheet[:3] == b"\xff\xd8\xff" and len(sheet) < tool.MAX_SHEET


@pytest.mark.live_net
async def test_page_script_infinite_loop_ends_in_nav_timeout(tmp_path, sbx):
    rig(tmp_path)
    with pytest.raises(ToolErr) as e:
        await browse(data_url(LOOP))
    assert e.value.token == "nav_timeout"


@pytest.mark.live_net
async def test_design_on_example_com_through_the_tool(tmp_path, sbx):
    env, sink = rig(tmp_path)
    ad = Ad(vis=["a plain white page"])
    env.app = NS(budget=Budget(), log=env.app.log, config=NS(default_cheap_model="google/gm", gemini_paid_tier_confirmed=True), providers={"google": ad})
    env.tctx.agent, env.tctx.run_id, env.tctx.tainted = NS(id="p1"), "r1", False
    r = await tool.run({"url": "https://example.com/", "action": "design"}, env)
    assert r.ok and "measured (page data):" in r.content and "a plain white page" in r.content and sink.sent == [] and env.tctx.tainted
    assert ad.vcalls[0]["image"][:3] == b"\xff\xd8\xff"
