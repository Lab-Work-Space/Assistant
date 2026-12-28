"""Real BudgetGuard: usage tracking only (spec 3.11 + 10.2, limits removed in TASK-067). record never raises."""
import math
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

from core.budget import prices, repo
from core.interfaces import Usage

GATE = "_gate"
DOCS = "_docs"  # TASK-100 build spend: counts to the daily ceiling, not to the 10-minute loop rule
WINDOW_S = 600  # R3 window (TASK-067)


class Guard:
    """Usage tracking only. No limits, levels or fallbacks since TASK-067; the loop breaker reads recent_micro."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._warned: set[str] = set()
        self._recent: deque[tuple[float, int]] = deque()
        self._live: dict[str, int] = {}
        self._today: tuple = (None, 0)  # RT-B-06: (day, total micro) loaded once per day, then grown by record()
        self._tripped = None

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("budget", event, level, **f)

    def _day(self):
        return datetime.now(ZoneInfo(self.ctx.config.app_timezone)).date()

    def _prune(self, now: float) -> None:
        while self._recent and now - self._recent[0][0] > WINDOW_S:
            self._recent.popleft()

    def add_recent(self, micro: int) -> None:
        """Counts spend in the R3 window without a usage row (live worker meter deltas, G067-01)."""
        now = time.monotonic()
        self._recent.append((now, micro))
        self._prune(now)

    def add_live(self, ref: str, total_micro: int) -> None:
        """Running worker job: count growth of its meter file; record() later adds only the rest (no double count)."""
        d = total_micro - self._live.get(ref, 0)
        if d > 0:
            self._live[ref] = total_micro
            self.add_recent(d)

    def forgive(self) -> None:
        """/loop resume: past spend no longer counts toward R3 (G2T067-02); live meters keep counting from now."""
        self._recent.clear()

    def recent_micro(self, window_s: float) -> int:
        now = time.monotonic()
        self._prune(now)
        return sum(c for t, c in self._recent if now - t <= window_s)

    async def over_ceiling(self, share: float = 1.0) -> bool:
        """RT-B-06: today's estimated spend has reached spend.daily_ceiling_cents (0 = no ceiling). One DB read per day.
        share < 1 asks about a part of the ceiling and logs nothing (G1T100-11)."""
        limit = await self.ctx.settings._int("spend.daily_ceiling_cents")
        if limit <= 0:
            return False
        day = self._day()
        if self._today[0] != day:
            self._today = (day, await repo.day_total(self.ctx.db, day))
        hit = self._today[1] >= limit * 10_000 * share
        if hit and share >= 1 and self._tripped != day:
            self._tripped = day
            self._log("spend.ceiling_hit", "WARNING", day=day.isoformat(), limit_cents=limit, total_micro=self._today[1])
        return hit

    def _cost(self, model: str, usage: Usage, purpose: str, units: int) -> int:
        rd, wr = getattr(usage, "cache_read_tokens", 0), getattr(usage, "cache_write_tokens", 0)  # same rule as record()
        if purpose == "search":  # token cost of the grounded call + units x per-family fee
            (pin, pout), k1 = prices.token_price(model)
            fee, k2 = prices.search_fee(model)
            known = k1 and k2
            cr, cw = prices.cache_price(model)
            cost = math.ceil((usage.input_tokens * pin + usage.output_tokens * pout + rd * cr + wr * cw) / 1_000_000) + units * fee
        elif purpose in prices.UNIT:
            p, known = prices.unit_price(purpose, model.split("/", 1)[-1])  # price key has no provider/ prefix
            cost = units * p
        else:
            (pin, pout), known = prices.token_price(model)
            cr, cw = prices.cache_price(model)
            cost = math.ceil((usage.input_tokens * pin + usage.output_tokens * pout + rd * cr + wr * cw) / 1_000_000)
        if not known and model not in self._warned:
            self._warned.add(model)
            self._log("budget.unknown_model", "WARNING", model=model)
        return cost

    async def record(self, agent_id: str, provider: str, model: str, usage: Usage, purpose: str,
                     units: int = 0, ref: str | None = None) -> None:
        try:
            cost = self._cost(model, usage, purpose, units)
        except Exception:  # e.g. unknown purpose: charge the worst case rather than nothing
            cost = prices.UNIT["image"]["default"]
        day = self._day()
        rd, wr = getattr(usage, "cache_read_tokens", 0), getattr(usage, "cache_write_tokens", 0)  # callers may pass a bare namespace
        if self._today[0] == day:  # shortcut: a concurrent first load may double count one row, until midnight
            self._today = (day, self._today[1] + cost)
        if agent_id != DOCS:
            self.add_recent(max(0, cost - self._live.pop(ref, 0)) if ref else cost)  # also on the failed-insert path below
        try:
            await repo.insert_usage(self.ctx.db, agent_id, day, provider, model, purpose,
                                    usage.input_tokens, usage.output_tokens, units, cost, ref,
                                    rd, wr)
        except Exception:
            self._log("budget.record_failed", "ERROR", agent=agent_id, provider=provider, model=model,
                      purpose=purpose, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                      cache_read_tokens=rd, cache_write_tokens=wr, units=units, cost_micro_usd=cost)
