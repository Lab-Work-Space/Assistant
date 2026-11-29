"""Capture attachment refs of a Discord message (TASK-061 spec 3.3). Nothing is downloaded here."""
from __future__ import annotations

from urllib.parse import urlsplit

from core.interfaces import AttachmentRef

DISCORD_CDN = ("cdn.discordapp.com", "media.discordapp.net")
MAX_REFS = 20


def _cdn(url: str) -> bool:
    try:
        u = urlsplit(url)
        return u.scheme == "https" and u.hostname in DISCORD_CDN
    except ValueError:
        return False


def refs(m) -> tuple[AttachmentRef, ...]:
    """Current message first, then the replied-to message (only when resolved is a Message)."""
    srcs = [m]
    res = getattr(getattr(m, "reference", None), "resolved", None)
    if res is not None and hasattr(res, "attachments"):  # DeletedReferencedMessage has none
        srcs.append(res)
    out: list[AttachmentRef] = []
    for src in srcs:
        for a in getattr(src, "attachments", None) or ():
            if len(out) >= MAX_REFS:
                return tuple(out)
            url = str(getattr(a, "url", "") or "")
            if not _cdn(url):
                continue
            out.append(AttachmentRef(f"a{len(out) + 1}", str(a.filename or "")[:120],
                                     str(getattr(a, "content_type", None) or "")[:100], int(a.size or 0), url))
    return tuple(out)
