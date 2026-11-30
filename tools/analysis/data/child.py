"""data_analyze parse + ops child (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md 6, Gate 1 G065-04/05/07).
Run as `python -I -S -B child.py` in the sandbox. stdin: one JSON line {"kind": "data", "input": "", "extra": {root, rel, sheet, header_row,
ops, max_rows_out, export, work}}; last stdout line: JSON {"ok", ...}. Stdlib only. Ops are a closed enum; no code is ever evaluated.
The zip/xml guards come from ../docs/child.py, loaded by path (-I implies -P, so no sibling import)."""
import collections
import csv
import datetime
import decimal
import importlib.util
import io
import json
import math
import os
import re
import sys
import unicodedata
from decimal import Decimal

_p = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "child.py"))
_s = importlib.util.spec_from_file_location("docs_child", _p)
D = importlib.util.module_from_spec(_s)
_s.loader.exec_module(D)
Refuse, Zip, xml, ln, read_file, SHEET = D.Refuse, D.Zip, D.xml, D.ln, D.read_file, D.SHEET

MAX_ROWS, MAX_COLS, MAX_CELLS, MAX_CELL = 200_000, 200, 2_000_000, 32_768
EXPORT_ROWS, EXPORT_COLS, EXPORT_CHARS = 5000, 50, 300_000
FN = ("sum", "mean", "median", "min", "max", "count")
DP = ("day", "week", "month", "quarter", "year")
CMP = ("eq", "ne", "lt", "le", "gt", "ge", "contains", "starts_with", "empty", "not_empty", "in",
       "date_eq", "date_before", "date_after", "date_between")
Q = Decimal("0.0001")
CTX = decimal.Context(prec=50, traps=[decimal.InvalidOperation, decimal.Overflow, decimal.DivisionByZero])
NODATE = "(no date)"

# ---- numbers (spec 6.3; NBSP written as an escape, NUM restricted to ASCII digits, G065-04.5)
THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
NUM = r"[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?"


def num(s):
    if isinstance(s, Decimal):
        return s
    t = s.strip().translate(THAI_DIGITS).replace(" ", "").replace("\u00a0", "")
    neg = len(t) > 2 and t[0] == "(" and t[-1] == ")"
    if neg:
        t = t[1:-1]
    for cur in ("฿", "THB", "บาท"):
        t = t.removeprefix(cur).removesuffix(cur)
    if len(t) > 40 or not re.fullmatch(NUM, t, re.ASCII):
        return None
    d = Decimal(t.replace(",", ""))
    return -d if neg else d


def fd(d: Decimal) -> str:
    return format(Decimal(0) if d == 0 else d, "f")


# ---- dates (spec 6.3a)
class DStr(str):
    """An xlsx numeric cell with a date number format: the text stays the serial, `.d` is the calendar date."""
    d = None


MONTHS = {n: i for i, ns in enumerate(zip(
    "มกราคม กุมภาพันธ์ มีนาคม เมษายน พฤษภาคม มิถุนายน กรกฎาคม สิงหาคม กันยายน ตุลาคม พฤศจิกายน ธันวาคม".split(),
    "ม.ค. ก.พ. มี.ค. เม.ย. พ.ค. มิ.ย. ก.ค. ส.ค. ก.ย. ต.ค. พ.ย. ธ.ค.".split()), 1) for n in ns}


def text_date(s):
    t = s.strip()
    if not t or len(t) > 64:  # G065-04.4
        return None
    t = re.sub(r"[ T][0-9]{1,2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?$", "", t.translate(THAI_DIGITS))
    if m := re.fullmatch(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})", t):
        y, mo, d = m.groups()
    elif m := re.fullmatch(r"([0-9]{1,2})[/-]([0-9]{1,2})[/-]([0-9]{4})", t):
        d, mo, y = m.groups()
    elif (m := re.fullmatch(r"([0-9]{1,2}) (\S+) ([0-9]{4})", t)) and m.group(2) in MONTHS:
        d, mo, y = m.group(1), MONTHS[m.group(2)], m.group(3)
    else:
        return None
    y = int(y)
    try:
        return datetime.date(y - 543 if y >= 2400 else y, int(mo), int(d))
    except ValueError:
        return None


def serial_date(f: float, d1904: bool):
    if not math.isfinite(f) or f >= 1e7:  # G065-04.4: bounds before any date arithmetic
        return None
    n = math.floor(f)
    if d1904:
        o = datetime.date(1904, 1, 1).toordinal() + n if n >= 0 else 0
    elif n < 1 or n == 60:
        o = 0
    else:
        o = datetime.date(1899, 12, 31).toordinal() + n + (0 if n <= 59 else -1)
    return datetime.date.fromordinal(o) if 1 <= o <= datetime.date.max.toordinal() else None


def cell_date(c):
    return c.d if isinstance(c, DStr) else text_date(c)


def fmt_is_date(code: str) -> bool:
    if len(code) > 255:
        return False
    t = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.|_.|\*.|am/pm|a/p', "", code.lower())
    return "d" in t or "y" in t or ("m" in t and "h" not in t and "s" not in t)


def fmt_date(d, part: str) -> str:
    if part == "day":
        return d.isoformat()
    if part == "week":
        y, w, _ = d.isocalendar()
        return f"{y:04d}-W{w:02d}"
    if part == "month":
        return f"{d.year:04d}-{d.month:02d}"
    return f"{d.year:04d}-Q{(d.month - 1) // 3 + 1}" if part == "quarter" else f"{d.year:04d}"


# ---- reading
def decode(b: bytes) -> str:
    try:
        if b[:3] == b"\xef\xbb\xbf":
            s = b[3:].decode("utf-8")
        elif b[:2] in (b"\xff\xfe", b"\xfe\xff"):
            s = b.decode("utf-16")
        else:
            try:
                s = b.decode("utf-8")
            except UnicodeDecodeError:
                s = b.decode("cp874")
    except UnicodeError:
        raise Refuse("data_encoding") from None
    if "\x00" in s:
        raise Refuse("data_encoding")
    return s


def delimiter(s: str) -> str:
    """Count fields per row of the first lines for each candidate; csv.Sniffer is quadratic and guessed wrong on "1,234" in a TSV (G065-05)."""
    smp = s[:8192]  # 8 KiB cut at the last newline
    if len(s) > 8192 and "\n" in smp:
        smp = smp[:smp.rindex("\n")]
    best, score = ",", 0
    for d in ",\t;|":
        try:
            n = [len(r) for _, r in zip(range(20), csv.reader(io.StringIO(smp, newline=""), delimiter=d))]
        except csv.Error:
            continue
        k, c = collections.Counter(n).most_common(1)[0] if n else (1, 0)
        if k > 1 and c > score:
            best, score = d, c
    return best


def read_csv(s: str):
    csv.field_size_limit(MAX_CELL)
    d, rows, cells = delimiter(s), [], 0
    try:
        for r in csv.reader(io.StringIO(s, newline=""), delimiter=d):
            if not r:
                continue
            cells += len(r)
            if len(r) > MAX_COLS:
                raise Refuse("data_too_large:cols")
            if len(rows) >= MAX_ROWS:
                raise Refuse("data_too_large:rows")
            if cells > MAX_CELLS:
                raise Refuse("data_too_large:cells")
            rows.append(r)
    except csv.Error as e:
        raise Refuse("data_too_large:cells" if "field larger" in str(e) else "parse_failed") from None
    return rows, ("tsv" if d == "\t" else "csv")


def rich(el) -> str:  # shared string or inline string: plain and rich runs, no phonetic text
    return "".join((c.text or "") if ln(c) == "t" else "".join(t.text or "" for t in c if ln(t) == "t") for c in el if ln(c) in ("t", "r"))


def read_xlsx(z: Zip, want):
    wb = D.xml(z.read("xl/workbook.xml"))
    d1904 = any(ln(e) == "workbookPr" and e.get("date1904") in ("1", "true") for e in wb.iter())
    names = [s.get("name", "") for s in wb.iter() if ln(s) == "sheet"]
    sheets = sorted((int(m.group(1)), n) for n in z.names if (m := SHEET.match(n)) and 1 <= int(m.group(1)) <= 20)
    pairs = [(names[k - 1] if k <= len(names) else f"sheet{k}", n) for k, n in sheets]  # shortcut: order-based names, as the docs child
    if not pairs:
        raise Refuse("data_empty")
    pick = pairs[0] if want in (None, "") else next((p for p in pairs if p[0] == want), None)
    if pick is None:
        raise Refuse("data_sheet_not_found")
    shared = [rich(si) for si in xml(z.read("xl/sharedStrings.xml"))] if "xl/sharedStrings.xml" in z.names else []
    isdate, codes, xfs = set(), {}, []
    if "xl/styles.xml" in z.names:
        st = xml(z.read("xl/styles.xml"))
        codes = {e.get("numFmtId"): e.get("formatCode", "") for e in st.iter() if ln(e) == "numFmt"}
        xfs = next(([x.get("numFmtId", "0") for x in e if ln(x) == "xf"] for e in st.iter() if ln(e) == "cellXfs"), [])
        isdate = {i for i, f in enumerate(xfs) if (fmt_is_date(codes[f]) if f in codes else f.isdigit() and (14 <= int(f) <= 22 or 45 <= int(f) <= 47))}
    rows, cells = [], 0
    for sd in xml(z.read(pick[1])):
        if ln(sd) != "sheetData":
            continue
        for row in sd:
            if ln(row) != "row":
                continue
            out, col = [], 0
            for c in row:
                if ln(c) != "c":
                    continue
                if m := re.match(r"[A-Z]+", c.get("r", "")):
                    col = 0
                    for ch in m.group():
                        col = col * 26 + ord(ch) - 64
                    col = min(col, 10 ** 6) - 1
                v = next((x for x in c if ln(x) == "v"), None)
                t, val = c.get("t"), ""
                if t == "inlineStr":
                    val = "".join(rich(x) for x in c if ln(x) == "is")
                elif v is not None and v.text is not None:
                    raw = v.text.strip()
                    if t == "s":
                        val = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                    elif t == "b":
                        val = "TRUE" if raw == "1" else "FALSE"
                    elif t in ("str", "e", "d"):
                        val = v.text
                    else:
                        val = raw
                        try:
                            f = float(raw)
                            n = Decimal(format(f, ".15g")) if math.isfinite(f) else None  # G065-04.1
                        except ValueError:
                            n = None
                        if n is not None and n.adjusted() < 40:
                            val = DStr(fd(n))
                            val.d = serial_date(f, d1904) if (c.get("s", "").isdigit() and int(c.get("s")) in isdate) else None
                            val = val if val.d else str(val)
                if val != "":
                    if col >= MAX_COLS:
                        raise Refuse("data_too_large:cols")
                    if len(val) > MAX_CELL:
                        raise Refuse("data_too_large:cells")
                    out += [""] * (col - len(out)) + [val]
                col += 1
            if not out:
                continue
            rn = int(row.get("r")) - 1 if (row.get("r") or "").isdigit() else len(rows)
            rn = max(rn, len(rows))
            cells += len(out)
            if rn >= MAX_ROWS:
                raise Refuse("data_too_large:rows")
            if cells > MAX_CELLS:
                raise Refuse("data_too_large:cells")
            rows += [[] for _ in range(rn - len(rows))] + [out]
        break
    return rows, pick[0]


# ---- ops
def bad(i):
    raise Refuse(f"data_bad_op:{i}")


class Unknown(Exception):
    def __init__(self, cols):
        super().__init__("unknown")
        self.cols = cols


def nfc(s) -> str:
    return unicodedata.normalize("NFC", s).strip()


def fl(s) -> str:
    return re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]+", " ", s)


def col(cols, name) -> int:
    n = nfc(name)
    if n in cols:
        return cols.index(n)
    f = [i for i, c in enumerate(cols) if c.casefold() == n.casefold()]
    if len(f) == 1:
        return f[0]
    raise Unknown(cols)


def vnum(i, v):
    """A filter value as Decimal: JSON numbers through Decimal(str(v)) and finite; strings through num()."""
    if isinstance(v, bool):
        bad(i)
    if isinstance(v, (int, float)):
        try:
            d = Decimal(str(v))
        except ValueError:
            bad(i)
        return d if d.is_finite() else bad(i)
    d = num(v) if isinstance(v, str) else None
    return d if d is not None else bad(i)


def iso(i, v):
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v):
        bad(i)
    try:
        d = datetime.date.fromisoformat(v)
    except ValueError:
        bad(i)
    return d if d.year < 2400 else bad(i)  # a Buddhist year is not accepted in a value


def pred(i, op, cols):
    ci, cmp = col(cols, op["column"]), op.get("cmp")
    v, vs = op.get("value"), op.get("values")
    if cmp not in CMP:
        bad(i)
    if cmp in ("empty", "not_empty"):
        e = cmp == "empty"
        return lambda r: (r[ci].strip() == "") == e
    if cmp == "date_between":
        if not isinstance(vs, list) or len(vs) != 2:
            bad(i)
        lo, hi = iso(i, vs[0]), iso(i, vs[1])
        return lambda r: (d := cell_date(r[ci])) is not None and lo <= d <= hi
    if cmp == "in":
        if not isinstance(vs, list) or not vs:
            bad(i)
        ns = {vnum(i, x) for x in vs if isinstance(x, (int, float))}
        ts = {nfc(x) for x in vs if isinstance(x, str)}
        if len(ns) + len(ts) == 0 or any(isinstance(x, bool) for x in vs):
            bad(i)
        return lambda r: nfc(r[ci]) in ts or ((d := num(r[ci])) is not None and d in ns)
    if v is None or isinstance(v, bool):
        bad(i)
    if cmp.startswith("date_"):
        t = iso(i, v)
        return lambda r: (d := cell_date(r[ci])) is not None and (d == t if cmp == "date_eq" else d < t if cmp == "date_before" else d > t)
    if cmp in ("contains", "starts_with"):
        t = nfc(str(v)).casefold()
        return (lambda r: t in nfc(r[ci]).casefold()) if cmp == "contains" else (lambda r: nfc(r[ci]).casefold().startswith(t))
    if cmp in ("lt", "le", "gt", "ge") or isinstance(v, (int, float)):
        n = vnum(i, v)
        f = {"eq": Decimal.__eq__, "ne": Decimal.__ne__, "lt": Decimal.__lt__, "le": Decimal.__le__, "gt": Decimal.__gt__, "ge": Decimal.__ge__}[cmp]
        return lambda r: (d := num(r[ci])) is not None and f(d, n)
    t = nfc(v)
    return (lambda r: nfc(r[ci]) == t) if cmp == "eq" else (lambda r: nfc(r[ci]) != t)


def agg(fn, cells, st):
    if fn == "count":
        return str(len(cells))
    ns = []
    for c in cells:
        if (d := num(c)) is None:
            st["skipped"] += 1
        else:
            ns.append(d)
    return stat(fn, ns)


def stat(fn, ns):
    if not ns:
        return ""
    if fn in ("min", "max"):
        return fd((min if fn == "min" else max)(ns))
    if fn == "sum":
        return fd(sum(ns, Decimal(0)))
    if fn == "mean":
        return fd((sum(ns, Decimal(0)) / len(ns)).quantize(Q, decimal.ROUND_HALF_UP))
    ns = sorted(ns)
    k = len(ns)
    return fd((ns[k // 2] if k % 2 else (ns[k // 2 - 1] + ns[k // 2]) / 2).quantize(Q, decimal.ROUND_HALF_UP))


def aggs_of(i, op, cols):
    a = op.get("aggs")
    if not isinstance(a, list) or not a:
        bad(i)
    out = []
    for x in a:
        fn = x.get("fn")
        if fn not in FN or (fn != "count" and not x.get("column")):
            bad(i)
        out.append((fn, col(cols, x["column"]) if x.get("column") else None, f"{fn}_{nfc(x['column'])}" if x.get("column") else fn))
    return out


def cell_of(fn, ci, rs, st):
    return agg(fn, [r[ci] for r in rs] if ci is not None else rs, st) if not (fn == "count" and ci is not None) else \
        str(sum(1 for r in rs if r[ci].strip() != ""))


def uniq(names):
    out = []
    for n in names:
        m, k = n, 2
        while m in out:
            m, k = f"{n}_{k}", k + 1
        out.append(m)
    return out


def sort_key(rows, ci):
    """Date order when every non-empty cell is a date (6.4), else numbers before text."""
    ne = [r[ci] for r in rows if r[ci].strip() != ""]
    if ne and all(cell_date(c) is not None for c in ne):
        return lambda r: cell_date(r[ci]).toordinal()
    return lambda r: (0, num(r[ci])) if num(r[ci]) is not None else (1, r[ci])


def apply(i, op, cols, rows, st):
    if not isinstance(op, dict):
        bad(i)
    o = op.get("op")
    if o == "select":
        cs = op.get("columns")
        if not isinstance(cs, list) or not cs:
            bad(i)
        ix = [col(cols, c) for c in cs]
        return [cols[k] for k in ix], [[r[k] for k in ix] for r in rows]
    if o == "filter":
        if not op.get("column"):
            bad(i)
        p = pred(i, op, cols)
        return cols, [r for r in rows if p(r)]
    if o == "top_n":
        n = op.get("n")
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            bad(i)
        return cols, rows[:n]
    if o == "sort":
        by = op.get("by")
        if not isinstance(by, list) or not by:
            bad(i)
        for b in reversed([(col(cols, b["column"]), b.get("desc") is True) for b in by]):
            have = [r for r in rows if r[b[0]].strip() != ""]
            rest = [r for r in rows if r[b[0]].strip() == ""]
            have.sort(key=sort_key(have, b[0]), reverse=b[1])
            rows = have + rest
        return cols, rows
    if o == "group_by":
        keys = op.get("keys")
        if not isinstance(keys, list) or not keys:
            bad(i)
        ks = [(col(cols, k["column"]), k.get("date_part")) for k in keys]
        if any(dp is not None and dp not in DP for _, dp in ks):
            bad(i)
        ag, groups = aggs_of(i, op, cols), {}
        st["datekey"] |= any(dp for _, dp in ks)
        for r in rows:
            kv = []
            for ci, dp in ks:
                d = cell_date(r[ci]) if dp else None
                kv.append(r[ci] if not dp else fmt_date(d, dp) if d else NODATE)
            st["nodate"] += any(dp for _, dp in ks) and any(v == NODATE for v, (_, dp) in zip(kv, ks) if dp)
            groups.setdefault(tuple(kv), []).append(r)
        return [cols[c] for c, _ in ks] + uniq([a[2] for a in ag]), \
            [list(k) + [cell_of(fn, ci, rs, st) for fn, ci, _ in ag] for k, rs in groups.items()]
    if o == "pivot":
        if not (op.get("index") and op.get("pivot_column")) or op.get("fn") not in FN or (op["fn"] != "count" and not op.get("column")):
            bad(i)
        ii, pi = col(cols, op["index"]), col(cols, op["pivot_column"])
        ci = col(cols, op["column"]) if op.get("column") else None
        pv, cells, ix = [], {}, {}  # ix: insertion-ordered set; a list made 200k distinct index values quadratic (G2T065)
        for r in rows:
            if r[pi] not in pv:
                pv.append(r[pi])
                if len(pv) > 50:
                    raise Refuse("data_pivot_too_wide")
            ix.setdefault(r[ii], None)
            cells.setdefault((r[ii], r[pi]), []).append(r)
        return [cols[ii]] + uniq([p or "(empty)" for p in pv]), \
            [[x] + [cell_of(op["fn"], ci, cells[(x, p)], st) if (x, p) in cells else "" for p in pv] for x in ix]
    if o == "describe":
        ix = [col(cols, c) for c in op["columns"]] if op.get("columns") else range(len(cols))
        out = []
        for k in ix:
            cs = [r[k] for r in rows]
            ne = [c for c in cs if c.strip() != ""]
            ns = [d for c in ne if (d := num(c)) is not None]
            top = "; ".join(f"{v} ({n})" for v, n in collections.Counter(c for c in ne if num(c) is None).most_common(3))
            out.append([cols[k], str(len(cs)), str(len(cs) - len(ne)), str(len(ns))] + [stat(f, ns) for f in ("sum", "mean", "median", "min", "max")]
                       + [str(len(set(ne))), top])
        return ["column", "count", "empty", "numeric_n", "sum", "mean", "median", "min", "max", "distinct", "top3"], out
    bad(i)


def work(x: dict) -> dict:
    try:
        b = read_file(x["root"], x["rel"])
    except OSError:
        return {"ok": False, "error": "not_found"}
    if b[:4] == b"\xd0\xcf\x11\xe0":
        raise Refuse("unsupported_type:legacy_office")
    if b[:4] == b"PK\x03\x04":
        z = Zip(b)
        if "xl/workbook.xml" not in z.names:
            raise Refuse("unsupported_type")
        (rows, sheet), fmt = read_xlsx(z, x.get("sheet")), "xlsx"
    else:
        (rows, fmt), sheet = read_csv(decode(b)), "-"
    hr = x.get("header_row")
    hr = hr if isinstance(hr, int) and not isinstance(hr, bool) and 1 <= hr <= 50 else 1
    mx = x.get("max_rows_out")
    mx = mx if isinstance(mx, int) and not isinstance(mx, bool) and 1 <= mx <= 200 else 50
    ops = x.get("ops") or []
    if len(rows) < hr or not rows[hr - 1] or not isinstance(ops, list) or len(ops) > 20:
        if isinstance(ops, list) and len(ops) <= 20:
            raise Refuse("data_empty")
        bad(21)
    body = [r for r in rows[hr:] if any(c != "" for c in r)]
    n = max(len(rows[hr - 1]), max((len(r) for r in body), default=0))
    cols = uniq([(fl(nfc(c))[:200] or f"col{k}") for k, c in enumerate(rows[hr - 1] + [""] * (n - len(rows[hr - 1])), 1)])
    body = [r + [""] * (n - len(r)) for r in body]
    src_rows, st, t, rs = len(body), {"skipped": 0, "nodate": 0, "datekey": False}, cols, body
    try:
        with decimal.localcontext(CTX):
            for i, op in enumerate(ops, 1):
                try:
                    t, rs = apply(i, op, t, rs, st)
                except decimal.DecimalException:
                    bad(i)
    except Unknown as e:
        return {"ok": True, "fail": "data_unknown_column", "names": "\n".join(fl(c) for c in e.cols[:MAX_COLS])}
    if x.get("export"):
        if len(rs) > EXPORT_ROWS or len(t) > EXPORT_COLS or sum(len(c) for r in [t] + rs for c in r) > EXPORT_CHARS:
            raise Refuse("data_too_large:export")
        fdn = os.open(os.path.join(x["work"], "export.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fdn, "w", encoding="utf-8") as f:
            json.dump({"header": t, "rows": rs}, f, ensure_ascii=False)
    foot = lambda m: f"rows: {len(rs)} (shown {m}); skipped non-numeric: {st['skipped']}; sheet: {fl(sheet)}" + (f"; no date: {st['nodate']}" if st["datekey"] else "")
    head = "\t".join(fl(c) for c in t)[:20000]
    lines, size = [], len(head)
    for r in rs[:mx]:
        s = "\t".join(fl(c) for c in r)
        if size + len(s) > 36000:
            break
        lines.append(s)
        size += len(s) + 1
    return {"ok": True, "text": "\n".join([head] + lines + [foot(len(lines))]), "fmt": fmt, "rows": src_rows, "cols": len(cols), "out_rows": len(rs)}


if __name__ == "__main__":
    try:
        res = work(json.loads(sys.stdin.readline())["extra"])
    except Refuse as e:
        res = {"ok": False, "error": e.token}
    except (D.zipfile.BadZipFile, D.ET.ParseError, D.expat.ExpatError, D.zlib.error, NotImplementedError, RuntimeError, EOFError, UnicodeError):
        res = {"ok": False, "error": "doc_invalid"}
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
