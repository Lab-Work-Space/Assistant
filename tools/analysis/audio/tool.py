"""analysis_audio (TASK-065, spec 3): precheck before any download, convert, chunked parallel transcription, per-chunk billing."""
import asyncio
import math
import time

from core.agents.untrusted import wrap_untrusted
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult, Usage
from core.provider.registry import parse_model
from core.tools_builtin import audioconv
from core.tools_builtin.service import ToolErr
from core.voice import stt

CAP_NOTE = "[stopped at the 15-minute cap; the file may be longer]"

SPEC = {
    "name": "analysis_audio",
    "description": ("Transcribe an audio attachment (a1..): voice messages, mp3, m4a, wav, ogg, flac, webm, aac. Thai and English. "
                    "Up to 15 minutes; longer files stop at 15 minutes. Optional hint (names, topic). "
                    "Returns untrusted transcript text; costs model budget."),
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {
        "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
        "hint": {"type": "string", "maxLength": 300}}},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.audio.enabled",
}


async def _one(ad, model, chunk, prompt, timeout):
    try:
        text, _ = await ad.transcribe_audio(model=model, audio=stt.to_wav(chunk), mime="audio/wav", prompt=prompt, timeout_s=timeout)
        return text.strip(), ""
    except Exception as e:  # one chunk failing must not lose the others; never keep the message text
        return None, str(getattr(e, "code", "") or "unavailable")


async def _run(args, env, t0, f):
    svc, tctx, app = env.svc, env.tctx, env.app
    if "attachment" not in args:
        raise ToolErr("invalid_source")
    src = svc.pick_source(args, path_required=False)
    if src[0] != "attachment":
        raise ToolErr("invalid_source")
    if await app.budget.level(tctx.agent.id) not in ("ok", "warn"):
        raise ToolErr("budget_exhausted")
    try:
        prov, mid = parse_model(app.config.stt_model)
    except Exception:
        prov, mid = "", ""
    ad = app.providers.get("google") if prov == "google" else None
    if ad is None or not hasattr(ad, "transcribe_audio"):
        raise ToolErr("audio_unavailable")
    if not app.config.gemini_paid_tier_confirmed:  # 12.12.23: the free tier trains on inputs
        raise ToolErr("paid_tier_not_confirmed")
    with svc.rundir() as rd:
        await svc.fetch(tctx, rd, src, max_bytes=audioconv.MAX_IN)
        body = svc.read_body(rd, audioconv.MAX_IN)
    f["in_bytes"] = len(body)
    mime = audioconv.sniff(body)
    f["src_mime"] = mime or ""
    if mime is None:
        raise ToolErr("audio_type")
    pcm = await audioconv.convert(body, mime, getattr(app, "log", None))
    step = audioconv.CHUNK_S * audioconv.BPS
    chunks = [pcm[i:i + step] for i in range(0, len(pcm), step)]
    f["seconds"], f["chunks"] = round(len(pcm) / audioconv.BPS, 1), len(chunks)
    prompt = stt.PROMPT + "\nContext from the colleague (names, topic; may be empty): " + mask_secrets(args.get("hint", "")[:300])
    timeout = max(10.0, min(75.0, t0 + SPEC["timeout_s"] - 5 - time.monotonic()))
    res = await asyncio.gather(*(_one(ad, mid, c, prompt, timeout) for c in chunks))
    parts, codes = [], []
    for i, (c, (text, code)) in enumerate(zip(chunks, res)):
        if text is None:  # no response: nothing recorded (as in vision)
            codes.append(code)
            a = i * audioconv.CHUNK_S // 60
            parts.append(f"[minutes {a}–{math.ceil((i * audioconv.CHUNK_S + len(c) / audioconv.BPS) / 60)}: transcription failed]")
            continue
        await app.budget.record(tctx.agent.id, prov, mid, Usage(), "stt", units=stt.seconds_of(c), ref=tctx.run_id)
        parts.append(text)
    f["failed_chunks"] = len(codes)
    if len(codes) == len(chunks):
        raise ToolErr("audio_failed:rate_limited" if set(codes) == {"rate_limited"} else "audio_failed")
    text = "\n".join(parts) if any(p for p in parts if not p.startswith("[minutes ")) else "[no speech]"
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
