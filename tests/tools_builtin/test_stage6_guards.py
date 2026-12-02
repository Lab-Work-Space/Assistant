"""TASK-062 stage 6: spec-level guards not pinned elsewhere (access.toml 9.4, clean startup, yt-dlp/ffmpeg option constants)."""
import re
import subprocess
import sys
from pathlib import Path

from core.tools_builtin import access, loader

ROOT = Path(__file__).resolve().parents[2]


def test_access_toml_matches_spec_9_4():
    got = access.load(ROOT / "tools" / "access.toml", set(loader.MODULES))
    assert {n: got[n] for n in ("browser_chrome", "compression", "discord_music", "analysis_security", "security_code", "security_site")} == {
        "browser_chrome": ("*",), "compression": ("*",), "discord_music": ("*",), "analysis_security": ("*",),
        "security_code": ("DEV", "IT"), "security_site": ("DEV", "IT")}


def test_fresh_process_startup_is_clean():
    """Spec 12 quality bar: loader failed == {}, no warnings (-W error), no heavy imports, no stderr."""
    code = ("import sys; from core.tools_builtin import loader; t, f = loader.load(); "
            "assert f == {}, f; assert len(t) == len(loader.MODULES); "
            "assert not any(m in sys.modules for m in ('playwright', 'yt_dlp', 'bandit', 'fpdf', 'uharfbuzz', 'PIL')); print('ok')")
    r = subprocess.run([sys.executable, "-W", "error", "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout.strip(), r.stderr) == (0, "ok", "")


def test_ytdlp_options_are_constants_not_user_input():
    src = (ROOT / "tools" / "discord" / "music" / "dl_child.py").read_text()
    for must in ('"verbose": False', '"ignoreconfig": True', '"cachedir": False', '"postprocessors": []', '"cookiefile": None'):
        assert must in src
    assert not re.search(r"cfg\[[\"'](?!token|out_dir|deno|url|max_s|max_bytes|video)", src)  # only these cfg keys feed the options


def test_ffmpeg_argv_user_value_only_after_dash_i():
    from tools.discord.music import ffmpeg_args as fa
    a = fa.argv("/x/ffmpeg", "SRC", "OUT")
    assert a[a.index("-i") + 1] == "SRC" and a[-1] == "OUT" and a.count("SRC") == 1 and a.count("OUT") == 1
    assert a[a.index("-protocol_whitelist") + 1] == "file"
