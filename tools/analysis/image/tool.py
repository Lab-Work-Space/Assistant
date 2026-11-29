"""analysis_image (spec 3.5.4): precheck before any download, fetch, sniff and describe via core.tools_builtin.vision."""
from core.interfaces import ToolResult
from core.tools_builtin import vision
from core.tools_builtin.service import ToolErr

CAP = 10 << 20

SPEC = {
    "name": "analysis_image",
    "description": (
        "Describe an image and transcribe its text. Source: exactly one of url (a link sent in this chat) or attachment (a1.. from the attachment list). Optional question. Returns untrusted text; costs model budget."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "question": {"type": "string", "maxLength": 500},
    }},
    "class": "read",
    "timeout_s": 75,
    "setting": "tools.image.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    src = svc.pick_source(args, path_required=False)
    if src[0] == "workspace":
        raise ToolErr("invalid_source")
    pre = await vision.precheck(env.app, tctx)  # budget/provider refusals must happen before any download
    if isinstance(pre, ToolResult):
        return pre
    with svc.rundir() as rd:
        await svc.fetch(tctx, rd, src, max_bytes=CAP, accept="image/png,image/jpeg,image/webp,image/heic")
        body = svc.read_body(rd, CAP)
    return await vision.describe(env.app, tctx, body, args.get("question", ""))
