"""TASK-098: the Part A tables of migration 0019 (steps, requests, members, notices) and their audit rows.
A method that takes `tx` uses only that handle when it is given (the caller's transaction). Caller-made
timestamps are '%Y-%m-%dT%H:%M:%fZ' text (core.db.sqlite has the formatter)."""

NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
OPEN = ("asking", "writing")
CAP_DEPT, CAP_COMPANY, CAP_DAY = 3, 12, 3
CLEARED = "(cleared after retention)"
_REQ = frozenset("origin project_id version seat dept head asked_by channel_id skill why first_job outside_text status "
                 "run_ref answer tries fails next_at code persona".split())
_MEM = frozenset("persona request_id dept head asked_by source skill why first_job outside_text profile day".split())
_ACTIVE = ("FROM staff_members m JOIN personas_runtime r ON r.id = m.persona WHERE r.status = 'active'")


def _cols(given: dict, allowed: frozenset) -> list[str]:
    if not given or set(given) - allowed:  # names go into the SQL text
        raise ValueError("column")
    return list(given)


class StaffRepo:
    def __init__(self, db):
        self.db = db

    async def _insert(self, tx, table: str, allowed: frozenset, values: dict) -> dict:
        cols = _cols(values, allowed)
        marks = ",".join(f"?{i}" for i in range(1, len(cols) + 1))
        return await (tx or self.db).fetchrow(
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({marks}) RETURNING *", *values.values())

    # ---- staffing steps of a project version ------------------------------------------------------------------
    async def open_step(self, pid: int, n: int, tx=None) -> bool:
        return await (tx or self.db).execute(
            "INSERT OR IGNORE INTO staff_steps (project_id, version) VALUES (?1,?2)", pid, n) == 1

    async def step(self, pid: int, n: int) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM staff_steps WHERE project_id=?1 AND version=?2", pid, n)

    async def open_steps(self) -> list[dict]:
        return await self.db.fetch("SELECT * FROM staff_steps WHERE ended_at IS NULL ORDER BY started_at, project_id")

    async def end_step(self, pid: int, n: int, reason: str, tx=None) -> bool:
        return await (tx or self.db).execute(
            f"UPDATE staff_steps SET ended_at={NOW}, end_reason=?3 "
            "WHERE project_id=?1 AND version=?2 AND ended_at IS NULL", pid, n, reason) == 1

    # ---- requests -----------------------------------------------------------------------------------------------
    async def add_request(self, tx=None, **values) -> dict:
        return await self._insert(tx, "staff_requests", _REQ, values)

    async def request(self, rid: int, tx=None) -> dict | None:
        return await (tx or self.db).fetchrow("SELECT * FROM staff_requests WHERE id=?1", rid)

    async def by_run(self, run_ref: str) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM staff_requests WHERE run_ref=?1", run_ref)

    async def requests(self, *, status: tuple = (), project_id: int | None = None,
                       version: int | None = None) -> list[dict]:
        where, args = [], []
        if status:
            where.append(f"status IN ({','.join(f'?{i}' for i in range(1, len(status) + 1))})")
            args += status
        for col, v in (("project_id", project_id), ("version", version)):
            if v is not None:
                args.append(v)
                where.append(f"{col}=?{len(args)}")
        sql = "SELECT * FROM staff_requests" + (f" WHERE {' AND '.join(where)}" if where else "")
        return await self.db.fetch(sql + " ORDER BY id", *args)

    async def open_chat_count(self) -> int:
        return await self.db.fetchval(
            "SELECT COUNT(*) FROM staff_requests WHERE origin='chat' AND ended_at IS NULL")

    async def update_request(self, rid: int, tx=None, **values) -> dict | None:
        """Changes an open request only -> the new row, or None when it has ended. A final status sets ended_at."""
        sets = [f"{c}=?{i}" for i, c in enumerate(_cols(values, _REQ), 2)]
        if values.get("status", OPEN[0]) not in OPEN:
            sets.append(f"ended_at={NOW}")
        return await (tx or self.db).fetchrow(
            f"UPDATE staff_requests SET {', '.join(sets)} WHERE id=?1 AND ended_at IS NULL RETURNING *",
            rid, *values.values())

    # ---- members ------------------------------------------------------------------------------------------------
    async def add_member(self, tx=None, **values) -> dict:
        """The personas_runtime row is the caller's (same transaction)."""
        return await self._insert(tx, "staff_members", _MEM, values)

    async def member(self, persona: str) -> dict | None:
        """Also a removed one; `status` and `name` come from personas_runtime."""
        return await self.db.fetchrow(
            "SELECT m.*, r.status, r.name FROM staff_members m JOIN personas_runtime r ON r.id = m.persona "
            "WHERE m.persona=?1", persona)

    async def members(self, *, dept: str | None = None) -> list[dict]:
        """Active members only."""
        return await self.db.fetch(f"SELECT m.*, r.status, r.name {_ACTIVE} AND (?1 IS NULL OR m.dept=?1) "
                                   "ORDER BY m.request_id", dept)

    async def set_member_dept(self, persona: str, dept: str, tx=None) -> None:
        await (tx or self.db).execute("UPDATE staff_members SET dept=?2 WHERE persona=?1", persona, dept)

    async def cap(self, dept: str, day: str) -> str | None:
        """The code of the first cap that is full. A removed member frees its place but still counts for its day."""
        if await self.db.fetchval(f"SELECT COUNT(*) {_ACTIVE} AND m.dept=?1", dept) >= CAP_DEPT:
            return "dept_full"
        if await self.db.fetchval(f"SELECT COUNT(*) {_ACTIVE}") >= CAP_COMPANY:
            return "company_full"
        if await self.db.fetchval("SELECT COUNT(*) FROM staff_members WHERE day=?1", day) >= CAP_DAY:
            return "day_full"
        return None

    # ---- notices ------------------------------------------------------------------------------------------------
    async def add_notice(self, kind: str, *, persona=None, month=None, channel_id=None, text=None,
                         tx=None) -> dict | None:
        """None when this member already has the `hired` notice, or the `idle` one of the month."""
        return await (tx or self.db).fetchrow(
            "INSERT INTO staff_notices (kind, persona, month, channel_id, text) VALUES (?1,?2,?3,?4,?5) "
            "ON CONFLICT DO NOTHING RETURNING *", kind, persona, month, channel_id, text)

    async def notice(self, nid: str) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM staff_notices WHERE id=?1", nid)

    async def due_notices(self, now: str, limit: int = 20) -> list[dict]:
        return await self.db.fetch(
            "SELECT * FROM staff_notices WHERE status='unsent' AND (next_at IS NULL OR next_at<=?1) "
            "ORDER BY created_at, rowid LIMIT ?2", now, limit)

    async def sent(self, nid: str, message_id: int) -> None:
        await self.db.execute("UPDATE staff_notices SET status='sent', message_id=?2 WHERE id=?1 AND status='unsent'",
                              nid, message_id)

    async def retry_notice(self, nid: str, next_at: str) -> None:
        await self.db.execute("UPDATE staff_notices SET tries=tries+1, next_at=?2 WHERE id=?1 AND status='unsent'",
                              nid, next_at)

    async def close_notice(self, nid: str, tx=None) -> None:
        await (tx or self.db).execute("UPDATE staff_notices SET status='closed' WHERE id=?1", nid)

    # ---- audit and retention ------------------------------------------------------------------------------------
    async def audit(self, ref: str, action: str, value: str, actor: str, tx=None) -> None:
        """action: request | hire | refuse | fire; every row is marked as HR-made (field 'hr')."""
        await (tx or self.db).execute(
            "INSERT INTO audit_log (scope, ref, action, field, new_value, actor) VALUES ('persona',?1,?2,'hr',?3,?4)",
            ref, action, value, actor)

    async def purge(self, days: int) -> int:
        """Spec 2.4: ended requests, and idle or answer notices that are done, older than `days`. Hired stay, but
        lose the asker and the asker's words (G2T098A-08; the columns are NOT NULL, hence the fixed text)."""
        old = f"strftime('%Y-%m-%dT%H:%M:%fZ','now',?1)"
        await self.db.execute(
            "UPDATE staff_members SET asked_by=NULL, why=?2, first_job=?2 "
            f"WHERE created_at < {old} AND why<>?2", f"-{int(days)} days", CLEARED)
        n = await self.db.execute(f"DELETE FROM staff_requests WHERE ended_at < {old}", f"-{int(days)} days")
        return n + await self.db.execute(
            f"DELETE FROM staff_notices WHERE kind IN ('idle','answer') AND status<>'unsent' AND created_at < {old}",
            f"-{int(days)} days")
