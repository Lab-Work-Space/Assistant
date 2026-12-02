"""F2 (TASK-077 spec 7): a 6 s 640x360 test video made with the pinned ffmpeg (lavfi): red 0-2 s, blue 2-4 s, green 4-6 s, sine 440 Hz."""
import subprocess

from core.tools_builtin import pins

_COLORS = [x for c in ("red", "blue", "green") for x in ("-f", "lavfi", "-i", f"color=c={c}:s=640x360:d=2:r=25")]
_FC = "[0:v][1:v][2:v]concat=n=3:v=1:a=0,format=yuv420p[v]"
_VARIANTS = {"mp4": ("-c:v", "libx264", "-c:a", "aac"), "webm": ("-c:v", "libvpx-vp9", "-c:a", "libopus"),
             "mp4_noaudio": ("-c:v", "libx264")}


def make(kind: str, path) -> str:
    ff = pins.verify("ffmpeg")
    audio = kind != "mp4_noaudio"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", *_COLORS, *(["-f", "lavfi", "-i", "sine=f=440:d=6"] if audio else []),
           "-filter_complex", _FC, "-map", "[v]", *(["-map", "3:a"] if audio else []), *_VARIANTS[kind], str(path)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return str(path)
