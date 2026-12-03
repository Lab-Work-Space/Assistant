"""Extension entry (REQUIRED, spec 10.0): replaces the Noop guard and adds the loop breaker (TASK-067)."""
from core.budget.guard import Guard
from core.budget.loop import LoopGuard
from core.budget.report import SpendReport
from core.interfaces import AppContext


def init(ctx: AppContext) -> None:
    ctx.budget = Guard(ctx)
    ctx.loopguard = LoopGuard(ctx)
    ctx.loopguard.start()
    ctx.spend = SpendReport(ctx)  # TASK-082: started by notifier.register_budget once the app exists
