"""analysis_code workspace child (spec 3.5.5): read-only tree/read/search over a parked tree. stdin: one JSON line
{"kind": action, "input": rel path or "", "extra": {"root", "query", "start_line", "max_chars"}}; stdout: last line JSON."""
import json
import os
import stat
import sys

SKIP = {".git", "node_modules", ".venv", "__pycache__"}
MAX_ENT, MAX_FILE, MAX_FILES, MAX_TOTAL, MAX_HITS = 2000, 1 << 20, 5000, 50 << 20, 200


def fail(tok):
    print(json.dumps({"ok": False, "error": tok}))
    sys.exit(0)


def resolve(root, rel):
    """Walk component by component: any symlink on the way is refused (no escape out of the tree)."""
    p = root
    for c in [x for x in rel.split("/") if x]:
        if c in ("..", "."):
            fail("bad_path")
        p = os.path.join(p, c)
        try:
            st = os.lstat(p)
        except OSError:
            fail("file_not_found")
        if stat.S_ISLNK(st.st_mode):
            fail("bad_path")
    return p


def walk(top):
    for d, dirs, files in os.walk(top, followlinks=False):
        dirs[:] = sorted(x for x in dirs if x not in SKIP and not os.path.islink(os.path.join(d, x)))
        yield d, sorted(files)


def regular(p):
    try:
        st = os.lstat(p)
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def read_file(p, cap):
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            fail("file_not_found")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(cap)
    finally:
        os.close(fd)


def main():
    q = json.loads(sys.stdin.readline())
    act, rel, x = q["kind"], q["input"], q["extra"]
    root = os.path.realpath(x["root"])
    top = resolve(root, rel)
    if act == "tree":
        if not os.path.isdir(top):
            fail("not_a_directory")
        out = []
        for d, files in walk(top):
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if n in SKIP:
                    continue
                st = os.lstat(p)
                t = "d" if stat.S_ISDIR(st.st_mode) else "f" if stat.S_ISREG(st.st_mode) else "l" if stat.S_ISLNK(st.st_mode) else "o"
                if len(out) >= MAX_ENT:
                    break
                out.append(f"{t} {st.st_size if t == 'f' else 0} {os.path.relpath(p, root)}")
            if len(out) >= MAX_ENT:
                break
        out = sorted(set(out), key=lambda s: s.split(" ", 2)[2])[:MAX_ENT]
        return "\n".join(out)
    if act == "read":
        st = regular(top)
        if st is None:
            fail("file_not_found")
        if st.st_size > MAX_FILE:
            fail("too_large")
        b = read_file(top, MAX_FILE + 1)
        if b"\0" in b[:8192]:
            fail("binary_file")
        lines = b.decode("utf-8", "replace").splitlines()
        s, cap, out, n = max(1, int(x.get("start_line") or 1)), int(x.get("max_chars") or 20000), [], 0
        for i in range(s - 1, len(lines)):
            ln = f"{i + 1}: {lines[i]}"
            if n + len(ln) + 1 > cap:
                break
            out.append(ln)
            n += len(ln) + 1
        return "\n".join(out)
    if act == "search":
        needle, hits, files, total = x["query"].lower(), [], 0, 0
        scan = [top] if os.path.isfile(top) else None
        for d, fs in ([(os.path.dirname(top), [os.path.basename(top)])] if scan else walk(top)):
            for n in fs:
                p = os.path.join(d, n)
                st = regular(p)
                if st is None or st.st_size > MAX_FILE:
                    continue
                files += 1
                total += st.st_size
                if files > MAX_FILES or total > MAX_TOTAL:
                    return "\n".join(hits)
                try:
                    b = read_file(p, MAX_FILE)
                except OSError:
                    continue
                if b"\0" in b[:8192]:
                    continue
                for i, ln in enumerate(b.decode("utf-8", "replace").splitlines(), 1):
                    if needle in ln.lower():
                        hits.append(f"{os.path.relpath(p, root)}:{i}: {ln[:200]}")
                        if len(hits) >= MAX_HITS:
                            return "\n".join(hits)
        return "\n".join(hits)
    fail("bad_action")


try:
    print(json.dumps({"ok": True, "text": main()}))
except SystemExit:
    raise
except Exception:
    fail("scan_failed")
