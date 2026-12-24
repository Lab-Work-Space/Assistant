"""Loop breaker (TASK-067): replaces spend and count caps for agent-to-agent turns.
Reads persona text in memory only to measure similarity; text is never logged or posted. Human turns are never blocked."""
import asyncio
import difflib
import json
import os
from collections import OrderedDict, deque
from pathlib import Path

AGENT_TRIGGERS = frozenset({"brainstorm_turn", "task_assigned"})
RULES = ("repeat", "human_gap", "spend")  # G067-05: notice text is built only from this fixed set
MAX_SCOPES, KEEP_TEXTS, SIM, WINDOW_S, POLL_S = 1024, 8, 0.90, 600, 15
_SEEDS = {"loop.repeat_max": 3, "loop.human_gap_turns": 0, "loop.spend_10min_cents": 1000}


def _norm(t: str) -> str:
    return " ".join(t.casefold().split())[:2000]


class _Scope:
    __slots__ = ("texts", "streak", "rule")

    def __init__(self):
        self.texts: deque[str] = deque(maxlen=KEEP_TEXTS)
        self.streak, self.rule = 0, None


class LoopGuard:
    # shortcut: in-memory state lost on restart, persist if restart loops matter
    def __init__(self, ctx):
        self.ctx = ctx
        self.notifier = None  # async (scope|None, rule) -> None, attached by the Discord layer
        self.global_rule: str | None = None
        self._scopes: OrderedDict[int, _Scope] = OrderedDict()
        self._wake = asyncio.Event()
        self._seen: dict[str, float] = {}  # job id -> last live meter cost (micro USD)
        self._told = False  # the 'jobs cancelled during the pause' notice goes out once per pause
        self._cancelled: set = set()  # running worker jobs already cancelled during the current global pause
        self._doomed: set = set()  # job ids queued at a global trip: cancelled when they start (G2T067-01)
        self._task: asyncio.Task | None = None

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("loop", event, level, **f)

    def _notify_change(self) -> None:
        old, self._wake = self._wake, asyncio.Event()
        old.set()

    def blocked(self, scope: int) -> bool:
        s = self._scopes.get(scope)
        return self.global_rule is not None or (s is not None and s.rule is not None)

    def scope_rule(self, scope: int) -> str | None:
        s = self._scopes.get(scope)
        return s.rule if s is not None else None

    def clear(self, scope: int, by: str) -> None:
        """Lift one scope's pause without a human (a brainstorm closing on repeat). The global pause stays."""
        s = self._scopes.get(scope)
        if s is not None and s.rule is not None:
            s.texts.clear()
            s.streak, s.rule = 0, None
            self._log("loop.resumed", "WARNING", scope=scope, by=by)
            self._notify_change()

    async def wait(self, scope: int) -> None:
        while self.blocked(scope):  # G067-02: scope OR global; human() and resume() wake it
            await self._wake.wait()

    def _get(self, scope: int) -> _Scope | None:
        s = self._scopes.get(scope)
        if s is None:
            if len(self._scopes) >= MAX_SCOPES:  # G067-03: never evict a paused scope (that would lose the pause)
                victim = next((k for k, v in self._scopes.items() if v.rule is None), None)
                if victim is None:
                    return None
                del self._scopes[victim]
            s = self._scopes[scope] = _Scope()
        self._scopes.move_to_end(scope)
        return s

    async def _int(self, key: str) -> int:
        try:
            return int(await self.ctx.settings._int(key))
        except Exception:
            return _SEEDS[key]

    async def after_turn(self, req, text: str) -> None:
        scope = req.thread_id or req.channel_id
        s = self._get(scope)
        if s is None:  # every slot holds a paused scope: stop everything rather than track nothing
            return await self._trip(None, "spend", req.agent_id, 0)
        if s.rule is None:
            rm, gap = await self._int("loop.repeat_max"), await self._int("loop.human_gap_turns")
            s.streak += 1
            t = _norm(text or "")
            if t and rm >= 2:
                hits = 0
                for old in s.texts:
                    m = difflib.SequenceMatcher(None, t, old, autojunk=False)
                    if m.quick_ratio() >= SIM and m.ratio() >= SIM:
                        hits += 1
                if hits >= rm - 1:
                    return await self._trip(scope, "repeat", req.agent_id, hits + 1)
            if t:
                s.texts.append(t)
            if gap and s.streak >= gap:
                return await self._trip(scope, "human_gap", req.agent_id, s.streak)
        await self.check_spend(req.agent_id)

    async def check_spend(self, agent: str = "") -> None:
        cents = await self._int("loop.spend_10min_cents")
        if cents and self.global_rule is None:
            spent = self.ctx.budget.recent_micro(WINDOW_S)
            if spent >= cents * 10_000:
                await self._trip(None, "spend", agent, spent // 10_000)

    async def pressure(self) -> bool:
        """Read-only: spend in the window is above half of the trip point (T94-05). Never trips."""
        cents = await self._int("loop.spend_10min_cents")
        return cents > 0 and self.ctx.budget.recent_micro(WINDOW_S) > cents * 5_000

    async def _trip(self, scope: int | None, rule: str, agent: str, value: int) -> None:
        if scope is None:
            if self.global_rule is not None:
                return
            self.global_rule = rule
        else:
            s = self._scopes.get(scope)
            if s is None or s.rule is not None:
                return
            s.rule = rule
            s.texts.clear()
        self._log("loop.tripped", "WARNING", scope=scope, rule=rule, agent=agent, value=int(value))
        if scope is None:
            await self._cancel_jobs()
        if self.notifier:
            try:
                await self.notifier(scope, rule)
            except Exception as e:
                self._log("loop.notice_failed", "ERROR", error=type(e).__name__)

    def human(self, scope: int) -> None:
        """A human posted in `scope`: reset R1/R2 and clear that scope's pause. The global pause stays."""
        s = self._scopes.get(scope)
        if s is not None and (s.rule is not None or s.streak or s.texts):
            was = s.rule is not None
            s.texts.clear()
            s.streak, s.rule = 0, None
            if was:
                self._log("loop.resumed", "WARNING", scope=scope, by="human")
                self._notify_change()

    async def resume(self, actor_ref: str) -> None:
        self.global_rule = None
        self._doomed.clear()
        self._cancelled.clear()
        self._told = False
        getattr(self.ctx.budget, "forgive", lambda: None)()
        for s in self._scopes.values():
            s.rule, s.streak = None, 0
            s.texts.clear()
        self._log("loop.resumed", "WARNING", scope="all", by=actor_ref)
        try:
            await self.ctx.db.execute("INSERT INTO audit_log (scope, ref, action, old_value, new_value, actor) "
                                      "VALUES ('setting', 'loop.resume', 'set', NULL, 'resume', ?1)", actor_ref)  # no migration: 'loop' is not an allowed audit scope
        except Exception as e:
            self._log("loop.audit_failed", "ERROR", error=type(e).__name__)
        self._notify_change()

    def status(self) -> dict:
        return {"global": self.global_rule, "scopes": {k: v.rule for k, v in self._scopes.items() if v.rule},
                "spent_micro": self.ctx.budget.recent_micro(WINDOW_S)}

    # ---- running worker jobs (owner decision, Gate 1 G067-01) -------------------------------------------------
    def _meter(self, kind: str, payload: dict) -> Path | None:
        try:
            if kind == "artifact_build":
                return Path(payload["build_root"]) / f"{payload['code']}.usage.json"
            from core.code import workspace as W
            if not W.CODE_RE.fullmatch(payload["code"]) or not os.path.isabs(payload["root"]):
                return None
            return Path(payload["root"]) / f"{payload['code']}.usage.json"  # same as W.paths(code).usage, from the job's own root
        except Exception:
            return None

    async def _running(self):
        return await self.ctx.db.fetch(
            "SELECT id, kind, payload FROM jobs WHERE status='running' AND kind IN ('artifact_build', 'code_task')")

    async def poll_jobs(self) -> None:
        """Adds the live meter-file growth of running worker jobs to the R3 window, then evaluates R3."""
        rows = await self._running()
        live = set()
        for r in rows:
            live.add(r["id"])
            if r["id"] in self._doomed or (self.global_rule is not None and r["id"] not in self._cancelled):
                # queued at the last global trip (G2T067-01) or started during the pause (G2T067-03)
                self._doomed.discard(r["id"])
                self._cancelled.add(r["id"])
                await self.ctx.jobs.cancel(r["id"])
                self._log("loop.job_cancelled", "WARNING", job=r["id"], kind=r["kind"])
                if not self._told and self.notifier:
                    self._told = True
                    try:
                        await self.notifier(None, "jobs_cancelled")
                    except Exception as e:
                        self._log("loop.notice_failed", "ERROR", error=type(e).__name__)
            try:
                pl = json.loads(r["payload"]) if isinstance(r["payload"], (str, bytes)) else r["payload"]
                p = self._meter(r["kind"], pl)
                cost = float(json.loads(p.read_text()).get("cost_micro_usd", 0)) if p else 0
            except Exception:
                continue
            delta = cost - self._seen.get(r["id"], 0)
            if delta > 0:
                self._seen[r["id"]] = cost
                self.ctx.budget.add_live(pl["code"], int(cost))
        for k in set(self._seen) - live:
            del self._seen[k]
        await self.check_spend("worker")

    async def _cancel_jobs(self) -> None:
        try:
            for r in await self.ctx.db.fetch("SELECT id, kind, status FROM jobs WHERE status IN ('running', 'queued') "
                                             "AND kind IN ('artifact_build', 'code_task')"):
                if r["status"] == "queued":  # G2T067-01: it would fill a freed slot; cancel it once running so its on_done still settles the build/task
                    self._doomed.add(r["id"])
                    continue
                self._cancelled.add(r["id"])
                await self.ctx.jobs.cancel(r["id"])
                self._log("loop.job_cancelled", "WARNING", job=r["id"], kind=r["kind"])
        except Exception as e:
            self._log("loop.job_cancel_failed", "ERROR", error=type(e).__name__)

    def start(self) -> None:
        try:
            self._task = asyncio.get_running_loop().create_task(self._watch())
        except RuntimeError:  # no loop yet (sync tests): R3 is still evaluated after every agent turn
            self._log("loop.watch_unavailable", "WARNING")

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(POLL_S)
            try:
                await self.poll_jobs()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("loop.poll_failed", "ERROR", error=type(e).__name__)
