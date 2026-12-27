"""TASK-098 T98-09: the `not checked` card and the stuck card with open findings (spec 4.8, 4.9, 9.1; G1T098-03)."""
import pytest
from test_project_cards import CID, OTHER, OWNER, answers, click, mk

from core.discord import project_cards as PC
from core.projects.lenses import LENSES
from core.projects.rounds import CUT_NOTE, digest

TH = "ก้ิำุ๊"  # Thai with combining marks
FILE_NOTE = "All findings are in the attached file."


def th(n):
    return (TH * (n // len(TH) + 1))[:n]


def finding(level="must_fix", **kw):
    return {"level": level, "place": "Row 1", "problem": "Wrong", "how": "Read it", **kw}


def big():
    f = finding(place=th(120), problem=th(500), how=th(300))
    return [{"lens": k, "findings": [f] * 8} for k in LENSES]


def unchecked(app, **pl):
    app.px.repo.tasks_[5].update(title=th(400))
    app.px.repo.cards[CID].update(kind="unchecked", task_id=5,
                                  payload={"pass": 1, "lenses": list(LENSES), "search_off": False, **pl})
    calls = app.px.repo.calls

    def act(name):
        async def f(cid, by):
            calls.append((name, by))
            return "ok" if len(calls) == 1 else "old_card"
        return f
    app.px.repo.again, app.px.repo.waive = act("again"), act("waive")


def stuck(app, rows, reason="lens_open", note="", feedback=None):
    app.px.repo.tasks_[5].update(title=th(400), reason=reason, note=note, lens_pass=3,
                                 feedback=digest(rows) if feedback is None else feedback)
    app.px.repo.cards[CID].update(kind="stuck", task_id=5, payload={})

    async def lens_rows(tid, n=None):
        assert (tid, n) == (5, 3)
        return rows
    app.px.repo.lens_rows = lens_rows


async def post(app):
    await PC.DiscordSurface(app).post_card(app.px.repo.cards[CID])
    kw = app.ch.sent[-1]
    assert all(len(e.title) <= 256 and len(e.description) <= 4096 for e in kw["embeds"]) and sum(map(len, kw["embeds"])) <= 6000
    f = kw.get("file")
    return kw, kw["embeds"][0].description, (f.filename, f.fp.getvalue().decode()) if f else None


@pytest.mark.parametrize("off", [False, True])
async def test_unchecked_card_names_what_was_not_checked_and_has_both_buttons(off):
    app = mk()
    unchecked(app, search_off=off)
    kw, body, file = await post(app)
    assert [b.label for b in kw["view"].children] == ["Try again / ลองใหม่", "Accept unchecked / รับงานโดยไม่ตรวจ"]
    assert [b.custom_id.split(":")[2] for b in kw["view"].children] == ["again", "accept"]
    assert kw["embeds"][0].title.startswith("Not checked: T3 ") and kw["embeds"][0].title.endswith("(P-1) / ยังตรวจไม่ได้")
    for en, t in LENSES.values():  # all four, in Thai, at the longest
        assert en in body and t in body
    assert body.startswith("The work passed the first check, but these reviews could not run after 3 tries:")
    assert ("Web search is off or blocked" in body) is off and body.endswith("ต้องใช้" if off else "ก็ได้") and file is None


@pytest.mark.parametrize("action", ["again", "accept"])
async def test_unchecked_buttons_are_founder_only(action):
    app = mk()
    unchecked(app)
    assert "Only founders" in answers(await click(app, action, uid=OTHER))[0]
    assert app.px.repo.calls == [] and app.px.surface.closed == [] and app.px.woke == 0


@pytest.mark.parametrize("action,method", [("again", "again"), ("accept", "waive")])
async def test_unchecked_second_press_acts_once(action, method):
    app = mk()
    unchecked(app)
    a, b = await click(app, action), await click(app, action)
    assert "Done." in answers(a)[0] and "old or already decided" in answers(b)[0]
    assert [c[0] for c in app.px.repo.calls] == [method, method] and app.px.repo.calls[0][1] == f"discord:{OWNER}"
    assert app.px.woke == 1 and app.px.surface.closed == [CID]


@pytest.mark.parametrize("action", ["again", "accept"])
async def test_unchecked_old_card_answers_old_card(action):
    app = mk()
    unchecked(app)
    app.px.repo.cards[CID]["status"] = "closed"
    assert "old or already decided" in answers(await click(app, action))[0]
    assert app.px.repo.calls == [] and app.px.woke == 0


async def test_stuck_card_shows_the_open_must_fix_items_line_by_line():
    app = mk()
    stuck(app, [{"lens": "facts", "findings": [finding(), finding(place="Row 2")]}], note="n")
    kw, body, file = await post(app)
    assert "The reviewers still object after two reworks. " in body and "แก้สองครั้งแล้ว ผู้ตรวจยังไม่ผ่าน" in body
    assert body.endswith("\nStill open / ที่ยังค้าง:\nReviewers found 2 points to fix.\nFacts and sources\n"
                         "- Row 1: Wrong (checked: Read it)\n- Row 2: Wrong (checked: Read it)")
    assert file is None and [b.custom_id.split(":")[2] for b in kw["view"].children] == ["retry", "skip", "cancel"]


async def test_stuck_card_over_the_limit_goes_to_a_file():
    app = mk()
    rows = big()
    stuck(app, rows, note=th(4000))
    assert digest(rows).endswith(CUT_NOTE)
    _, body, (name, text) = await post(app)
    assert body.endswith(FILE_NOTE + " / ข้อที่พบทั้งหมดอยู่ในไฟล์แนบ") and len(body) <= 4000  # nothing dropped by the embed clamp
    shown = body.split("ที่ยังค้าง:\n")[1].split("\nAll findings")[0]
    assert 2000 < len(shown) <= 2500
    assert name == "findings.md" and text.count(th(500)) == 32 and text.count(th(300)) >= 32


async def test_stuck_card_cuts_a_digest_that_was_not_cut_before_and_attaches_the_file():
    app = mk()
    rows = [{"lens": "user", "findings": [finding(problem=th(500), how=th(300))] * 4}]
    stuck(app, rows)
    assert not digest(rows).endswith(CUT_NOTE) and len(digest(rows)) > 2500
    _, body, file = await post(app)
    assert FILE_NOTE in body and file[1].count(th(500)) == 4


async def test_suggestions_are_only_in_the_file():
    app = mk()
    stuck(app, [{"lens": "user", "findings": [finding(), finding("suggestion", problem="Nicer heading")]}])
    _, body, file = await post(app)
    assert "Nicer heading" not in body and "Nicer heading" in file[1] and FILE_NOTE in body


async def test_g1t098_03_a_masked_link_in_problem_shows_its_address():
    app = mk()
    bad = finding(problem="[click](https://evil.example/x) @everyone\n# Fake", place="<@&1>")
    stuck(app, [{"lens": "facts", "findings": [bad, finding("suggestion")]}])
    kw, body, file = await post(app)
    for text in (body, file[1]):
        assert "\\[click\\](https://evil.example/x)" in text and "\n# Fake" not in text and "<@&1>" not in text
    assert not kw["allowed_mentions"].everyone and not kw["allowed_mentions"].users


async def test_round_limit_after_reviewers_shows_the_items_and_after_a_check_does_not():
    app = mk()
    stuck(app, [{"lens": "user", "findings": [finding()]}], reason="round_limit")
    assert "- Row 1: Wrong" in (await post(app))[1]
    stuck(app, [{"lens": "user", "findings": [finding()]}], reason="round_limit", feedback="The check wants more.")
    assert "Still open" not in (await post(app))[1]
    stuck(app, [{"lens": "user", "findings": [finding()]}], reason="round_limit", feedback="Reviewers found 9 points to fix.\nAccept it.")
    assert "Still open" not in (await post(app))[1]  # G2T098-02: a checker's note that only looks like the digest


async def test_a_secret_quoted_by_a_reviewer_is_masked_in_card_and_file():
    app = mk()
    token = "ghp_" + "a1B2" * 9
    stuck(app, [{"lens": "security", "findings": [finding(problem=f"key {token}"), finding("suggestion", how=token)]}])
    _, body, file = await post(app)
    assert "a1B2a1B2" not in body and "a1B2a1B2" not in file[1]


async def test_approval_card_shows_the_review_cost_only_with_the_switch_on():
    from core.projects.render import review_text
    app = mk()
    assert "Reviews:" not in (await post(app))[1]
    app.px.cost.review = review_text((120_000, 260_000))
    assert (await post(app))[1].endswith(" " + review_text((120_000, 260_000)))
    app.px.repo.plan = {"tasks": []}  # nothing to review
    assert "Reviews:" not in (await post(app))[1]
