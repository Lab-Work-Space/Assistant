"""Self-tool offer and handler re-check (TASK-088 T88-23, spec 3.6). Deny / +self_x reverse is the TASK-087 path."""
import dataclasses
import logging
import sqlite3
import sys
from urllib.parse import quote

from core.interfaces import ToolResult
from core.config import PROJECT_ROOT

log = logging.getLogger(__name__)


class SelfTools:
    """ctx.selftools: initial(persona, text) is wired by the engine after reminders; the engine's deny filter runs afterwards."""

    def __init__(self, settings, get_backend, specs):
        self.settings, self.get_backend, self._specs = settings, get_backend, list(specs)
        self.specs = [dataclasses.replace(s, handler=self._guard(s.name, s.handler)) for s in self._specs]

    def _wants(self, persona, name: str) -> bool:
        if name.startswith("self_prj"):  # G2T096-03: its argument names were steered by web text; outside a project only by exact name
            return name in persona.tools
        return persona.id == "praw" or name in persona.tools or "self_*" in persona.tools  # bare "*" never counts

    def _allowed(self, persona, name: str) -> bool:
        return (not self.settings.is_disabled(persona.id) and self._wants(persona, name)
                and name not in getattr(persona, "deny", ()))

    async def initial(self, persona, text: str) -> list:
        try:
            if (self.specs and await self.settings.self_enabled("tools.self.enabled") and self.get_backend() is not None
                    and sys.platform != "darwin"):
                return [s for s in self.specs if self._allowed(persona, s.name)]
        except Exception as e:
            log.warning("selftools.offer_failed %s", type(e).__name__)
        return []

    async def for_project(self, persona) -> list:
        """Every self tool for a project round, whatever the persona lists; a block (`deny`) still counts."""
        everyone = dataclasses.replace(persona, tools=tuple(s.name for s in self.specs)) if dataclasses.is_dataclass(persona) else persona
        return await self.initial(everyone, "")

    def _guard(self, name, handler):
        async def run(ctx, args):
            try:
                if not await self.settings.self_enabled("tools.self.enabled"):
                    return ToolResult(ok=False, error="tool_disabled")
                if sys.platform == "darwin" or self.get_backend() is None:
                    return ToolResult(ok=False, error="sandbox_unavailable")
                if not (self._allowed(ctx.agent, name) or (ctx.trigger == "project_task" and not self.settings.is_disabled(ctx.agent.id)
                                                           and name not in getattr(ctx.agent, "deny", ()))):
                    return ToolResult(ok=False, error="tool_not_allowed")
            except Exception:
                return ToolResult(ok=False, error="tool_disabled")
            return await handler(ctx, args)
        return run


def _trusted(path, wlog=None):
    """Names a Founder read (table self_tool_trust). Any error: nobody is trusted, every tool gets plain text."""
    try:
        con = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=5)
        try:
            return frozenset(r[0] for r in con.execute("SELECT name FROM self_tool_trust"))
        finally:
            con.close()
    except Exception as e:
        try:
            wlog.write_log("selftools", "self_tool.trust_unavailable", level="WARNING", error=type(e).__name__)
        except Exception:
            pass
        return frozenset()


def init(ctx) -> None:
    try:
        from core.sandbox import get_backend
        from core.selftools import discovery
        from core.selftools.runner import make_handler_factory
        if ctx.tools is None or ctx.settings is None:
            return
        def gb():
            return get_backend(ctx.config)
        if sys.platform.startswith("linux"):
            from core.sandbox import cgroup
            cgroup.setup()  # once; on failure every self call is refused with sandbox_unavailable (one ERROR log), nothing else changes
        taken = {s for s in ctx.tools._tools}
        specs = discovery.discover(PROJECT_ROOT, ctx.log, make_handler_factory(gb, ctx.log), taken,
                                    trusted=_trusted(ctx.config.database_path, ctx.log))
        st = SelfTools(ctx.settings, gb, specs)
        for s in st.specs:
            ctx.tools.register(s)
        ctx.selftools = st
    except Exception as e:
        ctx.selftools = None
        log.warning("selftools.init_failed %s", type(e).__name__)
