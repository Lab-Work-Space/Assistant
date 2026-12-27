"""Project documents for Google Docs: the owner's font and sizes (2026-12-27), and nothing but our own tags."""
import re
import time
from html.parser import HTMLParser

import pytest

from core.projects.gdoc_html import to_html


class Tags(HTMLParser):
    def __init__(self, src):
        super().__init__()
        self.seen, self.open, self.text = [], [], ""
        self.feed(src)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.seen.append((tag, dict(attrs)))
        if tag not in ("br", "hr", "meta"):
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag

    def handle_data(self, d):
        self.text += d


def style(src, tag):
    return next(a["style"] for t, a in Tags(src).seen if t == tag)


@pytest.mark.parametrize("md,tag,size,bold", [("# x", "h1", 20, True), ("## x", "h2", 18, True), ("### x", "h3", 16, False),
                                              ("#### x", "h4", 16, False), ("###### x", "h4", 16, False), ("x", "p", 16, None)])
def test_font_and_sizes(md, tag, size, bold):
    st = style(to_html(md), tag)
    assert "'Angsana New'" in st and f"font-size:{size}pt" in st
    assert bold is None or f"font-weight:{'bold' if bold else 'normal'}" in st


EVIL = """# <script>alert(1)</script>
<img src=x onerror=alert(1)> <style>p{}</style> </span></p></body>
[a](javascript:alert(1)) [b](https://x.co/"onclick="y) ![pic](https://evil.co/t.png) [c](data:text/html,x)
| <iframe> | b |
|---|---|
| **<b onclick=1>** | `</td>` |
- <a href="http://z">z</a>
```
</p><script>
"""


def test_only_our_tags_and_https_links():
    t = Tags(to_html(EVIL))
    assert {n for n, _ in t.seen} <= {"html", "head", "meta", "body", "h1", "p", "span", "a", "b", "i", "br", "table", "tr", "td", "ul", "ol", "li", "hr"}
    for n, a in t.seen:
        assert set(a) <= ({"href"} if n == "a" else {"charset"} if n == "meta" else {"start"} if n == "ol" else {"style"}), (n, a)
        assert n != "a" or re.fullmatch(r"https://[^\s\"<>]+", a["href"])
    assert t.open == [] and "<script>alert(1)</script>" in t.text and "onerror=alert(1)" in t.text


def test_text_survives_and_structure():
    t = Tags(to_html("intro **หนา** a*b*c 2 * 3 * 4\n- ก\n  - ข\n- ค\n\n3. สาม\n4. สี่\n\n| a\\|b | c |\n|:--|--:|\n| 1 |\n\n> คำพูด\n---\nจบ"))
    for s in ("intro ", "หนา", "a*b*c 2 * 3 * 4", "ก", "ข", "ค", "สาม", "สี่", "a|b", "คำพูด", "จบ"):
        assert s in t.text
    names = [n for n, _ in t.seen]
    assert (names.count("ul"), names.count("ol"), names.count("li"), names.count("td"), names.count("hr")) == (2, 1, 5, 4, 1)
    assert next(a for n, a in t.seen if n == "ol") == {"start": "3"}


@pytest.mark.parametrize("line", ["**a " * 5000, "`" * 20000, "[" * 20000, "|" * 20000 + "\n" + "|-" * 10000, "- " * 10000, "*a" * 10000, "- " + " " * 20000 + "x"])
def test_hostile_lines_are_fast(line):
    t0 = time.monotonic()
    to_html(line)
    assert time.monotonic() - t0 < 5
