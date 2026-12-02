"""Download child for discord_music (spec r2 6.4, G062-09). Runs under the venv python `-I -B` in the sandbox with public_web egress.
stdin: one JSON line {url | query, token, out_dir, max_s, max_bytes, deno[, video]} (query = YouTube search by name, passed only as data); the proxy port comes from HTTPS_PROXY. stdout: last line
{ok, title, duration, extractor, ext} or {ok: false, error: <fixed token>}. Never verbose (yt-dlp prints the proxy URL, which holds the token)."""
import json
import re
import os
import sys
import unicodedata
from urllib.parse import urlsplit

YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")


class _Mute:
    def debug(self, *a): pass
    warning = error = info = debug


_WHY = re.compile(r"^[A-Za-z0-9_:,]{0,120}$")


def _bad(tok: str, why: str = "") -> None:
    """`why` is a diagnostic made of class names and fixed words only (never exception text: it can hold the proxy URL)."""
    print(json.dumps({"ok": False, "error": "music_source_failed:" + tok, "why": why if _WHY.fullmatch(why) else "invalid"}))


def _classify(msg: str) -> str:
    m = msg.lower()
    for key, tok in (("geo", "geo"), ("country", "geo"), ("live", "live"), ("playlist", "playlist"), ("larger than", "too_large"),
                     ("private", "unavailable"), ("unavailable", "unavailable"), ("removed", "unavailable"), ("sign in", "unavailable"),
                     ("confirm your age", "unavailable"), ("copyright", "unavailable")):
        if key in m:
            return tok
    return "extractor"


def main() -> None:
    cfg = json.loads(sys.stdin.readline())
    q = cfg.get("query")
    if q is not None and (not isinstance(q, str) or not 0 < len(q) <= 200 or q.startswith("-") or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn") for c in q)):
        return _bad("extractor", "bad_query")
    port = urlsplit(os.environ.get("HTTPS_PROXY", "")).port
    if not port:
        return _bad("extractor", "no_proxy_port")
    from yt_dlp import YoutubeDL  # late: only this child imports it (F-R2)
    rej: list[str] = []
    accepted: dict = {}

    def match(info, *, incomplete=False):
        if info.get("_type") in ("playlist", "multi_video"):
            return None
        why = None
        if q is not None:  # search hits: https on YouTube only; a flat first pass may carry only an id, judged by ie_key
            raw = str(info.get("webpage_url") or info.get("url") or "")
            u = urlsplit(raw)
            if (raw or not incomplete) and (u.scheme != "https" or (u.hostname or "").lower() not in YT_HOSTS) or info.get("ie_key") not in (None, "Youtube"):
                why = "extractor"
        if why is None and (info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming")):
            why = "live"
        elif why is None and isinstance(info.get("duration"), (int, float)) and info["duration"] > cfg["max_s"]:
            why = "too_long"
        if why:  # this hit is skipped; with a search the next hit is tried
            rej.append(why)
            return "rejected"
        if not incomplete:
            accepted.update(title=info.get("title"), duration=info.get("duration"), extractor=info.get("extractor_key"))
        return None

    # video (strict bool, TASK-077 G1T077-03): one pre-muxed file over plain http(s); no m3u8/dash fragments, no postprocessors
    # (`protocol^=http` alone also matches http_dash_segments: the dash exclusion is needed, found by the G1T077-03 selector test)
    fmt = ("best[height<=720][ext=mp4][protocol^=http][protocol!*=dash]/best[height<=720][protocol^=http][protocol!*=dash]"
           "/worst[protocol^=http][protocol!*=dash]" if cfg.get("video") is True else "bestaudio/best")
    opts = {"format": fmt, "noplaylist": True, "max_filesize": cfg["max_bytes"], "match_filter": match,
            "outtmpl": os.path.join(cfg["out_dir"], "src.%(ext)s"), "restrictfilenames": True, "max_downloads": 1,
            "ignoreerrors": "only_download",  # a hit that fails to download (age gate, block) is skipped; the next hit is tried
            "proxy": f"http://tool:{cfg['token']}@127.0.0.1:{port}", "ignoreconfig": True, "cookiefile": None, "cachedir": False,
            "noprogress": True, "quiet": True, "no_warnings": True, "verbose": False, "logger": _Mute(), "socket_timeout": 20,
            "retries": 2, "postprocessors": [], "js_runtimes": {"deno": {"path": cfg["deno"]}},
            "extractor_args": {"youtube-ejs": {"jitless": ["true"]}}}  # G2M-01: deno V8 lags Chrome fixes; no JIT for player JS
    try:
        from yt_dlp.utils import MaxDownloadsReached
    except ImportError:  # test doubles of yt_dlp
        class MaxDownloadsReached(Exception):
            pass
    # YouTube returns no hits at all for some plain names it filters (e.g. "Big Ass"); "<name> song" finds them.
    targets = [f"ytsearch10:{q}", f"ytsearch10:{q} song"] if q is not None else [cfg["url"]]
    for target in targets:
        try:
            with YoutubeDL(opts) as ydl:  # a search tries up to 10 hits and stops after the first accepted download
                info = ydl.extract_info(target, download=True)
        except MaxDownloadsReached:
            info = None
        except Exception as e:
            return _bad(_classify(str(e)), "exc:" + type(e).__name__)
        if q is None or rej or not isinstance(info, dict) or info.get("entries"):
            break
    if q is not None and isinstance(info, dict) and info.get("_type") == "playlist":
        info = next((e for e in (info.get("entries") or []) if isinstance(e, dict)), None) or {}
    if q is None and isinstance(info, dict) and info.get("_type") in ("playlist", "multi_video"):
        return _bad("playlist")
    got = [n for n in os.listdir(cfg["out_dir"]) if re.fullmatch(r"src\.[a-z0-9]{1,10}", n)]  # never a .part left by a skipped hit
    info = info if isinstance(info, dict) else {}
    if not got:  # every hit rejected, or max_filesize skipped silently
        counts = {}
        for r in rej:
            counts[r] = counts.get(r, 0) + 1
        if rej:
            return _bad(rej[0], "rej:" + ",".join(f"{k}{v}" for k, v in counts.items()))
        return _bad("too_large" if (info.get("filesize") or info.get("filesize_approx") or 0) > cfg["max_bytes"] else "extractor", "no_file")
    title = accepted.get("title") or info.get("title") or ""
    print(json.dumps({"ok": True, "title": str(title)[:200], "duration": accepted.get("duration") or info.get("duration") or 0,
                      "extractor": str(accepted.get("extractor") or info.get("extractor_key") or "")[:40],
                      "ext": got[0].rsplit(".", 1)[-1][:10]}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _bad("extractor")
