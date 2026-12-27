"""T94-23: DiscordSurface, the `proj` button handler and its forms, with fake Discord objects and fake project services."""
import asyncio
import json
from types import SimpleNamespace as NS

import discord
import pytest

from core.discord import project_cards as PC
from core.discord.buttons import Router, make_custom_id
from core.interfaces import Actor
from tests.discord_fakes import FakeLog

OWNER, OTHER, CH, ME, ROLE = 444444444444444401, 444444444444444402, 555, 900, 777
CID = "12345678-1234-4234-8234-123456789012"
SECRET = "ZQXW-secret-title"


class Chan:
    def __init__(self, cid=CH):
        self.id, self.sent, self.edits, self.parent = cid, [], [], None

    async def send(self, **kw):
        self.sent.append(kw)
        return NS(id=len(self.sent) + 1000)

    def get_partial_message(self, mid):
        async def edit(**kw):
            self.edits.append((mid, kw))
        return NS(edit=edit)


class Repo:
    def __init__(self):
        self.cards = {CID: {"id": CID, "project_id": 1, "task_id": None, "kind": "approve", "status": "open", "version": 2,
                            "payload": {}, "message_id": 1001, "outcome": "approved", "decided_by": f"discord:{OWNER}"}}
        self.tasks_ = {5: {"id": 5, "num": 3, "status": "stuck", "pr_url": None, "title": "T [x](http://evil) @everyone", "reason": "no_progress", "note": "n`n", "repo": "a/b",
                           "step_what": "send it", "result_link": "http://l"}}
        self.p = {"id": 1, "status": "awaiting_approval", "pause_reason": None, "topic": f"top ```{SECRET}``` [m](http://e)",
                  "thread_id": CH, "channel_id": CH, "budget_micro": 5_000_000, "version": 1, "status_message_id": None}
        self.plan = {"tasks": [{"num": 1, "kind": "code", "repo": "a/b", "outside": None}, {"num": 2, "kind": "work", "outside": {"kind": "call"}}]}
        self.approved, self.calls = 0, []

    async def card(self, cid): return self.cards.get(cid)
    async def get(self, pid): return self.p
    async def task(self, tid): return self.tasks_[tid]
    async def tasks(self, pid, v=None): return list(self.tasks_.values())

    async def version(self, pid, n):
        return {"n": n, "plan": json.dumps(self.plan), "plan_sha256": "ab" * 32, "budget_micro": 5_000_000, "doc_link": "http://doc"}

    async def approve(self, cid, by):
        self.approved += 1
        return ("ok", self.p) if self.approved == 1 else ("old_card", None)

    async def retry(self, cid, by, hint): self.calls.append(("retry", hint)); return "ok"
    async def skip(self, cid, by): return "ok"
    async def cancel(self, pid, by): self.calls.append("cancel"); return []
    async def orphan_code(self): return ["CT-OLD"]


class Svc:
    """One fake for report, outside, rounds, cost, codewatch: records calls; returns what `ret` says."""
    def __init__(self): self.calls, self.ret = [], "ok"

    def __getattr__(self, name):
        async def f(*a, **k):
            self.calls.append((name, a))
            return self.ret
        return f

    async def file(self, pid, n): return ("P-1-v2.md", b"# report")
    async def spent(self, pid): return 1_000_000
    async def can_start(self, p, k): return None
    review = None
    async def review_text(self, tasks): return self.review


class Surf:
    def __init__(self): self.closed, self.said, self.statuses = [], [], []
    async def close_card(self, c): self.closed.append(c["id"])
    async def status(self, pid): self.statuses.append(pid)
    async def say(self, tid, text, mention=False): self.said.append(text)


class Db:
    async def fetch(self, *a): return []
    async def execute(self, *a): return 1


def mk():
    ch, log, svc = Chan(), FakeLog(), Svc()
    px = NS(repo=Repo(), report=svc, outside=svc, rounds=svc, cost=svc, codewatch=svc, surface=Surf(), woke=0,
            stopped=[], ctx=NS(db=Db()))
    px.runner = NS(stop_project=px.stopped.append)
    px.wake = lambda: setattr(px, "woke", px.woke + 1)
    async def owner(actor): return actor.user_id == str(OWNER)
    app = NS(cfg=NS(discord_guild_id=1, owner_discord_user_id=None), log=log, ch=ch, px=px,
             ctx=NS(projects=px, approver_policy=NS(is_founder=owner, surface="discord"), db=Db()),
             intake=NS(get_channel=lambda i: ch, user=NS(id=ME)), gate=NS(channel_ok=lambda c: True, approver_role_id=ROLE))
    return app


def inter(app, action, uid=OWNER, kind=discord.InteractionType.component, cid=CID):
    out = []
    async def rec_f(*a, **k): out.append(("follow", a, k))
    async def rec_r(*a, **k): out.append(("resp", a, k))
    async def modal(m): out.append(("modal", m, None))
    i = NS(type=kind, data={"custom_id": make_custom_id("proj", action, cid)}, out=out, guild_id=1, channel=app.ch, channel_id=CH,
           user=NS(id=uid, bot=False, display_name="x"), client=NS(user=NS(id=ME)), message=NS(id=1001, author=NS(id=ME)),
           response=NS(send_message=rec_r, defer=rec_r, send_modal=modal), followup=NS(send=rec_f))
    return i


def router(app):
    class R(Router):
        async def _bound(self, *a): return True
    r = R(app.log)
    r.register("proj", PC.make_project_handler(app), PC.FORMS)
    return r


def answers(i): return [o[1][0] for o in i.out if o[0] == "follow"]


async def click(app, action, **kw):
    i = inter(app, action, **kw)
    await router(app).dispatch(i)
    return i


async def test_non_owner_denied_for_every_action_and_logged_by_reason():
    app = mk()
    for k, a in PC._ACTIONS:
        if a in PC.FORMS:
            continue
        app.px.repo.cards[CID]["kind"] = k
        i = await click(app, a, uid=OTHER)
        assert "Only founders" in answers(i)[0]
    assert app.px.report.calls == [] and app.px.repo.approved == 0 and app.px.repo.calls == []
    assert {f["reason"] for f in app.log.events("command.denied")} == {"not_owner"}


async def test_form_submit_checks_owner_and_opening_does_not_defer():
    app = mk()
    i = await click(app, "changes", uid=OTHER)  # opening a form: no defer, only the modal
    assert [o[0] for o in i.out] == ["modal"]
    m = i.out[0][1]
    sub = inter(app, "changes", uid=OTHER, kind=discord.InteractionType.modal_submit)
    m.children[0].value = "more"
    await m.callback(sub)
    assert "Only founders" in answers(sub)[0] and app.px.report.calls == []
    assert app.log.events("command.denied")[0]["reason"] == "not_owner"
    ok = inter(app, "changes", kind=discord.InteractionType.modal_submit)
    m.children[1].value = "12.5"
    await m.callback(ok)
    assert app.px.report.calls == [("change", (CID, f"discord:{OWNER}", "more", 12_500_000))]
    assert "Done." in answers(ok)[0]


async def test_forms_all_actions_call_service():
    app = mk()
    for kind, action, vals, call in [("stuck", "retry", ["h"], None), ("call", "reject", ["r"], ("reject", (CID, f"discord:{OWNER}", "r"))),
                                     ("goal", "reject", ["r"], ("goal_decide", (CID, f"discord:{OWNER}", False, "r"))),
                                     ("budget", "budget", ["abc"], ("add_budget", (CID, f"discord:{OWNER}", -1))),
                                     ("question", "answer", ["yes"], ("answer", (CID, f"discord:{OWNER}", "yes")))]:
        app.px.repo.cards[CID]["kind"] = kind
        app.px.report.calls.clear()
        m = PC._Form(app, action, CID)
        for ch, v in zip(m.children, vals):
            ch.value = v
        sub = inter(app, action, kind=discord.InteractionType.modal_submit)
        await m.callback(sub)
        assert answers(sub), kind
        if call:
            assert app.px.report.calls == [call]
    assert ("retry", "h") in app.px.repo.calls


Q = "พี่คะ ขอถาม 2 ข้อค่ะ\n(ก) ได้กี่หน้าคะ [x](http://evil)\n(ข) ใครอ่าน\nถ้ายังไม่มี บอกได้เลยค่ะ"


def fill(m, *vals):
    """What Discord sends back: the text item too, without a value."""
    sent = iter(vals)
    m._refresh(None, [{"type": 10, "id": 1} if c["type"] == 10 else
                      {"type": 18, "id": 2, "component": {"type": 4, "custom_id": c["component"]["custom_id"], "value": next(sent)}}
                      for c in m.to_dict()["components"]])


async def answer_form(app, question):
    app.px.repo.cards[CID].update(kind="question", payload={"question": question})
    (kind, m, _), = (await click(app, "answer")).out
    assert kind == "modal"
    return m


async def test_a_question_is_answered_part_by_part():
    app = mk()
    m = await answer_form(app, Q)
    top, a, b = m.to_dict()["components"]
    assert top["content"].count("\n") == 3 and "[x](" not in top["content"] and "ขอถาม 2 ข้อ" in top["content"]
    assert (a["label"], b["label"]) == ("(ก)", "(ข)") and a["description"].startswith("ได้กี่หน้าคะ") and "บอกได้เลย" in b["description"]
    fill(m, "1 หน้า", " ")
    sub = inter(app, "answer", kind=discord.InteractionType.modal_submit)
    await m.callback(sub)
    assert app.px.rounds.calls == [("answer", (CID, f"discord:{OWNER}", f"(ก) 1 หน้า\n(ข) {PC.NO_ANSWER}"))]
    assert "Done." in answers(sub)[0]
    fill(m, "", " ")
    await m.callback(sub)
    assert app.px.rounds.calls[-1][1][2] == ""  # nothing written: the service refuses it


async def test_one_question_or_too_many_parts_get_one_box():
    app = mk()
    for q in ("Which colour?", "\n".join(f"{i}. q" for i in range(1, 6)), "Pay 1.5 now?\n(a) x\n(a) y"):
        m = await answer_form(app, q)
        assert len(m.children) == 2, q
        fill(m, "blue")
        app.px.rounds.calls.clear()
        await m.callback(inter(app, "answer", kind=discord.InteractionType.modal_submit))
        assert app.px.rounds.calls[0][1][2] == "blue"


async def test_the_longest_question_and_answers_fit():
    app = mk()
    m = await answer_form(app, "\n".join(f"({k}) " + "*" * 370 for k in "กขคง"))
    parts = m.to_dict()["components"]
    assert len(parts) == 5 and len(parts[0]["content"]) <= 4000 and all(len(p["description"]) <= 100 for p in parts[1:])
    fill(m, *["ก" * p["component"]["max_length"] for p in parts[1:]])
    await m.callback(inter(app, "answer", kind=discord.InteractionType.modal_submit))
    assert len(app.px.rounds.calls[0][1][2]) <= 2000


@pytest.mark.parametrize("others,kind,says", [(0, "work", False), (1, "work", False), (2, "work", True), (0, "code", True)])
async def test_in_line_is_said_only_when_other_projects_take_the_places(others, kind, says):
    app, shown = mk(), []

    async def get(pid): return {"id": 2, "topic": "x", "status": "active", "version": 1, "thread_id": 5, "budget_micro": 1, "status_message_id": 9}
    async def tasks(pid, v): return [{"num": 1, "title": "t", "kind": kind, "status": "ready", "reason": None, "next_at": None}]
    async def gate(p, kind): return None
    async def spent(pid): return 0
    async def count(*a): return others
    async def edit(**kw): shown.append(kw["embed"].description)
    app.px.repo, app.px.cost, app.px.ctx.db = NS(get=get, tasks=tasks), NS(can_start=gate, spent=spent), NS(fetchval=count)
    app.ch.get_partial_message = lambda mid: NS(edit=edit)
    await PC.DiscordSurface(app).status(2)
    assert [PC.IN_LINE in t for t in shown] == [says]


async def test_two_status_calls_at_once_post_one_message():
    """An approval: the button and the runner both ask for the status before the project has a status message."""
    app = mk()
    p = {"id": 2, "topic": "x", "status": "active", "version": 1, "thread_id": 5, "budget_micro": 1, "status_message_id": None}
    sent, edited = [], []

    async def get(pid): return dict(p)
    async def tasks(pid, v): return []
    async def gate(p, kind): return None
    async def spent(pid): return 0
    async def store(sql, pid, mid): p["status_message_id"] = mid
    async def edit(**kw): edited.append(kw)

    async def send(**kw):
        sent.append(kw)
        await asyncio.sleep(0.01)
        return NS(id=77)
    app.px.repo, app.px.cost, app.px.ctx.db = NS(get=get, tasks=tasks), NS(can_start=gate, spent=spent), NS(execute=store)
    app.ch.send, app.ch.get_partial_message = send, lambda mid: NS(edit=edit)
    s = PC.DiscordSurface(app)
    await asyncio.gather(s.status(2), s.status(2))
    assert len(sent) == 1 and len(edited) == 1


async def test_a_closed_box_of_an_open_card_comes_back():
    app = mk()
    app.px.surface = PC.DiscordSurface(app)

    async def at(mid): return app.px.repo.cards[CID] if mid == 1001 and app.px.repo.cards[CID]["status"] == "open" else None
    app.px.repo.open_card_at = at
    fn = PC.make_unhide(app)
    for mid, data in ((1001, {"flags": 0}), (1001, {}), (7, {"flags": 4})):
        await fn(NS(message_id=mid, data=data))
    assert app.ch.edits == []
    await fn(NS(message_id=1001, data={"flags": 4}))
    assert [(m, kw["suppress"]) for m, kw in app.ch.edits] == [(1001, False)]
    app.px.repo.cards[CID]["status"] = "done"
    await fn(NS(message_id=1001, data={"flags": 4}))
    assert len(app.ch.edits) == 1


async def test_double_click_approve_acts_once_and_wakes():
    app = mk()
    a, b = await click(app, "approve"), await click(app, "approve")
    assert app.px.repo.approved == 2 and app.px.woke == 1 and app.px.surface.closed == [CID]
    assert "Done." in answers(a)[0] and "old or already decided" in answers(b)[0]
    assert [c for c in app.px.codewatch.calls if c[0] == "cancel"] == [("cancel", (["CT-OLD"],))]  # G2T094-02: once


async def test_a_decided_card_does_nothing():  # G2T094-05
    for action in ("approve", "cancel", "keep"):
        app = mk()
        app.px.repo.cards[CID]["status"] = "done"
        assert "old or already decided" in answers(await click(app, action))[0]
        assert app.px.repo.calls == [] and app.px.repo.approved == 0 and app.px.report.calls == []


async def test_messages_have_no_link_preview_and_cards_stay_visible():  # G2T094-01
    app = mk()
    s = PC.DiscordSurface(app)
    await s.say(CH, "R1: https://attacker.example/?d=1")
    await s.say_file(CH, "a.md", b"x", "https://attacker.example")
    await s.post_card(app.px.repo.cards[CID])
    assert [kw.get("suppress_embeds") for kw in app.ch.sent] == [True, True, None]


async def test_old_custom_ids_still_route_and_proj_binding():
    from core.discord.buttons import CUSTOM_ID
    for k in ("task", "appr", "rec", "proj", "staff"):
        assert CUSTOM_ID.fullmatch(make_custom_id(k, "approve", CID))


async def test_unknown_card_or_wrong_action_and_tokens():
    app = mk()
    assert "old or already decided" in answers(await click(app, "skip"))[0]  # approve card has no `skip`
    app.px.repo.cards[CID]["kind"] = "call"
    for tok, text in [("unsent", "not reachable"), ("disabled", "not available"), ("plan_stale", "Finished tasks"), ("bad_usd", "1 to 1000"),
                      ("not_found", "No such project"), ("revise_open", "new version is open"), ("old_card", "old or already"),
                      ("bad_state", "Not possible while P-1 is awaiting_approval"), ("ok", "Done."), ("weird", "Something went wrong")]:
        app.px.report.ret = tok
        assert text in answers(await click(app, "approve"))[0], tok


async def test_cancel_closes_cards_says_t7_and_cancels_code():
    app = mk()
    app.px.repo.cards[CID]["kind"] = "stuck"
    assert "Done." in answers(await click(app, "cancel"))[0]
    assert app.px.repo.calls == ["cancel"] and app.px.surface.said == [PC.T7.format(id=1)] and app.px.stopped == [1]


async def test_approve_card_has_file_text_code_embed_and_no_ping_from_model():
    app = mk()
    s = PC.DiscordSurface(app)
    assert await s.post_card(app.px.repo.cards[CID]) == 1001
    kw = app.ch.sent[0]
    assert kw["file"].filename == "P-1-v2.md" and kw["content"] == f"<@&{ROLE}>"
    assert kw["allowed_mentions"].roles and not kw["allowed_mentions"].everyone and kw["allowed_mentions"].users is False
    e0, e1 = kw["embeds"]
    assert "2 tasks" in e0.description and "Outside steps: 2" in e0.description and "abababababab" in e0.description
    assert "http://doc" in e0.description and "T1 -> a/b" in e1.description and "push branch" in e1.description
    assert "\\[m\\]" in e0.title and "\\`\\`\\`" in e0.title
    acts = [c.custom_id.split(":")[2] for c in kw["view"].children]
    assert acts == ["approve", "changes", "cancel"]


async def test_approve_card_without_tasks_has_no_approve_and_revise_has_keep():
    app = mk()
    app.px.repo.plan = {"tasks": []}
    app.px.repo.p.update(status="paused", pause_reason="revise")
    await PC.DiscordSurface(app).post_card(app.px.repo.cards[CID])
    kw = app.ch.sent[0]
    assert [c.custom_id.split(":")[2] for c in kw["view"].children] == ["changes", "cancel", "keep"]
    assert "no work" in kw["embeds"][0].description and kw["file"]


async def test_card_not_posted_when_file_cannot_be_made():
    app = mk()
    async def boom(pid, n): raise RuntimeError("x")
    app.px.report.file = boom
    with pytest.raises(RuntimeError):
        await PC.DiscordSurface(app).post_card(app.px.repo.cards[CID])
    app.px.report.file = lambda pid, n: _empty()
    with pytest.raises(ValueError):
        await PC.DiscordSurface(app).post_card(app.px.repo.cards[CID])
    assert app.ch.sent == []


async def _empty(): return ("a.md", b"")


async def test_call_and_goal_cards_always_carry_files():
    app = mk()
    c = app.px.repo.cards[CID]
    c.update(kind="call", task_id=5, payload={"service": "github", "tool": "t", "cls": "write", "asker": "Tek", "why": "```@everyone [a](http://x)",
                                              "args": {"b": 1, "a": "é"}, "args_sha256": "cd" * 32, "planned": False})
    s = PC.DiscordSurface(app)
    await s.post_card(c)
    kw = app.ch.sent[0]
    assert json.loads(kw["file"].fp.read()) == {"a": "é", "b": 1} and kw["file"].filename == "args.json"
    d = kw["embeds"][0].description
    assert "Not in the approved plan" in d and "Reason written by the model" in d and "```" not in d
    c.update(kind="goal", payload={"goal": "do it"})
    await s.post_card(c)
    assert app.ch.sent[1]["file"].filename == "goal.txt" and "a/b" in app.ch.sent[1]["embeds"][0].description
    assert [x.custom_id.split(":")[2] for x in app.ch.sent[1]["view"].children] == ["approve", "reject"]


async def test_stuck_owner_question_budget_report_cards():
    app = mk()
    c, s = app.px.repo.cards[CID], PC.DiscordSurface(app)
    for kind in ("stuck", "owner", "question", "budget", "report"):
        c.update(kind=kind, task_id=5 if kind in ("stuck", "owner", "question") else None, payload={"question": "why [x](http://y)?"})
        await s.post_card(c)
    d = [kw["embeds"][0].description for kw in app.ch.sent]
    assert "Three rounds without progress" in d[0] and "สามรอบ" in d[0] and "[x](" not in d[0]
    assert "Press Done" in d[1] and "\\[x\\]" in d[2] and "Spent $1.00 of $5.00" in d[3] and "ended early" in d[4]
    assert all(kw["allowed_mentions"].users is False for kw in app.ch.sent)


async def test_close_card_edits_without_buttons_and_logs_no_text():
    app = mk()
    await PC.DiscordSurface(app).close_card({"id": CID})
    mid, kw = app.ch.edits[0]
    assert mid == 1001 and kw["view"] is None and kw["content"] == f"approved by <@{OWNER}>"
    assert all(SECRET not in str(r) for r in app.log.rows)


async def test_say_never_pings_unless_mention():
    app = mk()
    s = PC.DiscordSurface(app)
    await s.say(CH, "hi @everyone")
    await s.say(CH, "hi", True)
    assert not app.ch.sent[0]["allowed_mentions"].everyone and not app.ch.sent[0]["allowed_mentions"].roles
    assert app.ch.sent[1]["content"].startswith(f"<@&{ROLE}>") and app.ch.sent[1]["allowed_mentions"].roles


def test_usd_is_bounded_and_unknown_has_its_text():
    from core.discord.project_cards import T, _usd
    assert [_usd(x) for x in ("", "$20", "0.5", "1e999999", "-3", "abc", "NaN", "Infinity")] == [None, 20_000_000, 500_000, -1, -1, -1, -1, -1]
    assert "Look in the service" in T["unknown"]
