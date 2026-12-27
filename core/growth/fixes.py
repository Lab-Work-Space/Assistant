"""TASK-099 (spec 3, 4, 5): FixService. Takes the log signals, groups them, settles the known ones by rule and has Phupha sort
the rest (status "new"). Everything it logs is a "fix.*" event, which on_signal drops."""
import asyncio
import json
import os
import posixpath
import re
import threading
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.agents.untrusted import wrap_untrusted
from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.growth import fix_rules as R
from core.interfaces import AgentRequest
from core.projects.render import esc_card

SWITCH = "fixes.enabled"
TICK_S = 30
RETENTION_DAYS = 90
_NAMED = ("tool", "provider", "service")
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_FIND = "SELECT id, lines, site FROM fix_groups WHERE system=?1 AND event=?2 AND token=?3"

TRIAGE_HOUR_MAX = 6
BUDGET_MICRO = 5_000_000
TRIES_MAX, WAITS = 3, (60, 300)  # spec 5.3: failed runs; a reply off the pattern gets one more run
EXCERPT_MAX = 16_000
_REPLY = re.compile(r"(fault|outside|setting|notice): ([^\r\n]{5,300})")
_OPEN = "พบข้อผิดพลาดใหม่ในระบบ FG-{id}: {system} {event} ({token}) เกิดแล้ว {hits} ครั้ง ทีม IT กำลังดูอยู่"
_SAID = {"fault": ("triage", "ภูผาตรวจแล้ว: เป็นข้อผิดพลาดของโค้ด {}"),
         "setting": ("setting", "ภูผาตรวจแล้ว: ต้องแก้ที่การตั้งค่า ไม่ใช่โค้ด สิ่งที่ต้องเปลี่ยน: {}")}
_PARKED = "FG-{id} พักไว้ให้ Founder ดู เหตุผล: {why} สั่งให้ลองใหม่ได้ด้วย /fix retry id:{id}"
_WHY = {"triage_failed": "เรียกโมเดลไม่สำเร็จ", "triage_unclear": "ผลตรวจไม่ชัดเจน"}
_NO_PERSONA = "{name} ไม่พร้อมทำงาน งานแก้ข้อผิดพลาดจึงรออยู่"
# the triage rows of the current round: those after the last one that gave a verdict or parked the group
_ROUND = ("SELECT count(*) FROM fix_runs WHERE group_id=?1 AND role='triage' AND status=?2 AND rowid > COALESCE((SELECT max(rowid) "
          "FROM fix_runs WHERE group_id=?1 AND role='triage' AND (status='ok' OR error IN ('triage_failed','triage_unclear'))), 0)")


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _source_lines(rel: str) -> list | None:
    """The lines of a .py file under core/ or tools/ of the running checkout; no link anywhere in its path."""
    if not rel.endswith(".py") or rel.split("/")[0] not in ("core", "tools") or posixpath.normpath(rel) != rel:
        return None
    path = os.path.join(os.path.realpath(PROJECT_ROOT), rel)
    if os.path.realpath(path) != path or not os.path.isfile(path):
        return None
    try:
        return Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None


def excerpts(site: list, event: str) -> str:
    """Spec 5.2: 15 lines each way of every frame; without frames, up to 3 places of the quoted event, 12 lines each way."""
    spots = [(f["file"], f["line"], 15) for f in site]
    if not site:
        quoted = (f'"{event}"', f"'{event}'")
        for p in sorted(Path(PROJECT_ROOT, "core").rglob("*.py")):
            rel = p.relative_to(PROJECT_ROOT).as_posix()
            spots += [(rel, n, 12) for n, line in enumerate(_source_lines(rel) or (), 1) if any(q in line for q in quoted)]
            if len(spots) >= 3:
                break
        del spots[3:]
    out = []
    for rel, n, around in spots:
        if lines := _source_lines(rel):
            lo, hi = max(1, n - around), min(len(lines), n + around)
            out.append(f"# {rel}:{lo}-{hi}\n" + "\n".join(lines[lo - 1:hi]))
    return "\n\n".join(out)[:EXCERPT_MAX]


def _wrap(text: str, source: str) -> str:
    # the engine wraps the whole message again and escapes every "<": content keeps none, so only the host's edges read as edges
    return wrap_untrusted(re.sub("[<＜﹤]", "‹", re.sub("&(?=lt;)", "&amp;", text, flags=re.I)), source)


async def _post(tx, key: str, group_id, place: str, text: str, ping: bool = False) -> None:
    """One row of fix_posts (spec 15.1), sent by FixSurface; a key is posted once."""
    await tx.execute("INSERT INTO fix_posts (key, group_id, place, text, ping, nonce) VALUES (?1,?2,?3,?4,?5,?6) "
                     "ON CONFLICT (key) DO NOTHING", key, group_id, place, text[:1800], int(ping), uuid.uuid4().hex[:24])


class FixService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.own_runs: set = set()  # run ids of this service's own model runs; their log lines are not signals
        self._buf: deque = deque(maxlen=R.BUFFER_MAX)  # shortcut: up to one tick of counts is lost on a crash, store at once if counts ever matter
        self._seen: OrderedDict = OrderedDict()
        self._lock, self._tick_lock = threading.Lock(), asyncio.Lock()
        self._wake = asyncio.Event()
        self._loop = self._task = None
        self.surface = self._posting = None  # FixSurface, set by register_fix_commands
        self._busy: set = set()  # model runs in progress: one at a time, beside the tick
        self.now = lambda: datetime.now(timezone.utc)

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
        if self._task is None:  # first start of the process: a run still "running" died with the last one and uses no try
            await self.ctx.db.execute("UPDATE fix_runs SET status='cut' WHERE status='running'")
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
            if self.surface is not None and (self._posting is None or self._posting.done()):
                self._posting = asyncio.ensure_future(self.surface.drain())  # not awaited: no state waits for a post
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
            await self._triage()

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

    # ---- before every model run (spec 5.4, 11.3)
    async def spent_micro(self) -> int:
        return await self.ctx.db.fetchval(
            "SELECT COALESCE(SUM(u.cost_micro_usd), 0) FROM usage_events u WHERE u.day = ?1 AND "
            "(substr(u.ref, 1, 32) IN (SELECT run_id FROM fix_runs) OR u.ref IN (SELECT code FROM fix_tasks))",
            self.ctx.budget._day().isoformat())

    async def can_run(self, persona_id) -> str | None:
        """None, or why nothing may start now. The group waits and is looked at again next tick."""
        from core.code.service import fix_stopped  # lazy: the code service imports half the bot

        ctx = self.ctx
        if not await ctx.settings.self_enabled(SWITCH):
            return "switch_off"
        if await fix_stopped(ctx.db):
            return "stopped"
        if await self.spent_micro() >= BUDGET_MICRO:
            return "budget"
        if await ctx.budget.over_ceiling():
            return "ceiling"
        if getattr(getattr(ctx, "loopguard", None), "global_rule", None) is not None:
            return "loop_paused"
        persona = ctx.personas.get(persona_id)
        if persona is None or ctx.settings.is_disabled(persona_id):
            async with ctx.db.transaction() as tx:  # one ping per persona and day
                await _post(tx, f"persona:{persona_id}:{ctx.budget._day().isoformat()}", None, "hq",
                            _NO_PERSONA.format(name=persona.name if persona else persona_id), True)
            return "persona_missing"
        return None

    async def _request(self, role, persona_id, prompt_file, text, run_id) -> AgentRequest:
        ctx, cfg = self.ctx, self.ctx.config
        prompt = (PROJECT_ROOT / cfg.prompts_dir / "_system" / prompt_file).read_text(encoding="utf-8")
        return AgentRequest(
            agent_id=persona_id, model=ctx.personas.get(persona_id).model, trigger="log_fix", guild_id=cfg.discord_guild_id,
            channel_id=cfg.approval_channel_id, thread_id=None, human_user_id=None, human_actor=None, origin=ctx.surface,
            text=text, context=[], sink=ctx.sinks.null(), tools_override=(), system_extra=prompt, start_tainted=False,
            max_output_tokens=1024, timeout_s=300, run_id=run_id)

    # ---- triage (spec 5)
    async def _triage(self) -> None:
        if any(not t.done() for t in self._busy):
            return
        db, now = self.ctx.db, self.now()
        g = await db.fetchrow("SELECT * FROM fix_groups WHERE status='new' AND (next_at IS NULL OR next_at<=?1) "
                              "ORDER BY first_at, id LIMIT 1", _iso(now))
        if g is None or await db.fetchval("SELECT count(*) FROM fix_runs WHERE role='triage' AND started_at>?1",
                                          _iso(now - timedelta(hours=1))) >= TRIAGE_HOUR_MAX:
            return
        if await self.can_run("phupha"):
            return
        run_id = uuid.uuid4().hex
        await db.execute("INSERT INTO fix_runs (run_id, group_id, role, started_at) VALUES (?1,?2,'triage',?3)",
                         run_id, g["id"], _iso(now))
        self.own_runs.add(run_id)
        task = asyncio.create_task(self._run_triage(run_id, g))
        self._busy.add(task)
        task.add_done_callback(self._busy.discard)

    async def _run_triage(self, run_id, g) -> None:
        try:
            try:
                head = (f"system: {g['system']}\nevent: {g['event']}\nlevel: {g['level']}\ntoken: {g['token']}\n"
                        f"count: {g['hits']}\n")
                code = await asyncio.to_thread(excerpts, json.loads(g["site"]), g["event"])
                text = _wrap(head + "\n".join(json.loads(g["lines"])), "log") + "\n" + _wrap(code, "code")
                res = await self.ctx.engine.run(await self._request("triage", "phupha", "fix-triage.md", text, run_id))
                error, reply = None if res.ok else res.error or "run_failed", res.text
            except Exception as e:
                error, reply = type(e).__name__, ""
            if await self._settle(run_id, g["id"], error, reply):
                self._wake.set()  # the next group does not wait for the tick
        except Exception as e:
            self._log("fix.run_failed", "WARNING", id=g["id"], error=type(e).__name__)

    async def _settle(self, run_id, gid, error, reply) -> bool:
        """Ends the run row and moves the group, in one transaction. False: cut, no try used."""
        m = None if error else _REPLY.fullmatch(reply.strip())
        status = "cut" if error in ("restarting", "loop_paused") else "failed" if error else "ok" if m else "bad_reply"
        parked = None
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("UPDATE fix_runs SET status=?2, error=?3 WHERE run_id=?1 AND status='running' RETURNING 1",
                                     run_id, status, error and error[:60]) or status == "cut":
                return False
            g = await tx.fetchrow("SELECT * FROM fix_groups WHERE id=?1 AND status='new'", gid)
            if g is None:  # dismissed meanwhile: the result is dropped
                return True
            n = await tx.fetchval("SELECT count(*) FROM fix_runs WHERE group_id=?1 AND role='triage'", gid)
            opened = _OPEN.format(**g)
            if m:
                verdict, why = m[1], mask_secrets(m[2])
                await tx.execute(
                    f"UPDATE fix_groups SET status=?2, verdict=?3, settled_by=?4, reason=?5, next_at=NULL, updated_at={_NOW} "
                    "WHERE id=?1", gid, "fault" if verdict == "fault" else "settled", verdict,
                    None if verdict == "fault" else "triage", why[:400])
                if verdict in _SAID:
                    key, said = _SAID[verdict]
                    await _post(tx, f"{gid}:open", gid, "open", opened)
                    await _post(tx, f"{gid}:{key}:{n}", gid, "thread", said.format(esc_card(why, 600)))
            else:
                tries = await tx.fetchval(_ROUND, gid, status)
                if tries >= (TRIES_MAX if error else 2):
                    parked = "triage_failed" if error else "triage_unclear"
                    await tx.execute("UPDATE fix_runs SET error=?2 WHERE run_id=?1", run_id, parked)
                    await tx.execute(f"UPDATE fix_groups SET status='parked', park_reason=?2, next_at=NULL, updated_at={_NOW} "
                                     "WHERE id=?1", gid, parked)
                    await _post(tx, f"{gid}:open", gid, "open", opened)
                    await _post(tx, f"{gid}:parked:{n}", gid, "thread", _PARKED.format(id=gid, why=_WHY[parked]), True)
                elif error:
                    await tx.execute(f"UPDATE fix_groups SET next_at=?2, updated_at={_NOW} WHERE id=?1",
                                     gid, _iso(self.now() + timedelta(seconds=WAITS[tries - 1])))
        if error:
            self._log("fix.run_failed", "WARNING", id=gid, error=error)
        if m:
            self._log("fix.triaged", id=gid, status=m[1])
        elif parked:
            self._log("fix.parked", id=gid, reason=parked)
        return True

    # ---- retention (spec 2.3)
    async def sweep(self) -> None:
        cut = f"strftime('%Y-%m-%dT%H:%M:%fZ','now','-{RETENTION_DAYS} days')"
        async with self.ctx.db.transaction() as tx:
            # the newest group stays: its id is part of a test file name
            await tx.execute(f"DELETE FROM fix_groups WHERE status IN ('settled','live','dismissed') AND last_at < {cut} "
                             "AND id < (SELECT max(id) FROM fix_groups)")
            await tx.execute(f"DELETE FROM fix_posts WHERE status IN ('sent','gone') AND created_at < {cut}")
