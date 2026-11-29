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
    for s in svc._specs.values():
        ctx.tools.register(s)
    ctx.tools_builtin = svc
