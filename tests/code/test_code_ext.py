"""Wiring: core.code.ext, AppContext.code, extension order, engine offers code_task via ctx.code.initial."""
import types

from core.agent_tools.registry import Registry
from core.extensions import EXTENSIONS
from core.interfaces import AppContext, ToolSpec
from tests.code.test_code_service import FakeBackend, Jobs
from tests.test_agent_engine import C, Sink, T, U, make, req
from tests.test_mcp_gateway import ELog
from core.interfaces import StreamEvent


def test_extension_order():
    assert EXTENSIONS.index("core.code.ext") == EXTENSIONS.index("core.artifacts.ext") + 1
    assert AppContext.__dataclass_fields__["code"].default is None


def test_ext_registers_tool_job_kind_sweep_and_recover(tmp_path, monkeypatch):
    from core.code import ext, git, service
    monkeypatch.setattr(git, "version_ok", lambda: True)
    kinds, sweeps = [], []
    jobs = types.SimpleNamespace(register_kind=kinds.append, add_sweep=sweeps.append)

    async def orig():
        return None
    cfg = types.SimpleNamespace(database_path=str(tmp_path / "data" / "emp.db"))
    log = ELog()
    ctx = AppContext(config=cfg, log=log, db=object(), personas=None, surface="cli", approver_policy=None, tools=Registry(log),
                     settings=object(), jobs=jobs, approvals=types.SimpleNamespace(recover=orig, stop=orig))
    monkeypatch.setattr(service, "get_backend", lambda: FakeBackend(tmp_path))
    ext.init(ctx)
    assert ctx.code is not None and ctx.code.git_ok is True
    assert [t.name for t in ctx.tools.for_agent(types.SimpleNamespace(id="x", tools=("*",)), ["code_task"])] == ["code_task"]
    (k,) = kinds
    assert (k.name, k.timeout_s, k.env_secrets, k.env_pick) == ("code_task", 3600, (), ("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"))
    assert k.on_done == ctx.code.on_job_done and sweeps == [ctx.code.sweep] and ctx.approvals.recover is not orig


def test_ext_fails_soft(tmp_path, monkeypatch):
    from core.code import ext, service
    monkeypatch.setattr(service, "get_backend", lambda: 1 / 0)
    log = ELog()
    ctx = AppContext(config=types.SimpleNamespace(database_path="x"), log=log, db=object(), personas=None, surface="cli", approver_policy=None,
                     tools=Registry(log), settings=object(), jobs=types.SimpleNamespace())
    ext.init(ctx)
    assert ctx.code is None


async def test_engine_offers_code_task_when_service_returns_it():
    spec = ToolSpec("code_task", "d", {"type": "object", "additionalProperties": False, "properties": {}}, None, override_only=True)
    seen = []

    class Code:
        async def initial(self, persona, text):
            seen.append(text)
            return [spec]
    eng, ctx, ad, log = make([[T("ok"), U(), StreamEvent("done", stop_reason="end")]])
    ctx.code = Code()
    r = await eng.run(req(Sink(), text="make a PR"))
    assert r.ok and seen == ["make a PR"]
    assert "code_task" in str(ad.calls[0].get("tools"))
