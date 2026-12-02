"""Argv for the sandboxed ffmpeg children of analysis_video (TASK-077). Pure data: no imports, no subprocess."""

MAX_S = 600
FULL_MAX_S = 120          # full decode up to 2 min; longer sources decode keyframes only (time budget, spec 3.4)
SHEETS, TILES = 3, 16     # at most 48 frames
SCENE = "0.30"
FORMATS = "mov,mp4,m4a,3gp,matroska,webm"
CODECS = "h264,hevc,vp9,av1,libdav1d,aac,mp3float,mp3,opus,libopus,vorbis,flac,pcm_s16le"  # G1T077-05: no mpeg4/vp8 until Gate 2
_IN = ["-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMATS,
       "-codec_whitelist", CODECS]


def audio(exe: str, src: str, out: str) -> list[str]:
    return [exe, *_IN, "-t", str(MAX_S), "-i", src, "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-bitexact", "-f", "wav", out]


def frames(exe: str, src: str, keyframes: bool, gap_s: int) -> list[str]:
    """cwd must be the run's dl dir: meta.txt and sheet%d.jpg are relative (no path inside the filtergraph)."""
    vf = ("scale=320:320:force_original_aspect_ratio=decrease,"
          f"select='eq(n\\,0)+gt(scene\\,{SCENE})+gte(t-prev_selected_t\\,{int(gap_s)})',"
          "metadata=print:file=meta.txt,pad=320:320:(ow-iw)/2:(oh-ih)/2,tile=4x4:padding=4:color=white")
    return [exe, *_IN, *(["-skip_frame", "nokey"] if keyframes else []), "-t", str(MAX_S), "-i", src,
            "-map", "0:v:0", "-an", "-sn", "-dn", "-map_metadata", "-1", "-vf", vf, "-fps_mode", "passthrough",
            "-frames:v", str(SHEETS), "-q:v", "4", "-f", "image2", "sheet%d.jpg"]
