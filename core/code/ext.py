"""Extension entry (TASK-060): builds CodeService, registers the code_task tool and job kind. Fails soft (not REQUIRED)."""
import asyncio
import logging

log = logging.getLogger(__name__)


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.code = None
        log.warning("code.init_failed %s", type(e).__name__)


def _init(ctx) -> None:
    from core.code import git
    from core.code.service import CodeService
    from core.interfaces import JobKind

    if ctx.tools is None or ctx.settings is None or ctx.db is None or ctx.jobs is None:
        return
    svc = CodeService(ctx, git_ok=git.version_ok())  # logs ERROR code.git_unsupported when too old; the tool then says not_configured
    for s in svc._specs:
        ctx.tools.register(s)
    if svc.backend is not None:
        ctx.jobs.register_kind(JobKind("code_task", 3600, env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"),
                                       on_done=svc.on_job_done))
    if hasattr(ctx.jobs, "add_sweep"):
        ctx.jobs.add_sweep(svc.sweep)
    ctx.code = svc
    if ctx.approvals is None:
        return
    orig = ctx.approvals.recover
    state = {"done": False}

    async def recover():
        await orig()
        if not state["done"]:
            state["done"] = True
            await svc.recover()
            svc.start_watch()  # spec 3.5: first tick right after recover

    ctx.approvals.recover = recover
