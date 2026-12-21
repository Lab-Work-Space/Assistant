"""Self-grow scheduler and daily run (TASK-089, spec 3.6): GrowRunner ticks every 60 s, claims one grow_runs row per day, runs Praw once."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

TICK_S = 60
RECONCILE_EVERY = 5
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"


class GrowRunner:
    def __init__(self, ctx):
        self.ctx = ctx
        self._lock, self._n, self._task = asyncio.Lock(), 0, None
        self.clock = datetime.now  # tests replace it

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("growth", event, level, **f)

    async def start(self) -> None:
        await self.ctx.db.execute(f"UPDATE grow_runs SET status='failed', reason='interrupted', finished_at={_NOW} WHERE status='running'")
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("growth.self_grow.tick_failed", "WARNING", error=type(e).__name__)
            await asyncio.sleep(TICK_S)

    async def tick(self) -> None:
        if self._lock.locked():  # non-blocking: a tick in progress owns the day
            return
        async with self._lock:
            ctx, gaps = self.ctx, self.ctx.gaps
            self._n += 1
            if gaps is not None and self._n % RECONCILE_EVERY == 0:
                await gaps.reconcile(daily=False)
            now = self.clock(ZoneInfo(getattr(ctx.config, "app_timezone", "Asia/Bangkok")))
            h = await ctx.settings._int("growth.self_grow.hour")
            if not 0 <= h <= 23:
                self._log("growth.self_grow.bad_hour", "WARNING")
                h = 3
            if now.hour < h or gaps is None or not await gaps._on():
                return
            day = now.date().isoformat()
            if await ctx.db.fetchval("INSERT INTO grow_runs (day) VALUES (?1) ON CONFLICT (day) DO NOTHING RETURNING day", day) is None:
                return
            try:
                status, reason, run_id = await self.run_once(day)
            except Exception as e:
                status, reason, run_id = "failed", "run_failed", None
                self._log("growth.self_grow.run_failed", "ERROR", error=type(e).__name__)
            await ctx.db.execute(f"UPDATE grow_runs SET status=?2, reason=?3, run_id=?4, finished_at={_NOW} WHERE day=?1", day, status, reason, run_id)
            await gaps.reconcile(daily=True)

    async def run_once(self, day):  # T89-28 fills this in
        return "skipped", "nothing", None
