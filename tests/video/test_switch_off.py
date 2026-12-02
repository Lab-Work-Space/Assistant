"""TASK-077 acceptance: with the switch off, analysis_video and the browser design action refuse tool_disabled before any child, fetch or taint."""
import pytest

from core.tools_builtin import service
from tests.tools_builtin.test_tb_framework import ALL_ON, P, call, mk


@pytest.mark.parametrize("name,args,setting", [
    ("analysis_video", {"attachment": "a1"}, "tools.video.enabled"),
    ("browser_chrome", {"action": "design", "url": "https://a.example/"}, "tools.browser.enabled"),
])
async def test_switch_off_is_tool_disabled_untainted_and_runs_nothing(tmp_path, monkeypatch, name, args, setting):
    monkeypatch.setattr(service, "get_backend", lambda: object())
    b, ctx = mk(tmp_path, on=ALL_ON - {setting})
    assert setting in ALL_ON
    r, t = await call(b, ctx, P("praw", "x"), name, args)
    assert (r.ok, r.error) == (False, "tool_disabled") and t.tainted is False
    # control: same call with the switch on is NOT tool_disabled (the refusal comes from the switch alone)
    b2, ctx2 = mk(tmp_path, on=ALL_ON)
    r2, _ = await call(b2, ctx2, P("praw", "x"), name, args)
    assert r2.error != "tool_disabled"
