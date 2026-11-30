"""Capture attachment refs of a Discord message (TASK-061 spec 3.3). Nothing is downloaded here."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from urllib.parse import urlsplit

from core.interfaces import AttachmentRef

DISCORD_CDN = ("cdn.discordapp.com", "media.discordapp.net")
MAX_REFS = 20
MAX_PREVIEWS, PREVIEW_WAIT_S = 3, 1.5
_LINK = re.compile(r"https?://", re.I)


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


def _line(v, n: int) -> str:
    t = " ".join(str(v or "").split())
    return "".join(c for c in t if unicodedata.category(c) not in ("Cc", "Cf"))[:n]


def _preview_rows(srcs) -> list[str]:
    out: list[str] = []
    for src in srcs:
        for e in getattr(src, "embeds", None) or ():
            if len(out) >= MAX_PREVIEWS:
                return out
            site = _line(getattr(getattr(e, "provider", None), "name", ""), 80)
            title, desc = _line(getattr(e, "title", ""), 200), _line(getattr(e, "description", ""), 500)
            if title or desc:
                out.append(" | ".join(x for x in (site, title, desc) if x))
    return out


async def previews(m, sleep=asyncio.sleep) -> tuple[str, ...]:
    """Link previews Discord built for links in the message (and the replied-to one): site, title, description. The text comes
    from the linked site, so it is untrusted. Discord adds a preview by editing the message a moment later, so a message with
    a link and no preview yet is fetched once more after PREVIEW_WAIT_S."""
    cur = m
    if not getattr(m, "embeds", None) and _LINK.search(str(getattr(m, "content", "") or "")):
        await sleep(PREVIEW_WAIT_S)
        try:
            cur = await m.channel.fetch_message(m.id)
        except Exception:  # missing permission, deleted, network: no preview, never a failed reply
            cur = m
    srcs = [cur]
    res = getattr(getattr(m, "reference", None), "resolved", None)
    if res is not None and hasattr(res, "embeds"):
        srcs.append(res)
    return tuple(_preview_rows(srcs))
