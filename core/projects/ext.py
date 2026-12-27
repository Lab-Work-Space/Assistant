"""Extension entry (TASK-094, spec 9.11): builds ctx.projects, registers its tools, starts the runner. Fails soft (not REQUIRED)."""


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.projects = None
        if ctx.log is not None:
            ctx.log.write_log("projects", "project.init_failed", "ERROR", step="init", error=type(e).__name__)


def _init(ctx) -> None:
    from core.agent_tools.project import make_project_tools
    from core.projects.closing import Closing
    from core.projects.codewatch import CodeWatch
    from core.projects.cost import Cost
    from core.projects.docs import Docs
    from core.projects.lensflow import LensFlow
    from core.projects.outside import Outside
    from core.projects.repo import ProjectRepo
    from core.projects.report import Report
    from core.projects.rounds import Rounds
    from core.projects.runner import Runner
    from core.projects.service import Projects
    from core.projects.toolbuild import ToolBuild

    if ctx.projects is not None or any(getattr(ctx, n) is None for n in ("tools", "settings", "db", "engine", "threads", "approvals")):
        return  # second init: hooks already installed
    px = Projects(ctx)
    px.repo = ProjectRepo(ctx.db, ctx.config.tasks_retention_days)
    px.cost, px.docs, px.report, px.rounds, px.outside = Cost(px), Docs(px), Report(px), Rounds(px), Outside(px)
    px.codewatch, px.closing, px.runner = CodeWatch(px), Closing(px), Runner(px)
    px.toolbuild, px.lensflow = ToolBuild(px), LensFlow(px)
    for s in make_project_tools(ctx):
        ctx.tools.register(s)
    if hasattr(ctx.jobs, "add_sweep"):
        ctx.jobs.add_sweep(px.repo.sweep)
    ctx.projects = px
    if ctx.surface != "discord":
        return
    orig, state = ctx.approvals.recover, {"done": False}

    async def recover():
        first, state["done"] = not state["done"], True
        if first:  # G1T094-10: before CodeService.recover, which is inside `orig`
            await px.runner.cancel_orphans()
        await orig()
        if not first:  # a Discord reconnect runs this again
            return
        from core.discord.project_cards import FORMS, DiscordSurface, make_project_handler, make_unhide
        app = ctx.sinks.app
        try:
            px.surface = DiscordSurface(app)
            await px.runner.start()
        except Exception as e:  # no button handler then: a click must not meet a card the recovery did not end (G1T094-14)
            px.surface = None
            px.log("project.init_failed", "ERROR", step="recover", error=type(e).__name__)
            return
        app.router.register("proj", make_project_handler(app), FORMS)
        app.listen("on_raw_message_edit", make_unhide(app))

    ctx.approvals.recover = recover
