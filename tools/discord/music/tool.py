"""discord_music (TASK-062-M, spec r2 6, G062-09): play / skip / stop / queue / list_files in the voice channel of the requester.
Built but OFF until the uid split (R-M1). The handler only validates and queues; download and transcode run later in MusicPlayer's
worker through `_prepare`. No heavy imports at module level (F-R2): yt_dlp lives only in dl_child.py, ffmpeg only runs as a sandboxed child."""
import asyncio
import functools
import importlib.util
import json
import os
import re
import secrets
import stat
import unicodedata

from core.agents.untrusted import wrap_untrusted
from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult
from core.tools_builtin import net, pins, run as trun, service
from core.tools_builtin.service import ToolErr
from core.voice.music import MusicError, OggOpusSource, safe_title

DIR = os.path.dirname(os.path.abspath(__file__))
DL_CHILD = os.path.join(DIR, "dl_child.py")
MUSIC_DIR = str(PROJECT_ROOT / "music")
EXTS = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav", ".webm")
FIRST_WAIT_S = 22  # under the 30 s tool timeout
MAX_ATT, MAX_DL, MAX_S, MAX_OUT = 25 << 20, 200 << 20, 3600, 64 << 20  # 1 h tracks (owner 2026-11-30)
_SRC = re.compile(r"^src\.[a-z0-9]{1,10}$")
_SRC_ERR = re.compile(r"^music_source_failed:(extractor|unavailable|too_long|too_large|live|playlist|geo)$")
_UNSAFE = ("Cc", "Cf", "Cs", "Co", "Cn")

SPEC = {
    "name": 'discord_music',
    "description": "Voice: join the requester's channel, or the channel named in `channel` when told which room; leave; play audio (queues while playing; source: query = YouTube search, link, attachment, music file), skip, stop, queue, volume 0-150, list_files.",
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['action'], 'properties': {'action': {'type': 'string', 'enum': ['join', 'leave', 'play', 'skip', 'stop', 'queue', 'volume', 'list_files']}, 'level': {'type': 'integer', 'minimum': 0, 'maximum': 150}, 'query': {'type': 'string', 'minLength': 1, 'maxLength': 200}, 'url': {'type': 'string', 'minLength': 8, 'maxLength': 2048}, 'attachment': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}, 'file': {'type': 'string', 'minLength': 1, 'maxLength': 256}, 'channel': {'type': 'string', 'minLength': 1, 'maxLength': 100}}},
    "class": 'read',
    "timeout_s": 30,
    "setting": 'tools.music.enabled',
    "slots": 2,
}


def _log(env, **f) -> None:
    try:
        env.app.log.write_log("tools", "tools.music", "ERROR" if f.get("error") else "INFO", **f)
    except Exception:  # logging never breaks a call
        pass


def _esc(n: str) -> tuple[str, bool]:
    """G062-03: control and format characters are escaped; the bool says the name was unsafe."""
    out = "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in _UNSAFE else c for c in n)
    return out, out != n


def _key(n: str) -> str:
    return unicodedata.normalize("NFC", n).casefold()


def _music_file(rel) -> str:
    """Validated realpath of a music file. Raises ToolErr(bad_music_file). Used at queue time and again at prepare time."""
    if (not isinstance(rel, str) or not 0 < len(rel) <= 256 or "\\" in rel or rel.startswith("/") or _esc(rel)[1]
            or any(x in ("", ".", "..") for x in rel.split("/")) or not rel.lower().endswith(EXTS)):
        raise ToolErr("bad_music_file")
    root = os.path.realpath(MUSIC_DIR)
    real = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([root, real]) != root or real == root:
        raise ToolErr("bad_music_file")
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ToolErr("bad_music_file") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ToolErr("bad_music_file")
    finally:
        os.close(fd)
    try:  # a sibling whose name folds to the same key makes the name ambiguous
        base = os.path.basename(real)
        if sum(_key(n) == _key(base) for n in os.listdir(os.path.dirname(real))) != 1:
            raise ToolErr("bad_music_file")
    except OSError:
        raise ToolErr("bad_music_file") from None
    return real


def _list_files() -> str:
    root, names = os.path.realpath(MUSIC_DIR), []
    seen = 0
    for dp, dns, fns in os.walk(root, followlinks=False):
        dns.sort()
        for fn in sorted(fns):
            seen += 1
            p = os.path.join(dp, fn)
            if seen <= 5000 and len(names) < 200 and fn.lower().endswith(EXTS):
                try:
                    if stat.S_ISREG(os.lstat(p).st_mode):
                        names.append(os.path.relpath(p, root))
                except OSError:
                    pass
    dup = {k for k in (_key(n) for n in names) if sum(_key(n) == k for n in names) > 1}
    rows = []
    for n in names:
        e, unsafe = _esc(n)
        flags = [f for f, on in (("unsafe_name", unsafe), ("duplicate", _key(n) in dup)) if on]
        rows.append(e + (f" [{' '.join(flags)}]" if flags else ""))
    return "\n".join(rows) or "no files"


@functools.cache
def _ffargs():  # tools/ is not a package: load the sibling by path, like the loader does
    sp = importlib.util.spec_from_file_location("music_ffmpeg_args", os.path.join(DIR, "ffmpeg_args.py"))
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


# ---- prepare (runs in MusicPlayer's worker, after the handler returned)
def _env(rd, **x) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", **x}


async def _download(be, rd, url: str, query: str | None = None) -> tuple[str, str]:
    """-> (title, path of the downloaded file). The host finds src.* itself and shape-checks the child's line (G062-09)."""
    from core.artifacts.toolhost import CA_BUNDLE
    from core.sandbox import runtime_reads
    deno = pins.require("deno")
    pins.require("ytdlp")
    py = os.path.join(str(PROJECT_ROOT), ".venv-tools", "bin", "python")
    token = secrets.token_urlsafe(24)  # stdin only
    cfg = {"query": query} if query is not None else {"url": url}
    cfg |= {"token": token, "out_dir": rd.dl, "max_s": MAX_S, "max_bytes": MAX_DL, "deno": deno}
    env = _env(rd, DENO_DIR=os.path.join(rd.tmp, "deno"), DENO_NO_UPDATE_CHECK="1", SSL_CERT_FILE=CA_BUNDLE)
    st = await trun.child(be, rd, "tool.music.dl", py, ["-I", "-B", DL_CHILD], env, read=runtime_reads(py) + (DL_CHILD, deno, CA_BUNDLE),
                          timeout=300, cpu_s=240, cwd=rd.tmp, cap=8192, stdin=(json.dumps(cfg) + "\n").encode(), public_web=True,
                          proxy_token=token, rules="deno", fsize_mb=210, nofile=256)
    if st.memory:
        raise ToolErr("music_source_failed:too_large")
    if st.timed_out:
        raise ToolErr("music_source_failed:unavailable")
    try:
        o = json.loads(st.out.decode("utf-8", "replace").strip().splitlines()[-1])
        if not isinstance(o, dict) or not isinstance(o.get("ok"), bool):
            raise ValueError
        if not o["ok"]:
            e, why = o.get("error"), o.get("why")
            why = why if isinstance(why, str) and re.fullmatch(r"[A-Za-z0-9_:,]{0,120}", why) else ""
            raise ToolErr(e if isinstance(e, str) and _SRC_ERR.fullmatch(e) else "music_source_failed:extractor", why)
        if not isinstance(o.get("title"), str) or not isinstance(o.get("duration"), (int, float)) or not isinstance(o.get("extractor"), str):
            raise ValueError
    except (ValueError, IndexError):
        raise ToolErr("music_source_failed:extractor", f"bad_child_output:rc{st.rc}") from None
    names = [n for n in os.listdir(rd.dl) if _SRC.fullmatch(n)]
    p = os.path.join(rd.dl, names[0]) if len(names) == 1 else ""
    if not p or not (s := os.lstat(p)) or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ToolErr("music_source_failed:extractor", f"files:{len(names)}")
    return o["title"][:200], p


async def _prepare(svc, item) -> tuple[bytes, str]:
    """-> (Ogg Opus bytes, title). Raises ToolErr with a fixed token."""
    from core.code.checks import read_under
    ffmpeg_args = _ffargs()
    be = service.get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    ff = pins.require("ffmpeg")
    with svc.rundir() as rd:
        if item.kind in ("url", "search"):
            title, src = await _download(be, rd, item.ref, item.ref if item.kind == "search" else None)
            ff_read = (ff, rd.dl)
        elif item.kind == "attachment":
            r = await net.fetch(item.ref.url, rd.root, max_bytes=MAX_ATT, max_redirects=0, accept="*/*", allow_hosts=net.DISCORD_CDN, out_name="src")
            if not r.get("ok"):
                raise ToolErr(str(r.get("error") or "fetch_failed"))
            title, src, ff_read = item.ref.filename, os.path.join(rd.dl, "src"), (ff, rd.dl)
        else:
            src = _music_file(item.ref)
            title, ff_read = item.ref, (ff, src)
        out = os.path.join(rd.dl, "out.ogg")
        st = await trun.child(be, rd, "tool.music.ff", ff, ffmpeg_args.argv(ff, src, out)[1:], _env(rd), read=ff_read, timeout=300, cpu_s=300,
                              cwd=rd.tmp, fsize_mb=66, rules="")
        data = None if st.timed_out or st.memory or st.rc != 0 else read_under(rd.dl, ("out.ogg",), MAX_OUT + 1, binary=True)
    if not data or len(data) > MAX_OUT or not data.startswith(b"OggS") or b"OpusHead" not in data[:64]:
        raise ToolErr("music_transcode_failed")
    try:
        long = OggOpusSource(data).duration >= ffmpeg_args.MAX_S - 1
    except Exception:
        raise ToolErr("music_transcode_failed") from None
    return data, title + (" (truncated to 15 min)" if long and item.kind not in ("url", "search") else "")


# ---- handler
async def _gate(env, music_needs_join: bool):
    """-> (mgr, session|None, member). Raises ToolErr with the spec 6.1 tokens."""
    mgr, t = getattr(env.app, "voice_manager", None), env.tctx
    if mgr is None:
        raise ToolErr("voice_disabled")
    if not mgr.opus_ok:
        raise ToolErr("opus_not_loaded")
    if t.trigger != "human_message" or not t.human_user_id:
        raise ToolErr("not_in_voice")
    guild = mgr.app.intake.get_guild(t.guild_id) if mgr.app is not None and t.guild_id else None
    member = guild.get_member(t.human_user_id) if guild is not None else None
    vch = getattr(getattr(member, "voice", None), "channel", None)
    if vch is None:
        raise ToolErr("not_in_voice")
    s = mgr.session
    if s is None and music_needs_join:
        err = await mgr.join(member, origin="tool")  # reuses the allowlist and channel checks
        if err:
            raise ToolErr(err if err in ("not_in_voice", "voice_busy", "opus_not_loaded") else "not_in_voice")
        mgr.music.joined = True
        s = mgr.session
    if s is not None and s.voice_channel.id != vch.id:
        raise ToolErr("voice_busy")
    return mgr, s, member


async def _join_named(env, name: str):
    """Join the voice channel the human named (id or name). Only on a human's own message; allowlist and consent flow
    are the normal join path. The human does not need to be in voice."""
    mgr, t = getattr(env.app, "voice_manager", None), env.tctx
    if mgr is None:
        raise ToolErr("voice_disabled")
    if not mgr.opus_ok:
        raise ToolErr("opus_not_loaded")
    if t.trigger != "human_message" or not t.human_user_id:
        raise ToolErr("needs_human")
    guild = mgr.app.intake.get_guild(t.guild_id) if mgr.app is not None and t.guild_id else None
    member = guild.get_member(t.human_user_id) if guild is not None else None
    if member is None:
        raise ToolErr("not_in_voice")
    key = str(name).strip().casefold()
    chans = [c for c in getattr(guild, "voice_channels", []) if str(c.id) == key or key in c.name.casefold()]
    if len(chans) != 1:
        raise ToolErr("channel_not_found" if not chans else "channel_ambiguous")
    vch = chans[0]
    if mgr.session is not None:
        if mgr.session.voice_channel.id == vch.id:
            return mgr, mgr.session
        raise ToolErr("voice_busy")
    err = await mgr.join(member, origin="tool", channel=vch)
    if err:
        raise ToolErr(err if err in ("voice_busy", "opus_not_loaded", "channel_not_allowed", "target_not_allowed") else "not_in_voice")
    mgr.music.joined = False
    return mgr, mgr.session


async def _play(args, env) -> ToolResult:
    srcs = [k for k in ("query", "url", "attachment", "file") if args.get(k) is not None]
    if len(srcs) != 1:
        raise ToolErr("invalid_source")
    kind, v, host = srcs[0], args[srcs[0]], None
    if kind == "query":
        if not isinstance(v, str) or not 0 < len(v) <= 200 or v.startswith("-") or _esc(v)[1] or mask_secrets(v) != v:
            raise ToolErr("invalid_query")
        kind, ref, title = "search", v, v
        pins.require("ytdlp"), pins.require("deno")
    elif kind == "url":
        v = env.svc.url_ok(env.tctx, v)
        host, ref, title = net.check_url(v)[1], v, "link"
        pins.require("ytdlp"), pins.require("deno")
    elif kind == "attachment":
        ref = next((a for a in env.tctx.attachments if a.id == v), None)
        if ref is None:
            raise ToolErr("attachment_not_found")
        if ref.size > MAX_ATT:
            raise ToolErr("too_large")
        title = ref.filename
    else:
        _music_file(v)
        ref, title = v, v
    pins.require("ffmpeg")
    mgr, s, _ = await _gate(env, True)
    if s.recording:
        raise ToolErr("recording_active")
    m = mgr.music
    if m.prepare is None:
        m.prepare = functools.partial(_prepare, env.svc)
    try:
        n = m.add(kind, ref, env.tctx.human_user_id, title)
    except MusicError as e:
        raise ToolErr(e.token) from None
    _log(env, action="play", source_kind=kind, host=host, requester_id=env.tctx.human_user_id, queue_len=len(m.queue), error=None)
    ahead = len(m.queue) - 1 + (m.now is not None)
    if ahead:
        return ToolResult(ok=True, content=f"queued #{n} ({ahead} ahead). Not downloaded yet: it is fetched when its turn comes, and the bot "
                                           "posts 'Now playing' or 'Could not play' in the voice chat. Say it is queued, not that it plays.")
    item = next((i for i in (m.now, *m.queue) if i is not None and i.id == n), None)
    try:  # first in line: wait for the real outcome so the reply never claims a song that failed (owner report)
        tok = await asyncio.wait_for(asyncio.shield(item.ready), FIRST_WAIT_S) if item is not None and item.ready is not None else None
    except asyncio.TimeoutError:
        return ToolResult(ok=True, content=f"queued #{n}, still downloading. Not confirmed: the bot posts 'Now playing' or 'Could not play' "
                                           "in the voice chat. Say it is loading, not that it plays.")
    if tok:
        raise ToolErr(tok)
    return ToolResult(ok=True, content=f"now playing #{n}: {item.title}")


async def run(args: dict, env) -> ToolResult:
    action = args["action"]
    try:
        if action == "play":
            return await _play(args, env)
        if action == "list_files":
            r = ToolResult(ok=True, content=wrap_untrusted(_list_files(), "file_text"))
        elif action == "join" and args.get("channel"):  # "Praw, go to War Room": a named, allowlisted voice channel
            mgr, s = await _join_named(env, args["channel"])
            r = ToolResult(ok=True, content="joined; after the notice members can talk to personas by voice (start with a name)"
                           if getattr(s, "talk", False) else "joined; voice listening is off, replies are text and speech only")
        elif action == "join":  # talk mode starts on join (notice, delay, opt-out) when live capture is allowed
            mgr, s, _ = await _gate(env, True)
            mgr.music.joined = False  # joined to talk, not for music: no music idle-leave
            r = ToolResult(ok=True, content="joined; after the notice members can talk to personas by voice (start with a name)"
                           if getattr(s, "talk", False) else "joined; voice listening is off, replies are text and speech only")
        elif action == "leave":
            mgr, s, _ = await _gate(env, False)
            if s is None:
                raise ToolErr("not_in_voice")
            await mgr.stop("command", leave=True)
            r = ToolResult(ok=True, content="left the voice channel")
        else:
            mgr, s, _ = await _gate(env, False)
            m = mgr.music
            if action == "queue":
                r = ToolResult(ok=True, content=wrap_untrusted(m.listing() if s is not None else "queue is empty", "file_text"))
            elif action == "volume":
                if s is None:
                    raise ToolErr("nothing_playing")
                lv = args.get("level")
                r = ToolResult(ok=True, content=f"volume {m.volume if lv is None else m.set_volume(lv)}%")
            elif not (s is not None and (m.skip() if action == "skip" else m.stop())):
                raise ToolErr("nothing_playing")
            else:
                r = ToolResult(ok=True, content="skipped" if action == "skip" else "stopped")
        _log(env, action=action, source_kind=None, host=None, requester_id=env.tctx.human_user_id, queue_len=None, error=None)
        return r
    except ToolErr as e:
        _log(env, action=action, source_kind=None, host=None, requester_id=getattr(env.tctx, "human_user_id", None), queue_len=None, error=e.token)
        raise
