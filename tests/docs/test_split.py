import hashlib
import time

from core.docs.embed import doc_text
from core.docs.split import PART_BYTES, PART_CHARS, one_line, split_page

TH = "ก"


def invariants(parts):
    for p in parts:
        assert 1 <= len(p.body) <= PART_CHARS and len(p.body.encode()) <= PART_BYTES and p.body.strip()
        assert p.hash == hashlib.sha256(doc_text(p.title, p.head, p.body).encode()).digest()
    assert len({(p.sec, p.n) for p in parts}) == len(parts)


def test_headings_and_paths():
    got = split_page("k", "Title", "intro\n\n# A\n## B\nbee\n\n# C#\nsee\n\n# Empty\n\n# A\nagain")
    assert [(p.head, p.body, p.n) for p in got] == [("Title", "intro", 0), ("A > B", "bee", 0), ("C#", "see", 0), ("A", "again", 0)]
    invariants(got)


def test_split_keeps_fences():
    code = "\n".join(f"line {i} " + "x" * 60 for i in range(100))
    got = split_page("k", "T", f"# H\n\n```python\n# not a heading\n\n{code}\n```\n\ntail\n")
    assert len(got) > 2 and {p.head for p in got} == {"H"}
    for p in got:
        assert sum(line.startswith("```") for line in p.body.split("\n")) % 2 == 0
    assert got[1].body.startswith("```python\n")
    assert all(f"line {i} " in "".join(p.body for p in got) for i in range(100))
    invariants(got)


def test_same_input_same_ids():
    text = "# A\n\n" + ("word " * 100 + "\n\n") * 20 + "# A\n\nmore"
    a, b = split_page("key", "T", text), split_page("key", "T", text)
    assert a == b and [p.n for p in a if p.sec == a[0].sec] == list(range(len(a) - 1))
    assert a[-1].head == "A" and a[-1].sec != a[0].sec
    other = split_page("key", "T", text + "\n\n# B\n\nnew")
    assert [(p.sec, p.n, p.hash) for p in other[:len(a)]] == [(p.sec, p.n, p.hash) for p in a]
    assert split_page("key2", "T", text)[0].page != a[0].page


def test_thai_part_stays_under_byte_limit():
    got = split_page("k", "T", TH * 6000)
    assert [len(p.body) for p in got][0] <= 2333 and "".join(p.body for p in got) == TH * 6000
    invariants(got)
    for text in ("a" * 9000, "```\n" + "a\n" * 4000, "~~~~\n" + TH * 9000):
        invariants(split_page("k", "T", text))
    invariants(split_page("k", "T", "Bearer x " * 2000))  # masking lengthens the text


def test_title_and_heading_are_one_line():
    got = split_page("k", "a\nb | c\u2028d\x1b", "# x\u2028# forged | y\u202e\nbody")
    assert len(got) == 1 and (got[0].title, got[0].head) == ("a b / c d", "x # forged / y")
    assert one_line(" a \r\n\t|b\x00 ") == "a /b"


def test_hostile_blocks_are_masked_quickly():
    for unit in ("\n", " \n", "\x00\n", "-----BEGIN PRIVATE KEY-----\n"):
        text = unit * (65536 // len(unit))
        t = time.process_time()
        split_page("k", "T", "a\n" + text + "b")
        assert time.process_time() - t < 2, repr(unit)  # without the guards: 0.7 s (keys) and 50 s (blank lines) per block


def test_secret_across_a_cut_is_masked():
    key = "sk-ant-api03-" + "A1b2C3d4" * 6
    got = split_page("k", "T", "a" * (PART_CHARS - 70) + " " + key + " end")
    assert "A1b2" not in "".join(p.body for p in got)
    pem = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 600 + "-----END PRIVATE KEY-----\n"
    got = split_page("k", "T", "x\n" * 8_100 + pem + "tail")  # straddles the 16 KiB masking block
    assert "QUJD" not in "".join(p.body for p in got)
