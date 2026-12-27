"""Self-grow scheduler and daily run (TASK-089, spec 3.6): GrowRunner ticks every 60 s, claims one grow_runs row per day, runs Praw once."""
import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.growth.gaps import _is_protected, qualified
from core.interfaces import AgentRequest

TICK_S = 60
RECONCILE_EVERY = 5
PROMPT = Path(__file__).resolve().parents[2] / "prompts" / "_system" / "self-grow.md"
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
G3 = ("Grow run {day}: started {n} task(s): {codes}. Open access gaps: {m}. / "
      "รอบพัฒนาตัวเอง {day}: เริ่ม {n} งาน: {codes} ช่องว่างด้านสิทธิ์ที่ค้าง: {m}")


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

    async def _eligible(self) -> bool:
        db, gaps = self.ctx.db, self.ctx.gaps
        for g in await db.fetch("SELECT * FROM gaps WHERE group_id IS NULL AND tainted=0 AND source='agent' AND kind<>'access' AND created_at > "
                                "strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 days')"):
            if not _is_protected(g):
                return True
        for grp in await db.fetch("SELECT * FROM gap_groups WHERE status IN ('open','failed')"):
            if not await gaps.fix_owns(grp["signal_key"]) and qualified(
                    grp["kind"], grp["signal_key"] is not None, (await gaps.counted(grp["id"])).E2):
                return True
        return False

    async def run_once(self, day):
        ctx = self.ctx
        if sys.platform == "darwin":
            return "skipped", "not_configured", None
        praw = ctx.personas.get("praw") if getattr(ctx, "personas", None) else None
        if not all((getattr(ctx, "gaps", None), getattr(ctx, "engine", None), getattr(ctx, "sinks", None), praw)):
            return "failed", "not_configured", None
        if getattr(getattr(ctx, "loopguard", None), "global_rule", None) is not None:
            return "skipped", "paused", None
        try:
            text = PROMPT.read_text(encoding="utf-8")
        except OSError:
            text = ""
        if not text.strip():
            self._log("growth.self_grow.prompt_missing", "ERROR")
            return "failed", "prompt_missing", None
        cfg = ctx.config
        hq = ctx.bot.get_channel(cfg.approval_channel_id) if getattr(ctx, "bot", None) else None
        if hq is None:
            return "failed", "hq_unavailable", None
        if not await self._eligible():
            return "skipped", "nothing", None
        res = await ctx.engine.run(AgentRequest(
            agent_id="praw", trigger="self_grow", guild_id=cfg.discord_guild_id, channel_id=cfg.approval_channel_id, thread_id=None,
            human_user_id=None, human_actor=None, origin="discord", text="Start today's grow run.",
            tools_override=("gap_list", "gap_group", "code_task"), system_extra=text, sink=ctx.sinks.for_channel(hq, praw)))
        codes = [r["code"] for r in await ctx.db.fetch("SELECT code FROM gap_tasks WHERE origin='self_grow' AND day=?1 ORDER BY code", day)]
        m = await ctx.db.fetchval("SELECT count(*) FROM gaps g LEFT JOIN gap_groups p ON p.id=g.group_id WHERE g.tainted=0 AND g.kind='access' "
                                  "AND (p.id IS NULL OR p.status='open')")
        await ctx.gaps._post(cfg.approval_channel_id, "praw", G3.format(day=day, n=len(codes), codes=", ".join(codes) or "-", m=m))
        rid = getattr(res, "run_id", None)
        rid = rid if isinstance(rid, str) and re.fullmatch(r"[0-9a-f]{32}", rid) else None
        return ("done", "ok", rid) if res.ok else ("failed", "engine_error", rid)
