"""TASK-063 image normalise (spec 3, G063-06): sniff table, pass-through, argv golden, fake children, real ffmpeg child (skips without pin)."""
import os
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin import imgconv, pins, run as trun, service
from core.tools_builtin.service import ToolErr

PNG = b"\x89PNG\r\n\x1a\n"
JPG = b"\xff\xd8\xff\xe0" + b"j" * 40


def png(w, h, pad=0):
    return PNG + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\0\0\0\0" + b"0" * pad


@pytest.mark.parametrize("b,mime", [
    (PNG + b"x", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"RIFF\0\0\0\0WEBPx", "image/webp"),
    (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"), (b"BM" + b"0" * 10, "image/bmp"),
    (b"II*\0xx", "image/tiff"), (b"MM\0*xx", "image/tiff"),
    *[(b"\0\0\0\x18ftyp" + br + b"0000", "image/heic") for br in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1")],
    (b"\0\0\0\x18ftypavif", "image/avif"), (b"\0\0\0\x18ftypavis", "image/avif"),
    (b"\0\0\0\0", None), (b"<svg", None), (b"", None), (b"\0\0\0\x18ftypmp42", None)])
def test_sniff_table(b, mime):
    assert imgconv.sniff(b) == mime


def test_argv_golden():
    a = imgconv.argv("/x/ff", "image/gif", "/r/in", "/r/out.png", 2048, False)
    assert a == ["/x/ff", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
                 "-f", "gif", "-format_whitelist", "gif", "-codec_whitelist", "gif", "-max_pixels", "100000000",
                 "-i", "/r/in", "-frames:v", "1", "-map_metadata", "-1",
                 "-vf", "scale=w='min(2048,iw)':h='min(2048,ih)':force_original_aspect_ratio=decrease",
                 "-c:v", "png", "-f", "image2", "-update", "1", "/r/out.png"]
    b = imgconv.argv("/x/ff", "image/jpeg", "/r/in", "/r/out.jpg", 1568, True)
    assert b[b.index("-c:v"):b.index("-f", b.index("-c:v"))] == ["-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p"]
    assert "min(1568,iw)" in b[b.index("-vf") + 1] and b.index("-i") < b.index("/r/in") and b[-1] == "/r/out.jpg"
    assert imgconv.argv("/x/ff", "image/tiff", "i", "o", 2048, True)[imgconv.argv("/x/ff", "image/tiff", "i", "o", 2048, True).index("-q:v") + 1] == "3"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    trun.root(tmp_path / "data")
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: "/x/ffmpeg")
    calls = []

    def script(*outs, rc=0, timed_out=False, memory=False):
        outs = list(outs)

        async def child(be, rd, label, cmd, args, env, **kw):
            calls.append((label, args))
            o = outs.pop(0) if outs else None
            if o is not None:
                with open(args[-1], "wb") as f:
                    f.write(o)
            return NS(rc=rc, timed_out=timed_out, memory=memory)
        monkeypatch.setattr(trun, "child", child)
        return calls
    return script


async def test_pass_through_needs_no_backend_or_pin(monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: None)
    monkeypatch.setattr(pins, "require", lambda n: (_ for _ in ()).throw(AssertionError("pin")))
    for b in (png(8000, 8000, 100), JPG, b"RIFF\0\0\0\0WEBPx" + b"0" * 10, JPG + b"0" * (imgconv.MAX_OUT - len(JPG))):
        out, mime = await imgconv.normalise(b)
        assert out is b and mime == imgconv.sniff(b)


@pytest.mark.parametrize("b,tok", [(b"\0\0\0\0", "image_type"), (b"\0\0\0\x18ftypheic", "image_type"), (b"\0\0\0\x18ftypavif", "image_type"),
                                   (b"GIF89a" + b"0" * (imgconv.MAX_IN + 1), "too_large")])
async def test_refusals_before_any_child(b, tok, monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: (_ for _ in ()).throw(AssertionError("backend")))
    with pytest.raises(ToolErr) as e:
        await imgconv.normalise(b)
    assert e.value.token == tok


async def test_no_backend_for_conversion(monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: None)
    for b in (b"GIF89a....", png(8001, 10)):
        with pytest.raises(ToolErr) as e:
            await imgconv.normalise(b)
        assert e.value.token == "sandbox_unavailable"


async def test_not_installed_pin(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    trun.root(tmp_path / "data")
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: (_ for _ in ()).throw(ToolErr("not_installed:ffmpeg")))
    with pytest.raises(ToolErr) as e:
        await imgconv.normalise(b"GIF89a....")
    assert e.value.token == "not_installed:ffmpeg"


async def test_gif_converts_to_png_attempt1(fake):
    calls = fake(PNG + b"small")
    out, mime = await imgconv.normalise(b"GIF89a....")
    assert mime == "image/png" and out == PNG + b"small" and len(calls) == 1
    assert calls[0][0] == "tool.image.ff" and "gif" in calls[0][1] and calls[0][1][-1].endswith("/out.png")


async def test_jpeg_source_oversize_uses_jpeg_then_fallback(fake):
    big = JPG + b"0" * imgconv.MAX_OUT
    calls = fake(big, JPG + b"ok")
    out, mime = await imgconv.normalise(big)
    assert mime == "image/jpeg" and out == JPG + b"ok" and len(calls) == 2
    assert "min(2048,iw)" in " ".join(calls[0][1]) and "min(1568,iw)" in " ".join(calls[1][1]) and calls[1][1][-1].endswith("/out.jpg")


async def test_png_too_big_falls_back_to_jpeg_and_then_too_large(fake):
    huge = PNG + b"0" * imgconv.MAX_OUT
    calls = fake(huge, JPG + b"ok")
    out, mime = await imgconv.normalise(b"GIF89a....")
    assert mime == "image/jpeg" and calls[0][1][-1].endswith("/out.png") and calls[1][1][-1].endswith("/out.jpg")
    fake(huge, JPG + b"0" * imgconv.MAX_OUT)
    with pytest.raises(ToolErr) as e:
        await imgconv.normalise(b"GIF89a....")
    assert e.value.token == "image_too_large"


@pytest.mark.parametrize("kw,outs", [(dict(rc=1), [PNG + b"x"]), (dict(timed_out=True), [PNG + b"x"]), (dict(memory=True), [PNG + b"x"]),
                                     (dict(), [b"GIF89a-not-png"]), (dict(), [None]), (dict(), [JPG])])  # wrong magic for the png attempt
async def test_child_failures(fake, kw, outs):
    fake(*outs, **kw)
    with pytest.raises(ToolErr) as e:
        await imgconv.normalise(b"GIF89a....")
    assert e.value.token == "image_convert_failed"


async def test_log_has_no_names(fake):
    fake(PNG + b"s")
    logs = []
    await imgconv.normalise(b"GIF89a....", NS(write_log=lambda *a, **k: logs.append((a, k))))
    (a, k), = logs
    assert a[:2] == ("tools", "tools.image_norm") and k["path"] == "ff" and k["src_mime"] == "image/gif" and k["error"] == ""


# ---- real ffmpeg child under the generated sandbox profile (probe P-IM2 cases)
def _real(sbx):
    if pins.verify("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")


def _chunk(t, d):
    return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))


def _png(w, h, color=0):
    z, row = zlib.compressobj(9), b"\0" + bytes([color]) * w  # streamed: a 20000x20000 header must not cost 400 MB here
    body = b"".join(z.compress(row) for _ in range(h)) + z.flush()
    return PNG + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + _chunk(b"IDAT", body) + _chunk(b"IEND", b"")


def _bmp(w, h):  # 24-bit, rows padded to 4 bytes
    stride = (w * 3 + 3) & ~3
    return (b"BM" + struct.pack("<IHHI", 54 + stride * h, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, stride * h, 2835, 2835, 0, 0)
            + (b"\x80" * (w * 3) + b"\0" * (stride - w * 3)) * h)


async def _norm(tmp_path, b):
    trun.root(tmp_path / "data")
    return await imgconv.normalise(b)


async def test_real_bmp_and_big_png(tmp_path, sbx):
    _real(sbx)
    out, mime = await _norm(tmp_path, _bmp(3000, 20))
    assert mime == "image/png" and out[:8] == PNG and struct.unpack(">II", out[16:24]) == (2048, 14)
    out, mime = await _norm(tmp_path, _png(9000, 40))  # over the PNG pass-through side limit
    assert mime == "image/png" and struct.unpack(">II", out[16:24])[0] == 2048


async def test_real_decoder_whitelist_refuses_wrong_format(tmp_path, sbx, monkeypatch):
    _real(sbx)
    with pytest.raises(ToolErr) as e:  # PNG bytes forced through the gif demuxer: the format whitelist refuses them
        monkeypatch.setattr(imgconv, "sniff", lambda b: "image/gif")
        await _norm(tmp_path, _png(10, 10) + b"0" * imgconv.MAX_OUT)
    assert e.value.token == "image_convert_failed"


async def test_real_pixel_bomb_refused(tmp_path, sbx):
    _real(sbx)
    with pytest.raises(ToolErr) as e:
        await _norm(tmp_path, _png(20000, 20000))
    assert e.value.token == "image_convert_failed"


async def test_png_attempt_killed_by_size_cap_falls_back_to_jpeg(fake, monkeypatch):
    calls = []

    async def child(be, rd, label, cmd, args, env, **kw):
        calls.append(args[-1])
        if args[-1].endswith("out.png"):
            return NS(rc=1, timed_out=False, memory=False)  # RLIMIT_FSIZE kill
        Path(args[-1]).write_bytes(JPG + b"ok")
        return NS(rc=0, timed_out=False, memory=False)
    monkeypatch.setattr(trun, "child", child)
    out, mime = await imgconv.normalise(b"BM" + b"0" * 20)
    assert mime == "image/jpeg" and [c.rsplit("/", 1)[1] for c in calls] == ["out.png", "out.jpg"]



def test_mif1_with_avif_compatible_brand_is_avif():
    from core.tools_builtin import imgconv
    avif = (24).to_bytes(4, "big") + b"ftypmif1" + b"\0\0\0\0" + b"miafavif" + b"0" * 20
    heic = (24).to_bytes(4, "big") + b"ftypmif1" + b"\0\0\0\0" + b"heicmiaf" + b"0" * 20
    assert imgconv.sniff(avif) == "image/avif" and imgconv.sniff(heic) == "image/heic"
