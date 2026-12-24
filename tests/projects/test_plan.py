import copy

import pytest

from core.projects.plan import check, hidden, plan_sha, waves

PERSONAS = {"praw", "mali", "ton"}


def task(num, **kw):
    t = {"num": num, "title": f"Task {num}", "kind": "work", "what": "Do the work properly",
         "done_when": "It is done", "maker": "mali"}
    t.update(kw)
    return t


def raw(*tasks, **kw):
    p = {"about": "A project about something real", "structure": "s", "decisions": "d", "risks": "r",
         "unknowns": "u", "finished": "all done", "sources": "src", "tasks": list(tasks)}
    p.update(kw)
    return p


def run(r, carried=(), own=("hostinger-bot",)):
    return check(r, personas=PERSONAS, owner="praw", carried=set(carried), own_repos=set(own))


def tokens(r, **kw):
    return {(e.token, e.num) for e in run(r, **kw)[1]}


def test_valid_plan_and_empty_plan():
    p, errs = run(raw(task(1), task(2, needs=[1])))
    assert errs == [] and [t["num"] for t in p["tasks"]] == [1, 2]
    assert run(raw())[1] == []


def test_error_has_hint_and_plan_none():
    p, errs = run(raw(task(1, done_when="")))
    assert p is None and errs[0].token == "no_done_when" and errs[0].num == 1 and errs[0].hint


def test_too_many_tasks_counts_carried():
    assert run(raw(*[task(i) for i in range(1, 21)]))[1] == []
    assert ("too_many_tasks", None) in tokens(raw(*[task(i) for i in range(1, 21)]), carried={30})
    assert ("too_many_tasks", None) in tokens(raw(*[task(i) for i in range(1, 22)]))


@pytest.mark.parametrize("n", [0, 21, 99, -1])
def test_bad_number_range(n):
    assert ("bad_number", n) in tokens(raw(task(n)))


def test_bad_number_20_ok_and_duplicate():
    assert run(raw(task(20)))[1] == []
    assert ("bad_number", 2) in tokens(raw(task(2), task(2)))


def test_number_taken():
    assert ("number_taken", 3) in tokens(raw(task(3)), carried={3})


@pytest.mark.parametrize("field,lo,hi", [("title", 3, 120), ("what", 10, 4000), ("done_when", 5, 1000)])
def test_text_length_bounds(field, lo, hi):
    ok = lambda n: run(raw(task(1, **{field: "x" * n})))[1]
    assert ok(lo) == [] and ok(hi) == []
    assert ("text_length", 1) in tokens(raw(task(1, **{field: "x" * (lo - 1)}))) or field == "done_when"
    assert ("text_length", 1) in tokens(raw(task(1, **{field: "x" * (hi + 1)})))


def test_done_when_short_and_spaces_only():
    assert ("text_length", 1) in tokens(raw(task(1, done_when="xxxx")))
    assert tokens(raw(task(1, done_when="   "))) == {("no_done_when", 1)}


def test_outside_text_bounds():
    ok = lambda n: run(raw(task(1, outside={"kind": "owner", "what": "x" * n})))[1]
    assert ok(5) == [] and ok(300) == []
    assert ("text_length", 1) in tokens(raw(task(1, outside={"kind": "owner", "what": "x" * 4})))
    assert ("text_length", 1) in tokens(raw(task(1, outside={"kind": "owner", "what": "x" * 301})))


def test_chapter_minimums_after_cleaning():
    assert ("text_length", None) in tokens(raw(about="x" * 19))
    assert ("text_length", None) in tokens(raw(finished="abcd"))
    assert ("text_length", None) in tokens(raw(structure="   "))
    assert ("text_length", None) in tokens(raw(about=" " * 5 + "x" * 19))
    assert ("text_length", None) in tokens(raw(sources="\u200b"))
    assert ("text_length", None) in tokens(raw(about="x" * 6001))
    assert run(raw(about="x" * 20, finished="abcde"))[1] == []


def test_unknown_persona_and_checker_rules():
    assert ("unknown_persona", 1) in tokens(raw(task(1, maker="nobody")))
    assert ("unknown_persona", 1) in tokens(raw(task(1, checker="nobody")))
    assert ("checker_is_maker", 1) in tokens(raw(task(1, checker="mali")))
    assert ("checker_needed", 1) in tokens(raw(task(1, maker="praw")))
    assert run(raw(task(1, maker="praw", checker="ton")))[1] == []


def test_missing_checker_becomes_owner():
    p, _ = run(raw(task(1)))
    assert p["tasks"][0]["checker"] == "praw"


def test_normalise_needs_work():
    p, _ = run(raw(task(1), task(2), task(3, needs=[2, 1, 2], use_results=True)))
    t = p["tasks"][2]
    assert t["needs"] == [1, 2] and t["use_results"] is False


def test_normalise_code():
    c = task(2, kind="code", repo="myrepo", maker="mali", checker="ton", needs=[1], use_results=True)
    p, errs = run(raw(task(1), c))
    assert errs == []
    t = p["tasks"][1]
    assert t["maker"] == "praw" and "checker" not in t and t["use_results"] is True
    c2 = task(1, kind="code", repo="myrepo", use_results=True)
    assert run(raw(c2))[0]["tasks"][0]["use_results"] is False


def test_unknown_need_and_carried_need():
    assert ("unknown_need", 1) in tokens(raw(task(1, needs=[7])))
    assert run(raw(task(1, needs=[7])), carried={7})[1] == []


@pytest.mark.parametrize("graph", [{1: [1]}, {1: [2], 2: [1]}, {1: [3], 2: [1], 3: [2]}])
def test_cycle(graph):
    toks = {t for t, _ in tokens(raw(*[task(n, needs=v) for n, v in graph.items()]))}
    assert "cycle" in toks


def test_no_cycle_for_chain_and_diamond():
    assert run(raw(task(1), task(2, needs=[1]), task(3, needs=[1]), task(4, needs=[2, 3])))[1] == []


def test_repo_rules():
    code = lambda **kw: task(1, kind="code", repo="myrepo", **kw)
    assert run(raw(code()))[1] == []
    assert ("repo_needed", 1) in tokens(raw(task(1, kind="code")))
    assert ("repo_needed", 1) in tokens(raw(task(1, kind="code", repo="bad/name")))
    assert ("repo_not_allowed", 1) in tokens(raw(task(1, kind="work", repo="myrepo")))
    assert ("repo_not_allowed", 1) in tokens(raw(task(1, kind="code", repo="hostinger-bot")))
    assert ("repo_not_allowed", 1) in tokens(raw(task(1, kind="code", repo="Hostinger-Bot.git")))
    assert ("repo_not_allowed", 1) in tokens(raw(task(1, kind="code", repo="hostinger-bot.GIT")))
    assert run(raw(task(1, kind="code", repo="myrepo.git")), own={"hostinger-bot.git"})[1] == []


def test_code_outside():
    o = {"kind": "owner", "what": "ask the bank"}
    assert ("code_outside", 1) in tokens(raw(task(1, kind="code", repo="myrepo", outside=o)))
    assert run(raw(task(1, outside=o)))[1] == []


def test_goal_too_long():
    fixed = len("Title\n\n\n\nDone when: done now")

    def code(w, **kw):
        return task(1, kind="code", repo="myrepo", what="x" * w, done_when="done now", title="Title", **kw)
    assert run(raw(code(4000 - fixed)))[1] == []
    assert ("goal_too_long", 1) in tokens(raw(code(4001 - fixed)))
    dep = task(2)  # the 3400 limit applies only when use_results survives normalising (needs not empty)
    assert run(raw(dep, code(3400 - fixed, needs=[2], use_results=True)))[1] == []
    assert ("goal_too_long", 1) in tokens(raw(dep, code(3401 - fixed, needs=[2], use_results=True)))
    assert run(raw(code(3401 - fixed, use_results=True)))[1] == []


def test_max_ten_errors():
    assert len(run(raw(*[task(i, done_when="") for i in range(1, 16)]))[1]) == 10


def test_input_not_mutated():
    r = raw(task(1, needs=[2, 2]), task(2))
    before = copy.deepcopy(r)
    run(r)
    assert r == before


# G1T094-03
HIDDEN = [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x200B, 0x200C, 0x200D, 0x2800,
          0x3164, *range(0xFE00, 0xFE10), 0xFFA0, 0xE0100, 0xE01EF, 0xE0150, 0x2065, 0xFFF0, 0xFFF8, 0xE0000, 0xE0002, 0xE001F, 0xE0080, 0xE00FF, 0xE01F0, 0xE0FFF]


@pytest.mark.parametrize("cp", HIDDEN)
def test_hidden_drops_each(cp):
    assert hidden(f"a{chr(cp)}b") == "ab"


def test_hidden_keeps_thai_emoji_and_ordinary():
    s = "สวัสดี ครับ 😀 👍🏽 ok\nline\t"
    assert hidden(s) == s
    assert hidden("\u200e") == "\u200e"  # not on the list: clean_text handles it


def test_hidden_in_plan_fields_and_tasks():
    p, errs = run(raw(task(1, title="Ti\u200btle", what="wh\u2800at is this", done_when="d\u3164one now"),
                      about="about\u034f something real here"))
    assert errs == []
    t = p["tasks"][0]
    assert (t["title"], t["what"], t["done_when"]) == ("Title", "what is this", "done now")
    assert p["about"] == "about something real here"


def test_secret_split_by_zwsp_is_masked():
    key = "sk-ant-api03-" + "A" * 40
    split = key[:10] + "\u200b" + key[10:]
    p, _ = run(raw(task(1), structure=f"key {split} end"))
    assert key[15:30] not in p["structure"] and "\u200b" not in p["structure"]


def test_clean_text_and_strip_apply():
    p, _ = run(raw(task(1, title="  \x07Title  ")))
    assert p["tasks"][0]["title"] == "Title"


# waves
def test_waves():
    ts = [task(1), task(2, needs=[1]), task(3, needs=[1]), task(4, needs=[2, 3]), task(5)]
    assert waves(ts, set()) == [[1, 5], [2, 3], [4]]
    assert waves(ts, {1}) == [[2, 3, 5], [4]]
    assert waves([task(2, needs=[1]), task(3, needs=[2])], {1}) == [[2], [3]]
    assert waves([], set()) == []


def test_waves_skips_done_and_stops_on_unmet():
    ts = [task(1), task(2, needs=[1]), task(3, needs=[9])]
    assert waves(ts, {1}) == [[2]]
    assert waves([task(1, needs=[2]), task(2, needs=[1])], set()) == []


# hash
def test_plan_sha_changes_with_each_input():
    p = {"a": 1}
    base = plan_sha(1, 1, 100, p)
    assert len(base) == 64 and base == plan_sha(1, 1, 100, {"a": 1})
    assert len({base, plan_sha(2, 1, 100, p), plan_sha(1, 2, 100, p), plan_sha(1, 1, 101, p), plan_sha(1, 1, 100, {"a": 2})}) == 5


def test_blank_space_cannot_push_text_out_of_view():  # G2T094-06
    from core.projects.plan import squeeze
    assert squeeze("Fix it" + "\n" * 1500 + "and more" + " " * 1500 + "end") == "Fix it\n\nand more" + " " * 8 + "end"
    assert squeeze("a\n \u3000\n\t\nb") == "a\n\nb"
    assert squeeze("a\n\n    code\nb") == "a\n\n    code\nb"
