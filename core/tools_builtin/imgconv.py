"""Image normalise step (TASK-063 spec 3, G063-06): sniff by magic, pass PNG/JPEG/WebP through, convert the rest in a no-network child.

Pass-through needs no child and no pin. Everything else is decoded by the pinned ffmpeg (format, codec and protocol whitelists,
max_pixels, one frame); output is re-sniffed and size-capped. HEIC/AVIF are refused (OQ-5): under the sandbox profile sips exits 0 with
a black image (probe P-IM1), and the pinned ffmpeg has no HEIF demuxer. Fixed error tokens only.
"""
import os
import struct
import time

from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr

TARGET_LONG, FALLBACK_LONG = 2048, 1568
MAX_IN = 20 << 20
MAX_OUT = 3_670_016  # 3.5 MiB raw: Anthropic's 5 MB cap is assumed to count base64 bytes (P-IM3); also inside Gemini's 20 MB inline cap
PASS = {"image/png", "image/jpeg", "image/webp"}
DEMUX = {"image/png": "png_pipe", "image/jpeg": "jpeg_pipe", "image/webp": "webp_pipe", "image/gif": "gif",
         "image/bmp": "bmp_pipe", "image/tiff": "tiff_pipe"}
DEC = {"image/png": "png", "image/jpeg": "mjpeg", "image/webp": "webp", "image/gif": "gif", "image/bmp": "bmp", "image/tiff": "tiff"}
HEIF = {"image/heic", "image/avif"}
HEIF_HINT = "HEIC/AVIF cannot be read here; ask the member to send the picture as JPEG or PNG"
PNG_MAX_SIDE = 8000
_HEIC = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
          (b"BM", "image/bmp"), (b"II*\0", "image/tiff"), (b"MM\0*", "image/tiff"))


def sniff(b: bytes) -> str | None:
    """Mime by magic only (no decoder on the host); EXIF is neither parsed nor stripped on pass-through (R-T6, accepted)."""
    for m, mime in _MAGIC:
        if b.startswith(m):
            return mime
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[4:8] == b"ftyp":
        major = b[8:12]
        if major in (b"mif1", b"msf1"):  # generic HEIF major brand: the compatible brands say whether it is AVIF
            size = min(int.from_bytes(b[0:4], "big"), len(b), 256)
            compat = {b[i:i + 4] for i in range(16, size - 3, 4)}
            if compat & {b"avif", b"avis"}:
                return "image/avif"
        if major in _HEIC:
            return "image/heic"
        if major in (b"avif", b"avis"):
            return "image/avif"
    return None


def argv(exe, mime, src, out, long_side, jpeg):
    enc = ["-c:v", "mjpeg", "-q:v", "3" if long_side == 2048 else "5", "-pix_fmt", "yuvj420p"] if jpeg else ["-c:v", "png"]
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
            "-f", DEMUX[mime], "-format_whitelist", DEMUX[mime], "-codec_whitelist", DEC[mime], "-max_pixels", "100000000",
            "-i", src, "-frames:v", "1", "-map_metadata", "-1",
            "-vf", f"scale=w='min({long_side},iw)':h='min({long_side},ih)':force_original_aspect_ratio=decrease",
            *enc, "-f", "image2", "-update", "1", out]


def _env(rd) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def _passes(b: bytes, mime: str) -> bool:
    if mime not in PASS or len(b) > MAX_OUT:
        return False
    if mime == "image/png":
        if len(b) < 24:
            return False
        w, h = struct.unpack(">II", b[16:24])
        return w <= PNG_MAX_SIDE and h <= PNG_MAX_SIDE
    return True


async def _convert(be, rd, mime: str, long_side: int, jpeg: bool) -> bytes | None:
    src = os.path.join(rd.dl, "in")
    name = "out.jpg" if jpeg else "out.png"
    out = os.path.join(rd.dl, name)
    ff = pins.require("ffmpeg")
    st = await trun.child(be, rd, "tool.image.ff", ff, argv(ff, mime, src, out, long_side, jpeg)[1:], _env(rd), read=(ff, rd.dl),
                          timeout=20, cpu_s=15, rss_mb=768, cwd=rd.tmp, fsize_mb=8, nofile=64, rules="")
    if st.timed_out or st.memory or st.rc != 0:
        raise ToolErr("image_convert_failed")
    data = trun.read_dl(rd, name, MAX_OUT + 1)
    if data is None or sniff(data) != ("image/jpeg" if jpeg else "image/png"):
        raise ToolErr("image_convert_failed")
    return data if len(data) <= MAX_OUT else None  # None: too big, caller retries smaller


async def normalise(image: bytes, log=None) -> tuple[bytes, str]:
    """-> (bytes, mime) that every vision provider accepts. Raises ToolErr(image_type|too_large|sandbox_unavailable|
    not_installed:ffmpeg|image_too_large|image_convert_failed)."""
    t0 = time.monotonic()
    mime = sniff(image)
    if mime is None or mime in HEIF:
        raise ToolErr("image_type")
    if _passes(image, mime):
        _log(log, "pass", mime, mime, len(image), len(image), t0)
        return image, mime
    if len(image) > MAX_IN:
        raise ToolErr("too_large")
    be = service.get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    err = ""
    try:
        with trun.rundir() as rd:
            fd = os.open(os.path.join(rd.dl, "in"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(image)
            # attempt 1 keeps alpha (PNG) unless the source is JPEG; attempt 2 is always JPEG at the smaller size
            first_png = mime != "image/jpeg"
            try:
                out = await _convert(be, rd, mime, TARGET_LONG, not first_png)
            except ToolErr:
                if not first_png:
                    raise
                out = None  # a noisy photo as PNG can hit the child's file-size cap: JPEG is the fallback for that too
            if out is None:
                out = await _convert(be, rd, mime, FALLBACK_LONG, True)
            if out is None:
                raise ToolErr("image_too_large")
    except ToolErr as e:
        err = e.token
        raise
    finally:
        if err:
            _log(log, "ff", mime, "", len(image), 0, t0, err)
    o = sniff(out)
    _log(log, "ff", mime, o, len(image), len(out), t0)
    return out, o


def _log(log, path, src, out, n_in, n_out, t0, error=""):
    if log is not None:  # never filenames or URLs
        log.write_log("tools", "tools.image_norm", "WARNING" if error else "INFO", path=path, src_mime=src, out_mime=out,
                      in_bytes=n_in, out_bytes=n_out, ms=int((time.monotonic() - t0) * 1000), error=error)
