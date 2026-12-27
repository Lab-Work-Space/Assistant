"""doc_create PDF child (TASK-063-D, spec 8.4, G063-05, G063-08). Run as `python -I -B pdf_child.py` with the .venv-tools python in the sandbox.
stdin: one JSON line {"title": str, "blocks": [...], "out": <path in work/>}; last stdout line {"ok": true} or {"ok": false, "error": <token>}.
Only text, cell and table calls are used: no document metadata from user text and nothing that can carry links, scripts or embedded files.
Thai line wrap is our own (shaping does not break lines): break at spaces, U+200B and Thai cluster boundaries."""
import hashlib
import json
import os
import sys
import unicodedata
from datetime import datetime, timezone

from fpdf import FPDF

FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
MARGIN, BODY_PT, INDENT, CELL_LINES = 20.0, 12.0, 7.0, 28
SIZES = {1: 18.0, 2: 15.0, 3: 13.0, 4: 13.0}
# with the owner's Angsana New files (2026-12-27): title and H1 20 bold, H2 18 bold, H3, H4 and body 16; its glyphs are small, so lines are closer
OWNER = {"title": 20.0, "body": 16.0, "sizes": {1: 20.0, 2: 18.0, 3: 16.0, 4: 16.0}, "bold": (1, 2), "lead": 0.47}
PLAIN = {"title": 22.0, "body": BODY_PT, "sizes": SIZES, "bold": (1, 2, 3, 4), "lead": 0.62}
CLUSTER_MARKS = {0x0E31, *range(0x0E34, 0x0E3B), *range(0x0E47, 0x0E4F)}
NO_BEFORE = CLUSTER_MARKS | {0x0E30, 0x0E32, 0x0E33, 0x0E45, 0x0E46}
LEADING = range(0x0E40, 0x0E45)
ZWSP = chr(0x200B)
STRIP = {chr(0x200B), chr(0x200C), chr(0x200D)}


def thai(c: str) -> bool:
    return 0x0E01 <= ord(c) <= 0x0E5B


def can_break(a: str, b: str) -> bool:
    """Break opportunity between a and b (neither is a space): Thai cluster boundaries only."""
    return b != " " and (thai(a) or thai(b)) and ord(b) not in NO_BEFORE and ord(a) not in LEADING


def units(text: str) -> list[str]:
    """Split one paragraph into unbreakable units; spaces stay at the end of their unit, ZWSP is dropped."""
    out, cur = [], ""
    for i, c in enumerate(text):
        if c == ZWSP:
            out.append(cur)
            cur = ""
            continue
        cur += c
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if nxt and (c == " " and nxt != " " or c != " " and can_break(c, nxt)):
            out.append(cur)
            cur = ""
    return out + [cur] if cur else out


def split_long(pdf, u: str, w: float) -> list[str]:
    """A unit wider than the line (long URL or number): split by grapheme, marks stay with their base."""
    out, cur = [], ""
    for c in u:
        if cur and unicodedata.category(c) != "Mn" and pdf.get_string_width(cur + c) > w:
            out.append(cur)
            cur = ""
        cur += c
    return out + [cur] if cur else out


def wrap(pdf, text: str, w: float) -> list[str]:
    lines = []
    for para in "".join(c for c in text if c not in STRIP - {ZWSP}).split("\n"):
        cur = ""
        for u in units(para):
            for p in (split_long(pdf, u, w) if pdf.get_string_width(u.rstrip()) > w else [u]):
                if cur and pdf.get_string_width((cur + p).rstrip()) > w:
                    lines.append(cur.rstrip())
                    cur = ""
                cur += p
        lines.append(cur.rstrip())
    return lines


class Doc(FPDF):
    doc_hash = ""

    def file_id(self):  # spec 8.4: /ID from sha256 of the cleaned input, so equal input gives equal bytes
        return f"<{self.doc_hash}><{self.doc_hash}>"


def build(req: dict) -> FPDF:
    pdf = Doc(format="A4")
    pdf.doc_hash = hashlib.sha256(json.dumps({k: v for k, v in req.items() if k != "out"}, sort_keys=True).encode()).hexdigest()[:32].upper()
    pdf.add_font("Sarabun", "", os.path.join(FONTS, "Sarabun-Regular.ttf"))
    pdf.add_font("Sarabun", "B", os.path.join(FONTS, "Sarabun-Bold.ttf"))
    st, fam = PLAIN, "Sarabun"
    if req.get("fonts"):
        st, fam = OWNER, "Angsana"
        pdf.add_font(fam, "", os.path.join(req["fonts"], "angsa.ttf"))
        pdf.add_font(fam, "B", os.path.join(req["fonts"], "angsab.ttf"))
        pdf.set_fallback_fonts(["Sarabun"], exact_match=False)
    pdf.set_text_shaping(use_shaping_engine=True, script="thai", language="THA")
    pdf.set_creation_date(datetime(2000, 1, 1, tzinfo=timezone.utc))
    pdf.set_producer("employee doc_create")
    pdf.set_margins(MARGIN, MARGIN, MARGIN)
    pdf.set_auto_page_break(True, MARGIN)
    pdf.add_page()
    width = pdf.w - 2 * MARGIN

    def lines(text, size, style="", indent=0.0, label=""):
        pdf.set_font(fam, style, size)
        lh = size * st["lead"]
        for i, ln in enumerate(wrap(pdf, text, width - indent)):
            pdf.set_x(MARGIN)
            if indent:
                pdf.cell(indent, lh, label if i == 0 else "")
            pdf.cell(0, lh, ln, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.5)

    if req.get("title"):
        lines(req["title"], st["title"], "B")
    for b in req["blocks"]:
        t = b["type"]
        if t == "heading":
            pdf.ln(2)
            lv = b.get("level", 1)
            lines(b["text"], st["sizes"][lv], "B" if lv in st["bold"] else "")
        elif t == "paragraph":
            lines(b["text"], st["body"])
        elif t in ("bullets", "numbered"):
            for i, it in enumerate(b["items"], 1):
                lines(it, st["body"], indent=INDENT, label="•" if t == "bullets" else f"{i}.")
        elif t == "table":
            rows = b["rows"]
            n = max((len(r) for r in rows), default=1) or 1
            pdf.set_font(fam, "", st["body"])
            inner = width / n - 2 * pdf.c_margin - 0.5
            with pdf.table(col_widths=tuple([1] * n), line_height=st["body"] * st["lead"], first_row_as_headings=bool(b.get("header")), text_align="LEFT") as tb:
                for r in rows:
                    row = tb.row()
                    for c in r + [""] * (n - len(r)):
                        ls = wrap(pdf, c, inner)
                        row.cell("\n".join(ls[:CELL_LINES] + (["\u2026"] if len(ls) > CELL_LINES else [])))  # shortcut: a row taller than a page cannot render; cap, upgrade if owners need long cells
            pdf.ln(3)
        else:  # page_break
            pdf.add_page()
    return pdf


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline())
        build(req).output(req["out"])
        out = {"ok": True}
    except Exception:  # no exception text leaves this process
        out = {"ok": False, "error": "doc_render_failed"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
