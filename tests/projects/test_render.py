import re

import pytest

from core.projects import render as R


def task(num, **kw):
    t = {"num": num, "title": f"Task {num}", "kind": "work", "what": f"What {num} must do",
         "done_when": f"Done {num}", "maker": "mali", "checker": "ton", "needs": []}
    t.update(kw)
    return t


def plan(*tasks, **kw):
    p = {"about": "ABOUT text", "structure": "STRUCT text", "decisions": "DECIDED text", "risks": "RISKS text",
         "unknowns": "UNKNOWN text", "finished": "FINISHED text", "sources": "SOURCES text",
         "tasks": list(tasks), "carried": []}
    p.update(kw)
    return p


PROJ = {"id": 7, "topic": "Topic", "lang": "en", "budget_micro": 5_000_000}
VER = {"n": 2, "budget_micro": 5_000_000, "created_at": "2026-12-24T10:00:00.000Z"}
BAD = "[click](http://evil.example) `x` ```y``` <@123> <b>h</b> <!-- c --> ![i](http://evil.example/i.png) # h || s ||"


def rep(p=None, lang="en", est=None, carried=(), spent=0):
    p = p or plan(task(1), task(2, needs=[1]))
    return R.report_md({**PROJ, "lang": lang}, VER, p, list(carried), est, spent)


def chapters(md):
    return re.findall(r"^## (\d+)\. (.*)$", md, re.M)


def chapter(md, n):
    return re.split(rf"^## {n}\. .*$", md, flags=re.M)[1].split("\n## ")[0]


def test_order_and_headings_both_languages():
    en = chapters(rep())
    assert [n for n, _ in en] == [str(i) for i in range(1, 11)]
    assert en[3][1] == "Tasks" and en[0][1].startswith("What this project does")
    th = chapters(rep(lang="th"))
    assert th[3][1] == "งานทั้งหมด" and th[9][1] == "แหล่งข้อมูล"


def test_first_page():
    md = rep()
    head = md.split("## 1.")[0]
    assert "P-7 version 2" in head and "2026-12-24" in head
    assert "have no effect" in head and "ไม่ว่าก่อนหรือหลังอนุมัติไม่มีผล" in head


def test_first_page_code_from_version():
    md = R.report_md(PROJ, {**VER, "plan_sha256": "ab" * 32}, plan(), [], None, 0)
    assert "abababababab" in md.split("## 1.")[0]


def test_every_task_field_in_chapter_4():
    t = task(3, kind="code", maker="praw", checker=None, needs=[1, 2], repo="acme/web", use_results=True,
             outside=None)
    w = task(4, outside={"kind": "call", "what": "Send the mail"})
    c4 = chapter(rep(plan(task(1), task(2), t, w)), 4)
    for s in ["T3", "Task 3", "code", "What 3 must do", "Done 3", "praw", "T1, T2", "acme/web", "T4", "mali", "ton",
              "call", "Send the mail"]:
        assert s in c4
    assert c4.count("Earlier results go into the goal") == 4  # one line per task
    assert "yes" in c4 and "no" in c4


def test_changed_data_changes_4_to_6_but_model_text_cannot_reach_them():
    base = rep()
    other = rep(plan(task(1), task(2, needs=[1]), task(5, title="Added")))
    other = rep(plan(task(1), task(2, needs=[1]), task(5, title="Added", needs=[2]),
                     task(6, kind="code", maker="praw", checker=None, repo="acme/web")))
    for n in (4, 5, 6):
        assert chapter(base, n) != chapter(other, n)
    inj = plan(task(1), task(2, needs=[1]), about="INJECT", structure="INJECT", decisions="INJECT",
               risks="INJECT", unknowns="INJECT", finished="INJECT", sources="INJECT",
               chapter4="INJECT", budget="INJECT")
    md = rep(inj)
    for n in (4, 5, 6):
        assert "INJECT" not in chapter(md, n)
    assert chapter(md, 1).strip() == "INJECT"


def test_waves_in_chapter_5():
    c5 = chapter(rep(plan(task(1), task(2), task(3, needs=[1, 2]))), 5)
    assert c5.index("T1, T2") < c5.index("T3")


def test_no_estimate_without_data_and_with_data():
    c6 = chapter(rep(est=None), 6)
    assert "No estimate yet" in c6
    assert "ยังไม่มีประมาณการ" in chapter(rep(est=None, lang="th"), 6)
    c6 = chapter(rep(est=(2_500_000, 600), spent=1_000_000), 6)
    assert "$2.50" in c6 and "10 min" in c6 and "waiting for people" in c6 and "$1.00" in c6
    assert "$5.00" in c6


def test_carried_listed_not_run():
    md = rep(plan(task(2, needs=[1]), carried=[1]), carried=[1])
    assert "T1" in chapter(md, 4) and "finished earlier" in chapter(md, 4)
    assert "T1" not in chapter(md, 5) and "T2" in chapter(md, 5)


def test_two_code_tasks_both_lines_in_chapter_6():
    p = plan(task(1, kind="code", maker="praw", checker=None, repo="acme/web"),
             task(2, kind="code", maker="praw", checker=None, repo="acme/api"))
    c6 = chapter(rep(p), 6)
    lines = R.code_lines(p["tasks"])
    assert len(lines) == 2
    assert all(l in c6 for l in lines)
    assert lines[0].startswith("T1 -> acme/web: pushes a branch and publishes the task text in a pull request")


def test_code_lines_skips_work_and_escapes_repo():
    ls = R.code_lines([task(1), task(2, kind="code", repo="a/b_c")])
    assert ls == ["T2 -> a/b\\_c: pushes a branch and publishes the task text in a pull request"]


def test_esc_plan_fields():
    out = R.esc(BAD + " & \\ * _ ~ | !")
    assert "<" not in out and ">" not in out and "&lt;b&gt;" in out
    assert "\\[click\\](http://evil.example)" in out and "\\`x\\`" in out and "&lt;@123&gt;" in out
    assert "&lt;\\!-- c --&gt;" in out and "\\!\\[i\\]" in out and "\\# h" in out and "\\|\\|" in out
    assert "&amp;" in out and "\\\\" in out
    assert R.esc("a&b") == "a&amp;b"


def test_plan_fields_stay_visible_in_report():
    md = rep(plan(task(1, what=BAD, title=BAD), about=BAD))
    c4 = chapter(md, 4)
    assert "<" not in c4 and "](http" not in c4.replace("\\](http", "")
    assert "![" not in c4.replace("\\!\\[", "")


def test_esc_model():
    out = R.esc_model(BAD + " \\[a](http://x)")
    assert "<" not in out and ">" not in out
    assert "\\[click](http://evil.example)" in out          # url visible, link not formed
    assert "!\\[i](http://evil.example/i.png)" in out       # image not formed
    assert "&lt;!-- c --&gt;" in out
    assert "\\\\\\[a]" in out                                # model's own \[ cannot reopen the link
    assert R.esc_model("[ref]: http://x") == "\\[ref]: http://x"
    assert "`x`" in out                                      # other markdown stays
    assert not re.search(r"(?<!\\)\[", out)


def test_model_text_cannot_fake_a_chapter():
    out = R.esc_model("## 4. Tasks\n  # x\n> ## y\n- # z\nFake\n---\nFake\n===\nC# is fine - so is this")
    assert out == "#### 4. Tasks\n#### x\n&gt; ## y\n- \\# z\nFake\n\\---\nFake\n\\===\nC# is fine - so is this"
    for text in ("# 1. Summary", "  ## x", "### T9 pay now", "~~~\n# x\n```\n## y\n~~~\n## z", "```\n## 6. Tasks", "\t## x", "x\r## 2. y", "Fake\n\n---"):
        for ln in R.esc_model(text).replace("\r", "\n").split("\n"):
            assert not re.match(r"[ \t]*#{1,3}[ \t]", ln), (text, ln)


def test_model_headings_and_rules_are_shown_as_such():
    assert R.esc_model("## a\n\n---\n\n### b #\n#### c", 2) == "## a\n\n---\n\n### b #\n#### c"
    assert R.esc_model("### a\n##### b\n###### c", 2) == "## a\n#### b\n#### c"
    assert R.esc_model("```\n# comment\n---\n```\n# a", 2) == "```\n\\# comment\n\\---\n```\n## a"  # code is not a heading
    assert R.esc_model("#tag and # x") == "\\#tag and # x"
    assert R.esc_model("- [ ] a\n  * [x] b\n1. [X] c") == "- ☐ a\n  * ☑ b\n1. ☑ c"
    assert R.esc_model("- [ ](http://x)\n- [x]: http://x\n[ ] a") == "- \\[ ](http://x)\n- \\[x]: http://x\n\\[ ] a"  # links stay closed


def test_plan_field_cannot_fake_another_field():
    assert R._block("a\n- Maker: x") == "a\n  - Maker: x"


def test_esc_card_rules():
    out = R.esc_card(BAD, 1000)
    assert not re.search(r"(?<!\\)[\[\]`<>|#]", out)
    assert "\\[click\\](http://evil.example)" in out and "\\`\\`\\`y\\`\\`\\`" in out
    assert "\\|\\| s \\|\\|" in out and "\\<@123\\>" in out
    assert R.esc_card("a\n\n# h\r\n  b\t\tc", 100) == "a \\# h b c"
    assert R.esc_card("x\\y*z_w~", 100) == "x\\\\y\\*z\\_w\\~"


def test_esc_card_masks_secrets():
    assert "sk-ant" not in R.esc_card("key sk-ant-api03-" + "a" * 40, 200)


def test_esc_card_cap_never_splits_an_escape():
    s = "ab" + "*" * 10
    assert R.esc_card(s, 100) == "ab" + "\\*" * 10
    for cap in range(1, 14):
        o = R.esc_card(s, cap)
        assert len(o) <= cap
        body = o[:-1] if o.endswith("…") else o
        assert len(re.sub(r"\\.", "", body)) * 1 >= 0 and re.fullmatch(r"(ab|a|b|\\\*)*", body)
        if cap < 22:
            assert o.endswith("…")
    assert R.esc_card("ab" + "*" * 10, 6) == "ab\\*…"  # 'ab' + one escape = 4, + next would be 6 > 5
    assert R.esc_card("abc", 3) == "abc"


def test_usd():
    assert R.usd(5_000_000) == "$5.00" and R.usd(0) == "$0.00" and R.usd(1500) == "$0.0015"


def test_status_text():
    tasks = [{"num": 1, "status": "running", "title": "[a](http://x)\n# h"},
             {"num": 2, "status": "waiting", "title": "B"}]
    s = R.status_text({**PROJ, "status": "active", "topic": "T|x"}, tasks, 1_000_000, "Budget used up")
    assert "P-7 T\\|x" in s and "T1 running \\[a\\](http://x) \\# h" in s and "$1.00" in s and "$5.00" in s
    assert "Budget used up" in s
    big = [{"num": i % 20 + 1, "status": "waiting", "title": "x" * 300} for i in range(100)]
    assert len(R.status_text({**PROJ, "status": "active"}, big, 0, None)) <= 3900


def test_result_md():
    tasks = [{"num": 1, "status": "done", "title": "A", "result_link": "http://doc", "reason": None},
             {"num": 2, "status": "skipped", "title": "B <b>", "result_link": None, "reason": "skipped_by_owner"}]
    md = R.result_md(PROJ, tasks, 2_000_000, "Made [x](http://evil)")
    assert "http://doc" in md and "skipped_by_owner" in md and "&lt;b&gt;" in md
    assert "$2.00" in md and "$5.00" in md and "Made \\[x](http://evil)" in md


@pytest.mark.parametrize("key", ["ghp_" + "a1B2" * 9, "sk-ant-api03_" + "Ab1_" * 8, "GOCSPX-" + "ab_1" * 6, "AIza" + "Sy_1a" * 7])
def test_a_key_in_a_topic_or_model_text_is_masked_before_the_escaping(key):
    """TASK-098 Gate 2 G2T098-01: escaping puts a backslash into a key, and then no mask pattern matches it."""
    p = {**PROJ, "topic": f"Rotate {key}"}
    for md in (R.report_md(p, VER, plan(), [], None, 0), R.result_md(p, [], 0, f"Used {key}")):
        assert "Rotate \\*\\*\\*" in md and not any(x in md for x in (key[-12:], R._BODY.sub(r"\\\1", key[-12:])))


def test_an_exact_secret_with_a_bracket_is_masked_in_model_text(monkeypatch):
    from core.functions.logs import masking
    monkeypatch.setattr(masking, "_exact", ("Zz[made-up]&value",))
    assert "made-up" not in R.esc_model("x Zz[made-up]&value y") and "made-up" not in R.esc("x Zz[made-up]&value y")
