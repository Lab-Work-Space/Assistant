"""analysis_image (spec 3.5.4): precheck before any download, fetch, sniff and describe via core.tools_builtin.vision."""
import time
from core.interfaces import ToolResult
from core.tools_builtin import net, vision
from core.tools_builtin.service import ToolErr

CAP = 20 << 20
ACCEPT = "image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff,image/heic,image/heif,image/avif"

SPEC = {
    "name": "analysis_image",
    "description": (
        "Describe an image and transcribe its text. Source: one of url (link sent in this chat), attachment (a1..) or preview (p1..p3, a link-preview image). GIF/BMP/TIFF and large photos work; HEIC via Gemini only; no AVIF. Optional question. Returns untrusted text; costs model budget."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "preview": {"type": "string", "pattern": "^p[1-3]$"},
    "question": {"type": "string", "maxLength": 500},
    }},
    "class": "read",
    "timeout_s": 100,
    "setting": "tools.image.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx, t0 = env.svc, env.tctx, time.monotonic()
    pv, src = args.get("preview"), None
    if pv is not None and ("url" in args or "attachment" in args):
        raise ToolErr("invalid_source")
    if pv is None:
        src = svc.pick_source(args, path_required=False)
        if src[0] == "workspace":
            raise ToolErr("invalid_source")
    pre = await vision.precheck(env.app, tctx)  # budget/provider refusals must happen before any download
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
