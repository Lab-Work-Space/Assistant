"""Capture attachment refs of a Discord message (TASK-061 spec 3.3). Nothing is downloaded here."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from urllib.parse import urlsplit

from core.interfaces import AttachmentRef

DISCORD_CDN = ("cdn.discordapp.com", "media.discordapp.net")
PREVIEW_HOSTS = ("media.discordapp.net", "images-ext-1.discordapp.net", "images-ext-2.discordapp.net")  # assumed until probe P-IM4
PREVIEW_IMAGES = False  # owner has not accepted PREVIEW_HOSTS yet (G2T063-04): no p1.. refs until P-IM4 confirms the hosts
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


def carded(m, personas) -> bool:
    """G2T100-14: m replies to a bot's embed or file, which `refs` and `previews` read into the run. Any bot: a persona
    that is not logged in is missing in `personas` (G2T100-19)."""
    res = getattr(getattr(m, "reference", None), "resolved", None)
    author = getattr(res, "author", None)
    return ((getattr(author, "bot", False) or getattr(author, "id", None) in personas)
            and bool(getattr(res, "embeds", None) or getattr(res, "attachments", None)))


def _line(v, n: int) -> str:
    t = " ".join(str(v or "").split())
    return "".join(c for c in t if unicodedata.category(c) not in ("Cc", "Cf"))[:n]


def _proxy(e) -> str:
    """Discord's own proxy copy of the embed image. The origin `url` is never used (SSRF, IP leak)."""
    for k in ("image", "thumbnail"):
        u = str(getattr(getattr(e, k, None), "proxy_url", "") or "")
        try:
            p = urlsplit(u)
            if p.scheme == "https" and p.hostname in PREVIEW_HOSTS and p.username is None and p.port is None:
                return u
        except ValueError:
            pass
    return ""


def _preview_rows(srcs, images: list | None = None) -> list[str]:
    out: list[str] = []
    for src in srcs:
        for e in getattr(src, "embeds", None) or ():
            if len(out) >= MAX_PREVIEWS:
                return out
            site = _line(getattr(getattr(e, "provider", None), "name", ""), 80)
            title, desc = _line(getattr(e, "title", ""), 200), _line(getattr(e, "description", ""), 500)
            img = _proxy(e) if images is not None and PREVIEW_IMAGES else ""
            tag = ""
            if img:
                images.append(AttachmentRef(f"p{len(images) + 1}", "", "", 0, img))
                tag = f"[image p{len(images)}]"
            if title or desc or tag:
                out.append(" | ".join(x for x in (site, title, desc, tag) if x))
    return out


async def previews(m, sleep=asyncio.sleep, images: list | None = None) -> tuple[str, ...]:
    """Link previews Discord built for links in the message (and the replied-to one): site, title, description. The text comes
    from the linked site, so it is untrusted. Discord adds a preview by editing the message a moment later, so a message with
    a link and no preview yet is fetched once more after PREVIEW_WAIT_S. With `images` (a list) the proxied preview images are
    appended as AttachmentRef p1..p3 and each row says [image pN]."""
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
    return tuple(_preview_rows(srcs, images))
