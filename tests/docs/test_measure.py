"""T100-10: the question set run (spec 15). Invented documents, fake vectors."""
import json
import re

import pytest

from core.docs import measure as M
from core.docs.parse.child import LEFT_OUT
from core.tools_builtin.service import ToolErr
from tests.docs.test_search import add, one, svc, vec  # noqa: F401  (svc is a fixture)


def question(i, pages, *, lang="en", source="owasp", word=None):
    return {"id": f"q{i:02d}", "lang": lang, "ask": f"SECRET ASK {i}", "queries": [word or f"zebra{i}"], "source": source,
            "pages": pages}


async def library(svc, *, vectors=True, scope="public"):
    """Two sources of five pages; page i of source s holds the word zebra<5*(s-1)+i>."""
    for sid, kind in ((1, "owasp"), (2, "claude")):
        await add(svc, sid, [(f"P{i}", [("H", f"zebra{5 * (sid - 1) + i} text", vec((i, 1.0)) if vectors else None)])
                             for i in range(5)], kind=kind, scope=scope)


def ten(wrong=0):
    """Ten answerable questions, half Thai, half per source; the first `wrong` ones expect another page."""
    return [question(i, ["0/0"] if i < wrong else [f"{1 + i // 5}/{i % 5}"], lang="th" if i % 2 else "en",
                     source="claude" if i >= 5 else "owasp") for i in range(10)]


def test_question_set_shape():
    qs = json.loads(M.QUESTIONS.read_text(encoding="utf-8"))
    real, none = [q for q in qs if q["pages"]], [q for q in qs if not q["pages"]]
    assert len(real) >= 40 and len(none) >= 5
    assert len({q["id"] for q in qs}) == len(qs) == len({q["ask"] for q in qs})
    for key, value in (("lang", "th"), ("lang", "en"), ("source", "owasp"), ("source", "claude")):
        assert sum(q[key] == value for q in real) >= 15
    other = [q for q in real if q.get("other_words")]
    assert 3 * len(other) >= len(real)
    words = lambda s: set(re.findall(r"[a-z0-9]+", s.lower())) - set(
        "a an and are as at be by can do does for from how i in is it of on or our should the to we what when where which"
        " why with cheat sheet security prevention".split())
    for q in other:  # "other words than the page": no query word is in the name of an expected page
        assert not words(" ".join(q["queries"])) & words(" ".join(q["pages"]).replace("_", " ")), q["id"]
    for q in qs:
        assert set(q) <= {"id", "lang", "ask", "queries", "source", "pages", "other_words"}
        assert q["lang"] in ("th", "en") and bool(re.search("[\u0e00-\u0e7f]", q["ask"])) == (q["lang"] == "th")
        assert 1 <= len(q["queries"]) <= 4 and len(set(q["queries"])) == len(q["queries"])
        assert all(2 <= len(p) <= 300 for p in q["queries"])
        for page in q["pages"]:  # page keys only, never text
            if q["source"] == "owasp":
                assert re.fullmatch(r"[A-Za-z0-9_.-]+_Cheat_Sheet", page)
            else:
                assert q["source"] == "claude" and re.fullmatch(r"[a-z0-9_/-]+", page)
                assert not any(page == p or page.startswith(p + "/") for p in LEFT_OUT)


async def test_counts_and_pass_mark(svc):
    await library(svc)
    out = await M.run(svc, "full", ten(wrong=1) + [question(10, [], word="zebra0"), question(11, [], word="nothing")])
    assert "NOT COMPLETE" not in out
    assert out.splitlines()[0] == "PASS: 9/10 in the first 5, needs 9"
    assert "lang: th 5/5, en 4/5" in out and "source: claude 5/5, owasp 4/5" in out
    assert "misses (rank): q00 (-)" in out
    assert "no answer expected: 2, with results: q10" in out
    assert "parts 10, vectors 10/10" in out
    assert re.search(r"time per search: middle \d+ ms, longest \d+ ms", out)
    assert re.search(r"best score: lowest of the hits -?\d\.\d\d, highest of no answer -?\d\.\d\d", out)
    assert "SECRET" not in out and "zebra" not in out
    assert {a[0] for a, _ in svc.ctx.budget.recs} == {"_docs_test"}


async def test_fails_under_90(svc):
    await library(svc)
    out = await M.run(svc, "full", ten(wrong=2))
    assert out.splitlines()[0] == "FAIL: 8/10 in the first 5, needs 9"


async def test_sixth_result_is_a_miss(svc):
    await add(svc, 1, [(f"P{i}", [("H", "zebra text", None)]) for i in range(6)])
    out = await M.run(svc, "words", [question(1, ["1/5"], word="zebra"), question(2, ["1/4"], word="zebra")])
    assert "hits 1/2" in out and "misses (rank): q01 (6)" in out


async def test_words_mode_has_no_pass_and_calls_nothing(svc):
    await library(svc)
    out = await M.run(svc, "words", ten())
    assert out.splitlines()[0] == "words only, no pass mark: 10/10 in the first 5"
    assert "PASS" not in out and "best score" not in out and svc.provider.texts == []


@pytest.mark.parametrize("case, why", [("source", "missing source: claude"), ("private", "missing source: claude, owasp"),
                                       ("vectors", "vectors 9/10"), ("fallback", "10 searches ran words only")])
async def test_not_complete_has_no_pass(svc, case, why):
    if case == "source":
        await add(svc, 1, one("zebra0 text", v=vec((0, 1.0))))
    else:
        await library(svc, scope="ch-5" if case == "private" else "public")
    if case == "vectors":
        await svc.index.db.execute("DELETE FROM vectors WHERE hash = (SELECT hash FROM parts LIMIT 1)")
    if case == "fallback":
        svc.provider.fail = RuntimeError("down")
    out = await M.run(svc, "full", ten())
    assert out.startswith("NOT COMPLETE") and why in out.splitlines()[0]
    assert "PASS" not in out and "FAIL" not in out


async def test_skipped_part_does_not_block_the_pass(svc):
    await library(svc)
    await svc.index.db.execute("DELETE FROM vectors WHERE hash = (SELECT hash FROM parts WHERE id = 1)")
    await svc.index.skip(1)
    assert (await M.run(svc, "full", ten())).startswith("PASS")


async def test_skipped_part_with_a_vector_does_not_hide_a_missing_one(svc):
    await library(svc)
    await svc.index.skip(1)
    await svc.index.db.execute("DELETE FROM vectors WHERE hash = (SELECT hash FROM parts WHERE id = 2)")
    assert "vectors 8/9" in (await M.run(svc, "full", ten())).splitlines()[0]


async def test_words_mode_without_vectors_says_not_complete(svc):
    await library(svc, vectors=False)
    out = await M.run(svc, "words", ten())
    assert out.splitlines()[0] == "NOT COMPLETE (no pass): vectors 0/10" and "hits 10/10" in out


async def test_bad_mode_and_no_index(svc):
    with pytest.raises(ToolErr):
        await M.run(svc, "fast", ten())
    svc.index, index = None, svc.index
    with pytest.raises(ToolErr, match="index_unavailable"):
        await M.run(svc, "words", ten())
    svc.index = index
