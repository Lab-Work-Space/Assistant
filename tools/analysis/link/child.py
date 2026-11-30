"""Sandboxed extractor (stdlib only, python -I -S -B, no network). stdin: {"kind": html|text, "input": path, "extra": {...}}."""
import codecs
import json
import re
import sys
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

DROP = {"script", "style", "noscript", "template", "svg", "iframe", "object", "canvas"}
BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
         "footer", "nav", "main", "aside", "blockquote", "pre", "hr", "dt", "dd", "form", "figure", "figcaption"}
CS = re.compile(rb"""charset\s*=\s*["']?([A-Za-z0-9_.:-]+)""", re.I)


def decode(b: bytes) -> str:
    m = CS.search(b[:2048])
    enc = "utf-8"
    if m:
        try:
            enc = codecs.lookup(m.group(1).decode("ascii")).name
        except (LookupError, UnicodeError):
            pass
    return b.decode(enc, "replace")


class X(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self.links, self.title, self.meta = base, [], [], "", []
        self.skip, self.depth, self.head, self.in_title = None, 0, False, False
        self.bot_check = False

    def handle_starttag(self, tag, attrs):
        if self.skip:
            self.depth += tag == self.skip
            return
        if tag == "script" and "/cdn-cgi/challenge-platform/" in str(dict(attrs).get("src") or ""):
            self.bot_check = True  # Cloudflare bot check page, not the site's content
        if tag in DROP:
            self.skip, self.depth = tag, 1
            return
        if tag == "head":
            self.head = True
        elif tag == "body":
            self.head = False
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "meta" and (str(a.get("name", "")).lower() == "description" or str(a.get("property", "")).lower() == "og:title"):
            self.meta.append(str(a.get("content") or "")[:1000])
        elif tag == "a" and a.get("href") and len(self.links) < 200:
            try:
                u = urljoin(self.base, str(a["href"]).strip())
                if urlsplit(u).scheme in ("http", "https"):
                    self.links.append(u)
            except ValueError:
                pass
        if tag in BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.depth -= 1
                if self.depth <= 0:
                    self.skip = None
            return
        if tag == "title":
            self.in_title = False
        elif tag == "head":
            self.head = False
        if tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, d):
        if self.skip:
            return
        if self.in_title:
            self.title += d
        elif not self.head:
            self.out.append(d)


def squash(s: str) -> str:
    lines = [re.sub(r"[ \t\r\f\v ]+", " ", ln).strip() for ln in s.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def main():
    req = json.loads(sys.stdin.readline())
    ex = req.get("extra") or {}
    with open(req["input"], "rb") as f:
        raw = f.read(4 << 20)
    s = decode(raw)
    title, links, bot = "", [], False
    if req["kind"] == "html":
        p = X(ex.get("final_url", ""))
        p.feed(s)
        p.close()
        title, links, bot = squash(p.title)[:300], p.links, p.bot_check
        s = "\n".join(m for m in p.meta if m) + "\n" + "".join(p.out)
    text = squash(s)
    off, mc = int(ex.get("offset", 0)), int(ex.get("max_chars", 12000))
    sl = text[off:off + mc]
    print(json.dumps({"ok": True, "text": sl, "links": links,
                      "meta": {"bot_check": bot, "title": title, "total": len(text), "start": off, "end": min(off + mc, len(text))}}))


try:
    main()
except Exception:
    print(json.dumps({"ok": False, "error": "parse_failed"}))
