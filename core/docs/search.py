"""Search, contents and reading of the document library (TASK-100 spec 8 and 9). Every read takes the scopes of the room
and filters by them before anything is ranked or counted. No logging here: the caller has the run id (spec 14).

`svc` (core.docs.service) gives: `ctx` (db, config, providers, budget, loopguard), `index` (Index or None),
`cache` (VectorCache) and `on_damage(error)`, which has the index rebuilt."""
import asyncio
import contextlib
import heapq
import json
import math
import re
import sqlite3
import time
from array import array
from typing import NamedTuple

from core.agents.untrusted import wrap_untrusted
from core.docs import embed
from core.docs.index import is_damage, quantize
from core.docs.split import one_line
from core.tools_builtin.service import ToolErr

MIN_COS = 0.65  # spec 21; P-2 decides the final value
LIST_LIMIT, CANDIDATES, RRF_K = 50, 200, 60
MAX_HITS, PER_PAGE, EXTRACT_CHARS = 8, 2, 600
EN_WORDS, TH_GRAMS = 32, 60
CONTENTS_LINES, READ_CHARS = 200, 12_000
STOP = frozenset("a an and are as at be by can do does for from how i in is it of on or should the to what when where"
                 " which why with".split())
THAI = re.compile("[\u0e00-\u0e7f]+")
_SEARCH_REF = re.compile(r"D([1-9][0-9]{0,5})(?:-p([0-9a-f]{12}))?")
_READ_REF = re.compile(r"D([1-9][0-9]{0,5})-(p?)([0-9a-f]{12})")
HEADER = "Closest parts. They may not answer the question."
NOTHING = "No document in the library matched. Tell the person that the library has nothing on this."
NO_MEANING = "Meaning search was not available; words only."
PREPARING = "{n} documents are still being prepared."


class Hit(NamedTuple):
    ref: str        # section: D<id>-<sec>
    source_id: int
    kind: str       # page | file | owasp | claude
    page: str       # 12 hex of the page key (split.Part.page)
    head: str
    url: str | None
    extract: str


class Result(NamedTuple):
    text: str                # ready for the persona; document text is already inside wrap_untrusted
    private: bool            # holds something from a source that is not public (G1T100-01)
    words_only: bool         # holds something from a source with vectors = 0 (G1T100-03)
    hits: tuple = ()         # search only, best first
    mode: str = "words"      # "full" when meaning search ran
    preparing: int = 0       # visible documents that are not indexed yet
    best_cos: float | None = None  # best meaning score seen, also below MIN_COS (P-2)
    ms: int = 0


class VectorCache:
    """Per version: (sha256, part ids, bit numbers). The service calls drop(ver) after it adds vectors to a version
    removes it or writes its parts again (`Index.begin`: the old vectors stay, part ids can be reused), and drop() after
    it rebuilds the index."""

    def __init__(self):
        self.lists, self.gen = {}, 0

    def drop(self, ver: int | None = None) -> None:
        self.gen += 1  # a load that is running must not put its old rows back
        if ver is None:
            self.lists.clear()
        else:
            self.lists.pop(ver, None)

    async def load(self, index, ver: int, sha256: str):
        got = self.lists.get(ver)
        if got is None or got[0] != sha256:
            gen = self.gen
            rows = await index.db.fetch("SELECT p.id, v.bits FROM parts p JOIN vectors v ON v.hash = p.hash"
                                        " AND v.model = ?2 WHERE p.ver = ?1", ver, embed.MODEL)
            got = await asyncio.to_thread(lambda: (sha256, array("q", [r["id"] for r in rows]),
                                                   [int.from_bytes(r["bits"], "big") for r in rows]))
            if gen == self.gen:
                self.lists[ver] = got
        return got[1], got[2]


async def meeting_thread(db, tctx) -> bool:
    """A meeting's or a project's thread becomes a report, a Drive document and tasks: public documents only (G2T100-10)."""
    return bool(await db.fetchval(
        "SELECT 1 FROM brainstorm_threads WHERE kind = 'brainstorm' AND thread_id = ?1"
        " UNION ALL SELECT 1 FROM projects WHERE thread_id = ?1",  # outlives the meeting's row
        tctx.thread_id or tctx.channel_id))


async def scopes_for(library, tctx) -> tuple:
    """The scopes a room may READ. A room that cannot be judged sees public documents only.
    Never for a proposal: there an unknown room refuses (G1T100-04)."""
    try:
        return tuple(dict.fromkeys(library.visible((await library.room_scope(tctx))[0])))
    except Exception:
        return ("public",)


@contextlib.contextmanager
def _index(svc):
    """Damage that SQLite reports is never "nothing found" (G1T100-09). Rows of `parts` lost without their words raise
    nothing in these joined queries: only the integrity check of `Index.open` finds that."""
    if svc.index is None:
        raise ToolErr("index_unavailable")
    try:
        yield svc.index
    except sqlite3.DatabaseError as e:
        if not is_damage(e):
            raise
        svc.on_damage(e)
        raise ToolErr("index_unavailable") from e


async def _live(svc, scopes, source_id: int | None = None) -> list[dict]:
    """Live versions of the sources these scopes may see: the one room filter of every read."""
    marks = ",".join(f"?{i}" for i in range(2, len(scopes) + 2))
    return await svc.ctx.db.fetch(
        "SELECT v.id AS ver, v.sha256, v.fetched_at, s.id AS source_id, s.scope, s.vectors, s.kind, s.title,"
        " s.address, s.checked_at FROM docs_versions v JOIN docs_sources s ON s.id = v.source_id"
        f" WHERE v.status = 'live' AND (?1 IS NULL OR s.id = ?1) AND s.scope IN ({marks})", source_id, *scopes)


def thai_grams(text: str) -> list[str]:
    grams = dict.fromkeys(run[i:i + 3] for run in THAI.findall(text) for i in range(len(run) - 2))
    return list(grams)[:TH_GRAMS]


def _en_words(text: str) -> list[str]:
    # Thai goes out first: its vowel marks are not \w, so it would come apart into false words
    words = dict.fromkeys(w for w in re.findall(r"\w+", THAI.sub(" ", text).lower()) if w not in STOP)
    return list(words)[:EN_WORDS]


async def _word_list(index, table: str, words: list[str], vers: str) -> list[int]:
    if not words:
        return []
    match = " OR ".join(f'"{w}"' for w in words)  # only \w or Thai characters: no quote, no operator
    return [r["id"] for r in await index.db.fetch(
        f"SELECT p.id FROM {table} JOIN parts p ON p.id = {table}.rowid WHERE {table} MATCH ?1"
        f" AND p.ver IN (SELECT value FROM json_each(?2)) ORDER BY bm25({table}, 6, 4, 1), p.id LIMIT {LIST_LIMIT}",
        match, vers)]


def _nearest(queries: list, lists: list) -> list[list[int]]:
    """Per query, the ids of the CANDIDATES parts with the fewest differing bits."""
    out = []
    for q in queries:
        bits = int.from_bytes(quantize(q)[0], "big")
        pairs = (pair for ids, numbers in lists for pair in zip(map(int.bit_count, map(bits.__xor__, numbers)), ids))
        out.append([i for _, i in heapq.nsmallest(CANDIDATES, pairs)])
    return out


def _rescore(queries: list, nearest: list, v8: dict) -> tuple[list[list[int]], float | None]:
    """Cosine on the 768 signed bytes; -> (one ranked list per query, best cosine seen)."""
    signed = {i: memoryview(b).cast("b") for i, b in v8.items()}
    norms = {i: math.hypot(*s) for i, s in signed.items()}
    ranked, best = [], None
    for q, ids in zip(queries, nearest):
        size = math.hypot(*q)
        scores = [(math.sumprod(q, signed[i]) / (size * norms[i]), i) for i in ids if size and norms.get(i)]
        if scores:
            best = max(best or -1.0, max(scores)[0])
        ranked.append([i for _, i in sorted((-c, i) for c, i in scores if c >= MIN_COS)[:LIST_LIMIT]])
    return ranked, best


def merge(lists: list[list[int]]) -> list[int]:
    """Reciprocal rank fusion, every list with weight 1; ties go to the lower id."""
    terms: dict[int, list[float]] = {}
    for ids in lists:
        for rank, i in enumerate(ids, 1):
            terms.setdefault(i, []).append(1 / (RRF_K + rank))
    return sorted(terms, key=lambda i: (-math.fsum(terms[i]), i))  # fsum: equal ranks give equal sums in any order


def _extract(body: str, words: list[str]) -> str:
    m = re.search("|".join(map(re.escape, words)), body, re.I) if words else None
    start = max(0, min(m.start() - 100, len(body) - EXTRACT_CHARS)) if m else 0
    return body[start:start + EXTRACT_CHARS]


def _label(source: str, page: str, head: str = "") -> str:
    """"source > page > headings", without saying the same name twice."""
    source, page, head = one_line(source), one_line(page), one_line(head)
    path = [source]
    if page != source and head != page and not head.startswith(page + " > "):
        path.append(page)
    head = "" if head == source else head.removeprefix(source + " > ")
    return " > ".join(path + [head] if head else path)


def _where(src: dict, url: str | None) -> str:
    address = "uploaded file" if src["kind"] == "file" else one_line(url or src["address"])
    checked = f", checked {src['checked_at'][:10]}" if src["checked_at"] else ""
    return f"{address} | copy of {src['fetched_at'][:10]}{checked}"


async def search(svc, scopes, phrasings: list[str], agent_id: str, *, words_only_read: bool = False,
                 ref: str | None = None) -> Result:
    """`words_only_read`: this run already got a part of a words-only document, so no phrasing goes to Google."""
    if not (1 <= len(phrasings) <= 4 and len(set(phrasings)) == len(phrasings)
            and all(isinstance(p, str) and 2 <= len(p) <= 300 for p in phrasings)):
        raise ToolErr("invalid_arguments")
    started = time.monotonic()
    with _index(svc) as index:
        live = {r["ver"]: r for r in await _live(svc, scopes)}
        ready = await index.ready({v: r["sha256"] for v, r in live.items()})
        preparing = len(live) - len(ready)
        lists = [] if words_only_read else [await svc.cache.load(index, v, live[v]["sha256"])
                                            for v in sorted(ready) if live[v]["vectors"]]
        queries = await embed.query_vectors(svc.ctx, phrasings, agent_id, ref=ref,
                                            vectors=any(ids for ids, _ in lists))
        vers, ranked, words, best = json.dumps(sorted(ready)), [], [], None  # vers also guards the reads by part id
        for phrasing in phrasings:
            en, th = _en_words(phrasing), thai_grams(phrasing)
            words += en + th
            ranked.append(await _word_list(index, "parts_en", en, vers))
            ranked.append(await _word_list(index, "parts_th", th, vers))
        if queries:
            nearest = await asyncio.to_thread(_nearest, queries, lists)
            rows = await index.db.fetch(
                "SELECT p.id, v.v8 FROM parts p JOIN vectors v ON v.hash = p.hash AND v.model = ?1"
                " WHERE p.id IN (SELECT value FROM json_each(?2)) AND p.ver IN (SELECT value FROM json_each(?3))",
                embed.MODEL, json.dumps(list({i for ids in nearest for i in ids})), vers)
            by_meaning, best = await asyncio.to_thread(_rescore, queries, nearest, {r["id"]: r["v8"] for r in rows})
            ranked += by_meaning
        order = await asyncio.to_thread(merge, ranked)
        parts = {r["id"]: r for r in await index.db.fetch(
            "SELECT id, ver, page, sec, url, title, head, body FROM parts WHERE id IN (SELECT value FROM json_each(?1))"
            " AND ver IN (SELECT value FROM json_each(?2))", json.dumps(order), vers)}
    hits, blocks, per_page, sources = [], [], {}, []
    for part in (parts[i] for i in order if i in parts):
        key, src = (part["ver"], part["page"]), live[part["ver"]]
        if per_page.get(key, 0) >= PER_PAGE:
            continue
        per_page[key] = per_page.get(key, 0) + 1
        hit = Hit(f"D{src['source_id']}-{part['sec']}", src["source_id"], src["kind"], part["page"], part["head"],
                  part["url"] or src["address"], _extract(part["body"], words))
        hits.append(hit)
        sources.append(src)
        quoted = "\n".join(f"   > {line}" for line in hit.extract.splitlines())  # G1T100-08
        blocks.append(f"{len(hits)}. ref {hit.ref} | {_label(src['title'], part['title'], part['head'])}\n"
                      f"   {_where(src, part['url'])}\n{quoted}")
        if len(hits) == MAX_HITS:
            break
    tail = ([] if queries else [NO_MEANING]) + ([PREPARING.format(n=preparing)] if preparing else [])
    text = wrap_untrusted("\n".join([HEADER, *blocks, *tail]), "docs") if hits else "\n".join([NOTHING, *tail])
    return Result(text, any(s["scope"] != "public" for s in sources), any(not s["vectors"] for s in sources),
                  tuple(hits), "full" if queries else "words", preparing, best,
                  int((time.monotonic() - started) * 1000))


def _result(src: dict, lines: list[str]) -> Result:
    return Result(wrap_untrusted("\n".join(lines), "docs"), src["scope"] != "public", not src["vectors"])


async def _source(svc, index, scopes, source_id: str) -> dict:
    """One answer for hidden, missing and not yet indexed."""
    for src in await _live(svc, scopes, int(source_id)):
        if await index.ready({src["ver"]: src["sha256"]}):
            return src
    raise ToolErr("not_found")


async def contents(svc, scopes, ref: str, start: int = 1) -> Result:
    """The pages of a document, or the sections of a page (also of a document with one page). `start` from 1."""
    m = _SEARCH_REF.fullmatch(ref) if isinstance(ref, str) else None
    if not m:
        raise ToolErr("not_found")
    sid, page = m.groups()
    start = max(1, start)
    with _index(svc) as index:
        src = await _source(svc, index, scopes, sid)
        pages = [] if page else await index.db.fetch(
            "SELECT page, title, min(id) AS first FROM parts WHERE ver = ?1 GROUP BY page ORDER BY first", src["ver"])
        if len(pages) > 1:
            label, total = _label(src["title"], src["title"]), len(pages)
            lines = [f"D{sid}-p{r['page']} | {one_line(r['title'])}" for r in pages[start - 1:][:CONTENTS_LINES]]
        else:
            page = page or (pages[0]["page"] if pages else "")
            found = await index.db.fetch(
                "SELECT sec, head, title, url, min(ord) AS o, min(id) AS first FROM parts WHERE ver = ?1 AND page = ?2"
                " GROUP BY sec ORDER BY o, first", src["ver"], page)
            if not found:
                raise ToolErr("not_found")
            label, total = _label(src["title"], found[0]["title"]), len(found)
            lines = [f"D{sid}-{r['sec']} | {one_line(r['head'])}" for r in found[start - 1:][:CONTENTS_LINES]]
    more = start - 1 + len(lines)
    tail = [f"Continue with from={more + 1}"] if more < total else []
    return _result(src, [f"Contents of {label}", _where(src, None), *lines, *tail])


async def read(svc, scopes, ref: str, start: int = 0) -> Result:
    """One section (D3-<sec>) or one page (D3-p<page>), from character `start`; 12,000 characters at most."""
    m = _READ_REF.fullmatch(ref) if isinstance(ref, str) else None
    if not m:
        raise ToolErr("not_found")
    sid, is_page, key = m.groups()
    column, start = "page" if is_page else "sec", max(0, start)
    with _index(svc) as index:
        src = await _source(svc, index, scopes, sid)

        async def batch(offset):
            return await index.db.fetch(
                f"SELECT sec, title, head, url, body FROM parts WHERE ver = ?1 AND {column} = ?2"
                " ORDER BY ord, id LIMIT 200 OFFSET ?3", src["ver"], key, offset)

        rows = await batch(0)
        if not rows:
            raise ToolErr("not_found")
        source = f"{ref} | {_label(src['title'], rows[0]['title'], '' if is_page else rows[0]['head'])}"
        top = [source, _where(src, rows[0]["url"]), ""]
        room = READ_CHARS - len("\n".join([*top, "", "", "Continue with from=999999999", source]))
        out, pos, offset, sec = [], 0, 0, None  # batches: one upload is one page and may be 25 MiB
        while rows and pos <= start + room:
            for r in rows:
                head = f"## {one_line(r['head'])}\n" if is_page and r["sec"] != sec else ""
                piece = ("" if not pos else "\n\n" if head else "\n") + head + r["body"]
                sec = r["sec"]
                if pos + len(piece) > start:
                    out.append(piece[max(0, start - pos):])
                pos += len(piece)
                if pos > start + room:
                    break
            offset += len(rows)
            rows = await batch(offset) if pos <= start + room else []
    text = "".join(out)
    tail = [f"Continue with from={start + room}"] if len(text) > room else []
    return _result(src, [*top, text[:room], "", *tail, source])
