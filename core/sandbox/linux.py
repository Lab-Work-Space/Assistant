"""Linux backend stub (spec 11.12.3, built later). D7: unavailable means artifacts stay disabled."""
from core.sandbox import SandboxUnavailable


class LinuxBackend:
    name = "linux"

    def available(self) -> bool:
        return False

    async def wrap(self, spec, cmd, args, env):
        raise SandboxUnavailable("sandbox_unavailable")
