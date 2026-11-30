"""analysis_pdf parse child (TASK-061 wave 4). Run as `python -I -S -B child.py` in the sandbox.
stdin: one JSON line {"kind": "pdf", "input": "", "extra": {root, rel, page_start, page_end, want}}; last stdout line: JSON.
kind "pdf_images" (OCR, G063-04): extra adds `work`; writes the largest image of up to OCR_PAGES textless pages there.
Never prints exception text, only fixed tokens."""
import io
import json
import os
import stat
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES, MAX_PAGES = 20 << 20, 50
OCR_PAGES, MAX_RAW, MAX_IMG = 3, 64 << 20, 20 << 20


def read_file(root: str, rel: str) -> bytes:
    """No-follow walk from `root`; regular file only."""
    parts = rel.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for p in parts[:-1]:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nfd
        ffd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(ffd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError
        b = f.read(MAX_BYTES + 1)
    if len(b) > MAX_BYTES:
        raise OverflowError
    return b


def _open(x: dict):
    """-> (reader, None) or (None, error result). Shared by both kinds."""
    try:
        data = read_file(x["root"], x["rel"])
    except OverflowError:
        return None, {"ok": False, "error": "too_large"}
    except OSError:
        return None, {"ok": False, "error": "not_found"}
    if b"%PDF-" not in data[:1024]:
        return None, {"ok": False, "error": "unsupported_type"}
    sys.path.insert(0, os.path.join(HERE, "vendor"))
    try:
        from pypdf import PdfReader
        from pypdf import _configuration as cfg
        # G063-04: never rely on defaults. No jbig2dec subprocess, and Flate output is bounded below the 75 MB default.
        cfg.overwrite_configuration(jbig2dec_binary=None, zlib_maximum_output_length=MAX_RAW + 1)
        r = PdfReader(io.BytesIO(data), strict=False)
        if r.is_encrypted:
            try:
                ok = r.decrypt("") != 0
            except Exception:  # wrong password or missing crypto library
                ok = False
            if not ok:
                return None, {"ok": False, "error": "pdf_encrypted"}
        len(r.pages)  # force the page tree parse here, so a broken file is pdf_invalid
        return r, None
    except Exception:
        return None, {"ok": False, "error": "pdf_invalid"}


def work(x: dict) -> dict:
    r, err = _open(x)
    if err:
        return err
    try:
        total = len(r.pages)
        a = max(1, int(x["page_start"]))
        b = min(total, int(x["page_end"]), a + MAX_PAGES - 1)
        out, n, read = [], 0, 0
        for i in range(a - 1, b):
            t = r.pages[i].extract_text() or ""
            out.append(t)
            n += len(t) + 1
            read += 1
            if n >= x["want"]:
                break
        title = None
        try:
            title = (r.metadata.title or None) if r.metadata else None
        except Exception:
            pass
        return {"ok": True, "text": "\n".join(out), "pages_total": total, "pages_read": read, "page_from": a,
                "last_page": a + read - 1, "title": title and str(title)[:200]}
    except Exception:
        return {"ok": False, "error": "pdf_invalid"}


def _images(res):
    """Image XObjects of a resources dict, then Form XObjects one level deep."""
    xo = (res or {}).get("/XObject")
    xo = xo.get_object() if xo is not None else {}
    for k in list(xo)[:200]:
        o = xo[k].get_object()
        st = o.get("/Subtype")
        if st == "/Image":
            yield o
        elif st == "/Form":
            sub = (o.get("/Resources") or {})
            sub = sub.get_object() if hasattr(sub, "get_object") else sub
            inner = sub.get("/XObject")
            inner = inner.get_object() if inner is not None else {}
            for k2 in list(inner)[:200]:
                o2 = inner[k2].get_object()
                if o2.get("/Subtype") == "/Image":
                    yield o2


def _png(raw: bytes, w: int, h: int, n: int, bpc: int) -> bytes:
    stride = (w * n * bpc + 7) // 8
    body = b"".join(b"\0" + raw[i * stride:(i + 1) * stride] for i in range(h))

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, bpc, 0 if n == 1 else 2, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(body, 6)) + ch(b"IEND", b""))


def _num(o, k, default=None):
    v = o.get(k, default)
    v = v.get_object() if hasattr(v, "get_object") else v
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def extract_raw(img, w, h):
    """No filter or sole FlateDecode with DeviceGray/DeviceRGB/ICCBased N in {1,3} at 8 bpc (1 for gray or ImageMask)."""
    mask = img.get("/ImageMask") is True
    bpc = 1 if mask else _num(img, "/BitsPerComponent")
    cs = img.get("/ColorSpace")
    cs = cs.get_object() if hasattr(cs, "get_object") else cs
    if mask:
        n = 1
    elif cs == "/DeviceGray":
        n = 1
    elif cs == "/DeviceRGB":
        n = 3
    elif isinstance(cs, list) and len(cs) == 2 and cs[0] == "/ICCBased":
        n = _num(cs[1].get_object(), "/N")  # from the stream dict; the profile is never decoded
    else:
        return "unsupported_image"
    if n not in (1, 3) or not (bpc == 8 or (bpc == 1 and n == 1)):
        return "unsupported_image"
    stride = (w * n * bpc + 7) // 8
    if stride * h > MAX_RAW:
        return "too_large"
    try:
        d = img.get_data()
    except Exception:
        return "unsupported_image"
    if len(d) != stride * h:
        return "unsupported_image"
    out = _png(d, w, h, n, bpc)
    return ("png", out) if len(out) <= MAX_IMG else "too_large"


def pick(img):
    """-> (ext, bytes) or a skip token. The filter is read from the dict before any decode (G063-04): sole DCT or CCITT give the
    stream bytes, sole Flate or none gives a PNG. JBIG2, JPX, filter arrays, DCT behind other filters, Indexed, CMYK: unsupported."""
    f, w, h = img.get("/Filter"), _num(img, "/Width"), _num(img, "/Height")
    if not w or not h or w > 100000 or h > 100000 or not (f is None or isinstance(f, str)):
        return "unsupported_image"
    if f is None or f == "/FlateDecode":
        return extract_raw(img, w, h)
    magic = {"/DCTDecode": ("jpg", (b"\xff\xd8\xff",)), "/CCITTFaxDecode": ("tif", (b"II*\0", b"MM\0*"))}.get(f)
    if magic is None:
        return "unsupported_image"
    d = img.get_data()  # both filters return the stream as is (CCITT wrapped in a TIFF header)
    if len(d) > MAX_IMG:
        return "too_large"
    return (magic[0], d) if d.startswith(magic[1]) else "unsupported_image"


def ocr_images(x: dict) -> dict:
    r, err = _open(x)
    if err:
        return err
    try:
        total = len(r.pages)
        a = max(1, int(x["page_start"]))
        b = min(total, int(x["page_end"]), a + MAX_PAGES - 1)
        rows, last = [], None
        for i in range(a - 1, b):
            if len(rows) >= OCR_PAGES:
                last = i + 1  # first page not scanned: the host tells the model to continue from here
                break
            pg = r.pages[i]
            try:
                if (pg.extract_text() or "").strip():
                    continue
                res = pg.get("/Resources")
                imgs = list(_images(res.get_object() if res is not None else None))
                if not imgs:
                    rows.append({"page": i + 1, "skip": "no_image"})
                    continue
                best = max(imgs, key=lambda o: (_num(o, "/Width") or 0) * (_num(o, "/Height") or 0))
                got = pick(best)
            except Exception:
                got = "unsupported_image"
            if isinstance(got, str):
                rows.append({"page": i + 1, "skip": got})
                continue
            name = f"p{i + 1}.{got[0]}"
            fd = os.open(os.path.join(x["work"], name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(got[1])
            rows.append({"page": i + 1, "file": name})
        return {"ok": True, "pages_total": total, "ocr": rows, "next_page": last}
    except Exception:
        return {"ok": False, "error": "pdf_invalid"}


if __name__ == "__main__":
    try:
        req = json.loads(sys.stdin.readline())
        res = (ocr_images if req["kind"] == "pdf_images" else work)(req["extra"])
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
