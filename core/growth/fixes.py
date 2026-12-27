"""TASK-099 (spec 3, 4): FixService. Takes the log signals, groups them, settles the known ones by rule and leaves the rest
in status "new" for triage. Everything it logs is a "fix.*" event, which on_signal drops."""
import asyncio
import json
import threading
from collections import OrderedDict, deque

from core.growth import fix_rules as R

SWITCH = "fixes.enabled"
TICK_S = 30
RETENTION_DAYS = 90
_NAMED = ("tool", "provider", "service")
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_FIND = "SELECT id, lines, site FROM fix_groups WHERE system=?1 AND event=?2 AND token=?3"


class FixService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.own_runs: set = set()  # run ids of this service's own model runs; their log lines are not signals
        self._buf: deque = deque(maxlen=R.BUFFER_MAX)  # shortcut: up to one tick of counts is lost on a crash, store at once if counts ever matter
        self._seen: OrderedDict = OrderedDict()
        self._lock, self._tick_lock = threading.Lock(), asyncio.Lock()
        self._wake = asyncio.Event()
        self._loop = self._task = None

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("fixes", event, level, **f)

    # ---- the hook (any thread: never blocks, never raises, never logs)
    def on_signal(self, sig) -> None:
        try:
            if sig.event.startswith("fix.") or sig.fields.get("run") in self.own_runs:
                return
            fields = {k: "<text>" if k in _NAMED and v != "<text>" and not self._registered(k, v) else v
                      for k, v in sig.fields.items() if k != "run"}
            sig = sig._replace(fields=fields)
            key = R.key_of(sig)
            with self._lock:
                self._buf.append(sig)
                fresh = key not in self._seen
                if fresh:
                    self._seen[key] = None
                    if len(self._seen) > R.BUFFER_MAX:
                        self._seen.popitem(last=False)
            if fresh and self._loop is not None:
                self._loop.call_soon_threadsafe(self._wake.set)
        except Exception:
            pass

    def _registered(self, name, value) -> bool:
        """Spec 4.1: a model or another server chooses these names, so only one known to this process is kept."""
        ctx = self.ctx
        if name == "tool":
            return ctx.tools is not None and value in ctx.tools._tools and value not in getattr(ctx.mcp, "_specs", ())
        if name == "provider":
            return value in ctx.providers or value == getattr(ctx.config, "stt_provider", None)
        return ctx.mcp is not None and ctx.mcp.host.config(value) is not None

    # ---- the runner
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)
            try:
                await asyncio.wait_for(self._wake.wait(), TICK_S)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        async with self._tick_lock:
            with self._lock:
                signals = list(self._buf)
                self._buf.clear()
            # the watch of spec 10.2 reads `signals` here, before intake, whether the switch is on or off
            if signals and await self.ctx.settings.self_enabled(SWITCH):
                await self._intake(signals)

    async def _intake(self, signals) -> None:
        keys: dict = {}
        for s in signals:
            keys.setdefault(R.key_of(s), []).append(s)
        for (system, event, token), group in keys.items():
            try:
                await self._store(system, event, token, group)
            except Exception as e:  # one refused row never drops the others
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)

    async def _store(self, system, event, token, group) -> None:
        first = group[0]
        base = token.partition(":")[0]
        rule = R.rule_of(first, base)
        if rule:
            token = base  # a settled group does not split by place
        frames = next((s.frames for s in reversed(group) if s.frames), ())
        site = json.dumps([{"file": f.file[:160], "func": f.func[:80], "line": f.line} for f in frames])
        lines = [R.line_of(s) for s in group[-R.LINES_KEPT:]]
        start, last = min(s.at for s in group), max(s.at for s in group)
        new_id = None
        async with self.ctx.db.transaction() as tx:
            row = await tx.fetchrow(_FIND, system, event, token)
            # rule-settled rows have their own cap and overflow row: they must neither use up the places of real faults nor swallow them
            if row is None and await tx.fetchval(
                    "SELECT count(*) FROM fix_groups WHERE system=?1 AND event=?2 AND token NOT IN ('other','other.settled') "
                    "AND (settled_by IS 'rule')=?3", system, event, int(bool(rule))) >= R.TOKENS_MAX:
                token = "other.settled" if rule else "other"
                row = await tx.fetchrow(_FIND, system, event, token)
            if row is None:
                new_id = await tx.fetchval(
                    "INSERT INTO fix_groups (system, event, token, level, status, verdict, settled_by, reason, hits, site, lines, "
                    "first_at, last_at) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13) RETURNING id",
                    system, event, token, first.level, "settled" if rule else "new", rule and rule[0], "rule" if rule else None,
                    f"rule {rule[1]}" if rule else None, len(group), site, json.dumps(lines), start, last)
            else:
                await tx.execute(
                    f"UPDATE fix_groups SET hits=hits+?2, last_at=max(last_at, ?3), lines=?4, site=?5, updated_at={_NOW} WHERE id=?1",
                    row["id"], len(group), last, json.dumps((json.loads(row["lines"]) + lines)[-R.LINES_KEPT:]),
                    site if frames else row["site"])
        if new_id is not None:
            self._log("fix.group_new", id=new_id, count=len(group))

    # ---- retention (spec 2.3)
    async def sweep(self) -> None:
        cut = f"strftime('%Y-%m-%dT%H:%M:%fZ','now','-{RETENTION_DAYS} days')"
        async with self.ctx.db.transaction() as tx:
            # the newest group stays: its id is part of a test file name
            await tx.execute(f"DELETE FROM fix_groups WHERE status IN ('settled','live','dismissed') AND last_at < {cut} "
                             "AND id < (SELECT max(id) FROM fix_groups)")
            await tx.execute(f"DELETE FROM fix_posts WHERE status IN ('sent','gone') AND created_at < {cut}")
