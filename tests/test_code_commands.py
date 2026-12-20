"""TASK-060-17: /code commands against a fake CodeService (spec 3.11): gate first, no goal in output."""
import pytest

from core.discord import code_commands as CC, commands as K
from tests.test_discord_commands import APPROVER, STRANGER, inter, said, w  # noqa: F401
from tests.test_growth_commands import ok

ROW = {"code": "CT-HQ-0001", "status": "running", "owner": "acme", "repo": "app", "branch": "ai/x", "pr_number": 7,
       "cost_micro_usd": 1_500_000, "goal": "SECRET GOAL", "summary": "SECRET SUMMARY", "args": "SECRET ARGS"}


class Svc:
    def __init__(self):
        self.calls = []

    async def list_rows(self, limit=20):
        self.calls.append(("list", limit))
        return [ROW]

    async def show_row(self, code):
        self.calls.append(("show", code))
        return {**ROW, "error": "boom", "runs": 2, "created_at": "c1", "updated_at": "u1", "activity_at": "a1", "target": "self", "tier": "founder", "deploy": "waiting", "tainted": 1} if code == "CT-HQ-0001" else None

    async def cancel(self, code, actor):
        self.calls.append(("cancel", code, actor))
        return {"CT-HQ-0002": "busy", "CT-HQ-0003": "closed", "CT-HQ-0004": "not_found", "CT-HQ-0005": "weird"}.get(code, "ok")


CMDS = [lambda a, i: CC.code_list(a, i), lambda a, i: CC.code_show(a, i, "CT-HQ-0001"), lambda a, i: CC.code_cancel(a, i, "CT-HQ-0001")]


@pytest.mark.parametrize("n", range(len(CMDS)))
async def test_gate_refusal_without_service_call(w, n):
    s = w.app.ctx.code = Svc()
    i = inter(w, APPROVER)
    await CMDS[n](w.app, i)
    assert said(i) == K._SETTING_ERR["wrong_channel"]
    i = ok(w)
    i.user.id = STRANGER
    await CMDS[n](w.app, i)
    assert said(i) == K._SETTING_ERR["not_approver"] and s.calls == []


async def test_unconfigured(w):
    w.app.ctx.code = None
    i = ok(w)
    await CC.code_list(w.app, i)
    assert said(i) == CC._UNAVAILABLE


async def test_list_format_and_truncation(w):
    s = w.app.ctx.code = Svc()
    i = ok(w)
    await CC.code_list(w.app, i)
    assert said(i) == "CT-HQ-0001 running acme/app ai/x #7 $1.5000" and s.calls == [("list", 20)] and i.response.said[0][1] is True
    for bad in ("SECRET",):
        assert bad not in said(i)

    async def many(limit=20):
        return [ROW] * 100
    s.list_rows = many
    i = ok(w)
    await CC.code_list(w.app, i)
    assert len(said(i)) <= 1900


async def test_show_fields_no_goal_and_not_found(w):
    w.app.ctx.code = Svc()
    i = ok(w)
    await CC.code_show(w.app, i, "CT-HQ-0001")
    t = said(i)
    assert all(x in t for x in ("boom", "Runs: 2", "c1", "u1", "a1", "acme/app", "Target: self", "Tier: founder", "Deploy: waiting", "Taint: tainted")) and "SECRET" not in t
    i = ok(w)
    await CC.code_show(w.app, i, "CT-HQ-0009")
    assert said(i) == CC._NOT_FOUND


async def test_cancel_tokens_and_actor(w):
    s = w.app.ctx.code = Svc()
    for c, tok in (("CT-HQ-0001", "ok"), ("CT-HQ-0002", "busy"), ("CT-HQ-0003", "closed"), ("CT-HQ-0004", "not_found"), ("CT-HQ-0005", None)):
        i = ok(w)
        await CC.code_cancel(w.app, i, c)
        assert said(i) == (CC._CANCEL[tok] if tok else CC._BAD)
    assert s.calls[0] == ("cancel", "CT-HQ-0001", f"discord:{APPROVER}")


@pytest.mark.parametrize("bad", ["", "ct-hq-0001", "CT-HQ-1", "CT-HQ-0001x", "../x", "APR-HQ-0001"])
async def test_invalid_code(w, bad):
    s = w.app.ctx.code = Svc()
    for f in (CC.code_show, CC.code_cancel):
        i = ok(w)
        await f(w.app, i, bad)
        assert said(i) == CC._BAD
    assert s.calls == []
