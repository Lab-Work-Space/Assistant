"""Extension entry (TASK-061): builds BuiltinTools, registers the override-only specs, cleans toolruns/. Fails soft."""
import logging

log = logging.getLogger(__name__)


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.tools_builtin = None
        log.warning("tools.init_failed %s", type(e).__name__)


def _init(ctx) -> None:
    from core.tools_builtin import run
    from core.tools_builtin.service import BuiltinTools

    if ctx.tools is None or ctx.settings is None or ctx.db is None:
        return
    svc = BuiltinTools(ctx)
    run.cleanup()  # startup: nothing survives a restart (D5)
    for s in (*svc._specs.values(), svc.use_spec):  # use_spec: TASK-078 tool_use, registered once
        ctx.tools.register(s)
    ctx.tools_builtin = svc
    if getattr(ctx, "approvals", None) is not None and "screen_capture" in svc.tools:
        try:  # G065-10: its own try, so a failing registration never switches off the other built-ins
            mod = svc.tools["screen_capture"][1]
            ctx.approvals.register_handler("screen_capture", lambda row: mod.on_decision(svc, row))
        except Exception as e:
            log.warning("tools.handler_register_failed %s", type(e).__name__)
    try:  # TASK-083: its own try (G065-10 pattern), so a failing library never switches off the other built-ins
        from core.library.service import LibraryService
        ctx.library = LibraryService(ctx)
    except Exception as e:
        ctx.library = None
        log.warning("library.init_failed %s", type(e).__name__)
