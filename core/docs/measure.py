"""The question set run of `/docs test` (TASK-100 spec 15): how often the right page is in the first 5 results.
Public documents only. The answer holds ids, counts and times, never a question or document text."""
import hashlib
import json
import statistics
from pathlib import Path

from core.docs import embed, search
from core.tools_builtin.service import ToolErr

QUESTIONS = Path(__file__).with_name("questions.json")
TOP = 5
SCOPES = ("public",)
AGENT = "_docs_test"  # not `_docs`: a test counts to the 10-minute loop rule like any search (spec 15)


async def _state(svc, sources: set) -> tuple[list, int, int, int]:
    """-> (sources with nothing searchable, searchable parts, vectors ready, vectors wanted)."""
    with search._index(svc) as index:
        live = {r["ver"]: r for r in await search._live(svc, SCOPES)}
        ready = await index.ready({v: r["sha256"] for v, r in live.items()})
        parts = have = want = 0
        for ver in ready:
            row = await index.db.fetchrow(
                "SELECT count(*) AS parts, coalesce(sum(skip = 0), 0) AS want, coalesce(sum(skip = 0 AND EXISTS"
                " (SELECT 1 FROM vectors v WHERE v.hash = p.hash AND v.model = ?2)), 0) AS have"
                " FROM parts p WHERE ver = ?1", ver, embed.MODEL)
            parts, have = parts + row["parts"], have + row["have"]
            want += row["want"] if live[ver]["vectors"] else 0
    return sorted(sources - {live[v]["kind"] for v in ready}), parts, have, want


async def run(svc, mode: str, questions: list | None = None) -> str:
    """mode "words": a comparison, no call, no pass mark. mode "full": the pass mark, 90 percent in the first 5."""
    if mode not in ("words", "full"):
        raise ToolErr("invalid_arguments")
    if questions is None:
        questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    missing, parts, have, want = await _state(svc, {q["source"] for q in questions if q["pages"]})
    hits, total = {}, {}  # (field, value) -> count
    misses, answered, right, noise, times, fallback = [], [], [], [], [], 0
    for q in questions:
        got = await search.search(svc, SCOPES, q["queries"], AGENT, words_only_read=mode == "words")
        times.append(got.ms)
        fallback += mode == "full" and got.mode != "full"
        if not q["pages"]:
            if got.hits:
                answered.append(q["id"])
            if got.best_cos is not None:
                noise.append(got.best_cos)
            continue
        pages = {hashlib.sha256(key.encode()).hexdigest()[:12] for key in q["pages"]}
        rank = next((i for i, h in enumerate(got.hits, 1) if h.kind == q["source"] and h.page in pages), None)
        hit = rank is not None and rank <= TOP
        for k in (("all", ""), ("lang", q["lang"]), ("source", q["source"])):
            total[k] = total.get(k, 0) + 1
            hits[k] = hits.get(k, 0) + hit
        if not hit:
            misses.append(f"{q['id']} ({rank or '-'})")
        elif got.best_cos is not None:
            right.append(got.best_cos)
    n, found = total.get(("all", ""), 0), hits.get(("all", ""), 0)
    need = (9 * n + 9) // 10
    why = [f"missing source: {', '.join(missing)}"] if missing else []
    if have < want:
        why.append(f"vectors {have}/{want}")
    if fallback:
        why.append(f"{fallback} searches ran words only")
    if why:
        first = f"NOT COMPLETE (no pass): {'; '.join(why)}"
    elif mode == "words":
        first = f"words only, no pass mark: {found}/{n} in the first {TOP}"
    else:
        first = f"{'PASS' if n and found >= need else 'FAIL'}: {found}/{n} in the first {TOP}, needs {need}"
    by = lambda field: ", ".join(f"{v} {hits[f, v]}/{total[f, v]}" for f, v in sorted(total, reverse=field == "lang")
                                 if f == field)
    lines = [first, f"docs test, mode {mode}: hits {found}/{n} in the first {TOP}", f"lang: {by('lang')}",
             f"source: {by('source')}", f"misses (rank): {', '.join(misses) or 'none'}",
             f"no answer expected: {len(questions) - n}, with results: {', '.join(answered) or 'none'}",
             f"parts {parts}, vectors {have}/{want}",
             f"time per search: middle {round(statistics.median(times or [0]))} ms, longest {max(times, default=0)} ms"]
    if right and noise:  # for MIN_COS (probe P-2)
        lines.append(f"best score: lowest of the hits {min(right):.2f}, highest of no answer {max(noise):.2f}")
    return "\n".join(lines)
