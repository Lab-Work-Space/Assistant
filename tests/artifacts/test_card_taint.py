"""TASK-077 G1T077-06: the approval card names a tainted source and marks a cut skill excerpt; the model cannot set the taint flag."""
import json

import pytest

from core.artifacts import service as svc_mod
from tests.artifacts.envhelp import PS, build_ready, make_env, tctx


@pytest.fixture
async def e(tmp_path, db):
    return await make_env(tmp_path, db)


def skill(body: str) -> dict:
    return {"SKILL.md": f"---\nname: demo\ndescription: how to demo\n---\n{body}\n"}


async def card_text(e, code):
    return (await e.ctx.db.fetchrow("SELECT a.summary FROM approvals a JOIN artifact_versions v ON v.approval_id=a.id WHERE v.code=?1", code))["summary"]


async def test_tainted_request_shows_the_source_line_and_untainted_does_not(e):
    code = await build_ready(e, typ="skill", files=skill("Do the demo."), tainted=True)
    assert svc_mod.TAINT_LINE in await card_text(e, code)
    assert json.loads((await e.ctx.db.fetchrow("SELECT needs FROM artifact_versions WHERE code=?1", code))["needs"]) == {"_tainted": True}
    assert "needs" in e.jobs.q[-1][1] and "_tainted" not in e.jobs.q[-1][1]["needs"]  # the builder never sees the flag
    code2 = await build_ready(e, name="other", typ="skill", files={"SKILL.md": "---\nname: other\ndescription: d\n---\nDo it.\n"})
    assert svc_mod.TAINT_LINE not in await card_text(e, code2)


async def test_long_skill_body_gets_the_cut_marker_and_short_one_does_not(e):
    code = await build_ready(e, typ="skill", files=skill("x" * 4096))
    text = await card_text(e, code)
    assert text.count(svc_mod.CUT_MARK) == 1 and text.rstrip().endswith(svc_mod.CUT_MARK) and len(text) <= svc_mod.CARD_MAX
    code2 = await build_ready(e, name="short", typ="skill", files={"SKILL.md": "---\nname: short\ndescription: d\n---\nTiny body.\n"})
    t2 = await card_text(e, code2)
    assert "Tiny body." in t2 and svc_mod.CUT_MARK not in t2


async def test_model_cannot_set_the_taint_flag_through_needs(e):
    r = await e.svc.request(tctx(PS["praw"]), {"type": "skill", "name": "demo", "purpose": "purpose of the artifact", "needs": {"_tainted": True}})
    assert r.error == "artifact_refused:invalid_args"
    assert e.jobs.q == []
