"""usage_events access (budgets, budget_notices tables dormant since TASK-067) (SQLite, spec §11.7). `day` is bound as 'YYYY-MM-DD'."""
from datetime import date


async def spent(pool, agent: str, day: date) -> int:
    return int(await pool.fetchval(
        "SELECT COALESCE(SUM(cost_micro_usd), 0) FROM usage_events WHERE agent_id=?1 AND day=?2", agent, day.isoformat()))


async def insert_usage(pool, agent, day, provider, model, purpose, tin, tout, units, cost, ref, cr=0, cw=0) -> None:
    await pool.execute(
        "INSERT INTO usage_events (agent_id, day, provider, model, purpose, input_tokens, output_tokens, units,"
        " cost_micro_usd, ref, cache_read_tokens, cache_write_tokens) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)",
        agent, day.isoformat(), provider, model, purpose, tin, tout, units, cost, ref, cr, cw)
