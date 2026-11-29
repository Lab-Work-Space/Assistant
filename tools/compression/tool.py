"""compression (TASK-062, spec r2 5, G062-04): list / extract one member / create from attachments only. Parsing runs in child.py."""
import asyncio
import os

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr

DIR = os.path.dirname(os.path.abspath(__file__))
MAX_IN, MAX_ONE, MAX_ALL, MAX_OUT = 64 << 20, 25 << 20, 64 << 20, 8 << 20

SPEC = {
    "name": 'compression',
    "description": 'List, extract one member of, or create a zip or tar.gz archive. Source rule: one chat link, attachment or workspace file (create: attachments only). Result is untrusted data.',
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['action'], 'properties': {'action': {'type': 'string', 'enum': ['list', 'extract', 'create']}, 'url': {'type': 'string', 'minLength': 8, 'maxLength': 2048}, 'attachment': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}, 'workspace': {'type': 'string', 'pattern': '^CT-[A-Z]{2,4}-[0-9]{4,}$'}, 'path': {'type': 'string', 'minLength': 1, 'maxLength': 512}, 'member': {'type': 'string', 'minLength': 1, 'maxLength': 1024}, 'attachments': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'uniqueItems': True, 'items': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}}, 'format': {'type': 'string', 'enum': ['zip', 'tar.gz']}, 'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10000000}, 'max_chars': {'type': 'integer', 'minimum': 1000, 'maximum': 40000}}},
    "class": 'read',
    "timeout_s": 90,
    "setting": 'tools.compression.enabled',
}


def _log(env, **f):
    try:
        env.app.log.write_log("tools", "tools.compress", "ERROR" if f.get("error") else "INFO", **f)
    except Exception:  # logging never breaks a call
        pass


def _read_work(rd, name: str) -> bytes:
    from core.code.checks import read_under  # late: heavy import chain
    b = read_under(rd.work, (name,), MAX_OUT + 1, binary=True)
    if b is None:
        raise ToolErr("parse_failed")
    if len(b) > MAX_OUT:
        raise ToolErr("too_large")
    return b


def _page(text: str, off: int, cap: int) -> str:
    out = text[off:off + cap]
    return out + (f"\n[truncated: chars {off}-{off + cap}; call again with offset={off + cap}]" if len(text) > off + cap else "")


async def _fetch_attachments(tctx, rd, ids) -> list[str]:
    refs, total = [], 0
    for i in ids:
        ref = next((a for a in tctx.attachments if a.id == i), None)
        if ref is None:
            raise ToolErr("attachment_not_found")
        total += ref.size
        if ref.size > MAX_ONE or total > MAX_ALL:
            raise ToolErr("too_large")
        refs.append(ref)
    sem = asyncio.Semaphore(4)

    async def one(ref):
        async with sem:
            r = await net.fetch(ref.url, rd.root, max_bytes=MAX_ONE, max_redirects=0, accept="*/*", allow_hosts=net.DISCORD_CDN, out_name=ref.id)
        if not r.get("ok"):
            raise ToolErr(str(r.get("error") or "fetch_failed"))

    await asyncio.gather(*(one(r) for r in refs))
    return [r.filename for r in refs]


async def _create(args, env, rd) -> ToolResult:
    ids = args.get("attachments")
    if not ids or any(args.get(k) is not None for k in ("url", "attachment", "workspace", "path", "member")):
        raise ToolErr("invalid_source")  # G062-04: attachments only
    names = await _fetch_attachments(env.tctx, rd, ids)
    out = await env.svc.parse(rd, DIR, "create", "", {"root": rd.dl, "rels": list(ids), "format": args.get("format", "zip"),
                                                       "names": names, "work": rd.work}, read=(rd.dl,), timeout=60, cpu_s=40, fsize_mb=72, nofile=64)
    name = str(out.get("file") or "")
    if name not in ("archive.zip", "archive.tar.gz"):
        raise ToolErr("parse_failed")
    data = _read_work(rd, name)
    await env.tctx.sink.send_file(name, data)
    _log(env, action="create", members=out.get("members"), real_bytes=len(data), flags_n=0, error=None)
    return ToolResult(ok=True, content=wrap_untrusted(f"posted {name}, {len(data)} bytes, {out.get('members')} files", "file_text"),
                      data={"file": name, "size": len(data)})


async def _read(args, env, rd, action) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    if action == "extract" and not args.get("member"):
        raise ToolErr("invalid_arguments")
    if args.get("attachments") is not None:
        raise ToolErr("invalid_source")
    kind, v = svc.pick_source(args)
    if kind == "workspace":
        root, rel = await svc.workspace_tree(tctx, v[0]), svc.rel_path(v[1])
    else:
        await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_IN)
        root, rel = rd.dl, "body"
    x = {"root": root, "rel": rel, "work": rd.work}
    if action == "extract":
        x["member"] = args["member"]
    out = await svc.parse(rd, DIR, action, "", x, read=(root,), timeout=60, cpu_s=40, fsize_mb=72, nofile=64)
    if "file" in out:  # binary member: posted, never shown
        if out["file"] != "member.bin":
            raise ToolErr("parse_failed")
        if kind == "workspace":  # G2T062-06: binary output is never masked; a committed .p12/.keystore must not reach the channel
            raise ToolErr("binary_member")
        data = _read_work(rd, "member.bin")
        name = str(out.get("name") or "member.bin")[:100]
        await tctx.sink.send_file(name, data)
        _log(env, action=action, members=None, real_bytes=len(data), flags_n=0, error=None)
        return ToolResult(ok=True, content=wrap_untrusted(f"posted file {name}, {len(data)} bytes", "file_text"), data={"size": len(data)})
    text = str(out.get("text", ""))
    _log(env, action=action, members=out.get("members"), real_bytes=out.get("total_real", len(text)), flags_n=len(out.get("flags") or []), error=None)
    return ToolResult(ok=True, content=wrap_untrusted(_page(text, args.get("offset", 0), args.get("max_chars", 12000)), "file_text"))


async def run(args: dict, env) -> ToolResult:
    action = args["action"]
    try:
        with env.svc.rundir(work=True) as rd:
            return await (_create(args, env, rd) if action == "create" else _read(args, env, rd, action))
    except ToolErr as e:
        _log(env, action=action, members=None, real_bytes=0, flags_n=0, error=e.token)
        raise
