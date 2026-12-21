"""TASK-089 request path (T89-12..19): CodeService._request / start_grow with GrowStart. Fakes only."""
import inspect
import re
from pathlib import Path

from core.code import tools as T
from core.code.service import CodeService, GrowCtx, GrowStart
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_self_request import s, founder, ask, n, GOAL, OWNER  # noqa: F401  (fixtures)


async def test_request_has_no_grow_param_and_specs_pass_two_args(s):  # #31
    assert list(inspect.signature(CodeService.request).parameters) == ["self", "ctx", "args"]
    assert list(inspect.signature(CodeService.start_grow).parameters) == ["self", "gctx", "args", "grow"]
    seen = []

    async def fake(ctx, a):
        seen.append((ctx, a))

    s.svc.request = fake
    (spec,) = T.specs(s.svc)
    await spec.handler("c", {"x": 1})
    assert seen == [("c", {"x": 1})]
    src = Path(T.__file__).read_text()
    assert "start_grow" not in src and "_request" not in src


async def test_grow_ctx_works_where_toolctx_did(s):
    t = founder()
    g = GrowCtx(t.agent, t.trigger, t.human_actor, t.origin, t.human_user_id, t.channel_id, t.thread_id, False)
    gs = GrowStart("gap_build", 1, (1,), False, GOAL["goal"])
    r = await s.svc.start_grow(g, dict(GOAL), gs)
    await s.settle()
    assert r.ok or r.error.startswith("code_refused:")  # grow tx rules arrive in T89-13..15
