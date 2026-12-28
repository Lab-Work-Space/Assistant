"""Persona tools of the document library (TASK-100 spec 9). The descriptions equal the spec block (a test reads it).

Every read sets `private_read` and `words_only_read` on the run (G1T100-01, 03). No handler writes `tctx.urls`: an
address printed from a document is never openable (G1T100-13). The engine taints the run after any of the four."""
import sqlite3

from core.db.sqlite import DbError
from core.docs import search
from core.docs.work import WORK_CAPS
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult, ToolSpec
from core.tools_builtin.service import ToolErr

SEARCH = (
    "Search the full text of the approved reference documents, for example the OWASP Cheat Sheets and the Claude "
    "documentation. Use it before you answer a question that such a document may cover, instead of answering from "
    "memory. Give 2 to 4 phrasings of the question, not only the person's own words: 2 or 3 in English, at least one "
    "with the technical terms the document itself would use, also when the question is in Thai, and one in Thai when "
    "the document may be in Thai. Do not put names of people, customers or other private details into the phrasings. "
    "In your answer name the document, the section, the address and the date of the copy. If no result answers the "
    "question, say that the document library has nothing on it; never present your own knowledge as if it came from a document. This is not "
    "knowledge_search (the company's own notes), file_library (saved files) or analysis_docs (one Office file).")
CONTENTS = (
    "Show the table of contents of one document from docs_search: the pages of a collection, or the sections of a "
    "page. Use it to find the right section, then open that section with docs_read.")
READ = (
    "Read one section or page in full, by the ref that docs_search or docs_contents gave. Read the section before "
    "you quote it or rely on details.")
PROPOSE = (
    "Propose a new document for the library when the human asks for it in this message: one https link from this "
    "chat, or one attached file. A Founder decides with a card, and nothing is searchable before that. Call it before "
    "you read anything else in the same turn.")
PROPOSED = "Proposed D{id}. A Founder decides with a card. Nothing is searchable before that. Tell the person."


def _obj(props: dict, required: tuple = ()) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": props}


def _ref(pattern: str, first: int) -> dict:
    return _obj({"ref": {"type": "string", "pattern": pattern}, "from": {"type": "integer", "minimum": first}}, ("ref",))


_SEARCH = _obj({"queries": {"type": "array", "minItems": 1, "maxItems": 4, "uniqueItems": True,
                            "items": {"type": "string", "minLength": 2, "maxLength": 300}}}, ("queries",))
_CONTENTS = _ref("^D[1-9][0-9]{0,5}(-p[0-9a-f]{12})?$", 1)
_READ = _ref("^D[1-9][0-9]{0,5}-p?[0-9a-f]{12}$", 0)
_PROPOSE = _obj({"url": {"type": "string", "maxLength": 500},
                 "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
                 "title": {"type": "string", "maxLength": 120}})


def make_docs_tools(svc) -> list:
    def guarded(run):
        async def handler(tctx, a):
            try:
                cap = None if run is propose else WORK_CAPS.get(tctx.trigger)  # propose refuses such a run itself
                if not await (svc.enabled() if cap is None else svc.work_enabled()):
                    raise ToolErr("docs_disabled")
                if cap is not None:  # refusals count too
                    tctx.docs_calls += 1
                    if tctx.docs_calls > cap:
                        raise ToolErr("docs_limit")
                return ToolResult(ok=True, content=await run(tctx, a))
            except ToolErr as e:
                return ToolResult(ok=False, error=e.token)
        return handler

    async def looked(tctx, call) -> search.Result:
        try:
            scopes = await search.scopes_for(svc.ctx.library, tctx)
            # by trigger too: a private read would refuse project_step or brainstorm_end, and the run could not end
            if tctx.trigger in WORK_CAPS or await svc.ctx.db.fetchval(
                    "SELECT 1 FROM brainstorm_threads WHERE kind = 'brainstorm' AND thread_id = ?1"
                    " UNION ALL SELECT 1 FROM projects WHERE thread_id = ?1",  # outlives the meeting's row
                    tctx.thread_id or tctx.channel_id):
                scopes = ("public",)  # a meeting's thread becomes a report, a Drive document and tasks (G2T100-10)
            r = await call(scopes)
        except (sqlite3.Error, DbError) as e:  # not damage: search.py turns damage into ToolErr
            svc._log("docs.index_failed", "ERROR", id="read", error=type(e).__name__)
            raise ToolErr("index_unavailable") from None
        tctx.private_read |= r.private
        tctx.words_only_read |= r.words_only
        return r

    async def find(tctx, a):
        if tctx.trigger in WORK_CAPS:  # no human wrote these: the rule of web_search in a round (G1T094-07)
            from core.mcp.gateway import Gateway  # lazy, as in web_search
            if any(mask_secrets(q) != q or not Gateway._query_ok(q) for q in a["queries"]):
                raise ToolErr("query_refused")
        r = await looked(tctx, lambda scopes: search.search(
            svc, scopes, a["queries"], tctx.agent.id, words_only_read=tctx.words_only_read, ref=tctx.run_id))
        svc._log("docs.search", agent=tctx.agent.id, run=tctx.run_id, queries=len(a["queries"]), hits=len(r.hits),
                 mode=r.mode, ms=r.ms)
        return r.text

    async def contents(tctx, a):
        return (await looked(tctx, lambda scopes: search.contents(svc, scopes, a["ref"], a.get("from", 1)))).text

    async def read(tctx, a):
        return (await looked(tctx, lambda scopes: search.read(svc, scopes, a["ref"], a.get("from", 0)))).text

    async def propose(tctx, a):
        if tctx.trigger != "human_message" or tctx.human_actor is None:
            raise ToolErr("needs_human")
        if tctx.tool_tainted:
            raise ToolErr("tainted_run")
        url, att = a.get("url"), a.get("attachment")
        if (url is None) == (att is None):
            raise ToolErr("invalid_source")
        if url is not None:
            url = svc.ctx.tools_builtin.url_ok(tctx, url)  # url_not_in_chat
        else:
            att = next((x for x in tctx.attachments if x.id == att), None)
            if att is None:
                raise ToolErr("attachment_not_found")
        # the service takes the room's scope itself and refuses an unknown room (G1T100-04)
        sid = await svc.propose(tctx, "page" if att is None else "file", actor=tctx.human_actor,
                                agent_id=tctx.agent.id, url=url, attachment=att, title=a.get("title"))
        return PROPOSED.format(id=sid)

    return [
        ToolSpec("docs_search", SEARCH, _SEARCH, guarded(find), timeout_s=30, override_only=True),
        ToolSpec("docs_contents", CONTENTS, _CONTENTS, guarded(contents), timeout_s=10, override_only=True),
        ToolSpec("docs_read", READ, _READ, guarded(read), timeout_s=10, override_only=True),
        ToolSpec("docs_propose", PROPOSE, _PROPOSE, guarded(propose), timeout_s=130, needs_human_trigger=True,
                 override_only=True),
    ]
