"""analysis_image (spec 3.5.4): precheck before any download, fetch, sniff and describe via core.tools_builtin.vision."""
import asyncio
import time
import types
from core.interfaces import AttachmentRef, ToolResult
from core.discord.attachments import _cdn
from core.tools_builtin import net, vision
from core.tools_builtin.service import ToolErr

CAP = 20 << 20
ACCEPT = "image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff,image/heic,image/heif,image/avif"

SPEC = {
    "name": "analysis_image",
    "description": (
        "Describe images, transcribe text. Source: url, attachment (a1..), attachments ([a1,a2,..]: all images in ONE call; replied-to images are a-ids too), history (last N chat messages: re-read older images; skip pages on) or preview. Optional question. Untrusted text; paid."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "library": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
    "attachments": {"type": "array", "minItems": 1, "uniqueItems": True,
                    "items": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"}},
    "history": {"type": "integer", "minimum": 1, "maximum": 100},
    "skip": {"type": "integer", "minimum": 0, "maximum": 1000},
    "preview": {"type": "string", "pattern": "^p[1-3]$"},
    "question": {"type": "string", "maxLength": 500},
    }},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.image.enabled",
}


MANY_PAR = 6  # parallel describe calls for attachments/history
MAX_PER_CALL = 30  # images read per call (time budget, ~10 s each); history pages on with `skip`
TEXT_BUDGET = 60_000  # chars of image text per call, split across the images
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif")


async def run(args: dict, env) -> ToolResult:
    if "attachments" in args or "history" in args:
        return await run_many(args, env)
    if "skip" in args:
        raise ToolErr("invalid_source")
    svc, tctx, t0 = env.svc, env.tctx, time.monotonic()
    pv, src = args.get("preview"), None
    if pv is not None and ("url" in args or "attachment" in args or "library" in args):
        raise ToolErr("invalid_source")
    if pv is None:
        src = svc.pick_source(args, path_required=False)
        if src[0] == "workspace":
            raise ToolErr("invalid_source")
    pre = await vision.precheck(env.app, tctx)  # provider refusals must happen before any download
    if isinstance(pre, ToolResult):
        return pre
    ref = None
    if pv is not None:
        ref = next((p for p in tctx.previews if p.id == pv), None)
        if ref is None:
            raise ToolErr("preview_not_found")
    with svc.rundir() as rd:
        if ref is not None:  # Discord's proxy hosts only, no redirects; the URL never joins tctx.urls
            r = await net.fetch(ref.url, rd.root, max_bytes=CAP, max_redirects=0, accept=ACCEPT, allow_hosts=net.PREVIEW_HOSTS)
            if not r.get("ok"):
                raise ToolErr(str(r.get("error") or "fetch_failed"))
        else:
            await svc.fetch(tctx, rd, src, max_bytes=CAP, accept=ACCEPT)
        body = svc.read_body(rd, CAP)
    return await vision.describe(env.app, tctx, body, args.get("question", ""), deadline=t0 + SPEC["timeout_s"] - 5)


def _label(v, n: int) -> str:
    t = " ".join(str(v or "").split())
    return "".join(c for c in t if c.isprintable() and c not in "[]`")[:n]


async def history_refs(env, limit: int) -> list[tuple[str, AttachmentRef]]:
    """Images in the last `limit` messages of the run's own channel, newest first. URLs come from Discord, never the model."""
    tctx, ctx = env.tctx, env.app
    bot = getattr(ctx, "bot", None)
    if bot is None or not tctx.channel_id:
        raise ToolErr("history_unavailable")
    try:
        ch = bot.get_channel(tctx.channel_id) or await bot.fetch_channel(tctx.channel_id)
    except Exception:
        raise ToolErr("history_unavailable") from None
    guild = getattr(getattr(ch, "guild", None), "id", None)
    if guild is None or guild != tctx.guild_id or guild != ctx.config.discord_guild_id:  # this guild's channels only, never DMs
        raise ToolErr("history_unavailable")
    out: list[tuple[str, AttachmentRef]] = []
    try:
        async for m in ch.history(limit=limit):
            for a in getattr(m, "attachments", None) or ():
                url, fn, ct = str(getattr(a, "url", "") or ""), str(a.filename or ""), str(getattr(a, "content_type", None) or "")
                if not (ct.startswith("image/") or fn.lower().endswith(IMG_EXT)) or not _cdn(url):
                    continue
                when = m.created_at.strftime("%Y-%m-%d %H:%M") if getattr(m, "created_at", None) else ""
                hid = f"h{len(out) + 1}"
                out.append((f"{hid} · {_label(getattr(m.author, 'display_name', ''), 40)} · {when} · {_label(fn, 60)}",
                            AttachmentRef(hid, fn[:120], ct[:100], int(a.size or 0), url)))
    except ToolErr:
        raise
    except Exception:
        raise ToolErr("history_unavailable") from None
    return out


async def run_many(args: dict, env) -> ToolResult:
    """Many images in one tool round: listed attachments (message + replied-to) or images from recent chat history."""
    tctx, t0 = env.tctx, time.monotonic()
    ids, hist = args.get("attachments"), args.get("history")
    if any(k in args for k in ("url", "attachment", "library", "preview", "workspace")) or (ids is None) == (hist is None) \
            or (ids is not None and (not isinstance(ids, list) or not ids or len(set(ids)) != len(ids))) \
            or ("skip" in args and hist is None):
        raise ToolErr("invalid_source")
    pre = await vision.precheck(env.app, tctx)  # provider refusals before any Discord read or download
    if isinstance(pre, ToolResult):
        return pre
    if hist is not None:
        found = await history_refs(env, hist)
        skip = args.get("skip", 0)
        items = found[skip:skip + MAX_PER_CALL]
        if not items:
            return ToolResult(ok=True, content=f"No images in the last {hist} messages" + (f" after skip={skip}." if skip else "."))
        refs = types.SimpleNamespace(attachments=tuple(r for _, r in items), previews=())
        more = len(found) - skip - len(items)
    else:
        items = [(a, None) for a in ids]
        refs, more = tctx, 0
        if len(items) > MAX_PER_CALL:
            items, more = items[:MAX_PER_CALL], len(items) - MAX_PER_CALL
    cap = max(1500, TEXT_BUDGET // len(items))
    sem = asyncio.Semaphore(MANY_PAR)

    async def one(label: str, ref) -> ToolResult:
        aid = ref.id if ref is not None else label
        async with sem:
            try:
                body = await vision.fetch_ref(refs, aid, None)
            except ToolErr as e:
                return ToolResult(ok=False, error=e.token)
            return await vision.describe(env.app, tctx, body, args.get("question", ""), deadline=t0 + SPEC["timeout_s"] - 5,
                                         max_chars=cap)  # cut inside the untrusted wrapper, never after it

    res = await asyncio.gather(*(one(lb, r) for lb, r in items))
    parts = [f"[{lb}] " + (r.content if r.ok else f"error: {r.error}") for (lb, _), r in zip(items, res)]
    if more > 0:
        nxt = (args.get("skip", 0) + len(items)) if hist is not None else None
        parts.append(f"({more} more images not read" + (f"; call again with history={hist}, skip={nxt})" if nxt is not None
                                                         else "; call again with the remaining ids)"))
    if not any(r.ok for r in res):
        return ToolResult(ok=False, error=res[0].error, content="\n".join(parts))
    tctx.tainted = True
    return ToolResult(ok=True, content="\n\n".join(parts), data={"tainted": True})
