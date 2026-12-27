"""TASK-098 (spec 6.7): the department head takes over the open work of a removed member. No run is started here."""
from core.approvals.depts import code_of
from core.staff.members import can_work
from core.staff.repo import StaffRepo
from core.tasks.repo import Repo as TaskRepo

FINAL = "('done','skipped','cancelled')"
_WORK = (f"SELECT t.*, p.owner_agent FROM project_tasks t JOIN projects p ON p.id=t.project_id WHERE t.kind='work'"
         f" AND t.status NOT IN {FINAL} AND (t.maker=?1 OR t.checker=?1) ORDER BY t.id")
_CHAT = "SELECT 1 FROM tasks WHERE assignee_agent=?1 AND status IN ('open','in_progress')"


async def open_work(db, persona_id: str) -> int:
    """The number of tasks a takeover would move now."""
    return len(await db.fetch(_WORK, persona_id)) + len(await db.fetch(_CHAT, persona_id))


async def takeover(ctx, persona_id: str, by: str | None = None) -> tuple[int, str]:
    """-> (tasks moved, new owner of the work). Safe to run again. `by` is the audit actor of the removal;
    without it, whoever fired the member. A persona that is no member moves nothing."""
    db = ctx.db
    member = await StaffRepo(db).member(persona_id)
    if not member:
        return 0, "praw"
    head = await ctx.settings.head(code_of(member["dept"]))
    to = head if head and head != persona_id and can_work(ctx, head) else "praw"
    if not await db.fetchrow(_WORK + " LIMIT 1", persona_id) and not await db.fetchrow(_CHAT, persona_id):
        return 0, to
    by = by or await db.fetchval("SELECT updated_by FROM personas_runtime WHERE id=?1", persona_id)
    heads = []
    for code in sorted({code_of(p.dept) for p in ctx.personas.all()}):
        if (h := await ctx.settings.head(code)) and can_work(ctx, h):
            heads.append(h)
    everyone = [p.id for p in ctx.personas.all()]
    moved = 0

    async def audit(tx, ref, field, new):
        await tx.execute("INSERT INTO audit_log (scope, ref, action, field, new_value, actor)"
                         " VALUES ('task',?1,'edit',?2,?3,?4)", ref, field, new, by)

    async with db.transaction() as tx:
        for t in await tx.fetch(_WORK, persona_id):
            maker = to if t["maker"] == persona_id else t["maker"]
            checker = t["checker"]
            if checker in (persona_id, maker):  # Q-1: nobody checks its own work
                gone = (persona_id, maker)
                checker = next((i for i in (checker, t["owner_agent"], "praw", *sorted(heads))
                                if i and i not in gone and can_work(ctx, i)),
                               next((i for i in everyone if i not in gone), checker))
            await tx.execute("UPDATE project_tasks SET maker=?2, checker=?3, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                             " WHERE id=?1", t["id"], maker, checker)  # one statement: CHECK (checker <> maker)
            ref = f"P-{t['project_id']}:T{t['num']}"
            if maker != t["maker"]:
                await audit(tx, ref, "maker", maker)
            if checker != t["checker"]:
                await audit(tx, ref, "checker", checker)
            moved += 1
            # a run of the removed member that is still going settles nothing (settle looks only at `running` rows)
            for kind, was in (("round", t["maker"]), ("check", t["checker"])):
                if was == persona_id and await tx.execute(
                        "UPDATE project_runs SET status='cut', finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                        " WHERE task_id=?1 AND kind=?2 AND status='running'", t["id"], kind) and kind == "round":
                    await tx.execute("UPDATE project_tasks SET status='ready' WHERE id=?1 AND status='running'", t["id"])
        for task in await TaskRepo(db).reassign(tx, persona_id, to):
            await audit(tx, task["code"], "assignee", to)
            moved += 1
    if moved:
        ctx.log.write_log("staff", "staff.takeover", "NOTICE", persona=persona_id, n=moved)
    return moved, to
