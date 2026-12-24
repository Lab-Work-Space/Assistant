"""TASK-094 T94-05: LoopGuard.pressure() is read-only; true above half of the trip point."""
from tests.test_loop_breaker import Settings, mk


async def test_pressure_edges():
    lg, ctx = mk(Settings(**{"loop.spend_10min_cents": 1000}))  # half of the trip point = 5_000_000 micro
    for micro, want in ((0, False), (5_000_000, False), (5_000_001, True)):
        ctx.budget.recent_micro = lambda s, m=micro: m
        assert await lg.pressure() is want
    assert lg.global_rule is None and not lg._scopes


async def test_pressure_off_at_zero_cents():
    lg, ctx = mk(Settings(**{"loop.spend_10min_cents": 0}))
    ctx.budget.recent_micro = lambda s: 10**9
    assert await lg.pressure() is False
