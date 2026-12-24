"""One cancel path for the button and the command, on a real database: a fake repo once hid a column that does not exist."""
from types import SimpleNamespace as NS

from test_repo import F, active, by_num, wt

from core.discord.project_cards import cancel_project
from core.projects.repo import ProjectRepo


async def test_cancel_stops_runs_code_and_cards_and_names_open_prs(db):
    repo = ProjectRepo(db, 30)
    pid = await active(repo, wt(1), wt(2, kind="code"))
    tasks = await by_num(repo, pid)
    await db.execute("INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id,pr_number,pr_url)"
                     " VALUES ('CT-DEV-0001','DEV','tek','tek','o','r','main','ai/ct-dev-0001','a goal long enough','discord',1,7,'https://github.com/o/r/pull/7')")
    await db.execute("UPDATE project_tasks SET code='CT-DEV-0001' WHERE id=?1", tasks[2]["id"])
    async with db.transaction() as tx:
        cid = await repo.add_card(tx, pid, "budget")
    await db.execute("UPDATE project_cards SET message_id=5 WHERE id=?1", cid)
    did = []

    def rec(name):
        async def f(*a, **k):
            did.append((name, a[0]["id"] if name == "close" else a[0]))
        return f
    px = NS(repo=repo, ctx=NS(db=db), wake=lambda: None, runner=NS(stop_project=lambda p: did.append(("stop", p))),
            codewatch=NS(cancel=rec("code")), surface=NS(close_card=rec("close"), say=rec("say"), status=rec("status")))
    assert await cancel_project(px, pid, F) == ["T2 https://github.com/o/r/pull/7"]
    thread = (await repo.get(pid))["thread_id"]
    assert did == [("stop", pid), ("code", ["CT-DEV-0001"]), ("close", cid), ("say", thread), ("status", pid)]
    assert await cancel_project(px, pid, F) is None and len(did) == 5
