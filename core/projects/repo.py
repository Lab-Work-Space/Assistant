"""SQLite access and state machines of projects (spec 3, 9.6). Every move is one conditional UPDATE (compare-and-set);
no row back means another caller won. Parameterised only; `tx` methods use the transaction handle and nothing else."""
import json

from core.projects.plan import hidden
from core.tools_builtin.service import clean_text

NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
LIVE = "status NOT IN ('finished','cancelled')"
FINAL = ("done", "skipped", "cancelled")
OPEN_T = ("waiting", "ready", "running", "reviewing", "waiting_owner", "stuck")
# spec 3.3; ready->stuck added for 8.3 (code_refused) and 10.4 (persona_unavailable), which name it
LEGAL = {("waiting", "ready"), ("ready", "running"), ("ready", "waiting_owner"), ("ready", "stuck"),
         ("running", "ready"), ("running", "reviewing"), ("running", "waiting_owner"), ("running", "stuck"),
         ("reviewing", "done"), ("reviewing", "waiting_owner"), ("reviewing", "ready"), ("reviewing", "stuck"),
         ("waiting_owner", "ready"), ("waiting_owner", "running"), ("waiting_owner", "done"),
         ("waiting_owner", "stuck"), ("waiting_owner", "reviewing"), ("stuck", "ready"), ("stuck", "reviewing"), ("stuck", "skipped"), ("stuck", "done"),
         *((s, "skipped") for s in ("waiting", "ready", "waiting_owner")),
         *((s, "cancelled") for s in OPEN_T)}
COLS = frozenset({"reason", "note", "owner_words", "feedback", "goal", "result_title", "result_text", "result_link",
                  "rounds", "stale", "returns", "rejects", "ci_followups", "fails", "next_at", "code", "thread_id",
                  "lens_returns", "lens_open", "lens_pass"})
COUNTERS = ("rounds", "stale", "returns", "rejects", "ci_followups", "fails", "lens_returns")
SPENT = ("SELECT coalesce(sum(u.cost_micro_usd), 0) FROM project_runs r JOIN usage_events u "
         "ON u.ref >= r.ref AND u.ref < r.ref || ';' AND (u.ref = r.ref OR substr(u.ref, length(r.ref) + 1, 1) = ':') "
         "WHERE r.project_id = ?1")
_COPY = "num, kind, title, what, done_when, maker, checker, deps, repo, use_results, step_kind, step_what, owner_words"


def dumps(x) -> str:
    """Compact for the length CHECKs: Thai stays one character, not six. Text SQLite cannot store (a lone surrogate) is escaped."""
    s = json.dumps(x, ensure_ascii=False)
    try:
        s.encode()
    except UnicodeEncodeError:
        return json.dumps(x)
    return s


def call_unknown(payload: dict) -> str:
    return (f"It is not known whether the call {payload.get('service')}.{payload.get('tool')} went out. "
            "Check with a reading tool before you propose it again.")


class Inc(int):
    """A counter column value for `move`: add this much instead of setting."""


class _Abort(Exception):
    def __init__(self, token, project=None):
        self.token, self.project = token, project


class ProjectRepo:
    def __init__(self, db, days: int):
        self.db, self.days = db, days

    # ---- projects -------------------------------------------------------------------------------------------
    async def live_by_thread(self, thread_id) -> dict | None:
        return await self.db.fetchrow(f"SELECT * FROM projects WHERE thread_id=?1 AND {LIVE}", thread_id)

    async def get(self, pid) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM projects WHERE id=?1", pid)

    async def create(self, *, guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro) -> dict:
        """4.1: `reporting` gets version 1 `drafting`; `report_failed` gets a `report` card instead."""
        if status not in ("reporting", "report_failed"):
            raise ValueError("status")
        async with self.db.transaction() as tx:
            p = await tx.fetchrow(
                "INSERT INTO projects (guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro)"
                " VALUES (?1,?2,?3,?4,?5,?6,?7,?8) RETURNING *",
                guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro)
            if status == "reporting":
                await tx.execute("INSERT INTO project_versions (project_id, n, budget_micro) VALUES (?1, 1, ?2)",
                                 p["id"], budget_micro)
            else:
                await self.add_card(tx, p["id"], "report", payload={"token": "meeting_ended_early"})
            return p

    async def _audit(self, tx, pid, action, by, field=None, new=None, num=None):
        await tx.execute("INSERT INTO audit_log (scope, ref, action, field, new_value, actor) VALUES ('task',?1,?2,?3,?4,?5)",
                         f"P-{pid}" + (f":T{num}" if num else ""), action, field, new, by)

    async def pause(self, pid, by) -> str:
        async with self.db.transaction() as tx:
            if await tx.execute(f"UPDATE projects SET status='paused', pause_reason='command', updated_at={NOW}"
                                " WHERE id=?1 AND status='active'", pid):
                await self._audit(tx, pid, "set", by, "status", "paused")
                return "ok"
        return "bad_state" if await self.get(pid) else "not_found"

    async def resume(self, pid, by) -> str:
        async with self.db.transaction() as tx:
            if await tx.execute(f"UPDATE projects SET status='active', pause_reason=NULL, updated_at={NOW}"
                                " WHERE id=?1 AND status='paused' AND pause_reason='command'", pid):
                await self._audit(tx, pid, "set", by, "status", "active")
                return "ok"
        p = await self.get(pid)
        return "not_found" if not p else "revise_open" if p["pause_reason"] else "bad_state"

    async def cancel(self, pid, by) -> list[str] | None:
        """Project, open version, tasks and open cards in one transaction; returns code tasks still to cancel."""
        async with self.db.transaction() as tx:
            if not await tx.execute(f"UPDATE projects SET status='cancelled', pause_reason=NULL, updated_at={NOW}"
                                    f" WHERE id=?1 AND {LIVE}", pid):
                return None
            await tx.execute("UPDATE project_versions SET status='replaced' WHERE project_id=?1 AND status IN ('drafting','waiting')", pid)
            await tx.execute(f"UPDATE project_tasks SET status='cancelled', reason='project_cancelled', updated_at={NOW}"
                             " WHERE project_id=?1 AND status IN ('waiting','ready','running','reviewing','waiting_owner','stuck')", pid)
            await tx.execute(f"UPDATE project_cards SET status='closed', outcome='cancelled' WHERE project_id=?1 AND status='open'", pid)
            await self._audit(tx, pid, "cancel", by)
            rows = await tx.fetch(
                "SELECT t.code FROM project_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.project_id=?1"
                " AND t.status='cancelled' AND c.status IN ('cloning','running')", pid)
            codes = [r["code"] for r in rows]
        return codes + [r["code"] for r in await self.orphan_tools(pid)]

    # ---- versions -------------------------------------------------------------------------------------------
    async def _close_plan_cards(self, tx, pid, outcome):
        await tx.execute("UPDATE project_cards SET status='closed', outcome=?2 WHERE project_id=?1 AND task_id IS NULL"
                         " AND status='open' AND kind IN ('approve','report')", pid, outcome)

    async def _draft(self, tx, pid, words, budget_micro):
        n = await tx.fetchval("SELECT coalesce(max(n), 0) + 1 FROM project_versions WHERE project_id=?1", pid)
        return await tx.fetchrow("INSERT INTO project_versions (project_id, n, change_request, budget_micro)"
                                 " VALUES (?1,?2,?3,?4) RETURNING *", pid, n, words, budget_micro)

    async def new_version(self, pid, *, words: str | None, budget_micro: int, by: str, card: tuple[str, str] | None = None) -> dict | None:
        """4.1 and 4.8: replaces any open version (and closes its cards), drafts version max(n)+1. A live project
        in reporting/awaiting_approval/report_failed goes to `reporting`; an active or paused one is paused with
        `revise` (`revise_held` when a Founder had paused it, one CASE). None when the project is final or missing.
        card = (id, outcome): the open card that asked for it is decided in the same transaction; None when it is not open."""
        try:
            async with self.db.transaction() as tx:
                return await self._new_version(tx, pid, words, budget_micro, by, card)
        except _Abort:
            return None

    async def _new_version(self, tx, pid, words, budget_micro, by, card):
        if card and not await tx.execute(f"UPDATE project_cards SET status='done', outcome=?3, decided_by=?4, decided_at={NOW}"
                                         " WHERE id=?1 AND project_id=?2 AND status='open'", card[0], pid, card[1], by):
            raise _Abort("old_card")
        if not await tx.execute(
                f"UPDATE projects SET updated_at={NOW}, status=CASE WHEN status IN ('active','paused') THEN 'paused' ELSE 'reporting' END,"
                " pause_reason=CASE WHEN status NOT IN ('active','paused') THEN NULL"
                "  WHEN pause_reason IN ('command','revise_held') THEN 'revise_held' ELSE 'revise' END"
                f" WHERE id=?1 AND {LIVE}", pid):
            raise _Abort("bad_state")
        await tx.execute("UPDATE project_versions SET status='replaced' WHERE project_id=?1 AND status IN ('drafting','waiting')", pid)
        await self._close_plan_cards(tx, pid, "changes")
        v = await self._draft(tx, pid, words, budget_micro)
        await self._audit(tx, pid, "request", by, "version", str(v["n"]))
        return v

    async def version(self, pid, n) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM project_versions WHERE project_id=?1 AND n=?2", pid, n)

    async def open_version(self, pid) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM project_versions WHERE project_id=?1 AND status IN ('drafting','waiting')", pid)

    async def name_budget(self, pid, n, micro: int) -> bool:
        """A budget said in the meeting: lowers the default of the first plan only. A number typed by a founder is never changed."""
        return bool(await self.db.execute(
            "UPDATE project_versions SET budget_micro=?3 WHERE project_id=?1 AND n=?2 AND status='drafting' AND budget_micro>?3"
            " AND NOT EXISTS (SELECT 1 FROM project_versions x WHERE x.project_id=?1 AND x.n<?2 AND x.plan IS NOT NULL)", pid, n, micro))

    async def store_plan(self, pid, n, plan, sha) -> bool:
        return bool(await self.db.execute(
            "UPDATE project_versions SET plan=?3, plan_sha256=?4, error=NULL WHERE project_id=?1 AND n=?2 AND status='drafting'",
            pid, n, dumps(plan), sha))

    async def plan_failed_try(self, pid, n, error) -> int:
        r = await self.db.fetchval(
            "UPDATE project_versions SET tries=MIN(tries + 1, 3), error=?3 WHERE project_id=?1 AND n=?2 AND status='drafting'"
            " RETURNING tries", pid, n, (error or "")[:500] or None)
        return r or 0

    async def publish(self, pid, n) -> dict | None:
        """Step 3 of 4.2, one transaction: version waiting, project awaiting_approval (not in a revise), approve card."""
        async with self.db.transaction() as tx:
            v = await tx.fetchrow("UPDATE project_versions SET status='waiting' WHERE project_id=?1 AND n=?2"
                                  " AND status='drafting' AND plan IS NOT NULL RETURNING *", pid, n)
            if not v:
                return None
            await tx.execute(f"UPDATE projects SET status='awaiting_approval', updated_at={NOW} WHERE id=?1 AND status='reporting'", pid)
            cid = await self.add_card(tx, pid, "approve", version=n, payload={"plan_sha256": v["plan_sha256"]})
            return await tx.fetchrow("SELECT * FROM project_cards WHERE id=?1", cid)

    async def fail_version(self, pid, n) -> None:
        """3 tries or 8 failed runs: version failed; `reporting` becomes `report_failed`, a revise stays paused; a report card."""
        async with self.db.transaction() as tx:
            if await tx.execute("UPDATE project_versions SET status='failed' WHERE project_id=?1 AND n=?2 AND status='drafting'", pid, n):
                await tx.execute(f"UPDATE projects SET status='report_failed', updated_at={NOW} WHERE id=?1 AND status='reporting'", pid)
                await self.add_card(tx, pid, "report", payload={"version": n, "token": "report_failed"})

    async def keep(self, pid, by) -> str:
        """Keep the old plan (4.8): `revise` -> active, `revise_held` -> paused/command; open version replaced, cards closed."""
        async with self.db.transaction() as tx:
            if not await tx.execute(
                    f"UPDATE projects SET updated_at={NOW}, status=CASE WHEN pause_reason='revise' THEN 'active' ELSE 'paused' END,"
                    " pause_reason=CASE WHEN pause_reason='revise' THEN NULL ELSE 'command' END,"
                    " fails=0, next_at=NULL"  # the failures of the dropped report must not use up the closing's tries
                    " WHERE id=?1 AND status='paused' AND pause_reason IN ('revise','revise_held')", pid):
                return "bad_state"
            await tx.execute("UPDATE project_versions SET status='replaced' WHERE project_id=?1 AND status IN ('drafting','waiting')", pid)
            await self._close_plan_cards(tx, pid, "kept")
            await self._audit(tx, pid, "decide", by, "plan", "kept")
            return "ok"

    async def approve(self, card_id, by) -> tuple[str, dict | None]:
        """4.8, one transaction. Tokens: ok, old_card, bad_state, plan_stale. A double click gets old_card."""
        try:
            async with self.db.transaction() as tx:
                return await self._approve(tx, card_id, by)
        except _Abort as a:
            return a.token, a.project

    async def _approve(self, tx, card_id, by):
        c = await tx.fetchrow(f"UPDATE project_cards SET status='done', outcome='approved', decided_by=?2, decided_at={NOW}"
                              " WHERE id=?1 AND kind='approve' AND status='open' RETURNING *", card_id, by)
        if not c:
            raise _Abort("old_card")
        pid, n = c["project_id"], c["version"]
        p = await tx.fetchrow("SELECT * FROM projects WHERE id=?1", pid)
        v = await tx.fetchrow("SELECT * FROM project_versions WHERE project_id=?1 AND n=?2 AND status='waiting'", pid, n)
        revise = p["status"] == "paused" and p["pause_reason"] in ("revise", "revise_held")
        if not v or not (p["status"] == "awaiting_approval" or revise):
            raise _Abort("bad_state", p)
        plan = json.loads(v["plan"])
        old = p["version"] if revise else None
        if revise:
            done = {r["num"] for r in await tx.fetch(
                "SELECT num FROM project_tasks WHERE project_id=?1 AND version=?2 AND status='done'", pid, old)}
            if done != set(plan.get("carried") or []):  # `carried` is stored in the plan by the report job, so the hash covers it
                await tx.execute("UPDATE project_versions SET status='replaced' WHERE project_id=?1 AND n=?2", pid, n)
                await tx.execute("UPDATE project_cards SET status='closed', outcome='changes' WHERE id=?1", card_id)
                await self._draft(tx, pid, v["change_request"], v["budget_micro"])
                await self._audit(tx, pid, "decide", by, "plan", "plan_stale")
                return "plan_stale", p
        if old:
            await tx.execute("UPDATE project_versions SET status='replaced' WHERE project_id=?1 AND n=?2", pid, old)
            await tx.execute("UPDATE project_cards SET status='closed' WHERE status='open' AND task_id IN (SELECT id FROM project_tasks"
                             " WHERE project_id=?1 AND version=?2 AND status IN ('waiting','ready','running','reviewing','waiting_owner','stuck'))", pid, old)
            await tx.execute(f"UPDATE project_tasks SET status='cancelled', reason='replaced', updated_at={NOW} WHERE project_id=?1"
                             " AND version=?2 AND status IN ('waiting','ready','running','reviewing','waiting_owner','stuck')", pid, old)
        await tx.execute(f"UPDATE project_versions SET status='approved', approved_by=?3, approved_at={NOW} WHERE project_id=?1 AND n=?2", pid, n, by)
        if old:
            await tx.execute(f"INSERT INTO project_tasks (project_id, version, {_COPY}, status, result_title, result_text, result_link,"
                             f" code, thread_id, done_at) SELECT project_id, ?3, {_COPY}, 'done', result_title, result_text,"
                             " result_link, code, thread_id, done_at FROM project_tasks WHERE project_id=?1 AND version=?2 AND status='done'",
                             pid, old, n)
        for t in plan["tasks"]:
            o = t.get("outside") or {}
            await tx.execute(
                "INSERT INTO project_tasks (project_id, version, num, kind, title, what, done_when, maker, checker, deps, repo,"
                " use_results, step_kind, step_what) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14)",
                pid, n, t["num"], t["kind"], t["title"], t["what"], t["done_when"], t["maker"], t.get("checker"),
                json.dumps(t.get("needs") or []), t.get("repo"), int(bool(t.get("use_results"))), o.get("kind"), o.get("what"))
        await self.promote(tx, pid, n)
        spent, b = await tx.fetchval(SPENT, pid), v["budget_micro"]
        p = await tx.fetchrow(f"UPDATE projects SET status='active', pause_reason=NULL, version=?2, budget_micro=?3,"
                              f" approved_at=coalesce(approved_at, {NOW}), needed_at=NULL, notice=?4, updated_at={NOW}"
                              " WHERE id=?1 RETURNING *", pid, n, b, 100 if spent >= b else 80 if spent * 10 >= b * 8 else 0)
        # the budget may have changed: an old budget card is out of date, and one at 100 % needs its card (notice=100 stops Cost.notices)
        await tx.execute("UPDATE project_cards SET status='closed' WHERE project_id=?1 AND kind='budget' AND status='open'", pid)
        if p["notice"] == 100:
            await self.add_card(tx, pid, "budget")
        await self._audit(tx, pid, "decide", by, "plan", f"approved v{n}")
        return "ok", p

    # ---- tasks ----------------------------------------------------------------------------------------------
    async def tasks(self, pid, version=None) -> list[dict]:
        """`version=None` means the project's current (approved) version. `pr_url` comes from the code task."""
        return await self.db.fetch(
            "SELECT t.*, (SELECT c.pr_url FROM code_tasks c WHERE c.code=t.code) AS pr_url FROM project_tasks t WHERE t.project_id=?1 AND t.version=coalesce(?2, (SELECT version FROM projects WHERE id=?1))"
            " ORDER BY t.num", pid, version)

    async def task(self, tid) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM project_tasks WHERE id=?1", tid)

    async def move(self, tx, tid, frm: tuple[str, ...], to: str, **cols) -> dict | None:
        """Compare-and-set a task state (3.3). Illegal pairs change nothing. Leaving waiting_owner or stuck closes the
        task's open card in the same transaction. `owner_words` is appended (newest 4000 characters kept), a
        counter given as `Inc(n)` is added, `to='done'` sets done_at. Column names come from COLS only."""
        if set(cols) - COLS:
            raise ValueError("column")
        frm = tuple(s for s in frm if (s, to) in LEGAL)
        if not frm:
            return None
        sets, args = ["status=?2", f"updated_at={NOW}"], [tid, to]
        if to == "done":
            sets.append(f"done_at={NOW}")
        if to not in ("stuck", "skipped", "cancelled") and "reason" not in cols:
            sets.append("reason=NULL")
        for k, v in cols.items():
            if k == "owner_words" and not (v := clean_text(hidden(v or "")).strip()):
                continue  # an empty form never wipes earlier words
            args.append(v)
            i = len(args)
            if k == "owner_words":
                sets.append(f"owner_words=substr(coalesce(owner_words || char(10), '') || ?{i}, -4000)")
            elif isinstance(v, Inc):
                sets.append(f"{k}={k}+?{i}")
            else:
                sets.append(f"{k}=?{i}")
        prev = await tx.fetchval("SELECT status FROM project_tasks WHERE id=?1", tid)
        args.append(json.dumps(list(frm)))
        ph = f"?{len(args)}"
        row = await tx.fetchrow(f"UPDATE project_tasks SET {', '.join(sets)} WHERE id=?1 AND status IN (SELECT value FROM json_each({ph}))"
                                f" AND (status<>'stuck' OR ?2<>'done' OR kind='code') RETURNING *", *args)
        if row and prev in ("waiting_owner", "stuck"):
            await tx.execute("UPDATE project_cards SET status='closed' WHERE task_id=?1 AND status='open'", tid)
        return row

    async def promote(self, tx, pid, version) -> int:
        """waiting -> ready for every task whose needs are all done (3.3); call in the transaction that finishes one."""
        return await tx.execute(
            f"UPDATE project_tasks SET status='ready', updated_at={NOW} WHERE project_id=?1 AND version=?2 AND status='waiting'"
            " AND NOT EXISTS (SELECT 1 FROM json_each(project_tasks.deps) d WHERE NOT EXISTS (SELECT 1 FROM project_tasks x"
            " WHERE x.project_id=project_tasks.project_id AND x.version=project_tasks.version AND x.num=d.value AND x.status='done'))",
            pid, version)

    # ---- runs -----------------------------------------------------------------------------------------------
    async def begin_run(self, run_id, pid, kind, tid=None, lens=None, n=None) -> bool:
        return bool(await self.db.execute("INSERT INTO project_runs (ref, project_id, task_id, kind, lens, pass) VALUES (?1,?2,?3,?4,?5,?6)"
                                          " ON CONFLICT (ref) DO NOTHING", run_id, pid, tid, kind, lens, n))

    async def set_step(self, run_id, step: dict) -> bool:
        return bool(await self.db.execute("UPDATE project_runs SET step=?2 WHERE ref=?1 AND status='running' AND step IS NULL",
                                          run_id, dumps(step)))

    async def run(self, run_id) -> dict | None:
        r = await self.db.fetchrow("SELECT * FROM project_runs WHERE ref=?1", run_id)
        if r and r["step"] is not None:
            r["step"] = json.loads(r["step"])
        return r

    async def end_run(self, tx, run_id, status) -> bool:
        if status not in ("ok", "failed", "cut"):
            raise ValueError("status")
        return bool(await tx.execute(f"UPDATE project_runs SET status=?2, finished_at={NOW} WHERE ref=?1 AND status='running'", run_id, status))

    # ---- QA lenses (TASK-098) -------------------------------------------------------------------------------
    async def open_pass(self, tx, tid, lenses: tuple) -> bool:
        """The check accepted: the task stays `reviewing`, `lens_open` marks the pass."""
        n = await tx.fetchval(f"UPDATE project_tasks SET lens_open=1, lens_pass=lens_pass+1, stale=0, fails=0, next_at=NULL, updated_at={NOW}"
                              " WHERE id=?1 AND status='reviewing' AND lens_open=0 RETURNING lens_pass", tid)
        for lens in lenses if n else ():
            await tx.execute("INSERT INTO project_lenses (task_id, pass, lens) VALUES (?1,?2,?3)", tid, n, lens)
        return n is not None

    async def lens_rows(self, tid, n=None, tx=None) -> list[dict]:
        """Rows of one pass, or of all passes, in the order they were opened; `findings` parsed."""
        rows = await (tx or self.db).fetch("SELECT * FROM project_lenses WHERE task_id=?1 AND pass=coalesce(?2, pass) ORDER BY pass, rowid", tid, n)
        return [{**r, "findings": json.loads(r["findings"])} for r in rows]

    async def again(self, cid, by) -> str:
        """Try again on an `unchecked` card (4.9): ok | old_card | bad_state."""
        return await self._unchecked(cid, by, "retried", f"verdict=NULL, tries=0, next_at=NULL, updated_at={NOW}",
                                     ("edit", "again"), lens_returns=0)

    async def waive(self, cid, by) -> str:
        """Accept unchecked (4.9): ok | old_card | bad_state. The tick closes the pass."""
        return await self._unchecked(cid, by, "accepted", f"verdict='waived', decided_by=?3, updated_at={NOW}",
                                     ("decide", "accepted_unchecked"))

    async def _unchecked(self, cid, by, outcome, sets, audit, **cols) -> str:
        try:
            async with self.db.transaction() as tx:
                c = await tx.fetchrow(f"UPDATE project_cards SET status='done', outcome=?3, decided_by=?2, decided_at={NOW}"
                                      " WHERE id=?1 AND kind='unchecked' AND status='open' RETURNING *", cid, by, outcome)
                if not c:
                    return "old_card"
                t = await self.move(tx, c["task_id"], ("waiting_owner",), "reviewing", **cols)
                if not t or t["lens_pass"] != c["payload"].get("pass"):
                    raise _Abort("bad_state")
                args = (t["id"], t["lens_pass"], *((by,) if "?3" in sets else ()))
                await tx.execute(f"UPDATE project_lenses SET {sets} WHERE task_id=?1 AND pass=?2 AND verdict='unchecked'", *args)
                await self._audit(tx, c["project_id"], audit[0], by, "lens", audit[1], t["num"])
                return "ok"
        except _Abort as a:
            return a.token

    # ---- what a run must know about earlier decisions -------------------------------------------------------
    async def asked(self, tid) -> str:
        """The maker's answered questions with the founder's answers, oldest first ('' when none). The questions are model text:
        the caller wraps this (G1T094-02)."""
        out, size = [], 0
        for r in await self.db.fetch("SELECT payload FROM project_cards WHERE task_id=?1 AND kind='question' AND outcome='answered'"
                                     " ORDER BY decided_at DESC, rowid DESC", tid):
            q, a = (" ".join(str(r["payload"].get(k) or "").split()) for k in ("question", "answer"))
            s = f"Question: {q}\nFounder's answer: {a or '(under Words of the founder)'}"
            if size + len(s) > 12000:
                break
            out.append(s)
            size += len(s)
        return "Questions of the maker and the founder's answers, oldest first:\n" + "\n\n".join(out[::-1]) if out else ""

    async def calls(self, tid) -> str:
        """Calls of this task that a founder decided, so that a sent one is not proposed again."""
        rows = await self.db.fetch("SELECT payload, outcome FROM project_cards WHERE task_id=?1 AND kind='call' AND status='done'"
                                   " ORDER BY decided_at DESC, rowid DESC LIMIT 10", tid)
        return "Calls decided so far; never repeat one that was sent:\n" + "\n".join(
            f"- {r['payload'].get('service')}.{r['payload'].get('tool')}: {r['outcome']}" for r in rows[::-1]) if rows else ""

    async def last_return(self, tid) -> str:
        """What the check wanted, while its latest verdict is a return: the one `feedback` field survives a single round only."""
        s = await self.db.fetchval("SELECT step FROM project_runs WHERE task_id=?1 AND kind='check' AND step IS NOT NULL ORDER BY rowid DESC LIMIT 1", tid)
        s = json.loads(s) if s else {}
        return s.get("note") or "" if s.get("action") == "return" else ""

    async def done_note(self, tid) -> str:
        """The maker's words to the checker about the result in hand (model text: the caller wraps it)."""
        s = await self.db.fetchval("SELECT step FROM project_runs WHERE task_id=?1 AND kind='round' AND step IS NOT NULL ORDER BY rowid DESC LIMIT 1", tid)
        s = json.loads(s) if s else {}
        return s.get("note") or "" if s.get("action") == "done" else ""

    # ---- cards ----------------------------------------------------------------------------------------------
    async def add_card(self, tx, pid, kind, *, tid=None, version=None, payload=None) -> str:
        return await tx.fetchval("INSERT INTO project_cards (project_id, version, task_id, kind, payload) VALUES (?1,?2,?3,?4,?5) RETURNING id",
                                 pid, version, tid, kind, dumps(payload or {}))

    async def card(self, cid) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM project_cards WHERE id=?1", cid)

    async def open_card_at(self, message_id) -> dict | None:
        return await self.db.fetchrow("SELECT * FROM project_cards WHERE message_id=?1 AND status='open'", message_id)

    async def decide(self, cid, by, outcome, to="done") -> dict | None:
        """open -> done or closed; one winner."""
        if to not in ("done", "closed"):
            raise ValueError("to")
        return await self.db.fetchrow(f"UPDATE project_cards SET status=?2, outcome=?3, decided_by=?4, decided_at={NOW}"
                                      " WHERE id=?1 AND status='open' RETURNING *", cid, to, outcome, by)

    async def claim(self, cid, by) -> tuple[str, dict | None]:
        """7.3: open -> claimed in one UPDATE that also needs an active project (G1T094-08). Returns the card."""
        c = await self.db.fetchrow(
            f"UPDATE project_cards SET status='claimed', decided_by=?2, decided_at={NOW} WHERE id=?1 AND kind='call' AND status='open'"
            " AND (SELECT p.status FROM projects p WHERE p.id = project_cards.project_id) = 'active' RETURNING *", cid, by)
        if c:
            return "ok", c
        c = await self.card(cid)
        return ("bad_state", c) if c and c["kind"] == "call" and c["status"] == "open" else ("old_card", None)

    async def settle_claim(self, cid, outcome, reopen=False) -> dict | None:
        """claimed -> done with an outcome, or back to open when nothing was sent (3.5). Not in 9.6; the claimed
        state has no other way out."""
        return await self.db.fetchrow(
            "UPDATE project_cards SET status=?2, outcome=?3 WHERE id=?1 AND status='claimed' RETURNING *",
            cid, "open" if reopen else "done", None if reopen else outcome)

    async def unposted(self) -> list[dict]:
        return await self.db.fetch("SELECT * FROM project_cards WHERE status='open' AND message_id IS NULL ORDER BY created_at, rowid")

    async def set_message(self, cid, mid) -> None:
        await self.db.execute("UPDATE project_cards SET message_id=?2 WHERE id=?1 AND message_id IS NULL", cid, mid)

    async def retry(self, cid, by, hint: str) -> str:
        """Try again (6.8): every cap back to 0; the hint is added to owner_words."""
        try:
            return await self._retry(cid, by, hint)
        except _Abort as a:
            return a.token

    async def _retry(self, cid, by, hint):
        async with self.db.transaction() as tx:
            c = await tx.fetchrow(f"UPDATE project_cards SET status='done', outcome='retried', decided_by=?2, decided_at={NOW}"
                                  " WHERE id=?1 AND kind='stuck' AND status='open' RETURNING *", cid, by)
            if not c:
                return "old_card"
            # finished work whose check gave no verdict goes back to the check, not to the maker
            last = await tx.fetchrow("SELECT t.reason, r.kind, r.step FROM project_tasks t JOIN project_runs r ON r.task_id=t.id"
                                     " WHERE t.id=?1 AND r.kind IN ('round','check') AND r.step IS NOT NULL ORDER BY r.rowid DESC LIMIT 1", c["task_id"])
            checked = last and last["reason"] in ("check_failed", "run_failed", "persona_unavailable") and last["kind"] == "round" \
                and json.loads(last["step"])["action"] == "done"
            t = await self.move(tx, c["task_id"], ("stuck",), "reviewing" if checked else "ready", rounds=0, stale=0, returns=0, rejects=0,
                                ci_followups=0, fails=0, lens_returns=0, next_at=None, goal=None, owner_words=(hint or "").strip()[:1000] or None)
            if not t:
                raise _Abort("bad_state")  # the task is not stuck: roll the card back
            await self._audit(tx, c["project_id"], "edit", by, "retry", None, t["num"])
            return "ok"

    async def skip(self, cid, by) -> str:
        """Skip (6.8): the task and every task that depends on it, directly or not."""
        try:
            return await self._skip(cid, by)
        except _Abort as a:
            return a.token

    async def _skip(self, cid, by):
        async with self.db.transaction() as tx:
            c = await tx.fetchrow(f"UPDATE project_cards SET status='done', outcome='skipped', decided_by=?2, decided_at={NOW}"
                                  " WHERE id=?1 AND kind='stuck' AND status='open' RETURNING *", cid, by)
            if not c:
                return "old_card"
            t = await self.move(tx, c["task_id"], ("stuck",), "skipped", reason="skipped_by_owner")
            if not t:
                raise _Abort("bad_state")
            while await tx.execute(
                    f"UPDATE project_tasks SET status='skipped', reason='dependency_skipped', updated_at={NOW} WHERE project_id=?1 AND version=?2"
                    " AND status IN ('waiting','ready','stuck','waiting_owner') AND EXISTS (SELECT 1 FROM json_each(project_tasks.deps) d"
                    " JOIN project_tasks x ON x.project_id=project_tasks.project_id AND x.version=project_tasks.version AND x.num=d.value"
                    " WHERE x.status='skipped')", t["project_id"], t["version"]):
                pass
            await tx.execute("UPDATE project_cards SET status='closed' WHERE status='open' AND task_id IN (SELECT id FROM project_tasks"
                             " WHERE project_id=?1 AND version=?2 AND status='skipped')", t["project_id"], t["version"])
            await self._audit(tx, c["project_id"], "decide", by, "stuck", "skipped", t["num"])
            return "ok"

    # ---- restart, sweep -------------------------------------------------------------------------------------
    async def recover(self) -> list[str]:
        """3.6, database part. Returns run ids that hold a saved step (left `running`, their task left `running`, so
        the caller can settle them). A claimed call card ends `unknown`, its task `stuck` `call_unknown`, never sent again."""
        async with self.db.transaction() as tx:
            await tx.execute(f"UPDATE project_runs SET status='cut', finished_at={NOW} WHERE status='running' AND step IS NULL")
            await tx.execute(f"UPDATE project_tasks SET status='ready', updated_at={NOW} WHERE status='running' AND kind='work'"
                             " AND NOT EXISTS (SELECT 1 FROM project_runs r WHERE r.task_id=project_tasks.id AND r.status='running')")
            for c in await tx.fetch("UPDATE project_cards SET status='done', outcome='unknown' WHERE status='claimed' RETURNING *"):
                if await tx.execute(f"UPDATE project_tasks SET status='stuck', reason='call_unknown', feedback=?2, updated_at={NOW}"
                                    " WHERE id=?1 AND status='waiting_owner'", c["task_id"], call_unknown(c["payload"])):
                    await self.add_card(tx, c["project_id"], "stuck", tid=c["task_id"])
            return [r["ref"] for r in await tx.fetch("SELECT ref FROM project_runs WHERE status='running' AND step IS NOT NULL")]

    async def orphan_code(self) -> list[str]:
        """Code tasks still cloning or running whose project task is cancelled (3.6, G1T094-10)."""
        return [r["code"] for r in await self.db.fetch(
            "SELECT t.code FROM project_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.status='cancelled'"
            " AND c.status IN ('cloning','running')")] + [r["code"] for r in await self.orphan_tools()]

    async def orphan_tools(self, pid=None) -> list[dict]:
        """Tool builds (TASK-096) of cancelled tasks and projects that could still merge by themselves: open pull requests too, unlike a repo task's.
        Found through gap_tasks, not gap_groups.code: a Founder's later `/gap build` replaces that code, and is not ours to cancel (TASK-097)."""
        return await self.db.fetch(
            "SELECT c.code, c.status FROM projects p JOIN project_tasks t ON t.project_id=p.id"
            " JOIN gap_groups g ON g.slug GLOB 'prj-' || p.thread_id || '-' || t.id || '-*'"
            " JOIN gap_tasks x ON x.group_id=g.id AND x.origin='self_grow' JOIN code_tasks c ON c.code=x.code"
            " WHERE (t.status='cancelled' OR p.status='cancelled') AND (?1 IS NULL OR p.id=?1)"
            " AND (c.status IN ('cloning','running','shipping','open') OR (c.status IN ('failed','swept') AND c.pr_number IS NOT NULL))", pid)

    async def sweep(self) -> None:
        """2.3: only finished, cancelled and report_failed projects older than the retention days; children cascade."""
        await self.db.execute(
            "DELETE FROM projects WHERE status IN ('finished','cancelled','report_failed')"
            " AND updated_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-' || ?1 || ' days')", self.days)
