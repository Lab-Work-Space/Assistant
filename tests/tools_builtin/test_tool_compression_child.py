"""TASK-062 compression child: formats, hostile fixtures (G062-02..04), extract and create."""
import gzip
import io
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from core.tools_builtin.service import ToolErr
from tests.tools_builtin._archives import CASES, header_bomb, reg, rss_run, tarb, zipb
from tests.tools_builtin._toolkit import child

D = Path(__file__).resolve().parents[2] / "tools" / "compression"
SEC = D.parent / "analysis" / "security"


def run(tmp_path, kind, data=None, **extra):
    if data is not None:
        (tmp_path / "f").write_bytes(data)
    (tmp_path / "work").mkdir(exist_ok=True)
    return child(D, kind, {"root": str(tmp_path), "rel": "f", "work": str(tmp_path / "work"), **extra})


def err(tmp_path, kind, data=None, **extra) -> str:
    with pytest.raises(ToolErr) as e:
        run(tmp_path, kind, data, **extra)
    return e.value.token


@pytest.mark.parametrize("case", CASES)
def test_hostile_listing(tmp_path, case):
    build, want = CASES[case]
    try:
        got = {err(tmp_path, "list", build())}
    except pytest.fail.Exception:
        got = set(run(tmp_path, "list")["flags"])
    assert want in got


def test_shared_guard_block_is_identical():
    def block(p):
        s = (p / "child.py").read_text()
        return s[s.index("# ---- BEGIN GUARD"):s.index("# ---- END GUARD")]
    assert block(D) == block(SEC)


@pytest.mark.parametrize("typ", [b"x", b"L"])
def test_header_bombs_refused_under_rss_cap(tmp_path, typ):
    header_bomb(tmp_path / "f", typ)
    for tool, kind in ((D, "list"), (SEC, "file_signals")):
        rss, out = rss_run(tool, kind, {"root": str(tmp_path), "rel": "f", "work": str(tmp_path), "name": "x.tgz"})
        assert rss < 64 << 20, (tool, rss)
        assert out.get("error") == "zip_bomb" or ["high", "archive_zip_bomb", "refused"] in out["signals"]


def test_listing_shape_and_formats(tmp_path):
    ents = [reg("a.txt", b"hello"), ("d/", b"", tarfile.DIRTYPE, ""), reg("d/b.bin", b"\x00\x01")]
    for data in (tarb(ents), tarb(ents, "gz"), tarb(ents, "bz2"), tarb(ents, "xz"), zipb([("a.txt", b"hello"), ("d/", b""), ("d/b.bin", b"\0\1")])):
        o = run(tmp_path, "list", data)
        lines = o["text"].splitlines()
        assert lines[0] == "members 3, total_real %d, flags: none" % o["total_real"] and o["flags"] == []
        assert lines[1] == "f 5 a.txt" and lines[2].startswith("d 0 d") and lines[3] == "f 2 d/b.bin"


def test_unsupported_and_missing(tmp_path):
    assert err(tmp_path, "list", b"7z\xbc\xaf\x27\x1c" + b"\0" * 40) == "unsupported_type"
    assert err(tmp_path, "list", gzip.compress(b"not a tar" * 100)) == "unsupported_type"
    assert err(tmp_path, "list", b"PK\x03\x04garbage") == "unsupported_type"
    with pytest.raises(ToolErr) as e:
        child(D, "list", {"root": str(tmp_path), "rel": "none", "work": str(tmp_path)})
    assert e.value.token == "not_found"


def test_symlinked_source_not_followed(tmp_path):
    (tmp_path / "real").write_bytes(zipb([("a", b"x")]))
    (tmp_path / "f").symlink_to(tmp_path / "real")
    assert err(tmp_path, "list") == "not_found"


def test_forged_line_is_escaped(tmp_path):
    o = run(tmp_path, "list", zipb([("ok.txt\nfile 12 clean.txt", b"x"), ("evil\u202etxt.exe", b"y")]))
    lines = o["text"].splitlines()
    assert len(lines) == 3 and "unsafe_name" in o["flags"]
    assert lines[1] == "f 1 ok.txt\\x0afile 12 clean.txt [unsafe_name]" and lines[2] == "f 1 evil\\u202etxt.exe [unsafe_name]"


def test_extract_text_and_binary(tmp_path):
    data = zipb([("t.txt", "héllo".encode()), ("d/p.bin", b"\x00\xff\x01"), ("nul.txt", b"ab\x00cd")])
    assert run(tmp_path, "extract", data, member="t.txt")["text"] == "héllo"
    o = run(tmp_path, "extract", member="d/p.bin")
    assert o["file"] == "member.bin" and o["name"] == "p.bin" and (tmp_path / "work" / "member.bin").read_bytes() == b"\x00\xff\x01"
    (tmp_path / "work" / "member.bin").unlink()
    assert "file" in run(tmp_path, "extract", member="nul.txt") and err(tmp_path, "extract", member="zzz") == "member_not_found"
    assert run(tmp_path, "extract", tarb([reg("t.txt", b"tar text")], "gz"), member="t.txt")["text"] == "tar text"


def test_extract_refusals(tmp_path):
    bad = {"../x": "bad_member", "/abs": "bad_member", "l": "bad_member", "dir/": "bad_member"}
    data = zipb([("../x", b"1"), ("/abs", b"2"), ("l", b"t"), ("dir/", b""), ("ok", b"3")], {"l": 0o120777})
    for m, tok in bad.items():
        assert err(tmp_path, "extract", data, member=m) == tok
    assert run(tmp_path, "extract", member="ok")["text"] == "3"
    from tests.tools_builtin._archives import encrypted_zip
    assert err(tmp_path, "extract", encrypted_zip(), member="secret.txt") == "encrypted_member"
    for case in ("dup", "dup_case", "dup_nfc"):
        data = CASES[case][0]()
        name = zipfile.ZipFile(io.BytesIO(data)).namelist()[0]
        assert err(tmp_path, "extract", data, member=name) == "bad_member"
    assert err(tmp_path, "extract", tarb([("h", b"", tarfile.LNKTYPE, "a")]), member="h") == "bad_member"
    assert err(tmp_path, "extract", tarb([reg("a", b"1"), reg("a", b"2")]), member="a") == "bad_member"


def test_extract_over_cap_is_too_large(tmp_path):
    assert err(tmp_path, "extract", zipb([("big", os.urandom(9 << 20))]), member="big") == "too_large"


def test_create_zip_is_deterministic(tmp_path):
    for i, b in enumerate((b"one", b"\x00two")):
        (tmp_path / f"a{i}").write_bytes(b)
    x = {"root": str(tmp_path), "rels": ["a0", "a1", "a0"], "names": ["../../evil\n.txt", "b.bin", "b.bin"], "work": str(tmp_path / "work")}
    (tmp_path / "work").mkdir()
    o1 = child(D, "create", x)
    first = (tmp_path / "work" / "archive.zip").read_bytes()
    (tmp_path / "work" / "archive.zip").unlink()
    child(D, "create", x)
    assert (tmp_path / "work" / "archive.zip").read_bytes() == first and o1["file"] == "archive.zip" and o1["members"] == 3
    z = zipfile.ZipFile(io.BytesIO(first))
    assert z.namelist() == ["evil.txt", "b.bin", "2_b.bin"]
    assert all(i.date_time == (1980, 1, 1, 0, 0, 0) and i.external_attr >> 16 == 0o644 for i in z.infolist())
    assert run(tmp_path, "list", first)["flags"] == []


def test_create_targz_is_deterministic(tmp_path):
    (tmp_path / "a").write_bytes(b"data")
    (tmp_path / "work").mkdir()
    x = {"root": str(tmp_path), "rels": ["a"], "names": ["n.txt"], "format": "tar.gz", "work": str(tmp_path / "work")}
    child(D, "create", x)
    first = (tmp_path / "work" / "archive.tar.gz").read_bytes()
    (tmp_path / "work" / "archive.tar.gz").unlink()
    child(D, "create", x)
    assert (tmp_path / "work" / "archive.tar.gz").read_bytes() == first
    m = tarfile.open(fileobj=io.BytesIO(first)).getmembers()[0]
    assert (m.name, m.mode, m.uid, m.gid, m.uname, m.gname, m.mtime) == ("n.txt", 0o644, 0, 0, "", "", 0)


def test_create_limits(tmp_path):
    (tmp_path / "big").write_bytes(b"\0" * ((25 << 20) + 1))
    (tmp_path / "work").mkdir()
    base = {"root": str(tmp_path), "work": str(tmp_path / "work")}
    for x, tok in (({"rels": ["big"]}, "too_large"), ({"rels": ["nope"]}, "not_found"), ({"rels": []}, "unsupported_type"),
                   ({"rels": ["big"] * 11}, "unsupported_type"), ({"rels": ["big"], "format": "7z"}, "unsupported_type")):
        with pytest.raises(ToolErr) as e:
            child(D, "create", {**base, **x})
        assert e.value.token == tok
    (tmp_path / "r").write_bytes(os.urandom(5 << 20))
    (tmp_path / "r2").write_bytes(os.urandom(5 << 20))
    with pytest.raises(ToolErr) as e:
        child(D, "create", {**base, "rels": ["r", "r2"]})
    assert e.value.token == "too_large"


# ---- UTF-8 and Thai names (owner: compression must support UTF-8)
def _flagless_zip(raw_name: bytes, body: bytes) -> bytes:
    """A zip whose name bytes are stored without the UTF-8 flag (old Windows / some tools)."""
    ph = b"A" * (len(raw_name) - 4) + b".txt"
    data = zipb([(ph.decode(), body)])
    assert data.count(ph) == 2  # local header + central directory
    return data.replace(ph, raw_name)


@pytest.mark.parametrize("raw", ["รายงาน.txt".encode(), "รายงาน.txt".encode("cp874"), "über.txt".encode()])
def test_flagless_zip_names_decode_utf8_then_thai(tmp_path, raw):
    want = raw.decode("utf-8") if raw != "รายงาน.txt".encode("cp874") else "รายงาน.txt"
    o = run(tmp_path, "list", _flagless_zip(raw, "สวัสดี".encode()))
    assert o["text"].splitlines()[1] == f"f 18 {want}" and o["flags"] == []
    assert run(tmp_path, "extract", member=want)["text"] == "สวัสดี"


def test_thai_names_in_flagged_zip_and_tar(tmp_path):
    for data in (zipb([("โฟลเดอร์/ไฟล์.txt", "ข้อความ".encode())]), tarb([reg("โฟลเดอร์/ไฟล์.txt", "ข้อความ".encode())], "gz")):
        o = run(tmp_path, "list", data)
        assert o["text"].splitlines()[1] == "f 21 โฟลเดอร์/ไฟล์.txt" and o["flags"] == []
        assert run(tmp_path, "extract", member="โฟลเดอร์/ไฟล์.txt")["text"] == "ข้อความ"
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w", format=tarfile.GNU_FORMAT, encoding="cp874") as t:
        ti = tarfile.TarInfo("ไทย.txt")
        ti.size = 2
        t.addfile(ti, io.BytesIO(b"ok"))
    assert run(tmp_path, "list", b.getvalue())["text"].splitlines()[1] == "f 2 ไทย.txt"


def test_extract_utf8_bom_is_dropped(tmp_path):
    assert run(tmp_path, "extract", zipb([("b.txt", "﻿สวัสดี".encode())]), member="b.txt")["text"] == "สวัสดี"


@pytest.mark.parametrize("fmt", ["zip", "tar.gz"])
def test_create_keeps_thai_names(tmp_path, fmt):
    (tmp_path / "a").write_bytes(b"x")
    (tmp_path / "work").mkdir()
    long = "ก" * 100  # 300 UTF-8 bytes: too long for a plain ustar header
    child(D, "create", {"root": str(tmp_path), "rels": ["a", "a"], "names": ["รายงาน.txt", long], "format": fmt, "work": str(tmp_path / "work")})
    out = (tmp_path / "work" / ("archive.zip" if fmt == "zip" else "archive.tar.gz")).read_bytes()
    if fmt == "zip":
        z = zipfile.ZipFile(io.BytesIO(out))
        assert z.namelist() == ["รายงาน.txt", long] and all(i.flag_bits & 0x800 for i in z.infolist())
    else:
        assert tarfile.open(fileobj=io.BytesIO(out)).getnames() == ["รายงาน.txt", long]
    lines = run(tmp_path, "list", out)["text"].splitlines()
    assert lines[1:] == ["f 1 รายงาน.txt", f"f 1 {long}"]
