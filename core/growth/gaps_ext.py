"""Extension entry (TASK-089, spec 3.2/3.6/3.12): builds GapService, registers its tools and hooks, starts GrowRunner. Fails soft (not REQUIRED)."""
import asyncio
import logging

log = logging.getLogger(__name__)


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.gaps = None
        log.warning("gap.init_failed %s", type(e).__name__)


def _refusal(G, S) -> str | None:
    for bad, why in ((G.GROW_OPEN_MAX >= S.SELF_OPEN_MAX, "GROW_OPEN_MAX"), (G.GROW_DAY_MAX > S.SELF_DAY_MAX, "GROW_DAY_MAX"),
                     (not 1 <= G.GROW_SIGNAL_DAY_MAX <= G.GROW_DAY_MAX, "GROW_SIGNAL_DAY_MAX"), (G.GROUP_ATTEMPTS_MAX < 1, "GROUP_ATTEMPTS_MAX"),
                     (G.RETENTION_DAYS < 1, "RETENTION_DAYS"), (not 0.5 <= G.CORROBORATE_MIN <= 1.0, "CORROBORATE_MIN")):
        if bad:
            return why
    return None


def _init(ctx) -> None:
    from core.code import service as S
    from core.growth import gaps as G
    from core.growth.selfgrow import GrowRunner

    if ctx.gaps is not None or ctx.tools is None or ctx.settings is None or ctx.db is None or ctx.log is None:
        return  # second init: hooks already installed
    why = _refusal(G, S)
    if why:
        ctx.gaps = None
        ctx.log.write_log("gaps", "gap.init_refused", "ERROR", reason=why)
        return
    svc = G.GapService(ctx)
    for s in (svc.report_spec, svc.list_spec, svc.group_spec):
        ctx.tools.register(s)
    ctx.tools.on_fail = svc.on_tool_fail
    ctx.log.signal = svc.on_log
    if hasattr(ctx.jobs, "add_sweep"):
        ctx.jobs.add_sweep(svc.sweep)
    ctx.gaps = svc
    _fixes(ctx)
    if ctx.approvals is None:
        return
    orig, state = ctx.approvals.recover, {"done": False}

    async def recover():
        await orig()
        if state["done"]:
            return
        state["done"] = True
        svc._loop = asyncio.get_running_loop()
        mcp_names = set(getattr(getattr(ctx, "mcp", None), "_specs", None) or ())
        svc._builtin = frozenset(n for n in ctx.tools._tools if n not in mcp_names and n != "mcp_use" and n not in G.TOOL_EXCLUDE
                                 and not n.startswith("self_"))
        if ctx.surface == "discord":
            if ctx.fixes is not None:
                try:
                    await ctx.fixes.start()
                except Exception as e:
                    _no_fixes(ctx, e)
            await GrowRunner(ctx).start()

    ctx.approvals.recover = recover


def _fixes(ctx) -> None:
    """TASK-099: the fix service and its log hook. A failure here leaves the bot as it is without them."""
    try:
        from core.growth.fixes import FixService

        ctx.fixes = FixService(ctx)
        if hasattr(ctx.jobs, "add_sweep"):
            ctx.jobs.add_sweep(ctx.fixes.sweep)
        ctx.log.fix = ctx.fixes.on_signal
    except Exception as e:
        _no_fixes(ctx, e)


def _no_fixes(ctx, e) -> None:
    ctx.fixes = ctx.log.fix = None
    log.warning("fix.init_failed %s", type(e).__name__)
