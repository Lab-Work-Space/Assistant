"""Voice talk transcript (TASK-070b): one append-only line per addressed utterance and per persona reply, kept forever."""
import os
from datetime import datetime, timezone
from pathlib import Path

from core.functions.logs.masking import mask_secrets
from core.voice.session import sanitize_name

MAX_TEXT = 2000


def append(ctx, channel_id: int, speaker: str, to: str, text: str) -> None:
    """Never raises; a failure logs the error class only (never the text)."""
    try:
        now = datetime.now(timezone.utc)
        d = Path(ctx.config.database_path).parent / "voice-transcripts"
        d.mkdir(mode=0o700, exist_ok=True)
        body = " ".join(mask_secrets(str(text)).splitlines()).replace("\r", " ")[:MAX_TEXT]
        line = f"{now:%Y-%m-%dT%H:%M:%SZ} | ch {channel_id} | {sanitize_name(speaker)} \u2192 {sanitize_name(to)}: {body}\n"
        fd = os.open(d / f"{now:%Y-%m-%d}.txt", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as e:
        ctx.log.write_log("voice", "voice.transcript_failed", "WARNING", error=type(e).__name__)
