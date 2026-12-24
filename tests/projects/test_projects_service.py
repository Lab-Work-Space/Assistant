"""T94-09: the shared Projects object (spec 9.3)."""
from types import SimpleNamespace

from core.projects.service import CALLS_MAX, FAILS_MAX, ROUNDS_MAX, Projects


class Settings:
    def __init__(self, v):
        self.v = v

    async def get(self, key):
        assert key == "projects.enabled"
        return self.v


class Log:
    def __init__(self):
        self.rows = []

    def write_log(self, system, message, level="INFO", **f):
        self.rows.append((system, message, level, f))


async def test_enabled_wake_log_and_limits():
    log = Log()
    p = Projects(SimpleNamespace(settings=Settings("off"), log=log))
    assert not await p.enabled()
    p.ctx.settings.v = "on"
    assert await p.enabled()
    assert not p.event.is_set()
    p.wake()
    assert p.event.is_set()
    p.log("project.test", "WARNING", project=3)
    assert log.rows == [("projects", "project.test", "WARNING", {"project": 3})]
    assert (ROUNDS_MAX, CALLS_MAX, FAILS_MAX) == (12, 20, 8)
    assert p.repo is p.runner is p.surface is None
