"""TASK-098 T98-23 (spec 6.4, 6.5; G1T098-04, -05, -07, -08): the hire and what the member may do."""
import asyncio
import dataclasses
import json
import re
import types

import pytest

from core.agents.prompt_builder import build_system
from core.config import PROJECT_ROOT
from core.growth import GrowthError
from core.growth.ext import Growth
from core.growth.lessons import LessonService
from core.growth.personas import RuntimePersonaRegistry, StaffService
from core.interfaces import Actor, ToolResult, ToolSpec
from core.staff.hire import Hire
from core.staff.members import MEMBER_BUILTIN, MEMBER_LISTED, MEMBER_TOOLS, MEMBER_TURN, STAFF_MODEL
from core.tools_builtin import loader
from tests.staff.test_check import PROFILE, REQ
from tests.staff.test_profile import COVERED, DONE, add, hand_in, world, yes
from tests.test_agent_engine import C, T, U, Sink, make, persona, req
from tests.test_growth_registry import PROMPTS, files, hired_row
from tests.test_persona_settings import _tool_specs

ADMIN = Actor("cli", "admin")


async def hired(db, *, ready=hand_in, **req_over):
    """A request with a stored answer, and the services of a hire."""
    ctx, ad, repo, prof = await world(db, [ready(), DONE])
    ctx.growth = Growth(None, None, StaffService(ctx))
    ctx.growth.overlays = types.SimpleNamespace(prompt_block=no_lessons)
    rid = await add(repo, **req_over)
    assert (await prof.run(rid))["answer"]
    return ctx, ad, repo, rid


async def no_lessons(persona):
    return ""


async def rows(db, table):
    return await db.fetch(f"SELECT * FROM {table}")


async def test_the_member_works_without_a_restart(db):
    ctx, ad, repo, rid = await hired(db)
    pid = f"legal-s{rid}"
    assert await ctx.hr.create(rid) == "hired"
    p = ctx.personas.get(pid)
    assert (p.name, p.aliases, p.call_names, p.dept, p.model, p.cheap_model) == (
        PROFILE["name"], (pid,), (pid,), "legal", STAFF_MODEL, STAFF_MODEL)
    assert p.member and p.skill == REQ["skill"] and p.tools == MEMBER_LISTED and bool(p.deny) and "approval_request" in p.deny
    assert f"# {PROFILE['name']}" in p.body and f"### How you work\n{PROFILE['method']}" in p.body and "{" not in p.body
    (row,) = await rows(db, "personas_runtime")
    assert (row["kind"], row["updated_by"], row["model"], json.loads(row["aliases"])) == ("hired", "cli:system", STAFF_MODEL, [pid])
    m = await repo.member(pid)
    assert (m["head"], m["source"], m["asked_by"], m["outside_text"]) == ("thara", "chat", "discord:123456789012345678", 1)
    assert 100 <= len(m["profile"]) <= 3000
    r = await repo.request(rid)
    assert (r["status"], r["persona"], r["code"]) == ("hired", pid, None)
    notices = {n["kind"]: n for n in await rows(db, "staff_notices")}
    assert notices["hired"]["persona"] == pid and f"is ready for \"{REQ['skill']}\"" in notices["answer"]["text"]
    audit = await db.fetchrow("SELECT * FROM audit_log WHERE action='hire'")
    value = json.loads(audit["new_value"])
    assert (audit["ref"], audit["field"], audit["actor"]) == (pid, "hr", "agent:fahsai") and len(value["sha256"]) == 64
    assert await ctx.hr.create(rid) == "hired" and len(await rows(db, "staff_members")) == 1
    ad.script = [[T("hello"), U()]]
    res = await ctx.engine.run(req(Sink(), agent_id=pid))
    assert res.ok and res.text == "hello" and ad.calls[-1]["model"] == STAFF_MODEL.split("/")[1]
    offered = {t.name for t in ad.calls[-1]["tools"]}
    assert offered <= set(MEMBER_TOOLS)
    again = await RuntimePersonaRegistry.load(db, files(), PROMPTS, "google/cheap", ctx.log)  # after a restart
    assert again.get(pid) == p


async def test_a_member_of_a_project_outlives_the_project(db):
    ctx, ad, repo, rid = await hired(db)
    await db.execute("INSERT INTO projects (guild_id, channel_id, thread_id, owner_agent, topic, lang, status, budget_micro)"
                     " VALUES (1,2,3,'thara','t','en','reporting',1000000)")
    await db.execute("UPDATE staff_requests SET origin='project', asked_by=NULL, project_id=1, version=1")
    assert await ctx.hr.create(rid) == "hired"
    await db.execute("DELETE FROM projects")
    await ctx.personas.reload()
    assert (await repo.member(f"legal-s{rid}"))["source"] == "P-1" and ctx.personas.get(f"legal-s{rid}").member
    assert not [n for n in await rows(db, "staff_notices") if n["kind"] == "answer"]


@pytest.mark.parametrize("break_,code", [("channel", "notice_blocked"), ("default", "notice_blocked"), ("switch", "switch_off"),
                                         ("cancel", "cancelled"), ("id", "id_taken"), ("name", "name_taken")])
async def test_refused_hires_create_nobody(db, break_, code):
    ctx, ad, repo, rid = await hired(db)

    async def no():
        return False
    if break_ == "channel":
        ctx.hr.can_post = no
    elif break_ == "default":
        ctx.hr = Hire(ctx)
    elif break_ == "switch":
        await ctx.settings.set("staff.auto_hire", "off", "cli:test")
    elif break_ == "cancel":
        await db.execute("UPDATE staff_requests SET origin='project', asked_by=NULL")
    elif break_ == "id":
        await hired_row(db, pid=f"legal-s{rid}", name="Old One", aliases='["old one"]', status="fired")
        await ctx.personas.reload()
    elif break_ == "name":
        await hired_row(db, name=PROFILE["name"])
        await ctx.personas.reload()
    before = len(await rows(db, "personas_runtime"))
    assert await ctx.hr.create(rid) == code
    assert not await rows(db, "staff_members") and len(await rows(db, "personas_runtime")) == before
    r = await repo.request(rid)
    assert r["status"] == ("dropped" if code in ("switch_off", "cancelled") else "refused") and r["code"] == code


async def test_a_name_collision_after_the_commit_fires_the_row(db):
    ctx, ad, repo, rid = await hired(db)
    await hired_row(db, name=PROFILE["name"])  # not in the registry yet: the check before the commit cannot see it
    assert await ctx.hr.create(rid) == "name_taken"
    pid = f"legal-s{rid}"
    assert ctx.personas.get(pid) is None and (await repo.member(pid))["status"] == "fired"
    r = await repo.request(rid)
    assert (r["status"], r["code"]) == ("refused", "name_taken")
    assert [(n["kind"], n["status"]) for n in await rows(db, "staff_notices")] == [
        ("hired", "closed"), ("answer", "closed"), ("answer", "unsent")]


async def test_a_hire_cancelled_after_its_commit_still_loads_the_member(db, monkeypatch):  # G2T098A-10
    ctx, ad, repo, rid = await hired(db)
    reload, started = ctx.personas.reload, asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(0.05)
        await reload()

    monkeypatch.setattr(ctx.personas, "reload", slow)
    job = asyncio.ensure_future(ctx.hr.create(rid))
    await started.wait()
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    await asyncio.sleep(0.2)
    assert (await repo.request(rid))["status"] == "hired" and ctx.personas.get(f"legal-s{rid}")


async def test_covered_and_unanswered_requests_are_not_hired(db):
    ctx, ad, repo, prof = await world(db, [COVERED, DONE])
    ctx.growth = Growth(None, None, StaffService(ctx))
    rid = await add(repo)
    assert await ctx.hr.create(rid) == "not_ready"
    await prof.run(rid)
    assert await ctx.hr.create(rid) == "covered" and not await rows(db, "staff_members")


# ---- G1T098-05: a word that masking changes ------------------------------------------------------------------
@pytest.mark.parametrize("over", [{"name": "Pay to bearer"}, {"role": "Reviews cheques payable to bearer"}])
async def test_bearer_creates_nobody(db, over):
    ctx, ad, repo, prof = await world(db, [hand_in(**over), DONE])
    r = await prof.run(await add(repo))
    assert (r["status"], r["tries"], r["code"], r["answer"]) == ("writing", 1, "secret", None)
    await db.execute("UPDATE staff_requests SET answer=?1", json.dumps({**PROFILE, **over}))  # the hire checks again
    ctx.growth = Growth(None, None, StaffService(ctx))
    assert await Hire(ctx, yes).create(r["id"]) == "secret" and not await rows(db, "personas_runtime")


@pytest.mark.parametrize("member", [True, False])
async def test_a_bearer_row_put_in_by_hand_is_not_loaded(db, member):
    ctx, ad, repo, rid = await hired(db)
    pid = f"legal-s{rid}"
    if member:
        assert await ctx.hr.create(rid) == "hired"
    else:
        await hired_row(db, pid=pid, name="Ben Two", aliases='["ben two"]')
    await db.execute("UPDATE personas_runtime SET role='Reviews cheques payable to bearer'")
    await ctx.personas.reload()
    assert ctx.personas.get(pid) is None
    build_system(ctx.personas.get("praw"), ctx.personas.all(), ctx.config, req(Sink()))


async def test_no_prompt_shows_the_model_written_role(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    for pid, extra in (("praw", ""), ("thara", ""), ("praw", "## Project review: lens")):
        text, _ = build_system(ctx.personas.get(pid), ctx.personas.all(), ctx.config, req(Sink(), system_extra=extra))
        assert f"legal-s{rid} | {PROFILE['name']} | legal | specialist in legal" in text and PROFILE["role"] not in text


@pytest.mark.parametrize("template", ["", "---\neffort: medium\ntools: [approval_request]\ntraits: []\ncolor: '#000000'\nfragments: []\n---\nx"])
async def test_an_invalid_member_template_loads_no_member(db, tmp_path, template):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    (tmp_path / "_system").mkdir()
    (tmp_path / "_fragments").mkdir()
    for f in (PROMPTS / "_fragments").iterdir():
        (tmp_path / "_fragments" / f.name).write_text(f.read_text())
    (tmp_path / "_system" / "hired-persona.md").write_text((PROMPTS / "_system" / "hired-persona.md").read_text())
    (tmp_path / "_system" / "hired-member.md").write_text(template)
    reg = await RuntimePersonaRegistry.load(db, files(), tmp_path, "google/cheap", ctx.log)
    assert reg.template_ok and not reg.member_template_ok and reg.get(f"legal-s{rid}") is None
    assert not reg.member_fits("x-s1", "A B", "role", "legal", "skill", "p")


async def test_unreadable_member_rows_load_no_hired_persona(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    await hired_row(db)
    fetch = db.fetch

    async def broken(sql, *args):
        if "staff_members" in sql:
            raise RuntimeError("unreadable")
        return await fetch(sql, *args)
    ctx.personas.db = types.SimpleNamespace(fetch=broken)
    await ctx.personas.reload()
    assert ctx.personas.get(f"legal-s{rid}") is None and ctx.personas.get("ben") is None and ctx.personas.get("thara")
    build_system(ctx.personas.get("praw"), ctx.personas.all(), ctx.config, req(Sink()))


async def test_an_env_suffix_that_is_taken_refuses_the_id(db):
    ctx, ad, repo, rid = await hired(db)
    await hired_row(db, pid=f"legal_s{rid}", name="Old Two", aliases='["old two"]')
    await ctx.personas.reload()
    assert await ctx.hr.create(rid) == "id_taken" and not await rows(db, "staff_members")


def test_no_model_facing_tool_changes_a_persona():
    """Source pin: nothing a model can call moves, fires or re-tools a persona."""
    calls = re.compile(r"\.(fire|move|persona_set|persona_reset|add_dept|_move|hire)\(|(INTO|UPDATE) personas_runtime")
    found = [str(f.relative_to(PROJECT_ROOT)) for d in ("core/agent_tools", "core/mcp", "core/selftools", "core/tools_builtin", "tools")
             for f in (PROJECT_ROOT / d).rglob("*.py") if ".venv" not in str(f) and calls.search(f.read_text())]
    assert not found
    assert calls.search("await staff.fire(pid)") and calls.search("UPDATE personas_runtime SET")


# ---- 6.5: tools ----------------------------------------------------------------------------------------------
EVERY_TOOL = sorted({n for n, _ in _tool_specs()} | set(loader.MODULES) | {"github_create_issue", "added_later"})
TURN = {"respond", *MEMBER_TURN}
HEADS = {"all": (("*",), ()), "some": (("respond", "knowledge_*"), ("web_search", "task_update")), "none": None,
         "empty": ((), MEMBER_BUILTIN)}  # a head that may use nothing
ALLOWED = {"all": set(MEMBER_TOOLS),
           "some": TURN | {"knowledge_read_index", "knowledge_read", "knowledge_search", "knowledge_write"}
           | (set(MEMBER_BUILTIN) - {"web_search"}),
           "none": TURN, "empty": TURN}


def spec(name, ran):
    async def h(tctx, a):
        ran.append(name)
        return ToolResult(ok=True, content="x")
    return ToolSpec(name, "d", {"type": "object", "additionalProperties": False, "properties": {}}, h, override_only=True)


async def member_of(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    return dataclasses.replace(ctx.personas.get(f"legal-s{rid}"), model="google/gemini-x")


def engine_for(member, head, script, ran, hr="real"):
    people = {member.id: member}
    if head is not None:
        people["thara"] = dataclasses.replace(persona(head[0]), id="thara", dept="legal", deny=head[1])
    e, ctx, ad, log = make(script, tools=[spec(n, ran) for n in EVERY_TOOL if n != "respond"])
    ctx.personas = types.SimpleNamespace(get=people.get, all=lambda: list(people.values()))

    async def head_of(code):
        return "thara" if head is not None else None
    ctx.settings = types.SimpleNamespace(head=head_of)
    ctx.hr = Hire(ctx) if hr == "real" else hr
    return e, ctx, ad, log, people


async def offered_and_forced(e, ad, log, member, ran, allowed):
    ad.script = [[*(C(n, {}, id=f"c{i}") for i, n in enumerate(EVERY_TOOL) if n != "respond"), U()], [T("done"), U()]]
    ad.calls.clear()
    ran.clear()
    log.recs.clear()
    q = req(Sink(), agent_id=member.id, trigger="project_task", human_user_id=None, human_actor=None,
            tools_override=tuple(EVERY_TOOL))
    assert (await e.run(q)).ok
    assert {t.name for t in ad.calls[0]["tools"]} == allowed & set(EVERY_TOOL)
    assert set(ran) == allowed & set(EVERY_TOOL) - {"respond"}
    assert {r["error"] for r in log.ev("tool.call") if not r["ok"]} == {"tool_denied"}


@pytest.mark.parametrize("head", ["all", "some", "none", "empty"])
async def test_every_tool_offered_and_forced(db, head):
    member, ran = await member_of(db), []
    e, ctx, ad, log, _ = engine_for(member, HEADS[head], [], ran)
    assert set(MEMBER_TOOLS) <= set(EVERY_TOOL)
    await offered_and_forced(e, ad, log, member, ran, ALLOWED[head])


async def test_the_head_is_read_again_at_each_run(db):
    member, ran = await member_of(db), []
    e, ctx, ad, log, people = engine_for(member, HEADS["all"], [], ran)
    await offered_and_forced(e, ad, log, member, ran, ALLOWED["all"])
    people["thara"] = dataclasses.replace(people["thara"], tools=HEADS["some"][0], deny=HEADS["some"][1])
    await offered_and_forced(e, ad, log, member, ran, ALLOWED["some"])


class Broken:
    async def cut(self, persona):
        raise RuntimeError("down")


@pytest.mark.parametrize("hr", [None, Broken()], ids=["none", "raising"])
async def test_no_working_hr_leaves_respond_and_the_turn_tools(db, hr):
    member, ran = await member_of(db), []
    e, ctx, ad, log, _ = engine_for(member, HEADS["all"], [], ran, hr=hr)
    await offered_and_forced(e, ad, log, member, ran, TURN)


# ---- commands, lessons ---------------------------------------------------------------------------------------
async def test_owner_commands_on_a_member_only_narrow(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    pid, sv = f"legal-s{rid}", ctx.growth.staff
    for n in ("knowledge_write", "approval_request", "task_create"):
        ctx.tools.register(dataclasses.replace(spec(n, []), override_only=False))
    ctx.tools.register(spec("web_search", []))

    async def owner(actor):
        return None
    sv._owner = owner
    await sv.persona_set(pid, "tools", "-web_search -knowledge_write +task_create", ADMIN)
    p = ctx.personas.get(pid)
    assert p.member and "web_search" in p.deny and "knowledge_write" in p.deny and "respond" not in p.deny
    assert "task_create" in p.deny and "approval_request" in p.deny
    assert not {"task_create", "approval_request", "knowledge_write"} & set(p.tools)
    cut = await ctx.hr.cut(p)
    assert "web_search" in cut.deny and "task_create" in cut.deny
    await sv.persona_reset(pid, "tools", ADMIN)
    assert "web_search" not in ctx.personas.get(pid).deny

    with pytest.raises(GrowthError, match="name_invalid"):
        await sv.persona_set(pid, "name", "Pay to bearer", ADMIN)
    with pytest.raises(GrowthError, match="head_invalid"):
        await sv.move(pid, "sales", True, ADMIN)
    await sv.move(pid, "sales", False, ADMIN)
    assert (await repo.member(pid))["dept"] == "sales" and ctx.personas.get(pid).dept == "sales"
    assert [m["persona"] for m in await repo.members(dept="sales")] == [pid]
    await sv.fire(pid, "no work", ADMIN)
    assert ctx.personas.get(pid) is None and not await repo.members()


async def test_a_manual_hire_cannot_add_a_name_that_breaks_prompts(db):
    ctx, *_ = await world(db)
    with pytest.raises(GrowthError, match="role_invalid"):
        await StaffService(ctx).hire(pid="ben", name="Ben", aliases="benny", role="Pays the bearer", dept="dev",
                                     model="google/cheap", actor=ADMIN)
    assert not await rows(db, "personas_runtime")


async def test_a_member_proposes_no_lesson(db):
    ctx, ad, repo, rid = await hired(db)
    await ctx.hr.create(rid)
    ctx.providers, called = {}, []

    class Watch(dict):
        def get(self, k):
            called.append(k)
            return None
    ctx.providers = Watch()
    lessons = LessonService(ctx, None)
    task = {"assignee_agent": f"legal-s{rid}", "status": "done", "title": "t", "short_id": 1}
    assert await lessons.propose(task) == [] and not called and not await rows(db, "lessons")
    await lessons.propose({**task, "assignee_agent": "thara"})  # a normal persona still reaches the model
    assert called


async def test_a_member_is_open_at_the_member_sites_and_closed_as_head(db, tmp_path):
    """Spec 6.5: the three sites that `is_disabled` or the job name had wrong."""
    from core.gate.reply_gate import ReplyGate
    from core.settings.service import SettingsError
    from core.tools_builtin.service import BuiltinTools as Service
    from core.voice.talk import _names
    ctx, _, _, rid = await hired(db)
    assert await ctx.hr.create(rid) == "hired"
    pid = f"legal-s{rid}"
    p = ctx.personas.get(pid)
    ctx.settings.is_disabled = lambda i: i == pid  # no bot of its own (F-1)
    svc = types.SimpleNamespace(access={"calc": {"*"}}, _specs={"calc": None}, ctx=ctx)
    assert Service.allowed(svc, p, "calc") and not Service.allowed(svc, dataclasses.replace(p, member=False), "calc")

    gate = types.SimpleNamespace(cfg=types.SimpleNamespace(persona_name_suffix=""), ctx=ctx)
    assert pid not in [i for i, _ in ReplyGate.tier1(gate, p.name)]
    assert pid in [i for i, _ in ReplyGate.tier1(gate, f"{pid} help")]
    assert [n for n, i in _names(ctx.personas, "") if i == pid] == [pid]

    with pytest.raises(SettingsError):
        ctx.settings.is_disabled = lambda i: False  # the CLI has no disabled list
        ctx.settings.validate("approval.head.leg", pid)


@pytest.mark.parametrize("status,code", [("hired", None), ("covered", None), ("refused", "dept_full")])
async def test_the_chat_answers_show_model_text_as_text(db, status, code):  # G2T098A-02, G1T098-11: A1 to A3
    from core.staff.hire import answer_text
    ctx, _, _, _ = await hired(db)
    bad = "[here](http://x.example) ||hidden|| <@1>"
    text = answer_text(ctx, {"skill": bad, "head": "thara"}, status, code, persona="legal-s9", name=bad)
    assert "\\[here\\]" in text and "[here]" not in text and "||hidden||" not in text and "<@1>" not in text


async def test_six_hires_at_once_keep_the_department_cap(db):  # G2T098A-02: the lock in Hire.create
    ctx, _, repo, first = await hired(db)
    answer = (await repo.request(first))["answer"]
    ids = [first]
    for i, name in enumerate(("Nora Vale", "Orin Pike", "Pia Stone", "Quill Ash", "Rhea Fox"), 2):
        rid = await add(repo, skill=f"Speciality number {i}")
        await repo.update_request(rid, answer=json.dumps({**json.loads(answer), "name": name}))
        ids.append(rid)
    got = await asyncio.gather(*(ctx.hr.create(r) for r in ids))
    assert sorted(got) == ["dept_full"] * 3 + ["hired"] * 3 and len(await rows(db, "staff_members")) == 3
