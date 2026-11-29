"""analysis_pdf parse child (TASK-061 wave 4). Run as `python -I -S -B child.py` in the sandbox.
stdin: one JSON line {"kind": "pdf", "input": "", "extra": {root, rel, page_start, page_end, want}}; last stdout line: JSON.
Never prints exception text, only fixed tokens."""
import io
import json
import os
import stat
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES, MAX_PAGES = 20 << 20, 50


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


def work(x: dict) -> dict:
    try:
        data = read_file(x["root"], x["rel"])
    except OverflowError:
        return {"ok": False, "error": "too_large"}
    except OSError:
        return {"ok": False, "error": "not_found"}
    if b"%PDF-" not in data[:1024]:
        return {"ok": False, "error": "unsupported_type"}
    sys.path.insert(0, os.path.join(HERE, "vendor"))
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data), strict=False)
        if r.is_encrypted:
            try:
                ok = r.decrypt("") != 0
            except Exception:  # wrong password or missing crypto library
                ok = False
            if not ok:
                return {"ok": False, "error": "pdf_encrypted"}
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


if __name__ == "__main__":
    try:
        res = work(json.loads(sys.stdin.readline())["extra"])
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
