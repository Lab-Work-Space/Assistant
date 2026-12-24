"""The shared Projects object (spec 9.3): `ctx.projects`. `ext.py` fills the parts; nothing here talks to a model."""
import asyncio
from typing import Protocol

ROUNDS_MAX, STALE_MAX, RETURNS_MAX, REJECTS_MAX, CI_MAX, CALLS_MAX, FAILS_MAX = 12, 3, 2, 2, 2, 20, 8


class Surface(Protocol):
    async def post_card(self, card: dict) -> int: ...              # approve: report file; call: args.json; goal: goal.txt
    async def close_card(self, card: dict) -> None: ...            # best effort: removes the buttons
    async def status(self, project_id: int) -> None: ...
    async def say(self, thread_id: int, text: str, mention: bool = False) -> None: ...
    async def say_file(self, thread_id: int, name: str, data: bytes, text: str) -> None: ...
    async def task_thread(self, project: dict, task: dict) -> int: ...   # falls back to the project thread


class Projects:                       # ctx.projects; ext.py fills the parts
    def __init__(self, ctx):
        self.ctx, self.event = ctx, asyncio.Event()  # the runner waits on `event`; any state change sets it
        self.repo = self.cost = self.docs = self.report = self.rounds = self.outside = None
        self.codewatch = self.closing = self.runner = self.surface = None

    async def enabled(self) -> bool:
        return await self.ctx.settings.get("projects.enabled") == "on"

    def wake(self) -> None:
        self.event.set()

    def log(self, event: str, level: str = "INFO", **ids) -> None:
        self.ctx.log.write_log("projects", event, level, **ids)
