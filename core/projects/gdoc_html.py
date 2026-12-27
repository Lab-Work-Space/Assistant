"""Markdown -> HTML for the Google Docs import of project documents: Angsana New and the owner's sizes (2026-12-27).
The text comes from models, so every character is escaped here and only the tags below are ever written: no images, styles,
scripts or raw HTML pass through. Links are kept for https addresses only.
shortcut: a Markdown subset (headings, lists by indent, tables, fences, quotes, bold, italic, code, links); use a parser if documents need more."""
import re
from html import escape

_F = "font-family:'Angsana New';font-size:"
_S = {"h1": _F + "20pt;font-weight:bold", "h2": _F + "18pt;font-weight:bold", "h3": _F + "16pt;font-weight:normal",
      "h4": _F + "16pt;font-weight:normal", "p": _F + "16pt", "b": _F + "16pt;font-weight:bold"}
_HEAD = re.compile(r" {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"(\s*)(?:([-*+])|(\d{1,9})[.)])\s+(.*)$")
_RULE = re.compile(r" {0,3}([-*_])(?:\s*\1){2,}\s*$")
_FENCE = re.compile(r" {0,3}(```|~~~)")
_SEP = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
# bounded lengths: hostile text cannot make the search slow
_INLINE = re.compile(r"`([^`\n]{1,500})`|!?\[([^\[\]\n]{0,300})\]\((https://[^\s()<>\"]{1,2000})\)|(https://[^\s<>\"|]+)|\*\*(?=\S)(.{1,1000}?)(?<=\S)\*\*|(?<![\w*])\*(?=[^\s*])([^*\n]{1,1000}?)(?<=\S)\*(?![\w*])")


def _inline(text: str) -> str:
    out, at = [], 0
    for m in _INLINE.finditer(text):
        out.append(escape(text[at:m.start()]))
        code, label, href, bare, bold, ital = m.groups()
        if code is not None:
            out.append(escape(code))
        elif href or bare:
            url = href or bare
            out.append(f'<a href="{escape(url)}">{escape(label or url)}</a>')
        elif bold is not None:
            out.append(f"<b>{_inline(bold)}</b>")
        else:
            out.append(f"<i>{escape(ital)}</i>")
        at = m.end()
    return "".join(out) + escape(text[at:])


def _tag(tag: str, body: str) -> str:
    return f'<{tag} style="{_S[tag]}"><span style="{_S[tag]}">{body}</span></{tag}>'


def _cells(line: str) -> list[str]:
    s = line.strip().removeprefix("|")
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _table(rows: list[list[str]]) -> str:
    n = max(len(r) for r in rows)
    out = ""
    for i, r in enumerate(rows):
        st = _S["b" if i == 0 else "p"]
        out += "<tr>" + "".join(f'<td style="border:1px solid #000;padding:4px"><span style="{st}">{_inline(c)}</span></td>' for c in r + [""] * (n - len(r))) + "</tr>"
    return f'<table style="border-collapse:collapse">{out}</table>'


def to_html(md: str) -> str:
    lines, out, para, lists, i = md.replace("\r\n", "\n").split("\n"), [], [], [], 0

    def flush():
        if para:
            out.append(_tag("p", "<br>".join(_inline(x) for x in para)))
            para.clear()

    def close(indent=-1):
        while lists and lists[-1][0] > indent:
            out.append(f"</{lists.pop()[1]}>")

    while i < len(lines):
        ln = lines[i]
        i += 1
        if f := _FENCE.match(ln):
            flush()
            close()
            body = []
            while i < len(lines) and not lines[i].lstrip().startswith(f[1]):
                body.append(escape(lines[i]).replace("  ", "&nbsp; "))
                i += 1
            i += 1
            out.append(_tag("p", "<br>".join(body)))
        elif not ln.strip():
            flush()
        elif h := _HEAD.match(ln):
            flush()
            close()
            out.append(_tag(f"h{min(len(h[1]), 4)}", _inline(h[2])))
        elif _RULE.match(ln):
            flush()
            close()
            out.append("<hr>")
        elif "|" in ln and i < len(lines) and "|" in lines[i] and _SEP.match(lines[i]):
            flush()
            close()
            rows = [_cells(ln)]
            i += 1
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            out.append(_table(rows))
        elif m := _ITEM.match(ln):
            flush()
            indent, kind = len(m[1].expandtabs(4)), "ul" if m[2] else "ol"
            close(indent)
            if lists and lists[-1] != (indent, kind) and lists[-1][0] == indent:
                close(indent - 1)
            if not lists or lists[-1][0] < indent:
                lists.append((indent, kind))
                out.append(f'<ol start="{int(m[3])}">' if kind == "ol" else "<ul>")
            out.append(f'<li style="{_S["p"]}"><span style="{_S["p"]}">{_inline(m[4])}</span></li>')
        else:
            if not ln.startswith((" ", "\t")):
                close()
            para.append(ln.strip().removeprefix(">").strip())
    flush()
    close()
    return f'<html><head><meta charset="utf-8"></head><body style="{_S["p"]}">' + "\n".join(out) + "</body></html>"
