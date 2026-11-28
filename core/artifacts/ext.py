"""Extension entry (TASK-050): builds ArtifactService, wires ToolHost behind the 2A gateway. Fails soft (not REQUIRED)."""
import asyncio
import logging
import os

log = logging.getLogger(__name__)
VERIFY_EVERY_S = 3600


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.artifacts = None
        log.warning("artifacts.init_failed %s", type(e).__name__)


def _init(ctx) -> None:
    from core.approvals.service import make_generic_handler
    from core.artifacts.service import ArtifactService
    from core.artifacts.toolhost import CompositeHost, ToolHost
    from core.interfaces import JobKind

    if ctx.approvals is None or ctx.tools is None or ctx.settings is None or ctx.db is None:
        return
    svc = ArtifactService(ctx)
    svc.generic = make_generic_handler(ctx)
    gw = ctx.mcp
    if gw is not None:
        th = ToolHost(svc.store, svc.backend, gw.policies, ctx.log, environ=os.environ, on_changed=svc.on_changed)
        svc.toolhost = th
        gw.host = CompositeHost(gw.host, th)
        gw.artifacts = svc
    for s in svc._specs:
        ctx.tools.register(s)
    ctx.approvals.register_handler("artifact_enable", svc.on_decision)
    if ctx.jobs is not None:
        if svc.backend is not None:
            ctx.jobs.register_kind(JobKind("artifact_build", 3600, env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"),
                                           on_done=svc.on_build_done))
        if hasattr(ctx.jobs, "add_sweep"):
            ctx.jobs.add_sweep(svc.sweep)
    ctx.artifacts = svc
    orig_recover, orig_stop = ctx.approvals.recover, ctx.approvals.stop
    state = {"task": None}

    async def hourly():
        while True:
            await asyncio.sleep(VERIFY_EVERY_S)
            try:
                await svc.verify_all()
            except Exception as e:
                log.warning("artifacts.verify_failed %s", type(e).__name__)

    async def recover():
        await orig_recover()
        if state["task"] is None:
            state["task"] = asyncio.ensure_future(hourly())
            await svc.recover()

    async def stop():
        if state["task"]:
            state["task"].cancel()
        await orig_stop()

    ctx.approvals.recover, ctx.approvals.stop = recover, stop
