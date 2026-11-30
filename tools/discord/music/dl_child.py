"""Download child for discord_music (spec r2 6.4, G062-09). Runs under the venv python `-I -B` in the sandbox with public_web egress.
stdin: one JSON line {url | query, token, out_dir, max_s, max_bytes, deno} (query = YouTube search by name, passed only as data); the proxy port comes from HTTPS_PROXY. stdout: last line
{ok, title, duration, extractor, ext} or {ok: false, error: <fixed token>}. Never verbose (yt-dlp prints the proxy URL, which holds the token)."""
import json
import os
import sys
import unicodedata
from urllib.parse import urlsplit

YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")


class _Mute:
    def debug(self, *a): pass
    warning = error = info = debug


def _bad(tok: str) -> None:
    print(json.dumps({"ok": False, "error": "music_source_failed:" + tok}))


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
        return _bad("extractor")
    port = urlsplit(os.environ.get("HTTPS_PROXY", "")).port
    if not port:
        return _bad("extractor")
    from yt_dlp import YoutubeDL  # late: only this child imports it (F-R2)
    rej: list[str] = []

    def match(info, *, incomplete=False):
        if q is not None and info.get("_type") not in ("playlist", "multi_video"):  # search hits: https on YouTube only
            raw = str(info.get("webpage_url") or info.get("url") or "")
            u = urlsplit(raw)  # a flat first pass (incomplete) may carry only an id: judge it by ie_key, the full pass by its URL
            if (raw or not incomplete) and (u.scheme != "https" or (u.hostname or "").lower() not in YT_HOSTS) or info.get("ie_key") not in (None, "Youtube"):
                rej.append("extractor")
        if rej:
            pass
        elif info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
            rej.append("live")
        elif isinstance(info.get("duration"), (int, float)) and info["duration"] > cfg["max_s"]:
            rej.append("too_long")
        return "rejected" if rej else None

    opts = {"format": "bestaudio/best", "noplaylist": True, "max_filesize": cfg["max_bytes"], "match_filter": match,
            "outtmpl": os.path.join(cfg["out_dir"], "src.%(ext)s"), "restrictfilenames": True,
            "proxy": f"http://tool:{cfg['token']}@127.0.0.1:{port}", "ignoreconfig": True, "cookiefile": None, "cachedir": False,
            "noprogress": True, "quiet": True, "no_warnings": True, "verbose": False, "logger": _Mute(), "socket_timeout": 20,
            "retries": 2, "postprocessors": [], "js_runtimes": {"deno": {"path": cfg["deno"]}},
            "extractor_args": {"youtube-ejs": {"jitless": ["true"]}}}  # G2M-01: deno V8 lags Chrome fixes; no JIT for player JS
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info("ytsearch1:" + q if q is not None else cfg["url"], download=True)
    except Exception as e:
        return _bad(_classify(str(e)))
    if rej:
        return _bad(rej[0])
    if q is not None and isinstance(info, dict) and info.get("_type") == "playlist":  # ytsearch1 wraps its single hit
        info = next(iter(info.get("entries") or []), None)
    if not isinstance(info, dict) or info.get("_type") in ("playlist", "multi_video"):
        return _bad("playlist")
    got = [n for n in os.listdir(cfg["out_dir"]) if n.startswith("src.")]
    if not got:  # max_filesize skips silently
        return _bad("too_large" if (info.get("filesize") or info.get("filesize_approx") or 0) > cfg["max_bytes"] else "extractor")
    print(json.dumps({"ok": True, "title": str(info.get("title") or "")[:200], "duration": info.get("duration") or 0,
                      "extractor": str(info.get("extractor_key") or "")[:40], "ext": str(info.get("ext") or "")[:10]}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _bad("extractor")
