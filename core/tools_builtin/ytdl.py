"""Sandboxed yt-dlp download child, shared by discord_music and analysis_video (TASK-077: the music `_download` moved here).
The host finds src.* itself and shape-checks the child's line (G062-09). Fixed error tokens only."""
import json
import math
import os
import re
import secrets
import stat

from core.config import PROJECT_ROOT
from core.tools_builtin import pins, run as trun
from core.tools_builtin.service import ToolErr

DL_CHILD = str(PROJECT_ROOT / "tools" / "discord" / "music" / "dl_child.py")
_SRC = re.compile(r"^src\.[a-z0-9]{1,10}$")
_SRC_ERR = re.compile(r"^music_source_failed:(extractor|unavailable|too_long|too_large|live|playlist|geo)$")
_WHY = re.compile(r"[A-Za-z0-9_:,]{0,120}")


def _env(rd, **x) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", **x}


async def download(be, rd, url: str, query: str | None = None, *, video: bool = False, max_s: int, max_bytes: int, timeout: int,
                   fsize_mb: int | None = None, cpu_s: int | None = None) -> tuple[str, float, str]:
    """-> (title, duration s, path of src.*). Raises ToolErr(<music|video>_source_failed:X). fsize and cpu derive from the arguments
    (G1T077-03a) unless the caller pins them (music keeps 210 MiB / 240 s)."""
    from core.artifacts.toolhost import CA_BUNDLE
    from core.sandbox import runtime_reads
    pre = "video" if video else "music"
    deno = pins.require("deno")
    pins.require("ytdlp")
    py = os.path.join(str(PROJECT_ROOT), ".venv-tools", "bin", "python")
    token = secrets.token_urlsafe(24)  # stdin only
    cfg = {"query": query} if query is not None else {"url": url}
    cfg |= {"token": token, "out_dir": rd.dl, "max_s": max_s, "max_bytes": max_bytes, "deno": deno}
    if video:
        cfg["video"] = True
    env = _env(rd, DENO_DIR=os.path.join(rd.tmp, "deno"), DENO_NO_UPDATE_CHECK="1", SSL_CERT_FILE=CA_BUNDLE)
    st = await trun.child(be, rd, f"tool.{pre}.dl", py, ["-I", "-B", DL_CHILD], env, read=runtime_reads(py) + (DL_CHILD, deno, CA_BUNDLE),
                          timeout=timeout, cpu_s=cpu_s or min(timeout, 240), cwd=rd.tmp, cap=8192, stdin=(json.dumps(cfg) + "\n").encode(),
                          public_web=True, proxy_token=token, rules="deno", fsize_mb=fsize_mb or math.ceil(max_bytes / (1 << 20)) + 1, nofile=256)
    if st.memory:
        raise ToolErr(f"{pre}_source_failed:too_large")
    if st.timed_out:
        raise ToolErr("video_source_failed:timeout" if video else "music_source_failed:unavailable")
    try:
        o = json.loads(st.out.decode("utf-8", "replace").strip().splitlines()[-1])
        if not isinstance(o, dict) or not isinstance(o.get("ok"), bool):
            raise ValueError
        if not o["ok"]:
            e, why = o.get("error"), o.get("why")
            why = why if isinstance(why, str) and _WHY.fullmatch(why) else ""
            tok = e if isinstance(e, str) and _SRC_ERR.fullmatch(e) else "music_source_failed:extractor"
            raise ToolErr(tok.replace("music_", pre + "_", 1), why)
        if not isinstance(o.get("title"), str) or not isinstance(o.get("duration"), (int, float)) or not isinstance(o.get("extractor"), str):
            raise ValueError
    except (ValueError, IndexError):
        raise ToolErr(f"{pre}_source_failed:extractor", f"bad_child_output:rc{st.rc}") from None
    names = [n for n in os.listdir(rd.dl) if _SRC.fullmatch(n)]
    p = os.path.join(rd.dl, names[0]) if len(names) == 1 else ""
    if not p or not (s := os.lstat(p)) or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ToolErr(f"{pre}_source_failed:extractor", f"files:{len(names)}")
    if video and s.st_size > max_bytes:  # G1T077-03c: max_filesize does not bind HLS/DASH fragments
        raise ToolErr("video_source_failed:too_large")
    return o["title"][:200], float(o["duration"]), p
