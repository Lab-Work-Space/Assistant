import asyncio
import random
import re
from pathlib import Path

import pytest

from core.agents.engine import untainted
from core.tools_builtin import loader
from core.tools_builtin.service import ToolErr
from tools.calc import tool

OUT = re.compile(r"^[a-z_]+: -?[0-9]+(\.[0-9]+)?(E[+-][0-9]+)?$")
TOKEN = re.compile(r"^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$")


def go(**a):
    """Returns (lines dict, None) on success or (None, token) on error."""
    try:
        r = asyncio.run(tool.run(a, None))
    except ToolErr as e:
        assert TOKEN.match(e.token)
        return None, e.token
    lines = r.content.split("\n")
    assert all(OUT.match(x) for x in lines), lines
    return dict(x.split(": ") for x in lines), None


def ok(**a):
    d, err = go(**a)
    assert err is None, err
    return d


def ev(e):
    return ok(op="eval", expr=e)


def err(**a):
    d, e = go(**a)
    assert d is None
    return e


def test_spec_passes_loader_check():
    assert loader._check("calc", tool.SPEC, tool) is None


def test_eval_basics_and_half_up():
    assert ev("0.005")["rounded"] == "0.01" and ev("-0.005")["rounded"] == "-0.01"
    assert ev("0.1+0.2")["value"] == "0.3"
    assert ev("2^3^2")["value"] == "512" and ev("-2^2")["value"] == "-4" and ev("2^-2")["value"] == "0.25"
    assert ev("1/3")["rounded"] == "0.33"
    assert ev("round(2.675, 2)")["value"] == "2.68" and ev("round(2.5)")["value"] == "3"
    assert ev("max(1,2,3)+min(4,5)+sum(1,2)+abs(-1)")["value"] == "11"
    assert ev("100")["value"] == "100" and ev("0")["value"] == "0"


@pytest.mark.parametrize("e,tok", [
    ("1+", "calc_syntax"), ("", "calc_syntax"), ("2 3", "calc_syntax"), ("1.", "calc_syntax"), (".5", "calc_syntax"), ("x", "calc_syntax"),
    ("1e5", "calc_syntax"), ("foo(1)", "calc_syntax"), ("abs()", "calc_syntax"), ("abs(1,2)", "calc_syntax"), ("round(1,2,3)", "calc_syntax"),
    ("1" * 31, "calc_syntax"), ("(" * 40 + "1" + ")" * 40, "calc_syntax"), ("-" * 40 + "1", "calc_syntax"),
    ("1+" * 120 + "1", "calc_too_long"),
    ("2^0.5", "calc_bad_power"), ("2^36501", "calc_bad_power"), ("2^-36501", "calc_bad_power"),
    ("1/0", "calc_div_zero"), ("0/0", "calc_div_zero"), ("0^-1", "calc_div_zero"),
    ("10^999", "calc_overflow"), ("10^60", "calc_overflow"), ("0^0", "calc_overflow"), ("9^36500", "calc_overflow"),
    ("round(1, 11)", "calc_bad_args"), ("round(1, 0.5)", "calc_bad_args"),
])
def test_eval_errors(e, tok):
    assert err(op="eval", expr=e) == tok


def test_eval_48_digits_ok_49_overflow():
    assert ev("10^47")["rounded"].startswith("1000000") and err(op="eval", expr="10^48") == "calc_overflow"


def test_vat():
    assert ok(op="vat_add", amount="100") == {"amount": "100", "vat": "7.00", "gross": "107.00"}
    assert ok(op="vat_remove", amount="107") == {"gross": "107", "vat": "7.00", "net": "100.00"}
    assert ok(op="vat_add", amount="100", vat_rate="10")["vat"] == "10.00"
    assert ok(op="vat_remove", amount="0.01")["vat"] == "0.00"
    assert err(op="vat_remove", amount="100", vat_rate="-100") == "calc_div_zero"
    assert err(op="vat_remove", amount="0", vat_rate="-100") == "calc_div_zero"
    assert err(op="vat_add", amount="1e3") == "calc_bad_args"


def test_wht():
    assert ok(op="wht", amount="1000", wht_rate="3") == {"amount": "1000", "wht": "30.00", "payable": "970.00"}
    assert ok(op="wht", amount="1000", wht_rate="3", include_vat=True) == {
        "amount": "1000", "vat": "70.00", "gross": "1070.00", "wht": "30.00", "payable": "1040.00"}
    assert ok(op="wht", amount="1000", wht_rate="3", include_vat=False)["payable"] == "970.00"
    assert err(op="wht", amount="1000", wht_rate="4") == "calc_bad_args"
    assert err(op="wht", amount="1000", wht_rate="3", include_vat="yes") == "calc_bad_args"


def test_discount_chain():
    d = ok(op="discount", amount="1000", discounts=["10", "5"])
    assert d == {"amount": "1000", "final": "855.00", "discount_total": "145.00"}
    for bad in (["0"], ["100"], ["-5"], [], ["1"] * 6, "10", [10]):
        assert err(op="discount", amount="1000", discounts=bad) == "calc_bad_args"


def test_compound():
    d = ok(op="compound", amount="1000", rate="5", years=2, per_year=1)
    assert d == {"principal": "1000", "fv": "1102.50", "interest": "102.50"}
    assert ok(op="compound", amount="1000", rate="12", years=1, per_year=12)["fv"] == "1126.83"
    for bad in (dict(years=0), dict(years=101), dict(years=True), dict(per_year=3), dict(per_year="12")):
        assert err(op="compound", **{**dict(amount="1", rate="5", years=1, per_year=1), **bad}) == "calc_bad_args"
    assert err(op="compound", amount="999999999999999", rate="999999999999999", years=100, per_year=365) == "calc_overflow"


def test_wrong_fields_for_op():
    for a in (dict(op="eval"), dict(op="eval", expr="1", amount="1"), dict(op="vat_add"), dict(op="vat_add", amount="1", expr="1"),
              dict(op="nope"), dict(op="compound", amount="1"), dict(op="discount", amount="1", discounts=["1"], rate="1")):
        assert err(**a) == "calc_bad_args"


def test_product_over_48_digits_is_overflow():
    assert err(op="eval", expr="9" * 30 + "*" + "9" * 30) == "calc_overflow"


def test_fuzz_no_exception_escapes():
    rnd = random.Random(63)
    pool = ["1", "0", "2.5", "99", "123456789012345678901234567890", "+", "-", "*", "/", "^", "(", ")", ",", "round", "abs", "min", "max",
            "sum", " ", "x", ".", "e", "10", "36500", "٣", "\n"]
    for _ in range(3000):
        e = "".join(rnd.choice(pool) for _ in range(rnd.randint(0, 40)))
        go(op="eval", expr=e)


def test_no_dynamic_code_in_tool_source():
    src = Path(tool.__file__).read_text()
    assert not re.search(r"\b(eval|exec|compile|__import__)\s*\(|\bimport\s+ast\b|\bfrom\s+ast\b", src)


def test_calc_is_untainted_in_engine():
    assert untainted("calc") and not untainted("cmd")



def test_log_has_op_and_error_only():
    import asyncio
    from types import SimpleNamespace as NS
    rows = []
    env = NS(app=NS(log=NS(write_log=lambda *a, **k: rows.append((a, k)))))
    asyncio.run(tool.run({"op": "eval", "expr": "123456+1"}, env))
    with pytest.raises(ToolErr):
        asyncio.run(tool.run({"op": "eval", "expr": "1/0"}, env))
    assert [r[1] for r in rows] == [{"op": "eval", "error": None}, {"op": "eval", "error": "calc_div_zero"}]
    assert "123456" not in repr(rows)
