"""file_library (TASK-083, spec 2026-12-03-file-library-spec, Gate 1 G1T083-01..12): a per-room-scope file library with category folders,
an index, a Drive copy and .docx/.xlsx templates. Untainted actions return only ids, numbers, fixed text, the fixed-list ext and this
call's own args (G1T083-02). Never logs names, titles, URLs or user text."""
import io
import json
import re
import time
import unicodedata
import zipfile
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from core.agents.untrusted import wrap_untrusted
from core.code.checks import read_under
from core.interfaces import AttachmentRef, ToolResult
from core.library import service as L
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr, clean_text

HERE = Path(__file__).resolve().parent
ACTIONS = ("save", "search", "list", "categories", "info", "send", "delete", "recent", "templates", "template_fields", "template_fill")
PAGE, OUT_CAP, LIMIT_DEFAULT = 20, 60 << 20, 10 << 20
RECENT_EXT = frozenset("pdf docx xlsx pptx csv txt md json png jpg jpeg gif webp svg mp3 m4a wav ogg mp4 mov zip".split())
TPL_WORDS = ("template", "เทมเพลต", "แม่แบบ")
_NAME = "^[A-Za-z0-9_฀-๿]{1,40}$"
_NAME_RE, _FILENAME = re.compile(_NAME), re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$")
_RECENT = re.compile(r"^([0-9]{17,20})\.([1-9]|10)$")
_ATT = re.compile(r"^a([1-9]|1[0-9]|20)$")
MIMES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

SPEC = {
    "name": "file_library",
    "description": ("Team file library by room scope. save (only if the human asks; attachment a1.., recent <msg_id>.<n> or url; needs "
                    "category and title), search, list, categories, info, send, delete, recent, templates, template_fields, "
                    "template_fill (fill .docx/.xlsx, post). Read with analysis tools: library=<id>."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
        "recent": {"type": "string", "pattern": "^[0-9]{17,20}\\.([1-9]|10)$"},
        "url": {"type": "string", "minLength": 8, "maxLength": 2048},
        "category": {"type": "string", "minLength": 1, "maxLength": 60},
        "save_category": {"type": "string", "minLength": 1, "maxLength": 60},
        "create_category": {"type": "boolean"},
        "allow_missing": {"type": "boolean"},
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "description": {"type": "string", "maxLength": 300},
        "tags": {"type": "array", "maxItems": 8, "uniqueItems": True,
                 "items": {"type": "string", "pattern": "^[a-z0-9฀-๿-]{1,24}$"}},
        "id": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
        "query": {"type": "string", "minLength": 1, "maxLength": 200},
        "skip": {"type": "integer", "minimum": 0, "maximum": 1000},
        "history": {"type": "integer", "minimum": 1, "maximum": 50},
        "values": {"type": "array", "maxItems": 200, "items": {
            "type": "object", "additionalProperties": False, "required": ["field", "value"], "properties": {
                "field": {"type": "string", "pattern": _NAME},
                "value": {"type": "string", "maxLength": 2000}}}},
        "filename": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$"},
    }},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.library.enabled",
    "sandbox": False,
}


def _need(args: dict, *keys: str) -> None:
    for k in keys:
        if args.get(k) in (None, "", []):
            raise ToolErr(f"missing:{k}")


def _human(tctx) -> None:
    """R-HUMAN (spec 3.1 step 1, G1T083-01): a human message with an actor, and no tool in THIS run has read content."""
    if tctx.trigger != "human_message" or tctx.human_actor is None or tctx.human_user_id is None:
        raise ToolErr("not_human_request")
    if tctx.tool_tainted:
        raise ToolErr("tainted_run")


def _is_tpl(name: str) -> bool:
    return L.name_key(str(name).strip()) in {L.name_key(x) for x in L.RESERVED}


def _line(r) -> str:
    return (f"{L.fid(r['id'])} · {r['cat_name']} · {r['title']} · {r['orig_name']} · {r['ext']} {L.human_size(r['size'])} · "
            f"{r['created_at'][:10]} · tags: {', '.join(json.loads(r['tags']))} · drive: {r['drive_status']}")


def _cdn(url: str) -> bool:
    try:
        u = urlsplit(url)
        return u.scheme == "https" and u.hostname in net.DISCORD_CDN
    except ValueError:
        return False


def _meta(args: dict) -> tuple[str, str, list]:
    title = L.clean_name(args["title"], "")[:120]
    if not title:
        raise ToolErr("missing:title")
    desc = clean_text(args.get("description", ""))[:300]
    tags = []
    for t in args.get("tags") or []:
        t = clean_text(t)
        if not L._TAG.fullmatch(t):
            raise ToolErr("invalid_arguments")
        tags.append(t)
    return title, desc, tags


def _log(env, f: dict, t0: float, error: str | None) -> None:
    try:
        env.app.library._log("tools.library", "ERROR" if error else "INFO", ms=int((time.monotonic() - t0) * 1000), error=error, **f)
    except Exception:
        pass


async def run(args: dict, env) -> ToolResult:
    t0, tctx, svc = time.monotonic(), env.tctx, env.svc
    lib, act, f = getattr(env.app, "library", None), args.get("action"), {"action": args.get("action")}
    try:
        if lib is None or act not in ACTIONS:
            raise ToolErr("tool_disabled" if lib is None else "invalid_arguments")
        r = await globals()["_" + act](args, env, lib, f)
    except ToolErr as e:
        _log(env, f, t0, e.token)
        if act in ("save", "delete", "template_fill") and lib is not None:
            await svc.audit(tctx, "file_library", "refuse", "token", e.token)
        raise
    _log(env, f, t0, None)
    return r


# ---- save (spec 3.1) -------------------------------------------------------------------------------------
async def _fetch_source(args, env, lib, ch, rd, grant, f):
    """-> (orig name, mime, fetch dict). Disk reservation `grant` is the byte budget."""
    tctx, svc = env.tctx, env.svc
    if args.get("attachment"):
        ref = next((a for a in tctx.attachments if a.id == args["attachment"] and _ATT.fullmatch(a.id)), None)
        if ref is None:
            raise ToolErr("attachment_not_found")
        r = await svc.fetch(tctx, rd, ("attachment", ref.id), max_bytes=grant)
        return ref.filename, r.get("content_type") or ref.content_type, r
    if args.get("recent"):
        ref = await _recent_ref(args["recent"], ch)
        r = await svc.fetch(NS(attachments=(ref,), urls=set()), rd, ("attachment", "a1"), max_bytes=grant)
        return ref.filename, r.get("content_type") or ref.content_type, r
    shadow = NS(urls=set(tctx.urls), attachments=())  # a fetch never adds URLs to the run's own set (G1T083-01)
    r = await svc.fetch(shadow, rd, ("url", args["url"]), max_bytes=grant)
    name = unquote(urlsplit(str(r.get("final_url") or "")).path.rsplit("/", 1)[-1])
    return name, r.get("content_type") or "", r


async def _recent_ref(rec: str, ch) -> AttachmentRef:
    m = _RECENT.fullmatch(rec)
    if m is None:
        raise ToolErr("recent_not_found")
    try:
        msg = await ch.fetch_message(int(m.group(1)))
        a = list(msg.attachments)[int(m.group(2)) - 1]
        url = str(a.url or "")
    except Exception:
        raise ToolErr("recent_not_found") from None
    if not _cdn(url):
        raise ToolErr("recent_not_found")
    return AttachmentRef("a1", str(a.filename or "")[:120], str(getattr(a, "content_type", None) or "")[:100], int(a.size or 0), url)


async def _size_for(args, tctx, ch) -> int | None:
    """Known size before the fetch (attachment, recent); None for a url."""
    if args.get("attachment"):
        ref = next((a for a in tctx.attachments if a.id == args["attachment"] and _ATT.fullmatch(a.id)), None)
        if ref is None:
            raise ToolErr("attachment_not_found")
        return ref.size
    if args.get("recent"):
        return (await _recent_ref(args["recent"], ch)).size
    return None


async def _fields_of(svc, rd, ext: str, root: str | None = None, rel: str = "body") -> list:
    root = root or rd.dl
    out = await svc.parse(rd, HERE, "tpl_fields", "", {"root": root, "rel": rel, "fmt": ext}, read=(root,),
                          timeout=40, cpu_s=30, fsize_mb=60, nofile=64)
    fields = out.get("fields")
    if (not isinstance(fields, list) or len(fields) > 200 or len(set(fields)) != len(fields)
            or not all(isinstance(x, str) and _NAME_RE.fullmatch(x) for x in fields)):
        raise ToolErr("parse_failed")
    if not fields:
        raise ToolErr("template_no_fields")
    return fields


async def _save(args, env, lib, f) -> ToolResult:
    tctx, svc = env.tctx, env.svc
    _human(tctx)
    if (bool(args.get("attachment")) + bool(args.get("recent")) + bool(args.get("url"))) != 1:
        raise ToolErr("invalid_source")
    _need(args, "category", "title")
    title, desc, tags = _meta(args)
    scope, ch, kind = await lib.room_scope(tctx)
    f["scope_kind"] = kind
    tpl = _is_tpl(args["category"])
    if tpl:
        if not any(w in tctx.human_text.casefold() for w in TPL_WORDS):  # S-T1
            raise ToolErr("templates_need_request")
        if not await svc.is_approver(tctx):  # G1T083-03
            raise ToolErr("not_approver")
    cat = await lib.category(scope, args["category"], bool(args.get("create_category")), tctx.human_user_id, lazy_templates=tpl)
    size = await _size_for(args, tctx, ch)
    async with lib.reserve(size) as grant:
        with svc.rundir() as rd:
            name, mime, r = await _fetch_source(args, env, lib, ch, rd, grant, f)
            orig = L.clean_name(name, "file")
            fields = None
            if tpl:
                ext = orig.rsplit(".", 1)[-1].lower() if "." in orig else ""
                if ext not in MIMES:  # S-T2
                    raise ToolErr("template_bad_type")
                if int(r.get("bytes") or 0) > L.TEMPLATE_MAX:
                    raise ToolErr("template_too_large")
                fields = await _fields_of(svc, rd, ext)
            n, dup = await lib.add(svc, tctx, rd.dl, "body", scope, cat, title=title, description=desc, tags=tags, orig_name=orig,
                                   mime=mime, source=("attachment" if args.get("attachment") else "recent" if args.get("recent") else "url"),
                                   fields=fields)
    f["id"] = L.fid(n)
    if dup:
        return ToolResult(ok=True, content=f"already saved as {L.fid(n)}")
    st = await lib.ctx.db.fetchval("SELECT drive_status FROM library_files WHERE id=?1", n)
    f["bytes"] = await lib.ctx.db.fetchval("SELECT size FROM library_files WHERE id=?1", n)
    return ToolResult(ok=True, content=f"saved {L.fid(n)}, drive {st}", data={"id": L.fid(n)})


# ---- read side (all taint: they show stored free text) ----------------------------------------------------
_COLS = ("SELECT f.*, c.name AS cat_name, c.slug AS cat_slug FROM library_files f JOIN library_categories c ON c.id=f.category_id ")


def _like(s: str) -> str:
    return "%" + s.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def _page(lib, scope, where: str, params: tuple, skip: int, full: bool = False) -> list:
    rows = await lib.ctx.db.fetch(_COLS + f"WHERE f.scope IN (?1, ?2) {where} ORDER BY f.id DESC LIMIT {PAGE} OFFSET {int(skip)}",
                                  *lib.visible(scope), *params)
    return [_line(r) + "\n  " + (r["description"] if full else r["description"][:160]) for r in rows]


def _out(lines: list, empty: str = "no results") -> ToolResult:
    return ToolResult(ok=True, content=wrap_untrusted("\n".join(lines) or empty, "library"))


async def _search(args, env, lib, f) -> ToolResult:
    _need(args, "query")
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    params = [_like(args["query"])]
    cols = ("f.title", "f.description", "f.tags", "f.orig_name", "c.name")
    where = "AND (" + " OR ".join(f"lower({c}) LIKE ?3 ESCAPE '\\'" for c in cols) + ")"
    if args.get("category"):
        where += " AND f.category_id IN (" + ",".join(str(i) for i in await lib.category_ids(scope, args["category"])) + ")"
    return _out(await _page(lib, scope, where, tuple(params), args.get("skip", 0)))


async def _list(args, env, lib, f) -> ToolResult:
    _need(args, "category")
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    ids = ",".join(str(i) for i in await lib.category_ids(scope, args["category"]))
    return _out(await _page(lib, scope, f"AND f.category_id IN ({ids})", (), args.get("skip", 0)))


async def _info(args, env, lib, f) -> ToolResult:
    _need(args, "id")
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    r = await lib.row(L.parse_id(args["id"]), scope)
    f["id"] = args["id"]
    extra = f"\n  sha256 {r['sha256']} · source {r['source']} · saved by {r['saved_by_agent']} for user {r['saved_by_user']}"
    return _out([_line({**r, "cat_name": r["cat_name"]}) + "\n  " + r["description"] + extra])


async def _categories(args, env, lib, f) -> ToolResult:
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    rows = await lib.ctx.db.fetch("SELECT c.name, c.slug, c.scope, (SELECT count(*) FROM library_files x WHERE x.category_id=c.id) AS n "
                                  "FROM library_categories c WHERE c.scope IN (?1, ?2) ORDER BY c.scope, c.name_key", *lib.visible(scope))
    return _out([f"{r['name']} ({r['slug']}) · {'public' if r['scope'] == 'public' else 'private'} · {r['n']} files" for r in rows],
                "no categories")


async def _templates(args, env, lib, f) -> ToolResult:
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    rows = await lib.ctx.db.fetch(_COLS + "WHERE f.scope IN (?1, ?2) AND c.slug='templates' ORDER BY f.id DESC LIMIT 100", *lib.visible(scope))
    return _out([f"{L.fid(r['id'])} · {r['title']} · {r['ext']} · {len(json.loads(r['fields'] or '[]'))} fields" for r in rows],
                "no templates")


async def _template_fields(args, env, lib, f) -> ToolResult:
    _need(args, "id")
    scope, _, f["scope_kind"] = await lib.room_scope(env.tctx)
    r = await lib.row(L.parse_id(args["id"]), scope)  # visibility before not_template (G1T083-05)
    if r["cat_slug"] != "templates":
        raise ToolErr("not_template")
    f["id"] = args["id"]
    return _out([", ".join(json.loads(r["fields"] or "[]"))])


# ---- send, delete, recent ---------------------------------------------------------------------------------
def _drive_url(r) -> str:
    return f"https://drive.google.com/file/d/{r['drive_file_id']}/view"  # rebuilt from the validated id, never the stored link text


async def _fallback(r, lim: int) -> ToolResult:
    if r["drive_status"] == "done" and r["drive_file_id"]:
        return ToolResult(ok=True, content=f"too large for Discord ({r['size'] >> 20} MB > {lim >> 20} MB); Drive copy: {_drive_url(r)}")
    raise ToolErr("too_large_for_discord")


async def _send(args, env, lib, f) -> ToolResult:
    tctx = env.tctx
    _need(args, "id")
    scope, ch, f["scope_kind"] = await lib.room_scope(tctx)
    r = await lib.row(L.parse_id(args["id"]), scope)
    f.update(id=args["id"], bytes=r["size"])
    lim = int(getattr(getattr(ch, "guild", None), "filesize_limit", LIMIT_DEFAULT) or LIMIT_DEFAULT)
    if r["size"] > lim:
        return await _fallback(r, lim)
    data = lib.read_file(r["scope"], r["cat_slug"], lib.disk_name(r), r["size"] + 1)
    if data is None or len(data) != r["size"]:
        raise ToolErr("file_missing")
    try:
        await tctx.sink.send_file(r["orig_name"], data)
    except Exception as e:
        if getattr(e, "status", None) == 413:
            return await _fallback(r, lim)
        raise ToolErr("discord_not_ready") from None
    return ToolResult(ok=True, content=f"posted {L.fid(r['id'])}, {r['size']} bytes")


async def _delete(args, env, lib, f) -> ToolResult:
    tctx, svc = env.tctx, env.svc
    _need(args, "id")
    if tctx.trigger != "human_message" or tctx.human_actor is None or tctx.human_user_id is None:
        raise ToolErr("not_human_request")
    n = L.parse_id(args["id"])
    if tctx.tainted and not re.search(rf"(?<![0-9A-Za-z]){L.fid(n)}(?![0-9A-Za-z])", tctx.human_text, re.I):  # G1T076-01b pattern
        raise ToolErr("tainted_run")
    scope, _, f["scope_kind"] = await lib.room_scope(tctx)
    r = await lib.row(n, scope)
    if r["saved_by_user"] != tctx.human_user_id and not await svc.is_approver(tctx):
        raise ToolErr("not_owner")
    lib.remove(r["scope"], r["cat_slug"], lib.disk_name(r))
    await lib.ctx.db.execute("DELETE FROM library_files WHERE id=?1", n)
    await lib.regen(r["scope"], r["category_id"])
    await svc.audit(tctx, "file_library", "delete", "id", L.fid(n))
    f["id"] = L.fid(n)
    return ToolResult(ok=True, content=f"deleted {L.fid(n)}; Drive copy kept; remove it in Drive if needed")


async def _recent(args, env, lib, f) -> ToolResult:
    tctx, app = env.tctx, lib.app
    scope, ch, f["scope_kind"] = await lib.room_scope(tctx)
    pmap = {c.user.id: pid for pid, c in app.bots.items() if getattr(c, "user", None)}
    tz = ZoneInfo(getattr(lib.ctx.config, "app_timezone", "Asia/Bangkok"))
    out = []
    try:
        async for m in ch.history(limit=min(int(args.get("history") or 20), 50)):
            for i, a in enumerate(getattr(m, "attachments", None) or (), 1):
                if i > 10 or not _cdn(str(getattr(a, "url", "") or "")):
                    continue
                uid = getattr(m.author, "id", None)
                who = "you" if uid == tctx.human_user_id else f"bot:{pmap[uid]}" if uid in pmap else "member"
                ext = str(a.filename or "").rsplit(".", 1)[-1].lower() if "." in str(a.filename or "") else ""
                when = m.created_at.replace(tzinfo=m.created_at.tzinfo or timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M")
                out.append(f"{int(m.id)}.{i} · {who} · {when} · {ext if ext in RECENT_EXT else 'file'} · {L.human_size(int(a.size or 0))}")
    except ToolErr:
        raise
    except Exception:
        raise ToolErr("history_unavailable") from None
    return ToolResult(ok=True, content="\n".join(out) or "no files in recent messages")


# ---- template_fill (spec 3.8, G1T083-02/03/09) -------------------------------------------------------------
def _names(x, cap=200) -> list:
    if not isinstance(x, list) or len(x) > cap or len(set(x)) != len(x) or not all(isinstance(n, str) and _NAME_RE.fullmatch(n) for n in x):
        raise ToolErr("parse_failed")
    return x


def _zip_names(data: bytes) -> list:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.namelist()
    except Exception:
        raise ToolErr("template_invalid") from None


async def _template_fill(args, env, lib, f) -> ToolResult:
    tctx, svc = env.tctx, env.svc
    _need(args, "id", "values")
    values = {}
    for it in args["values"]:
        k = unicodedata.normalize("NFC", it["field"])
        v = clean_text(it["value"])
        if not _NAME_RE.fullmatch(k) or k in values or len(v) > 2000:
            raise ToolErr("invalid_arguments")
        values[k] = v
    filename = args.get("filename", "document")
    if not _FILENAME.fullmatch(filename):
        raise ToolErr("invalid_arguments")
    scope, ch, f["scope_kind"] = await lib.room_scope(tctx)
    r = await lib.row(L.parse_id(args["id"]), scope)  # visibility first
    if r["cat_slug"] != "templates":
        raise ToolErr("not_template")
    ext, f["id"] = r["ext"], args["id"]
    if ext not in MIMES or r["size"] > L.TEMPLATE_MAX:
        raise ToolErr("template_invalid" if ext not in MIMES else "template_too_large")
    cat = title = desc = tags = None
    tpl = False
    if args.get("save_category"):  # refuse before anything is posted
        _human(tctx)
        _need(args, "title")
        title, desc, tags = _meta(args)
        tpl = _is_tpl(args["save_category"])
        if tpl and not any(w in tctx.human_text.casefold() for w in TPL_WORDS):  # S-T1
            raise ToolErr("templates_need_request")
        if tpl and not await svc.is_approver(tctx):  # G1T083-03
            raise ToolErr("not_approver")
        cat = await lib.category(scope, args["save_category"], bool(args.get("create_category")), tctx.human_user_id, lazy_templates=tpl)
    lim = int(getattr(getattr(ch, "guild", None), "filesize_limit", LIMIT_DEFAULT) or LIMIT_DEFAULT)
    async with lib.reserve(OUT_CAP if cat is not None else r["size"]):
        with svc.rundir(work=True) as rd:
            await lib.stage(tctx, args["id"], rd, L.TEMPLATE_MAX)
            out = await svc.parse(rd, HERE, "tpl_fill", "", {"root": rd.dl, "rel": "body", "fmt": ext, "values": values,
                                                             "allow_missing": bool(args.get("allow_missing")), "work": rd.work},
                                  read=(rd.dl,), timeout=40, cpu_s=30, fsize_mb=60, nofile=64)
            missing = _names(out.get("missing"))
            filled, unused = out.get("filled"), out.get("unused")
            if not all(type(x) is int and 0 <= x <= 200 for x in (filled, unused)):
                raise ToolErr("parse_failed")
            if missing and not args.get("allow_missing"):
                return ToolResult(ok=False, error="template_missing", content=f"missing {len(missing)} fields; call template_fields")
            data = read_under(rd.work, (f"out.{ext}",), OUT_CAP + 1, binary=True)
            tpl_bytes = read_under(rd.dl, ("body",), L.TEMPLATE_MAX + 1, binary=True)
            if (data is None or tpl_bytes is None or len(data) > OUT_CAP or not data.startswith(b"PK\x03\x04")
                    or _zip_names(data) != _zip_names(tpl_bytes)):
                raise ToolErr("template_invalid")
            fields = None
            if tpl:  # S-T3 on the output (before anything is posted): a fully filled document has no placeholders left
                fields = await _fields_of(svc, rd, ext, rd.work, f"out.{ext}")
            name, posted = f"{filename}.{ext}", False
            f["bytes"] = len(data)
            if len(data) <= lim:
                await tctx.sink.send_file(name, data)
                posted = True
            elif cat is None:
                raise ToolErr("too_large_for_discord")
            note = f"posted {name}, {len(data)} bytes; filled {filled}; unused {unused}" if posted else \
                f"too large for Discord ({len(data) >> 20} MB > {lim >> 20} MB); filled {filled}; unused {unused}"
            if cat is not None:
                n, dup = await lib.add(svc, tctx, rd.work, f"out.{ext}", scope, cat, title=title, description=desc, tags=tags,
                                       orig_name=name, mime=MIMES[ext], source="template_fill", fields=fields)
                note += f"; {'already saved as' if dup else 'saved'} {L.fid(n)}"
    return ToolResult(ok=True, content=note)
