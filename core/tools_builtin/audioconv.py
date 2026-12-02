"""Audio normalise step (TASK-065 spec 3, G065-06): sniff by magic, always convert to 16 kHz mono s16 WAV in a no-network child.

The pinned ffmpeg runs with protocol, format and codec whitelists and a hard `-t` cap; the output is re-parsed with the stdlib `wave`.
Fixed error tokens only. This is the only module of this round that may name the decoder (acceptance_b2 ALLOWED_FFMPEG).
"""
import asyncio
import io
import math
import os
import time
import wave

from core.functions.logs.masking import mask_secrets
from core.interfaces import Usage
from core.provider.registry import parse_model
from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr
from core.voice import stt

MAX_IN = 25 << 20
MAX_SECONDS, CHUNK_S, RATE, BPS = 900, 300, 16000, 32000
DEMUX = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/flac": "flac", "audio/mp4": "mov",
         "audio/aac": "aac", "audio/webm": "matroska"}
DEC = {"audio/ogg": "opus,vorbis,flac", "audio/mpeg": "mp3float,mp3",
       "audio/wav": "pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_u8,pcm_mulaw,pcm_alaw", "audio/flac": "flac",
       "audio/mp4": "aac,alac,mp3float", "audio/aac": "aac", "audio/webm": "opus,vorbis"}
_BRANDS = {b"M4A ", b"M4B ", b"mp42", b"mp41", b"isom", b"iso2", b"3gp4", b"3gp5", b"dash"}


def sniff(b: bytes) -> str | None:
    """Mime by magic only; the declared content type is ignored. ADTS is tested before MPEG audio (same sync bits)."""
    if b[:4] == b"OggS":
        return "audio/ogg"
    if b[:4] == b"RIFF" and b[8:12] == b"WAVE":
        return "audio/wav"
    if b[:4] == b"fLaC":
        return "audio/flac"
    if b[:4] == b"\x1aE\xdf\xa3":
        return "audio/webm"
    if b[4:8] == b"ftyp" and b[8:12] in _BRANDS:
        return "audio/mp4"
    if b[:3] == b"ID3":
        return "audio/mpeg"
    if b[:1] == b"\xff" and len(b) > 1:
        if b[1] & 0xF6 == 0xF0:
            return "audio/aac"
        if b[1] & 0xE0 == 0xE0 and b[1] & 0x06:
            return "audio/mpeg"
    return None


def argv(exe, mime, src, out):
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
            "-f", DEMUX[mime], "-format_whitelist", DEMUX[mime], "-codec_whitelist", DEC[mime],
            "-i", src, "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_SECONDS), "-map_metadata", "-1",
            "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", "-bitexact", "-f", "wav", out]


def _env(rd) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def read_pcm(data: bytes) -> bytes:
    try:
        with wave.open(io.BytesIO(data)) as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
                raise ToolErr("audio_convert_failed")
            return w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        raise ToolErr("audio_convert_failed") from None


async def convert(body: bytes, mime: str, log=None) -> bytes:
    """-> raw PCM (16 kHz mono s16le, at most MAX_SECONDS). Raises ToolErr(sandbox_unavailable|not_installed:ffmpeg|
    audio_convert_failed|audio_empty)."""
    t0 = time.monotonic()
    be = service.get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    err = ""
    try:
        ff = pins.require("ffmpeg")
        with trun.rundir() as rd:
            src, out = os.path.join(rd.dl, "in"), os.path.join(rd.dl, "out.wav")
            fd = os.open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            st = await trun.child(be, rd, "tool.audio.ff", ff, argv(ff, mime, src, out)[1:], _env(rd), read=(ff, rd.dl),
                                  timeout=40, cpu_s=35, rss_mb=768, cwd=rd.tmp, fsize_mb=30, nofile=64, rules="")
            if st.timed_out or st.memory or st.rc != 0:
                raise ToolErr("audio_convert_failed")
            data = trun.read_dl(rd, "out.wav", MAX_SECONDS * BPS + 4096)
        if data is None:
            raise ToolErr("audio_convert_failed")
        pcm = read_pcm(data)
        if len(pcm) < RATE:  # under 0.5 s of audio
            raise ToolErr("audio_empty")
        return pcm
    except ToolErr as e:
        err = e.token
        raise
    finally:
        if log is not None:  # never filenames or transcript text
            log.write_log("tools", "tools.audio_conv", "WARNING" if err else "INFO", src_mime=mime, in_bytes=len(body),
                          ms=int((time.monotonic() - t0) * 1000), error=err)


def stt_precheck(app):
    """-> (provider, model id, adapter). Raises ToolErr(audio_unavailable|paid_tier_not_confirmed) before any fetch."""
    try:
        prov, mid = parse_model(app.config.stt_model)
    except Exception:
        prov, mid = "", ""
    ad = app.providers.get("google") if prov == "google" else None
    if ad is None or not hasattr(ad, "transcribe_audio"):
        raise ToolErr("audio_unavailable")
    if not app.config.gemini_paid_tier_confirmed:  # 12.12.23: the free tier trains on inputs
        raise ToolErr("paid_tier_not_confirmed")
    return prov, mid, ad


async def _one(ad, model, chunk, prompt, timeout):
    try:
        text, _ = await ad.transcribe_audio(model=model, audio=stt.to_wav(chunk), mime="audio/wav", prompt=prompt, timeout_s=timeout)
        return text.strip(), ""
    except Exception as e:  # one chunk failing must not lose the others; never keep the message text
        return None, str(getattr(e, "code", "") or "unavailable")


async def transcribe(app, tctx, pcm: bytes, hint: str, timeout: float) -> tuple[str, list[str]]:
    """Chunked parallel transcription with per-chunk billing -> (text, error codes of the failed chunks). Never raises on a failed chunk."""
    prov, mid, ad = stt_precheck(app)
    step = CHUNK_S * BPS
    chunks = [pcm[i:i + step] for i in range(0, len(pcm), step)]
    prompt = stt.PROMPT + "\nContext from the colleague (names, topic; may be empty): " + mask_secrets(hint[:300])
    res = await asyncio.gather(*(_one(ad, mid, c, prompt, timeout) for c in chunks))
    parts, codes = [], []
    for i, (c, (text, code)) in enumerate(zip(chunks, res)):
        if text is None:  # no response: nothing recorded (as in vision)
            codes.append(code)
            parts.append(f"[minutes {i * CHUNK_S // 60}–{math.ceil((i * CHUNK_S + len(c) / BPS) / 60)}: transcription failed]")
            continue
        await app.budget.record(tctx.agent.id, prov, mid, Usage(), "stt", units=stt.seconds_of(c), ref=tctx.run_id)
        parts.append(text)
    return ("\n".join(parts) if any(p for p in parts if not p.startswith("[minutes ")) else "[no speech]"), codes
