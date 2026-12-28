"""SQLite queries for tasks and brainstorm_threads (spec §11.7). Parameterised only."""
import json
TERMINAL = ("closed", "aborted")
# 0001 NOT NULL/CHECK columns, not enforced since TASK-067; drop at the next brainstorm_threads rebuild
LEGACY_TURN_LIMIT, LEGACY_TOKEN_BUDGET = 50, 2**31 - 1


class Repo:
    def __init__(self, pool):
        self.db = pool

    async def insert_task(self, *, guild_id, channel_id, title, description, kind, by_id, assignee, dept="HQ",
                           priority=None, due=None, value_thb=None):
        """Allocates <DEPT>-<NNNN> from the per-department counter in the same transaction as the INSERT."""
        async with self.db.transaction() as tx:
            n = await tx.fetchval("INSERT INTO code_counters (kind, dept, last) VALUES ('task', ?1, 1) "
                                  "ON CONFLICT (kind, dept) DO UPDATE SET last = last + 1 RETURNING last", dept)
            return await tx.fetchrow(
                "INSERT INTO tasks (guild_id, origin_channel_id, title, description, created_by_kind, created_by_id,"
                " assignee_agent, code, dept, priority, due, value_thb) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)"
                " RETURNING *", guild_id, channel_id, title, description, kind, by_id, assignee, f"{dept}-{n:04d}",
                dept, priority, due, value_thb)

    async def task_by_code(self, code):
        return await self.db.fetchrow("SELECT * FROM tasks WHERE code=?1", code)

    async def link_task_thread(self, task, *, thread_id, embed_message_id, kind, by_id):
        """Set tasks.thread_id and insert the thread control row in one transaction."""
        async with self.db.transaction() as c:
            await c.execute("UPDATE tasks SET thread_id=?2, embed_message_id=?3, "
                            "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?1",
                            task["id"], thread_id, embed_message_id)
            return await c.fetchrow(
                "INSERT INTO brainstorm_threads (kind, task_id, guild_id, parent_channel_id, thread_id, topic,"
                " owner_agent, participants, turn_limit, token_budget, initiated_by_kind, initiated_by_id)"
                " VALUES ('task',?1,?2,?3,?4,?5,?6,json_array(?6),?7,?8,?9,?10) RETURNING *",
                task["id"], task["guild_id"], task["origin_channel_id"], thread_id, task["title"],
                task["assignee_agent"], LEGACY_TURN_LIMIT, LEGACY_TOKEN_BUDGET, kind, by_id)

    async def set_task(self, task_id, status, report=None, *, only_from=("open", "in_progress")):
        return await self.db.fetchrow(
            "UPDATE tasks SET status=?2, report=COALESCE(?3, report), updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE id=?1 AND status IN (SELECT value FROM json_each(?4)) RETURNING *",
            task_id, status, report, json.dumps(list(only_from)))

    async def reassign(self, tx, old: str, new: str) -> list[dict]:
        """TASK-098 6.7: the open chat tasks of `old` and their open threads, in the caller's transaction -> the tasks."""
        rows = await tx.fetch("UPDATE tasks SET assignee_agent=?2, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                              " WHERE assignee_agent=?1 AND status IN ('open','in_progress') RETURNING *", old, new)
        for t in rows:
            await tx.execute("UPDATE brainstorm_threads SET owner_agent=?2, participants=(SELECT json_group_array(v) FROM"
                             " (SELECT DISTINCT CASE value WHEN ?3 THEN ?2 ELSE value END AS v FROM json_each(participants)))"
                             " WHERE task_id=?1 AND kind='task' AND status='open'", t["id"], new, old)
        return rows

    async def task_by_thread(self, thread_id):
        return await self.db.fetchrow("SELECT * FROM tasks WHERE thread_id=?1", thread_id)

    async def task_by_id(self, task_id):
        return await self.db.fetchrow("SELECT * FROM tasks WHERE id=?1", task_id)

    async def get(self, row_id):
        return await self.db.fetchrow("SELECT * FROM brainstorm_threads WHERE id=?1", row_id)

    async def by_thread(self, thread_id):
        return await self.db.fetchrow("SELECT * FROM brainstorm_threads WHERE thread_id=?1", thread_id)

    async def create_brainstorm(self, *, guild_id, channel_id, topic, owner, participants,
                                kind, by_id, task_id=None):
        async with self.db.transaction() as c:
            return await c.fetchrow(
                "INSERT INTO brainstorm_threads (kind, task_id, guild_id, parent_channel_id, topic, owner_agent,"
                " participants, turn_limit, token_budget, initiated_by_kind, initiated_by_id)"
                " VALUES ('brainstorm',?1,?2,?3,?4,?5,?6,?7,?8,?9,?10) RETURNING *",
                task_id, guild_id, channel_id, topic, owner, json.dumps(list(participants)), LEGACY_TURN_LIMIT,
                LEGACY_TOKEN_BUDGET, kind, by_id)

    async def reopen_brainstorm(self, row_id, *, topic, owner, participants):
        """closed/aborted -> open for another session in the same thread (atomic: one caller wins). Turns and tokens keep adding up."""
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET status='open', topic=?2, owner_agent=?3, participants=?4, close_reason=NULL,"
            " closed_at=NULL WHERE id=?1 AND kind='brainstorm' AND status IN ('closed','aborted') RETURNING *",
            row_id, topic, owner, json.dumps(list(participants)))

    async def set_thread(self, row_id, thread_id):
        await self.db.execute("UPDATE brainstorm_threads SET thread_id=?2 WHERE id=?1", row_id, thread_id)

    async def add_turn(self, row_id, tokens):
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET turns_used=turns_used+1, tokens_used=tokens_used+?2"
            " WHERE id=?1 AND status IN ('open','summarising') RETURNING *", row_id, tokens)

    async def reserve_turn(self, row_id):
        """Atomically take one turn if the thread is open; None otherwise."""
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET turns_used=turns_used+1 WHERE id=?1 AND status='open' RETURNING *", row_id)

    async def add_tokens(self, row_id, tokens):
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET tokens_used=tokens_used+?2"
            " WHERE id=?1 AND status IN ('open','summarising') RETURNING *", row_id, tokens)

    async def begin_summary(self, row_id, reason):
        """open -> summarising (atomic: exactly one caller wins)."""
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET status='summarising', close_reason=?2 WHERE id=?1 AND status='open'"
            " RETURNING *", row_id, reason)

    async def close(self, row_id, summary_message_id=None):
        """An older session's summary id stays (the next session starts from it), so the audit row says whether this one has its own."""
        async with self.db.transaction() as tx:
            if await tx.execute(
                    "UPDATE brainstorm_threads SET status='closed', closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),"
                    " summary_message_id=COALESCE(?2, summary_message_id) WHERE id=?1 AND status='summarising'", row_id, summary_message_id):
                await tx.execute("INSERT INTO audit_log (scope, ref, action, field, new_value, actor) VALUES ('task',?1,'set','summary',?2,'agent:praw')",
                                 str(row_id), "posted" if summary_message_id else "missing")

    async def abort(self, row_id, reason):
        return await self.db.fetchrow(
            "UPDATE brainstorm_threads SET status='aborted', close_reason=?2, closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE id=?1 AND status IN ('open','summarising') RETURNING *", row_id, reason)

    async def open_in_channel(self, channel_id):
        """An open or summarising brainstorm whose parent is this channel (one huddle per department channel)."""
        return await self.db.fetchrow(
            "SELECT * FROM brainstorm_threads WHERE kind='brainstorm' AND parent_channel_id=?1"
            " AND status IN ('open','summarising') LIMIT 1", channel_id)

    async def sweep_brainstorms(self):
        """Restart sweep: brainstorm rows only (task threads must survive, G068-01)."""
        return await self.db.fetch(
            "UPDATE brainstorm_threads SET status='aborted', close_reason='restart',"
            " closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE kind='brainstorm' AND status IN ('open','summarising')"
            " RETURNING id, thread_id, owner_agent, topic")
