import sys
"""TASK-078 G1T078-01 (spec T11): tool_use never taints and never lifts a call-time taint gate. Real Engine, Registry, BuiltinTools and
cmd; only the provider is fake (global rule 29). Needs the macOS sandbox (fixture `sbx`)."""
import dataclasses

from core.interfaces import StreamEvent  # noqa: F401
from tests.test_agent_engine import C, Sink, T, U, make as make_engine, persona, req
from tests.tools_builtin.test_tb_framework import DEV, mk


def _engine(tmp_path, script, p):
    b, bctx = mk(tmp_path)
    bctx.config.owner_discord_user_id = 12345678901234567
    eng, ctx, ad, log = make_engine(script, p=p, cfg_over={"agent_max_tool_rounds": 8})
    ctx.tools_builtin, ctx.settings = b, bctx.settings
    for s in (*b._specs.values(), b.use_spec):
        ctx.tools.register(s)
    return eng, ad


def _results(ad, i):
    return [m.content for m in ad.calls[i]["messages"] if m.role == "tool"]


async def test_untainted_run_tool_use_does_not_taint_then_cmd_runs(tmp_path, sbx):
    p = dataclasses.replace(persona(), id="dev1", dept=DEV)
    eng, ad = _engine(tmp_path, [[C("tool_use", {"names": ["cmd"]}, "1"), U()], [T("x"), U()]], p)
    res = await eng.run(req(Sink(), agent_id="dev1"))
    assert res.tainted is False and "loaded: cmd" in _results(ad, 1)[0]  # tool_use alone leaves the run clean
    assert "cmd" in [t.name for t in ad.calls[1]["tools"]]
    eng, ad = _engine(tmp_path, [[C("tool_use", {"names": ["cmd"]}, "1"), U()], [C("cmd", {"command": "true"}, "2"), U()],
                                 [T("x"), U()]], p)
    res = await eng.run(req(Sink(), agent_id="dev1"))
    out = _results(ad, 2)
    assert "tool_not_allowed" not in out[1] and "tainted_run" not in out[1] and 'name="cmd"' in out[1]
    # cmd is not in UNTAINTED (engine.py G2T061-04), so its own result taints the run; tool_use did not
    assert res.tainted is True


async def test_tainted_run_tool_use_accepted_calls_still_refused(tmp_path, sbx):
    p = dataclasses.replace(persona(), id="praw")
    eng, ad = _engine(tmp_path, [[C("tool_use", {"names": ["cmd", "screen_capture"]}, "1"), U()],
                                 [C("cmd", {"command": "true"}, "2"), C("screen_capture", {}, "3"), U()], [T("x"), U()]], p)
    res = await eng.run(req(Sink(), agent_id="praw", start_tainted=True))
    out = _results(ad, 2)
    assert "loaded: cmd, screen_capture" in out[0] and "tainted_run" in out[1] and ("screen_tainted" if sys.platform == "darwin" else "screen_unsupported_os") in out[2]  # Linux refuses on OS first
    assert res.tainted is True
