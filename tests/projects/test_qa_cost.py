"""TASK-098 T98-08: money of QA lens runs, their range in the report and on the card, and the result report (spec 5, 9.1)."""
import asyncio

import pytest
from test_closing import active as closing_active
from test_closing import end
from test_closing import env as env  # noqa: F401  (fixture: Closing on a real database)
from test_cost import done_tasks, project, rid, run, use
from test_cost import task as cost_task
from test_lenses_flow import build, checked, plain, run_rows, task, verdicts
from test_report import mk_plan, wt

from core.projects.render import review_text

AVG = {"facts": 40_000, "figures": 20_000, "security": 30_000, "user": 10_000}  # the fixture of spec section 5, micro USD
NO_EN = "- Reviews of the results: no estimate yet"


@pytest.fixture(autouse=True)
def plain_docs(monkeypatch):
    """These tests read the report's text, so it goes out as Markdown; the Word file has its own tests (test_gdoc_docx.py)."""
    monkeypatch.setattr("core.projects.docs.PROJECT_DOC_MAX", 0)


@pytest.fixture
def px(db):
    return build(db)


async def lens_run(px, pid, lens, cost, status="ok"):
    ref = rid()
    await px.ctx.db.execute("INSERT INTO project_runs (ref, project_id, task_id, kind, lens, pass, status, finished_at) SELECT"
                            " ?1, ?2, id, 'lens', ?3, 1, ?4, strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM project_tasks WHERE project_id=?2",
                            ref, pid, lens, status)
    await use(px, f"{ref}:1", cost)


async def history(px, per_lens=3):
    pid = await project(px, 10**9)
    await cost_task(px, pid, 1, "work")
    for lens, avg in AVG.items():
        for d in (-3000, 0, 3000)[:per_lens]:  # differing costs, the same average
            await lens_run(px, pid, lens, avg + d)
    return pid


async def planned(px, *tasks, lang="en"):
    """A stored plan of version 1; returns the project id."""
    p = await px.repo.create(guild_id=1, channel_id=2, thread_id=int(rid(), 16) + 1, owner_agent="praw", topic="t", lang=lang,
                             status="reporting", budget_micro=20_000_000)
    assert await px.repo.store_plan(p["id"], 1, mk_plan(*tasks), "a" * 64)
    return p["id"]


async def report_text(px, pid):
    from core.projects.report import Report
    return (await Report(px).file(pid, 1))[1].decode()


# ---- the range ------------------------------------------------------------------------------------------------------------
async def test_range_low_is_two_lenses_high_is_four_per_work_task(px):
    await history(px)
    assert await px.cost.lens_range(3) == (150_000, 300_000)


@pytest.mark.parametrize("per_lens,n", [(0, 3), (2, 3), (3, 0)])
async def test_range_none_without_three_runs_or_work_tasks(px, per_lens, n):
    await history(px, per_lens)
    assert await px.cost.lens_range(n) is None


async def test_range_counts_only_ok_lens_runs_and_needs_all_four(px):
    pid = await history(px, 2)
    for lens in AVG:
        await lens_run(px, pid, lens, 10**6, "failed")
        await lens_run(px, pid, lens, 10**6, "cut")
    assert await px.cost.lens_range(1) is None
    for lens in ("facts", "figures", "security"):
        await lens_run(px, pid, lens, AVG[lens])
    assert await px.cost.lens_range(1) is None


async def test_report_shows_range_for_work_tasks_only(px):
    await history(px)
    pid = await planned(px, wt(1), wt(2), wt(3), wt(4, "code"))
    md = await report_text(px, pid)
    assert "- Reviews of the results: $0.15 to $0.30 for one pass; a rework adds another pass" in md
    assert md.index("- Estimate:") < md.index("- Reviews of the results:") < md.index("- Code tasks")


async def test_report_and_card_say_no_estimate_yet(px):
    tasks = [wt(1)]
    pid = await planned(px, *tasks)
    assert NO_EN in await report_text(px, pid)
    assert await px.cost.review_text(tasks) == "Reviews: no estimate yet. / ค่าตรวจผลงาน: ยังไม่มีประมาณการ"
    th = await planned(px, *tasks, lang="th")
    assert "- ค่าตรวจผลงาน: ยังไม่มีประมาณการ" in await report_text(px, th)


async def test_card_sentence_and_thai_line(px):
    await history(px)
    assert await px.cost.review_text([wt(1), wt(2), wt(3)]) == "Reviews: $0.15 to $0.30 per pass. / ค่าตรวจผลงาน: $0.15 ถึง $0.30 ต่อรอบ"
    assert review_text((150_000, 300_000), "th") == "- ค่าตรวจผลงาน: $0.15 ถึง $0.30 ต่อการตรวจหนึ่งรอบ หากต้องแก้งานจะมีรอบเพิ่ม"


async def test_switch_off_report_and_card_as_today(px):
    await history(px)
    pid = await planned(px, wt(1))
    on = await report_text(px, pid)
    px.ctx.settings.v["qa.lenses"] = "off"
    off = await report_text(px, pid)
    assert off == "\n".join(x for x in on.split("\n") if not x.startswith("- Reviews of the results:")) and off != on
    assert await px.cost.review_text([wt(1)]) is None


# ---- money ----------------------------------------------------------------------------------------------------------------
async def test_lens_run_is_spend_but_not_in_the_average_of_a_task(px):
    await done_tasks(px, "work", 3, 1000, 60)
    pid = await done_tasks(px, "work", 1, 1000, 60)
    before, spent = await px.cost.estimate([{"kind": "work"}]), await px.cost.spent(pid)
    t = await px.ctx.db.fetchval("SELECT id FROM project_tasks WHERE project_id=?1", pid)
    ref = rid()
    await run(px, pid, ref, "round", t, 0)
    await px.ctx.db.execute("UPDATE project_runs SET kind='lens', lens='facts', pass=1 WHERE ref=?1", ref)
    await use(px, f"{ref}:1", 500_000)
    assert await px.cost.estimate([{"kind": "work"}]) == before == (1000, 60)
    assert await px.cost.spent(pid) == spent + 500_000


async def test_at_full_budget_running_lens_settles_and_no_new_one_starts(px):
    px.ctx.engine.hold = asyncio.Event()
    pid = await checked(px, plain())
    tid = (await task(px, pid))["id"]
    running = asyncio.create_task(px.lensflow.run(tid, "facts"))
    for _ in range(200):
        if await run_rows(px):
            break
        await asyncio.sleep(0.01)
    await use(px, (await run_rows(px))[0]["ref"], 100_000_000)
    px.ctx.engine.hold.set()
    await running
    assert (await verdicts(px, pid))["facts"] == "accept"
    await px.lensflow.run(tid, "user")
    assert len(await run_rows(px)) == 1 and (await verdicts(px, pid))["user"] is None


# ---- the result report ----------------------------------------------------------------------------------------------------
async def lens(px, pid, num, key, verdict, n=1):
    t = next(t for t in await px.repo.tasks(pid) if t["num"] == num)
    await px.ctx.db.execute("INSERT INTO project_lenses (task_id, pass, lens, verdict, decided_by) VALUES (?1,?2,?3,?4,?5)",
                            t["id"], n, key, verdict, "discord:1" if verdict == "waived" else None)


async def result(px, pid):
    await px.closing.run(pid)
    return px.surface.files[-1][2].decode() if px.surface.files else px.ctx.mcp.calls[-1][1]["content"]


@pytest.mark.parametrize("lang,checked_line,waived_line", [
    ("en", "- Reviewed: T1 (Facts and sources, The user's view)", "- Accepted without a review: T1 (Security, privacy and law)"),
    ("th", "- ตรวจแล้ว: T1 (ข้อเท็จจริงและแหล่งที่มา, มุมมองผู้ใช้)", "- รับงานโดยไม่ได้ตรวจ: T1 (ความปลอดภัย ข้อมูลส่วนบุคคล และกฎหมาย)")])
async def test_result_report_names_checked_and_accepted_unchecked(env, lang, checked_line, waived_line):
    pid = await closing_active(env, wt(1), wt(2))
    await env.repo.db.execute("UPDATE projects SET lang=?2 WHERE id=?1", pid, lang)
    # pass 1: facts objects, user accepts; pass 2: facts accepts, security is waived
    await lens(env, pid, 1, "facts", "return")
    await lens(env, pid, 1, "user", "accept")
    await lens(env, pid, 1, "facts", "accept", 2)
    await lens(env, pid, 1, "security", "waived", 2)
    await end(env, pid, 1)
    await end(env, pid, 2, "skipped")
    md = await result(env, pid)
    assert checked_line in md and waived_line in md and "T2 (" not in md


async def test_waived_lens_that_accepted_later_is_not_named_unchecked(env):
    pid = await closing_active(env, wt(1))
    await lens(env, pid, 1, "facts", "waived")
    await lens(env, pid, 1, "facts", "accept", 2)
    await end(env, pid, 1)
    md = await result(env, pid)
    assert "- Reviewed: T1 (Facts and sources)" in md and "without a review" not in md


async def test_task_carried_into_a_new_version_keeps_its_review_lines(env):
    pid = await closing_active(env, wt(1), wt(2))
    await lens(env, pid, 1, "facts", "waived")
    await end(env, pid, 1)
    v = await env.repo.new_version(pid, words="more", budget_micro=20_000_000, by="discord:1")
    assert await env.repo.store_plan(pid, v["n"], mk_plan(wt(3), carried=[1]), "b" * 64)
    card = await env.repo.publish(pid, v["n"])
    assert (await env.repo.approve(card["id"], "discord:1"))[0] == "ok"
    await end(env, pid, 3)
    assert "- Accepted without a review: T1 (Facts and sources)" in await result(env, pid)


async def test_no_lenses_gives_the_result_report_of_today(env):
    pid = await closing_active(env, wt(1))
    await end(env, pid, 1)
    md = await result(env, pid)
    assert "Review" not in md and f"- T1 done: Task 1 https://x.test/1\n\nPlanned budget:" in md
