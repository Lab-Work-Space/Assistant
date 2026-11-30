"""Argv for the sandboxed ffmpeg child (spec r2 6.5, VERBATIM). Pure data: no imports, no subprocess (P-MU2; F-R11)."""

MAX_S = 3600  # owner 2026-11-30: long mixes; 1 h of 128k Opus is about 58 MB
MAX_OUT = 64 << 20
FORMATS = "mov,mp4,m4a,3gp,matroska,webm,ogg,mp3,wav,flac,aac"
CODECS = "mp3,mp3float,aac,aac_fixed,opus,libopus,vorbis,flac,alac,pcm_s16le,pcm_s24le,pcm_f32le"


def argv(exe: str, src: str, out: str) -> list[str]:
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMATS,
            "-codec_whitelist", CODECS, "-i", src, "-t", str(MAX_S), "-vn", "-sn", "-dn", "-map_metadata", "-1", "-ac", "2",
            "-ar", "48000", "-c:a", "libopus", "-b:a", "128k", "-application", "audio", "-fs", str(MAX_OUT), "-f", "ogg", out]
