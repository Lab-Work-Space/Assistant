"""browser_chrome host, action design, with a fake child (TASK-077 spec 3.1 steps 1-5; Gate 1 G1T077-01d, 08, 09)."""
import json
import logging
from types import SimpleNamespace as NS

import pytest

from core.functions.logs.logsystem import Log as RealLog
from core.tools_builtin.service import ToolErr
from tests.browser_design.test_child_design import DESIGN
from tests.tools_builtin.test_tool_browser import rig, tool  # noqa: F401  (fixture and the loaded host module)
from tests.video.test_video_tool import Ad, Budget

JPG = b"\xff\xd8\xff\xe0" + b"j" * 30
URL = "https://example.com/"


@pytest.fixture
def d(rig):
    st, env, sink, log = rig
    st.ad = Ad(vis=["VISIONCANARY sheet reading"])
    env.app = NS(budget=Budget(), log=log, config=NS(default_cheap_model="google/gm", gemini_paid_tier_confirmed=True), providers={"google": st.ad})
    env.tctx.agent, env.tctx.run_id, env.tctx.tainted = NS(id="p1"), "r1", False
    st.reply = {"ok": True, "status": 200, "final_url": "https://example.com/landing?x=SECRETQ", "title": "TITLECANARY", "design": DESIGN, "sheet": "sheet.jpg"}
    st.files = {"sheet.jpg": JPG}
    st.tool_env = env
    return st, env, sink, log


async def design(env, **kw):
    return await tool.run({"url": URL, "action": "design", **kw}, env)


def test_spec_changes():
    p = tool.SPEC["parameters"]["properties"]
    assert p["action"]["enum"] == ["read", "screenshot", "design"] and tool.SPEC["timeout_s"] == 130 and len(tool.SPEC["description"]) <= 300
    assert "design_extract_failed" in tool._ERR and tool.SPEC["setting"] == "tools.browser.enabled"


async def test_design_result_has_measured_data_and_visual_summary_wrapped_untrusted(d):
    st, env, sink, _ = d
    r = await design(env, question="QUESTIONCANARY")
    assert r.ok and r.content.startswith("<untrusted") and 'source="web_page"' in r.content and "image_text" not in r.content
    assert "measured (page data):\n" in r.content and "\nvisual summary:\nVISIONCANARY sheet reading" in r.content
    measured = r.content.split("measured (page data):\n")[1].split("\nvisual summary:")[0]
    assert json.loads(measured)["style"]["colors"][0]["v"] == "#ff5a1f"
    assert env.tctx.tainted and r.data == {"tainted": True} and sink.sent == []  # D5: nothing posted
    assert "https://example.com/landing?x=SECRETQ" in env.tctx.urls and "links:" not in r.content
    c = st.calls[0]
    assert json.loads(c.kw["stdin"])["action"] == "design" and c.kw["timeout"] == 85 and c.kw["public_web"] and c.kw["rules"] == "chromium"
    v = st.ad.vcalls[0]
    assert v["prompt"] == tool.DESIGN_PROMPT + "QUESTIONCANARY" and v["image"] == JPG


async def test_precheck_refusal_before_any_navigation(d):
    st, env, *_ = d
    env.app.config.gemini_paid_tier_confirmed = False
    env.app.providers = {}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "vision_unavailable" and st.calls == []
    env.app.providers = {"google": st.ad}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "paid_tier_not_confirmed" and st.calls == []


async def test_vision_failure_keeps_the_call_ok_and_tainted(d):
    from core.interfaces import ProviderError
    st, env, *_ = d
    st.ad.vis = [ProviderError("blocked")]
    r = await design(env)
    assert r.ok and "[visual summary unavailable: vision_failed]" in r.content and "measured (page data)" in r.content and env.tctx.tainted


BIG = json.loads(json.dumps(DESIGN))  # every list at its cap with long strings: over 32 KiB after clean
BIG["style"]["vars"] = [{"k": "--v", "v": "y" * 200}] * 60
BIG["motion"].update(transitions=[{"sel": "s" * 80, "prop": "p" * 60, "dur": "d" * 40, "easing": "e" * 60, "delay": "1s", "n": 1}] * 40,
                     hover=[{"sel": "h" * 120, "props": ["transform"] * 6}] * 30, keyframes=[{"name": "n" * 60, "steps": 3, "props": ["opacity"] * 8}] * 30)


@pytest.mark.parametrize("design_value", [None, "x", [], {"v": 2}, {"v": True}, {"v": 1, "style": {"colors": "x"}},
                                          BIG])
async def test_bad_design_is_browser_crashed(d, design_value):
    st, env, *_ = d
    st.reply = {**st.reply, "design": design_value}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "browser_crashed"


async def test_host_cleans_again_and_drops_unknown_keys(d):
    st, env, *_ = d
    st.reply = {**st.reply, "design": {**DESIGN, "evil": "x" * 500, "style": {**DESIGN["style"], "evil": 1}}}
    r = await design(env)
    assert "evil" not in r.content


async def test_sheet_name_whitelist_and_must_be_jpeg(d):
    st, env, *_ = d
    for name in ("../../etc/passwd", "shot.jpg", "other.jpg"):
        with pytest.raises(ToolErr):
            tool._read_shot(NS(work="/nowhere"), name)
    st.files = {"sheet.jpg": b"\x89PNG\r\n\x1a\n" + b"x" * 30}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "browser_crashed"
    st.files = {"sheet.jpg": b"\xff\xd8\xff" + b"x" * (5 << 20)}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "browser_crashed"


@pytest.mark.parametrize("tok", ["design_extract_failed", "nav_timeout", "blocked_by_bot_check", "weird"])
async def test_child_error_tokens(d, tok):
    st, env, *_ = d
    st.reply = {"ok": False, "error": tok}
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == (tok if tok != "weird" else "browser_crashed")


async def test_page_script_loop_is_the_child_timeout_nav_timeout(d, monkeypatch):  # G1T077-09 (the live twin is in acceptance_tools)
    st, env, *_ = d
    from core.tools_builtin import run as trun

    async def hung(*a, **k): return NS(out=b"", timed_out=True, memory=False, rc=-9)
    monkeypatch.setattr(trun, "child", hung)
    with pytest.raises(ToolErr) as e:
        await design(env)
    assert e.value.token == "nav_timeout"


async def test_leak_canaries_in_emitted_log_lines(d, caplog, tmp_path):  # G1T077-08: the REAL logger, read back from its file
    st, env, _, _ = d
    (tmp_path / "logs").mkdir(mode=0o700)
    real = RealLog(str(tmp_path / "logs" / "x.log"), stdout=False)
    env.app.log = real
    caplog.set_level(logging.DEBUG)
    await design(env, question="QUESTIONCANARY")
    real.close()
    out = (tmp_path / "logs" / "x.log").read_text() + caplog.text
    tok = st.calls[0].kw["proxy_token"]
    for canary in ("SECRETQ", "landing", "TITLECANARY", "VISIONCANARY", "QUESTIONCANARY", "#ff5a1f", tok):
        assert canary not in out, canary
    rec = [json.loads(ln) for ln in out.splitlines() if ln.startswith("{")]
    assert rec[-1]["event"] == "tools.browser" and rec[-1]["fields"]["action"] == "design"
