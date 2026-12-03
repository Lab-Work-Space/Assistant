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


# TASK-082 spend report: aggregates only, parameterised, never `ref` or content. `day` uses usage_day_idx.
async def by_model(pool, day: date) -> list[dict]:
    return await pool.fetch(
        "SELECT provider, model, SUM(cost_micro_usd) c, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cache_read_tokens) r,"
        " SUM(cache_write_tokens) w FROM usage_events WHERE day=?1 GROUP BY provider, model", day.isoformat())


async def by_agent(pool, first: date, last: date) -> list[dict]:
    return await pool.fetch(
        "SELECT agent_id, SUM(cost_micro_usd) c FROM usage_events WHERE day BETWEEN ?1 AND ?2 GROUP BY agent_id ORDER BY c DESC",
        first.isoformat(), last.isoformat())


async def image_units(pool, day: date) -> int:
    return int(await pool.fetchval(
        "SELECT COALESCE(SUM(units),0) FROM usage_events WHERE day=?1 AND purpose='image'", day.isoformat()))


async def by_provider(pool, first: date, last: date) -> list[dict]:
    return await pool.fetch(
        "SELECT provider, COALESCE(SUM(cost_micro_usd),0) c FROM usage_events WHERE day BETWEEN ?1 AND ?2 GROUP BY provider"
        " ORDER BY c DESC", first.isoformat(), last.isoformat())


async def day_total(pool, day: date) -> int:
    return int(await pool.fetchval("SELECT COALESCE(SUM(cost_micro_usd),0) FROM usage_events WHERE day=?1", day.isoformat()))


async def claim(pool, agent: str, day: date, level: str) -> bool:
    """At-most-once marker: True only for the caller that inserted the row (PK agent_id, day, level)."""
    return await pool.fetchval("INSERT INTO budget_notices (agent_id, day, level) VALUES (?1,?2,?3) ON CONFLICT DO NOTHING"
                               " RETURNING level", agent, day.isoformat(), level) is not None
