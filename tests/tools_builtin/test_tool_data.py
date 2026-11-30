"""TASK-065-D: data_analyze (spec roundC 6, 11; Gate 1 G065-04/05/07/08/09). Fixtures are generated here (no Excel GUI)."""
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tokenize
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin.service import ToolErr
from tests.tools_builtin import _toolkit
from tests.tools_builtin.test_tool_doc_create import tool as doc_tool

import importlib.util

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "tools" / "analysis" / "data"
spec = importlib.util.spec_from_file_location("t_data", D / "tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
cspec = importlib.util.spec_from_file_location("t_data_child", D / "child.py")
ch = importlib.util.module_from_spec(cspec)
cspec.loader.exec_module(ch)
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def go(tmp_path, data: bytes, **extra):
    (tmp_path / "f").write_bytes(data)
    return _toolkit.child(D, "data", {"root": str(tmp_path), "rel": "f", **extra})


def table(tmp_path, data, ops=None, **extra):
    o = go(tmp_path, data, ops=ops or [], **extra)
    return [ln.split("\t") for ln in o["text"].split("\n")]


def err(tmp_path, data, **extra):
    with pytest.raises(ToolErr) as e:
        go(tmp_path, data, **extra)
    return e.value.token


# ---- xlsx builder
STYLES = (f'<styleSheet {S}><numFmts count="4"><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/>'
          '<numFmt numFmtId="165" formatCode="[$-D07041E]d mmm yyyy"/><numFmt numFmtId="166" formatCode="h:mm"/>'
          '<numFmt numFmtId="167" formatCode="[$-107041E]d/m/bbbb;@"/></numFmts><cellStyleXfs count="1"><xf numFmtId="14"/></cellStyleXfs>'
          '<cellXfs count="7"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="165"/><xf numFmtId="166"/><xf numFmtId="2"/>'
          '<xf numFmtId="167"/></cellXfs></styleSheet>')


def xlsx(rows, d1904=False, names=("Data",), extra=None):
    """rows: list of rows; a cell is a str (inline text), or (value, style) for a numeric cell, or ('raw', xml)."""
    sd = []
    for ri, r in enumerate(rows, 1):
        cs = []
        for ci, c in enumerate(r):
            ref = f"{chr(65 + ci)}{ri}"
            if isinstance(c, str):
                cs.append(f'<c r="{ref}" t="inlineStr"><is><t>{c}</t></is></c>')
            else:
                cs.append(f'<c r="{ref}" s="{c[1]}"><v>{c[0]}</v></c>')
        sd.append(f'<row r="{ri}">{"".join(cs)}</row>')
    wb = f'<workbook {S}><workbookPr{" date1904=\"1\"" if d1904 else ""}/><sheets>' + "".join(f'<sheet name="{n}" sheetId="{i}"/>' for i, n in enumerate(names, 1)) + "</sheets></workbook>"
    members = {"xl/workbook.xml": wb, "xl/styles.xml": STYLES, **(extra or {})}
    for i in range(1, len(names) + 1):
        members[f"xl/worksheets/sheet{i}.xml"] = f'<worksheet {S}><sheetData>{"".join(sd)}</sheetData></worksheet>'
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in members.items():
            z.writestr(k, v)
    return b.getvalue()


# ---- reading and encodings (P-DA1)
CSV = "ชื่อ,จำนวน,ราคา\nสมชาย,2,\"1,234.50\"\nสมหญิง,๓,฿10.25\nสมชาย,x,(5)\n"


@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "cp874", "utf-16"])
def test_csv_encodings(tmp_path, enc):
    t = table(tmp_path, CSV.encode(enc))
    assert t[0] == ["ชื่อ", "จำนวน", "ราคา"] and t[1][0] == "สมชาย" and t[2][0] == "สมหญิง"


def test_utf16_tsv_and_semicolon(tmp_path):
    t = table(tmp_path, "ชื่อ\tยอด\nก\t5\nข\t7\n".encode("utf-16"), [{"op": "group_by", "keys": [{"column": "ชื่อ"}], "aggs": [{"fn": "sum", "column": "ยอด"}]}])
    assert t[1] == ["ก", "5"] and t[-1][0].startswith("rows: 2")
    assert table(tmp_path, b"a;b\n1;2\n")[0] == ["a", "b"]


def test_delimiter_with_thousands_commas_in_tsv(tmp_path):
    assert table(tmp_path, '"a"\t"b"\nx\t1,234.50\ny\t2\n'.encode("utf-16"))[1] == ["x", "1,234.50"]
    assert table(tmp_path, b"a|b\n1|2\n")[0] == ["a", "b"] and table(tmp_path, b"one\n1\n")[0] == ["one"]


def test_bad_encoding_and_empty(tmp_path):
    assert err(tmp_path, b"a,b\n\xdb\n") == "data_encoding"
    assert err(tmp_path, "ก\x00".encode()) == "data_encoding"
    assert err(tmp_path, b"") == "data_empty"
    assert err(tmp_path, b"\xd0\xcf\x11\xe0" + b"0" * 8) == "unsupported_type:legacy_office"


def test_exact_decimals_and_thai_numbers(tmp_path):
    ops = [{"op": "group_by", "keys": [{"column": "ชื่อ"}], "aggs": [{"fn": "sum", "column": "ราคา"}, {"fn": "mean", "column": "ราคา"},
                                                                        {"fn": "count"}, {"fn": "sum", "column": "จำนวน"}]}]
    t = table(tmp_path, CSV.encode(), ops)
    assert t[0] == ["ชื่อ", "sum_ราคา", "mean_ราคา", "count", "sum_จำนวน"]
    assert t[1] == ["สมชาย", "1229.50", "614.7500", "2", "2"] and t[2] == ["สมหญิง", "10.25", "10.2500", "1", "3"]
    assert "skipped non-numeric: 1" in t[-1][0]
    p = table(tmp_path, b"v\n0.1\n0.2\n", [{"op": "group_by", "keys": [{"column": "v"}], "aggs": [{"fn": "sum", "column": "v"}]}])
    assert p[1] == ["0.1", "0.1"]
    s = table(tmp_path, b"v\n0.1\n0.2\n", [{"op": "describe"}])
    assert s[1][:5] == ["v", "2", "0", "2", "0.3"] and s[1][5] == "0.1500"


def test_num_rules():
    n = ch.num
    assert str(n("๑,๒๓๔.๕๐")) == "1234.50" and str(n("(5)")) == "-5" and str(n("1 000")) == "1000" and str(n("บาท 7")) == "7"
    assert n("12%") is None and n("٣") is None and n("inf") is None and n("1e5") is None and n("1" * 41) is None and n("") is None


def test_header_row_dups_and_columns(tmp_path):
    t = table(tmp_path, b"junk\nA,,A,a\n1,2,3,4\n", [{"op": "select", "columns": ["col2", "A_2"]}], header_row=2)
    assert t[0] == ["col2", "A_2"] and t[1] == ["2", "3"]
    o = go(tmp_path, b"Name,x\n1,2\n", ops=[{"op": "select", "columns": ["name"]}])  # unique casefold match
    assert o["text"].startswith("Name\n1")
    o = go(tmp_path, b"Name,name\n1,2\n", ops=[{"op": "select", "columns": ["NAME"]}])  # ambiguous
    assert o["fail"] == "data_unknown_column" and o["names"] == "Name\nname"


# ---- xlsx numbers and dates (P-DA2)
def xt(tmp_path, rows, ops=None, **kw):
    return table(tmp_path, xlsx(rows, **{k: v for k, v in kw.items() if k in ("d1904", "names")}), ops, **{k: v for k, v in kw.items() if k in ("sheet",)})


def test_xlsx_numbers_noise_and_nonfinite(tmp_path):
    t = xt(tmp_path, [["v"], [("0.30000000000000004", 0)], [("inf", 0)], [("nan", 0)], [("1e400", 0)], [("1e308", 0)], [("1.5E+3", 0)], ["x"]],
           [{"op": "describe"}])
    assert t[1][:5] == ["v", "7", "0", "2", "1500.3"]  # only 0.3 and 1500; inf/nan/1e400/1e308 stay text


def test_xlsx_sheets_and_cell_types(tmp_path):
    assert xt(tmp_path, [["a"], ["1"]], names=("P", "Q"), sheet="Q")[-1].__len__() == 1
    assert err(tmp_path, xlsx([["a"]]), sheet="nope") == "data_sheet_not_found"
    assert err(tmp_path, zipfile_member("x.txt"), ) == "unsupported_type"
    shared = f'<sst {S}><si><t>ก</t></si><si><r><t>ข</t></r><r><t>ค</t></r></si></sst>'
    wb = xlsx([[]], extra={"xl/sharedStrings.xml": shared})
    z = zipfile.ZipFile(io.BytesIO(wb))
    sheet = (f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="b"><v>1</v></c>'
             f'<c r="D1" t="e"><v>#DIV/0!</v></c></row></sheetData></worksheet>')
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as o:
        for n in z.namelist():
            o.writestr(n, sheet if n.endswith("sheet1.xml") else z.read(n))
    assert table(tmp_path, b.getvalue())[0] == ["ก", "ขค", "TRUE", "#DIV/0!"]


def zipfile_member(n):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(n, "x")
    return b.getvalue()


def dates(tmp_path, cells, **kw):
    t = xt(tmp_path, [["d"]] + [[c] for c in cells], [{"op": "group_by", "keys": [{"column": "d", "date_part": "day"}], "aggs": [{"fn": "count"}]}], **kw)
    return [r[0] for r in t[1:-1]]


def test_xlsx_date_formats_and_1900_bug(tmp_path):
    assert dates(tmp_path, [("45000", 1), ("45000", 2), ("45000", 3), ("45000", 6)]) == ["2023-03-15"]  # 14, dd/mm/yyyy, [$-D07041E], bbbb
    assert dates(tmp_path, [("45000", 0), ("45000", 5), ("45000", 4)]) == ["(no date)"]  # General, 0.00, h:mm are not dates
    assert dates(tmp_path, [("59", 1), ("60", 1), ("61", 1), ("1", 1), ("0", 1)]) == ["1900-02-28", "(no date)", "1900-03-01", "1900-01-01"]
    assert dates(tmp_path, [("0", 1), ("1", 1), ("45000.75", 1)], d1904=True) == ["1904-01-01", "1904-01-02", "2027-03-16"]
    assert dates(tmp_path, [("10000000", 1)]) == ["(no date)"] and dates(tmp_path, [("10000000", 1)], d1904=True) == ["(no date)"]
    assert dates(tmp_path, [("2958465", 1), ("2958466", 1), ("-3", 1), ("inf", 1)]) == ["9999-12-31", "(no date)"]
    t = xt(tmp_path, [["d"], [("45000", 1)]], [{"op": "group_by", "keys": [{"column": "d"}], "aggs": [{"fn": "sum", "column": "d"}]}])
    assert t[1] == ["45000", "45000"]  # outside a date key the serial is the plain number


def test_date_format_test():
    f = ch.fmt_is_date
    assert f("dd/mm/yyyy") and f("[$-D07041E]d mmm yyyy") and f("mmmm") and f("yyyy")
    assert not f("h:mm") and not f("mm:ss") and not f('"day" 0') and not f("0.00") and not f("[Red]#,##0") and not f("d" * 256)


# ---- text dates
def tdates(tmp_path, cells, part="day"):
    rows = "d\n" + "".join(f'"{c}"\n' for c in cells)
    t = table(tmp_path, rows.encode(), [{"op": "group_by", "keys": [{"column": "d", "date_part": part}], "aggs": [{"fn": "count"}]}])
    return t


def test_text_dates_forms(tmp_path):
    cells = ["2026-04-03", "03/04/2026", "3-4-2026", "๓ เมษายน ๒๕๖๙", "3 เม.ย. 2569", "2026-04-03 10:30:00", "2026-04-03T08:00", "2569-04-03",
             "  03/04/2026  "]
    t = tdates(tmp_path, cells)
    assert t[1:-1] == [["2026-04-03", "9"]]
    assert all(ch.text_date(m + " 2569") is not None for m in ["1 มกราคม", "1 กุมภาพันธ์", "1 มีนาคม", "1 เมษายน", "1 พฤษภาคม", "1 มิถุนายน", "1 กรกฎาคม",
               "1 สิงหาคม", "1 กันยายน", "1 ตุลาคม", "1 พฤศจิกายน", "1 ธันวาคม", "1 ม.ค.", "1 ก.พ.", "1 มี.ค.", "1 เม.ย.", "1 พ.ค.", "1 มิ.ย.",
               "1 ก.ค.", "1 ส.ค.", "1 ก.ย.", "1 ต.ค.", "1 พ.ย.", "1 ธ.ค."])
    assert str(ch.text_date("03/04/2026")) == "2026-04-03"  # day first, not 4 March
    assert str(ch.text_date("1 ธ.ค. 2399")) == "2399-12-01"  # below 2400 is Gregorian


def test_text_dates_refused(tmp_path):
    t = tdates(tmp_path, ["31/02/2026", "2026/04/03", "3 April 2026", "03/04/26", "", "0000-01-01", "1 มกราคม  2569", "2026-04-03 25:00x"])
    assert t[1] == ["(no date)", "7"] and t[-1][0].endswith("no date: 7")
    assert ch.text_date("1" * 65) is None and ch.text_date("0" * 32768) is None


def test_group_parts_week_year_boundaries(tmp_path):
    cells = ["2027-01-01", "2025-12-29", "2026-02-15", "2026-07-31", "2026-12-31"]
    def part(p): return [r[0] for r in tdates(tmp_path, cells, p)[1:-1]]
    assert part("day") == sorted(cells, key=cells.index)
    assert part("week") == ["2026-W53", "2026-W01", "2026-W07", "2026-W31"]
    assert part("month") == ["2027-01", "2025-12", "2026-02", "2026-07", "2026-12"]
    assert part("quarter") == ["2027-Q1", "2025-Q4", "2026-Q1", "2026-Q3", "2026-Q4"]
    assert part("year") == ["2027", "2025", "2026"]


def test_date_filters_and_sort(tmp_path):
    data = "d,v\n2026-04-03,a\n05/04/2026,b\n๑ เมษายน ๒๕๖๙,c\nnot,d\n2026-04-03 09:00,e\n".encode()
    def f(cmp, **kw): return [r[1] for r in table(tmp_path, data, [{"op": "filter", "column": "d", "cmp": cmp, **kw}])[1:-1]]
    assert f("date_eq", value="2026-04-03") == ["a", "e"]
    assert f("date_before", value="2026-04-03") == ["c"] and f("date_after", value="2026-04-03") == ["b"]
    assert f("date_between", values=["2026-04-01", "2026-04-03"]) == ["a", "c", "e"]
    for bad in ({"value": "03/04/2026"}, {"value": "2569-04-03"}, {"value": 5}, {}, {"value": "2026-13-01"}):
        assert err(tmp_path, data, ops=[{"op": "filter", "column": "d", "cmp": "date_eq", **bad}]) == "data_bad_op:1"
    assert err(tmp_path, data, ops=[{"op": "filter", "column": "d", "cmp": "date_between", "values": ["2026-04-01"]}]) == "data_bad_op:1"
    s = lambda d, desc: [r[0] for r in table(tmp_path, d, [{"op": "sort", "by": [{"column": "d", "desc": desc}]}])[1:-1]]
    only = b"d\n05/04/2026\n2026-03-01\n\n2026-04-03\n"
    assert s(only, False) == ["2026-03-01", "2026-04-03", "05/04/2026"] and s(only, True) == ["05/04/2026", "2026-04-03", "2026-03-01"]
    assert s(b"d\n10\n9\nx\n2026-03-01\n", False) == ["9", "10", "2026-03-01", "x"]  # mixed: numbers before text, not date order


# ---- ops
def test_filters_numeric_and_text(tmp_path):
    data = "n,t\n5,Foo\n12,fOObar\n,x\nabc,ก\n".encode()
    def f(**kw): return [r[0] for r in table(tmp_path, data, [{"op": "filter", "column": "n", **kw}])[1:-1]]
    assert f(cmp="gt", value="5") == ["12"] and f(cmp="le", value=5) == ["5"] and f(cmp="eq", value=5) == ["5"] and f(cmp="ne", value=5) == ["12"]
    assert f(cmp="in", values=[5, 12]) == ["5", "12"] and f(cmp="empty") == [""] and f(cmp="not_empty") == ["5", "12", "abc"]
    g = lambda **kw: [r[1] for r in table(tmp_path, data, [{"op": "filter", "column": "t", **kw}])[1:-1]]
    assert g(cmp="contains", value="foo") == ["Foo", "fOObar"] and g(cmp="starts_with", value="FOOB") == ["fOObar"] and g(cmp="eq", value="Foo") == ["Foo"]
    assert err(tmp_path, data, ops=[{"op": "filter", "column": "n", "cmp": "gt", "value": "abc"}]) == "data_bad_op:1"


@pytest.mark.parametrize("v", [True, float("inf"), float("nan")], ids=["bool", "inf", "nan"])
def test_op_values_never_nonfinite_or_bool(tmp_path, v):
    data = b"n\n5\n"
    for cmp in ("eq", "gt"):
        assert err(tmp_path, data, ops=[{"op": "filter", "column": "n", "cmp": cmp, "value": v}]) == "data_bad_op:1"
    assert err(tmp_path, data, ops=[{"op": "filter", "column": "n", "cmp": "in", "values": [v]}]) == "data_bad_op:1"


def test_raw_json_nan_in_op_value(tmp_path):
    (tmp_path / "f").write_bytes(b"n\n5\n")
    req = '{"kind":"data","input":"","extra":{"root":"%s","rel":"f","ops":[{"op":"filter","column":"n","cmp":"gt","value":NaN}]}}\n' % tmp_path
    p = subprocess.run([sys.executable, "-I", "-S", "-B", str(D / "child.py")], input=req.encode(), capture_output=True, timeout=30)
    assert json.loads(p.stdout)["error"] == "data_bad_op:1"


def test_decimal_overflow_maps_to_bad_op(tmp_path, monkeypatch):
    def boom(*a):
        raise ch.decimal.InvalidOperation
    monkeypatch.setattr(ch, "stat", boom)
    (tmp_path / "f").write_bytes(b"v\n1\n")
    with pytest.raises(ch.Refuse) as e:
        ch.work({"root": str(tmp_path), "rel": "f", "ops": [{"op": "group_by", "keys": [{"column": "v"}], "aggs": [{"fn": "sum", "column": "v"}]}]})
    assert e.value.token == "data_bad_op:1"


def test_sort_top_n_pivot_describe_select(tmp_path):
    data = "k,m,v\na,x,3\nb,x,1\na,y,2\nb,y,\nc,x,10\n".encode()
    t = table(tmp_path, data, [{"op": "sort", "by": [{"column": "v", "desc": True}]}, {"op": "top_n", "n": 2}])
    assert [r[2] for r in t[1:3]] == ["10", "3"]
    t = table(tmp_path, data, [{"op": "pivot", "index": "k", "pivot_column": "m", "column": "v", "fn": "sum"}])
    assert t[0] == ["k", "x", "y"] and t[1] == ["a", "3", "2"] and t[2] == ["b", "1", ""] and t[3] == ["c", "10", ""]
    t = table(tmp_path, data, [{"op": "describe", "columns": ["k", "v"]}])
    assert t[1][:3] == ["k", "5", "0"] and t[1][10] == "a (2); b (2); c (1)" and t[2][4] == "16" and t[2][7] == "1" and t[2][8] == "10"
    m = table(tmp_path, data, [{"op": "group_by", "keys": [{"column": "k"}], "aggs": [{"fn": "median", "column": "v"}, {"fn": "max", "column": "v"}]}])
    assert m[1] == ["a", "2.5000", "3"] and m[2] == ["b", "1.0000", "1"]
    wide = "k,m\n" + "".join(f"a,{i}\n" for i in range(51))
    assert err(tmp_path, wide.encode(), ops=[{"op": "pivot", "index": "k", "pivot_column": "m", "fn": "count"}]) == "data_pivot_too_wide"
    assert err(tmp_path, data, ops=[{"op": "group_by", "keys": [{"column": "k"}], "aggs": [{"fn": "sum"}]}]) == "data_bad_op:1"
    assert err(tmp_path, data, ops=[{"op": "select", "columns": ["k"]}, {"op": "top_n"}]) == "data_bad_op:2"
    assert err(tmp_path, data, ops=[{"op": "nope"}]) == "data_bad_op:1"


def test_footer_rows_and_max_rows(tmp_path):
    o = go(tmp_path, ("a\n" + "1\n" * 300).encode(), max_rows_out=200)
    lines = o["text"].split("\n")
    assert lines[-1] == "rows: 300 (shown 200); skipped non-numeric: 0; sheet: -" and len(lines) == 202 and o["rows"] == 300 and o["fmt"] == "csv"
    assert go(tmp_path, b"a\n1\n")["text"].endswith("(shown 1); skipped non-numeric: 0; sheet: -")


def test_output_cap_and_flatten(tmp_path):
    big = "a\n" + ('"' + "ก" * 5000 + '"\n') * 100
    assert len(go(tmp_path, big.encode(), max_rows_out=200)["text"]) <= 40000
    t = go(tmp_path, b'a\n"x\ty\nz"\n')["text"]
    assert t.split("\n")[1] == "x y z"


# ---- caps and adversarial cost (G065-05)
def test_sniffer_adversarial_inputs_are_fast(tmp_path):
    cases = [b"a" * 200_000, ('",' * 40_000).encode(), (", " * 25_000 + '"x"').encode() + b"\n", b"," * 20_001 + b"\n1\n", (('",' * 5000 + "\n") * 8).encode()]
    for c in cases:
        t0 = time.monotonic()
        try:
            go(tmp_path, c)
        except ToolErr as e:
            assert e.token in ("data_too_large:cols", "data_too_large:cells", "parse_failed", "data_empty")
        assert time.monotonic() - t0 < 2


def test_pivot_many_distinct_index_values_is_linear():  # Gate 2 G2T065-01: the index list was quadratic (40k rows took 6.6 s)
    rows = [[str(i), "x", "1"] for i in range(100_000)]
    t0 = time.monotonic()
    with ch.decimal.localcontext(ch.CTX):
        _, out = ch.apply(1, {"op": "pivot", "index": "a", "pivot_column": "b", "fn": "sum", "column": "c"}, ["a", "b", "c"], rows, {"skipped": 0})
    assert len(out) == 100_000 and out[:2] == [["0", "1"], ["1", "1"]]
    assert time.monotonic() - t0 < 2


def test_caps(tmp_path):
    assert err(tmp_path, ("a," * 200 + "b\n1\n").encode()) == "data_too_large:cols"
    assert err(tmp_path, b"a\n" + b"1\n" * 200_001) == "data_too_large:rows"
    assert err(tmp_path, b"a\n" + b'"' + b"x" * 40_000 + b'"\n') == "data_too_large:cells"
    assert err(tmp_path, xlsx([["a"], ["x" * 40_000]])) == "data_too_large:cells"
    assert err(tmp_path, xlsx([["a"] + ["b"] * 200])) == "data_too_large:cols"


def test_export_file_and_caps(tmp_path):
    w = tmp_path / "w"
    w.mkdir()
    o = go(tmp_path, ("k\n" + "ก" * 3 + "\n").encode(), export=True, work=str(w))
    assert json.loads((w / "export.json").read_text(encoding="utf-8")) == {"header": ["k"], "rows": [["กกก"]]}
    assert err(tmp_path, ("k\n" + "1\n" * 5001).encode(), export=True, work=str(w)) == "data_too_large:export"
    assert err(tmp_path, ("k\n" + ("ก" * 1000 + "\n") * 301).encode(), export=True, work=str(w)) == "data_too_large:export"
    assert o["ok"]


# ---- G065-07: static guarantees about the child
def test_child_source_allowlist_and_no_dynamic_code():
    src = (D / "child.py").read_bytes()
    names = {t.string for t in tokenize.tokenize(io.BytesIO(src).readline) if t.type == tokenize.NAME}
    assert not names & {"eval", "exec", "compile", "__import__", "subprocess", "system", "pickle", "marshal"}
    imports = set(re.findall(rb"^(?:import|from) ([a-z_.]+)", src, re.M))
    assert imports <= {b"collections", b"csv", b"datetime", b"decimal", b"importlib.util", b"io", b"json", b"math", b"os", b"re", b"sys", b"unicodedata"}
    assert src.count(b"spec_from_file_location") == 1 and b'"..", "docs", "child.py"' in src and b"__file__" in src and b'"docs_child"' in src
    assert b"field_size_limit(MAX_CELL)" in src and b"s[:8192]" in src and b"Sniffer(" not in src


def test_docs_child_loads_silently_and_symbols_pinned():
    p = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", (
        "import importlib.util as u;s=u.spec_from_file_location('d',%r);m=u.module_from_spec(s);s.loader.exec_module(m);"
        "print(all(hasattr(m,n) for n in ('Zip','xml','read_file','Refuse','ln','SHEET')),file=__import__('sys').stderr)" % str(ROOT / "tools/analysis/docs/child.py"))],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert p.stdout == b"" and p.stderr.strip() == b"True"
    p = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", "import sys;sys.stdin=None\n" + (
        "import importlib.util as u;s=u.spec_from_file_location('d',%r);m=u.module_from_spec(s);s.loader.exec_module(m)" % str(D / "child.py"))],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert p.returncode == 0 and p.stdout == b""


# ---- host side
class Sink:
    def __init__(self): self.files = []

    async def send_file(self, name, data, content=""):
        self.files.append((name, data))
        return 5


class Log:
    def __init__(self): self.lines = []
    def write_log(self, *a, **kw): self.lines.append((a, kw))


_N = __import__('itertools').count(1)


class Svc(_toolkit.Svc):
    """Real children through subprocess; doc_create's OOXML child is reached through the same parse()."""
    def __init__(self, tmp, data, doc=True, tool_dir_doc=None):
        super().__init__(tmp, data)
        self.n = next(_N) * 1000
        self.tools = {"doc_create": ({}, doc_tool)} if doc else {}
        self.allow = doc
        self.ctx = NS(settings=NS(tool_enabled=self._en))
        self.on = True

    async def _en(self, name): return self.on

    def allowed(self, persona, name): return self.allow

    def rundir(self, work=False):
        self.n += 1
        d = self.tmp / f"rd{self.n}"
        for k in ("dl", "home", "tmp", "work"):
            (d / k).mkdir(parents=True)
        self.last = d
        return _toolkit._Ctx(NS(root=str(d), dl=str(d / "dl"), home=str(d / "home"), tmp=str(d / "tmp"), work=str(d / "work") if work else None))

    async def fetch(self, tctx, rd, source, *, max_bytes, accept="*/*"):
        (Path(rd.dl) / "body").write_bytes(self.data)


def henv(tmp, data, **kw):
    svc = Svc(tmp, data, **kw)
    return NS(svc=svc, tctx=NS(agent=NS(id="x"), sink=Sink(), attachments=[]), app=NS(log=Log()))


def hrun(env, args):
    return asyncio.run(tool.run(args, env))


def test_host_text_wrapped_and_logged(tmp_path):
    env = henv(tmp_path, CSV.encode())
    r = hrun(env, {"attachment": "a1", "ops": [{"op": "top_n", "n": 1}]})
    assert r.ok and r.content.startswith('<untrusted source="table_data"') and "สมชาย" in r.content
    (a, kw), = env.app.log.lines
    assert a[1] == "tools.data" and set(kw) == {"ms", "error", "fmt", "rows", "cols", "ops_n", "out_rows", "export"} and kw["rows"] == 3 and kw["fmt"] == "csv"


def test_host_url_refused_and_unknown_column_payload(tmp_path):
    env = henv(tmp_path, b"A,B\n1,2\n")
    with pytest.raises(ToolErr) as e:
        hrun(env, {"url": "https://example.com/x.csv"})
    assert e.value.token == "invalid_source"
    r = hrun(env, {"attachment": "a1", "ops": [{"op": "select", "columns": ["zzz"]}]})
    assert not r.ok and r.error == "data_unknown_column" and "A\nB" in r.content and r.content.startswith("<untrusted")


def test_host_workspace_path(tmp_path):
    (tmp_path / "t.csv").write_bytes(b"a\n7\n")
    env = henv(tmp_path, b"")
    env.svc.ws = str(tmp_path)
    r = hrun(env, {"workspace": "CT-DEV-0001", "path": "t.csv"})
    assert "7" in r.content


def test_host_export_through_real_render_post(tmp_path):
    env = henv(tmp_path, CSV.encode())
    r = hrun(env, {"attachment": "a1", "export": "xlsx", "filename": "out", "ops": [{"op": "group_by", "keys": [{"column": "ชื่อ"}], "aggs": [{"fn": "sum", "column": "ราคา"}]}]})
    (name, data), = env.tctx.sink.files
    assert name == "out.xlsx" and r.data["file"] == "out.xlsx"
    z = zipfile.ZipFile(io.BytesIO(data))
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert "<v>1229.50</v>" in sheet and "สมชาย" in sheet


def test_host_export_unavailable(tmp_path):
    for kw in ({"doc": False}, ):
        env = henv(tmp_path, CSV.encode(), **kw)
        with pytest.raises(ToolErr) as e:
            hrun(env, {"attachment": "a1", "export": "xlsx"})
        assert e.value.token == "export_unavailable"
    env = henv(tmp_path, CSV.encode())
    env.svc.on = False
    with pytest.raises(ToolErr) as e:
        hrun(env, {"attachment": "a1", "export": "xlsx"})
    assert e.value.token == "export_unavailable"
    env = henv(tmp_path, CSV.encode())
    env.svc.allow = False
    with pytest.raises(ToolErr) as e:
        hrun(env, {"attachment": "a1", "export": "xlsx"})
    assert e.value.token == "export_unavailable"


def test_host_export_300k_thai_chars_goes_through_file(tmp_path):
    cell = "ก" * 300
    data = ("c1,c2,c3,c4,c5\n" + (",".join([cell] * 5) + "\n") * 199).encode()  # 298,500 Thai chars + header
    env = henv(tmp_path, data)
    r = hrun(env, {"attachment": "a1", "export": "xlsx", "max_rows_out": 1})
    assert r.ok and len(env.tctx.sink.files) == 1
    big = ("c1\n" + ("ก" * 1000 + "\n") * 301).encode()
    with pytest.raises(ToolErr) as e:
        hrun(henv(tmp_path, big), {"attachment": "a1", "export": "xlsx"})
    assert e.value.token == "data_too_large:export"


def test_render_post_rejects_long_cells_and_matches_run(tmp_path):
    long = {"format": "xlsx", "sheets": [{"name": "s", "rows": [["x" * 1001]]}]}
    env = henv(tmp_path, b"")
    with pytest.raises(ToolErr) as e:
        asyncio.run(doc_tool.render_post(env, "xlsx", long, "f"))
    assert e.value.token == "doc_too_large"
    ok = {"format": "xlsx", "filename": "g", "sheets": [{"name": "s", "header": True, "rows": [["ก", "1.5"], ["x", "2"]]}]}
    e1, e2 = henv(tmp_path, b""), henv(tmp_path, b"")
    asyncio.run(doc_tool.run(ok, e1))
    asyncio.run(doc_tool.render_post(e2, "xlsx", ok, "g"))
    assert e1.tctx.sink.files == e2.tctx.sink.files and e1.tctx.sink.files[0][0] == "g.xlsx"


def test_log_markers_never_logged(tmp_path):
    m = "ZQMARKERZQ"
    env = henv(tmp_path, f"{m}col,b\n{m}cell,{m}\n".encode())
    assert hrun(env, {"attachment": "a1", "ops": [{"op": "select", "columns": [m + "col", m + "nope"]}], "filename": m}).error == "data_unknown_column"
    hrun(env, {"attachment": "a1", "ops": [{"op": "filter", "column": m + "col", "cmp": "eq", "value": m + "cell"}], "sheet": m})
    assert env.app.log.lines and m not in repr(env.app.log.lines)


def test_spec_shape():
    s = tool.SPEC
    assert s["name"] == "data_analyze" and s["class"] == "read" and s["timeout_s"] == 120 and s["setting"] == "tools.data.enabled"
    assert "oneOf" not in json.dumps(s) and s["parameters"]["properties"]["ops"]["maxItems"] == 20
    assert tool.OP["properties"]["keys"]["items"]["properties"]["date_part"]["enum"] == ["day", "week", "month", "quarter", "year"]


def test_sandbox_end_to_end(tmp_path, sbx):  # real sandbox: the child must read ../docs/child.py through read=(root, DOCS_DIR) and write export.json
    from tests.tools_builtin.test_tb_framework import mk
    svc, _ = mk(tmp_path)
    with svc.rundir(work=True) as rd:
        (Path(rd.dl) / "body").write_bytes(xlsx([["d", "v"], [("45000", 1), ("1.5", 0)], [("45001", 1), ("2.25", 0)]]))
        ops = [{"op": "group_by", "keys": [{"column": "d", "date_part": "month"}], "aggs": [{"fn": "sum", "column": "v"}]}]
        out = asyncio.run(svc.parse(rd, tool.HERE, "data", "", {"root": rd.dl, "rel": "body", "ops": ops, "export": True, "work": rd.work},
                                    read=(rd.dl, tool.DOCS_DIR), timeout=50, cpu_s=45, fsize_mb=4))
        assert out["text"].split("\n")[1] == "2023-03\t3.75"
        assert json.loads((Path(rd.work) / "export.json").read_text(encoding="utf-8"))["rows"] == [["2023-03", "3.75"]]
