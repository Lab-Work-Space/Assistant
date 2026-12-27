"""Extension entry (TASK-100 spec 16): builds ctx.docs, registers the tools and, once, starts the runner. Fails soft."""


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.docs = None
        if ctx.log is not None:
            ctx.log.write_log("docs", "docs.init_failed", "ERROR", step="init", error=type(e).__name__)


def _init(ctx) -> None:
    from core.docs.service import DocsService
    from core.docs.tools import make_docs_tools

    need = ("tools", "settings", "db", "approvals", "tools_builtin", "library")
    if ctx.docs is not None or any(getattr(ctx, n) is None for n in need):
        return  # second init: hooks already installed
    svc = DocsService(ctx)
    for spec in make_docs_tools(svc):
        ctx.tools.register(spec)
    ctx.docs = svc
    if ctx.surface != "discord":
        return
    orig, state = ctx.approvals.recover, {"done": False}

    async def recover():
        first, state["done"] = not state["done"], True
        await orig()
        if not first:  # a Discord reconnect runs this again
            return
        try:
            from core.discord.docs_cards import DocsSurface, make_docs_handler
            app = ctx.sinks.app
            await svc.start(DocsSurface(app))
            app.router.register("docs", make_docs_handler(app))
        except Exception as e:
            ctx.log.write_log("docs", "docs.init_failed", "ERROR", step="recover", error=type(e).__name__)

    ctx.approvals.recover = recover
