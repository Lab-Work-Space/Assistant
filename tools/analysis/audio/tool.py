"""analysis_audio (TASK-065, spec 3): precheck before any download, convert, chunked parallel transcription, per-chunk billing."""
import time

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult
from core.tools_builtin import audioconv
from core.tools_builtin.service import ToolErr

CAP_NOTE = "[stopped at the 15-minute cap; the file may be longer]"

SPEC = {
    "name": "analysis_audio",
    "description": ("Transcribe an audio attachment (a1..): voice messages, mp3, m4a, wav, ogg, flac, webm, aac. Thai and English. "
                    "Up to 15 minutes; longer files stop at 15 minutes. Optional hint (names, topic). "
                    "Returns untrusted transcript text; is paid."),
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {
        "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
        "library": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
        "hint": {"type": "string", "maxLength": 300}}},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.audio.enabled",
}


async def _run(args, env, t0, f):
    svc, tctx, app = env.svc, env.tctx, env.app
    if "attachment" not in args and "library" not in args:
        raise ToolErr("invalid_source")
    src = svc.pick_source(args, path_required=False)
    if src[0] not in ("attachment", "library"):
        raise ToolErr("invalid_source")
    audioconv.stt_precheck(app)
    with svc.rundir() as rd:
        await svc.fetch(tctx, rd, src, max_bytes=audioconv.MAX_IN)
        body = svc.read_body(rd, audioconv.MAX_IN)
    f["in_bytes"] = len(body)
    mime = audioconv.sniff(body)
    f["src_mime"] = mime or ""
    if mime is None:
        raise ToolErr("audio_type")
    pcm = await audioconv.convert(body, mime, getattr(app, "log", None))
    n = -(-len(pcm) // (audioconv.CHUNK_S * audioconv.BPS))
    f["seconds"], f["chunks"] = round(len(pcm) / audioconv.BPS, 1), n
    timeout = max(10.0, min(75.0, t0 + SPEC["timeout_s"] - 5 - time.monotonic()))
    text, codes = await audioconv.transcribe(app, tctx, pcm, args.get("hint", ""), timeout)
    f["failed_chunks"] = len(codes)
    if len(codes) == n:
        raise ToolErr("audio_failed:rate_limited" if set(codes) == {"rate_limited"} else "audio_failed")
    if len(pcm) / audioconv.BPS >= audioconv.MAX_SECONDS - 0.1:
        text += "\n" + CAP_NOTE
    tctx.tainted = True
    return ToolResult(ok=True, content=wrap_untrusted(text[:30000], "audio_transcript"), data={"tainted": True})


async def run(args: dict, env) -> ToolResult:
    t0, f, err = time.monotonic(), {}, ""
    try:
        return await _run(args, env, t0, f)
    except ToolErr as e:
        err = e.token
        raise
    finally:  # never transcript text, hint or filenames
        env.app.log.write_log("tools", "tools.audio", "ERROR" if err else "INFO", ms=int((time.monotonic() - t0) * 1000), error=err, **f)
