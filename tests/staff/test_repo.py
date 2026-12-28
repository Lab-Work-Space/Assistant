"""TASK-098 T98-21: the repository writes and reads every Part A table of migration 0019."""
import sqlite3

import pytest

from core.staff.repo import StaffRepo


async def add_member(db, persona="legal-s1", *, request_id=1, dept="legal", skill="Contract review", day="2026-12-27",
                     status="active", profile="p" * 100):
    await db.execute("INSERT INTO personas_runtime (id, kind, name, aliases, role, model, dept, status, updated_by) "
                     "VALUES (?1,'hired',?1,json_array(?1),'does things','google/cheap',?2,?3,'cli:system')", persona, dept, status)
    return await StaffRepo(db).add_member(
        persona=persona, request_id=request_id, dept=dept, head="thara", source="chat", skill=skill,
        why="Contracts wait too long.", first_job="Review the contract.", outside_text=0, profile=profile, day=day)


def chat(**over):
    return {"origin": "chat", "dept": "legal", "head": "thara", "asked_by": "discord:123456789012345678",
            "channel_id": 5, "status": "writing", "skill": "Contract review", "why": "Contracts wait too long.",
            "first_job": "Review the contract.", **over}


async def test_requests(db):
    r = StaffRepo(db)
    q = await r.add_request(**chat(run_ref="a" * 32))
    assert q["id"] == 1 and q["outside_text"] == 1 and q["ended_at"] is None
    assert (await r.request(1))["skill"] == "Contract review" and (await r.by_run("a" * 32))["id"] == 1
    assert await r.open_chat_count() == 1 and [x["id"] for x in await r.requests(status=("writing",))] == [1]
    q = await r.update_request(1, tries=1, code="secret")
    assert (q["tries"], q["code"], q["ended_at"]) == (1, "secret", None)
    q = await r.update_request(1, status="refused")
    assert q["ended_at"] and await r.open_chat_count() == 0
    assert await r.update_request(1, status="writing") is None  # an ended request never opens again
    with pytest.raises(ValueError):
        await r.update_request(1, **{"id=1 --": 1})
    with pytest.raises(ValueError):
        await r.add_request(**chat(nope=1))
    assert await r.purge(30) == 0
    await db.execute("UPDATE staff_requests SET ended_at='2000-01-01T00:00:00.000Z'")
    assert await r.purge(30) == 1 and await r.request(1) is None


async def test_steps(db):
    r = StaffRepo(db)
    await db.execute("INSERT INTO projects (guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro)"
                     " VALUES (1,2,3,'thara','t','en','reporting',1000000)")
    await db.execute("INSERT INTO project_versions (project_id, n, budget_micro) VALUES (1,1,1000000)")
    assert await r.open_step(1, 1) is True and await r.open_step(1, 1) is False
    assert (await r.step(1, 1))["ended_at"] is None and len(await r.open_steps()) == 1
    assert await r.end_step(1, 1, "timeout") is True and await r.end_step(1, 1, "complete") is False
    assert (await r.step(1, 1))["end_reason"] == "timeout" and not await r.open_steps()
    q = await r.add_request(origin="project", project_id=1, version=1, dept="legal", head="thara", channel_id=3,
                            status="asking")
    assert [x["id"] for x in await r.requests(project_id=1, version=1)] == [q["id"]]


async def test_members_and_audit(db):
    r = StaffRepo(db)
    await add_member(db)
    m = await r.member("legal-s1")
    assert (m["dept"], m["status"], m["name"]) == ("legal", "active", "legal-s1")
    assert [x["persona"] for x in await r.members(dept="legal")] == ["legal-s1"] and not await r.members(dept="sales")
    await db.execute("UPDATE personas_runtime SET status='fired'")
    assert not await r.members() and (await r.member("legal-s1"))["status"] == "fired"
    await r.set_member_dept("legal-s1", "sales")
    assert (await r.member("legal-s1"))["dept"] == "sales"
    with pytest.raises(sqlite3.IntegrityError):
        await add_member(db, "legal-s2", request_id=2, profile="p" * 3001)
    await r.audit("legal-s1", "hire", "value", "agent:fahsai")
    row = await db.fetchrow("SELECT * FROM audit_log WHERE scope='persona'")
    assert (row["ref"], row["action"], row["field"], row["new_value"], row["actor"]) == (
        "legal-s1", "hire", "hr", "value", "agent:fahsai")


async def test_notices(db):
    r = StaffRepo(db)
    await add_member(db)
    h = await r.add_notice("hired", persona="legal-s1")
    assert await r.add_notice("hired", persona="legal-s1") is None  # one per member
    a = await r.add_notice("answer", channel_id=5, text="done")
    i = await r.add_notice("idle", persona="legal-s1", month="2026-12")
    now = "2999-01-01T00:00:00.000Z"
    assert {x["id"] for x in await r.due_notices(now)} == {h["id"], a["id"], i["id"]}
    await r.retry_notice(h["id"], "2999-06-01T00:00:00.000Z")
    assert (await r.notice(h["id"]))["tries"] == 1
    await r.sent(a["id"], 77)
    await r.close_notice(i["id"])
    assert await r.due_notices(now) == []
    await db.execute("UPDATE staff_notices SET created_at='2000-01-01T00:00:00.000Z'")
    assert await r.purge(30) == 2 and await r.notice(h["id"]) is not None


async def test_writes_join_a_callers_transaction(db):
    r = StaffRepo(db)
    with pytest.raises(RuntimeError):
        async with db.transaction() as tx:
            q = await r.add_request(tx, **chat())
            await r.update_request(q["id"], tx, status="dropped", code="gate")
            await r.add_notice("answer", tx=tx, channel_id=5, text="x")
            await r.audit("R-1", "refuse", "gate", "agent:fahsai", tx)
            raise RuntimeError
    assert await db.fetchval("SELECT COUNT(*) FROM staff_requests") == 0
    assert await db.fetchval("SELECT COUNT(*) FROM staff_notices") == 0


async def test_the_asker_and_their_words_are_cleared_after_the_retention_time(db):  # G2T098A-08
    r = StaffRepo(db)
    await add_member(db)
    await db.execute("UPDATE staff_members SET asked_by='discord:123456789012345678'")
    await r.purge(30)
    assert (await r.member("legal-s1"))["asked_by"]
    await db.execute("UPDATE staff_members SET created_at='2000-01-01T00:00:00.000Z'")
    await r.purge(30)
    m = await r.member("legal-s1")
    assert (m["asked_by"], m["why"], m["first_job"], m["skill"]) == (
        None, "(cleared after retention)", "(cleared after retention)", "Contract review")
