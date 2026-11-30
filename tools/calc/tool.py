"""calc (TASK-063, spec docs/specs/2026-11-30-phase3c-roundA-spec.md s10): exact Decimal arithmetic and Thai business formulas.
Own tokenizer and recursive descent; no dynamic code evaluation. Output is labelled numeric lines only and never echoes input (G063-07)."""
import re
from decimal import ROUND_HALF_UP, Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext

from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

_DEC = r"^-?[0-9]{1,15}(\.[0-9]{1,6})?$"
_OPS = ["eval", "vat_add", "vat_remove", "wht", "discount", "compound"]
SPEC = {
    "name": "calc",
    "description": ("Exact decimal math. op=eval: expr (+ - * / ^, parens, round abs min max sum). vat_add/vat_remove: amount, vat_rate (7). "
                    "wht: amount, wht_rate 1/2/3/5, include_vat. discount: amount, discounts (chain). compound: amount, rate, years, per_year."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["op"], "properties": {
        "op": {"type": "string", "enum": _OPS},
        "expr": {"type": "string", "maxLength": 500},
        "amount": {"type": "string", "pattern": _DEC},
        "rate": {"type": "string", "pattern": _DEC},
        "vat_rate": {"type": "string", "pattern": _DEC},
        "wht_rate": {"type": "string", "enum": ["1", "2", "3", "5"]},
        "include_vat": {"type": "boolean"},
        "discounts": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string", "pattern": _DEC}},
        "years": {"type": "integer", "minimum": 1, "maximum": 100},
        "per_year": {"type": "integer", "enum": [1, 2, 4, 12, 365]},
    }},
    "class": "read",
    "timeout_s": 5,
    "setting": "tools.calc.enabled",
    "sandbox": False,
}

MAX_TOKENS, MAX_DEPTH, MAX_EXP = 200, 32, 36500
_FUNCS = {"round", "abs", "min", "max", "sum"}
_CTX = Context(prec=50, Emax=999, Emin=-999, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow])
_C2, _ONE, _HUND = Decimal("0.01"), Decimal(1), Decimal(100)
_NUM = r"[0-9]{1,30}(\.[0-9]{1,30})?"
_FIELDS = {  # op -> (required, optional)
    "eval": ({"expr"}, set()),
    "vat_add": ({"amount"}, {"vat_rate"}),
    "vat_remove": ({"amount"}, {"vat_rate"}),
    "wht": ({"amount", "wht_rate"}, {"include_vat", "vat_rate"}),
    "discount": ({"amount", "discounts"}, set()),
    "compound": ({"amount", "rate", "years", "per_year"}, set()),
}


def _tokens(s: str) -> list:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c in " \t":
            i += 1
        elif c.isascii() and c.isdigit():
            m = re.match(_NUM, s[i:])
            j = i + (m.end() if m else 0)
            if not m or (j < len(s) and (s[j].isascii() and s[j].isalnum() or s[j] == ".")):
                raise ToolErr("calc_syntax")
            out.append(("n", Decimal(m.group())))
            i = j
        elif c in "+-*/^(),":
            out.append((c, None))
            i += 1
        elif c.isascii() and c.isalpha():
            j = i
            while j < len(s) and s[j].isascii() and s[j].isalpha():
                j += 1
            if s[i:j] not in _FUNCS:
                raise ToolErr("calc_syntax")
            out.append(("f", s[i:j]))
            i = j
        else:
            raise ToolErr("calc_syntax")
        if len(out) > MAX_TOKENS:
            raise ToolErr("calc_too_long")
    return out


def _div(a: Decimal, b: Decimal) -> Decimal:
    if b == 0:
        raise ToolErr("calc_div_zero")
    return a / b


def _q(x: Decimal) -> Decimal:
    return x.quantize(_C2, rounding=ROUND_HALF_UP)


def _int(x: Decimal, lo: int, hi: int, err: str) -> int:
    if x != x.to_integral_value() or not lo <= x <= hi:
        raise ToolErr(err)
    return int(x)


class _P:
    def __init__(self, toks):
        self.t, self.i, self.d = toks, 0, 0

    def peek(self):
        return self.t[self.i][0] if self.i < len(self.t) else None

    def take(self, kind):
        if self.peek() != kind:
            raise ToolErr("calc_syntax")
        self.i += 1
        return self.t[self.i - 1][1]

    def deeper(self):
        self.d += 1
        if self.d > MAX_DEPTH:
            raise ToolErr("calc_syntax")

    def parse(self):
        v = self.expr()
        if self.i != len(self.t):
            raise ToolErr("calc_syntax")
        return v

    def expr(self):
        v = self.term()
        while self.peek() in ("+", "-"):
            op = self.peek()
            self.i += 1
            r = self.term()
            v = v + r if op == "+" else v - r
        return v

    def term(self):
        v = self.unary()
        while self.peek() in ("*", "/"):
            op = self.peek()
            self.i += 1
            r = self.unary()
            v = v * r if op == "*" else _div(v, r)
        return v

    def unary(self):
        if self.peek() in ("+", "-"):
            neg = self.peek() == "-"
            self.i += 1
            self.deeper()
            v = self.unary()
            self.d -= 1
            return -v if neg else v
        return self.power()

    def power(self):
        b = self.atom()
        if self.peek() != "^":
            return b
        self.i += 1
        self.deeper()
        e = self.unary()
        self.d -= 1
        e = _int(e, -MAX_EXP, MAX_EXP, "calc_bad_power")
        if b == 0 and e < 0:
            raise ToolErr("calc_div_zero")
        return b ** e

    def atom(self):
        k = self.peek()
        if k == "n":
            return self.take("n")
        self.deeper()
        if k == "(":
            self.i += 1
            v = self.expr()
            self.take(")")
        elif k == "f":
            name = self.take("f")
            self.take("(")
            a = [self.expr()]
            while self.peek() == ",":
                self.i += 1
                a.append(self.expr())
            self.take(")")
            v = self.call(name, a)
        else:
            raise ToolErr("calc_syntax")
        self.d -= 1
        return v

    @staticmethod
    def call(name, a):
        if name == "round":
            if len(a) > 2:
                raise ToolErr("calc_syntax")
            n = _int(a[1], 0, 10, "calc_bad_args") if len(a) == 2 else 0
            return a[0].quantize(_ONE.scaleb(-n), rounding=ROUND_HALF_UP)
        if name == "abs":
            if len(a) != 1:
                raise ToolErr("calc_syntax")
            return abs(a[0])
        return {"min": min, "max": max, "sum": sum}[name](a)


def _f(x: Decimal) -> str:
    return format(x, "f")


def _eval(a: dict) -> list:
    expr = a["expr"]
    if not isinstance(expr, str) or len(expr) > 500:
        raise ToolErr("calc_too_long")
    v = _P(_tokens(expr)).parse()
    r = _q(v)  # more than 48 integer digits raises InvalidOperation -> calc_overflow
    return [("value", v.normalize() if v else Decimal(0)), ("rounded", r)]


def _dec(x, lo=None, hi=None) -> Decimal:
    if not isinstance(x, str) or not re.fullmatch(r"-?[0-9]{1,15}(\.[0-9]{1,6})?", x):
        raise ToolErr("calc_bad_args")
    d = Decimal(x)
    if lo is not None and not lo < d < hi:
        raise ToolErr("calc_bad_args")
    return d


def _thai(op: str, a: dict) -> list:
    amt = _dec(a["amount"])
    vr = _dec(a.get("vat_rate", "7"))
    if op == "vat_add":
        vat = _q(amt * vr / _HUND)
        return [("amount", amt), ("vat", vat), ("gross", amt + vat)]
    if op == "vat_remove":
        vat = _q(_div(amt * vr, _HUND + vr))
        return [("gross", amt), ("vat", vat), ("net", amt - vat)]
    if op == "wht":
        wht = _q(amt * Decimal(a["wht_rate"]) / _HUND)
        if a.get("include_vat") is not True:
            return [("amount", amt), ("wht", wht), ("payable", amt - wht)]
        vat = _q(amt * vr / _HUND)
        return [("amount", amt), ("vat", vat), ("gross", amt + vat), ("wht", wht), ("payable", amt + vat - wht)]
    if op == "discount":
        ds = a["discounts"]
        if not isinstance(ds, list) or not 1 <= len(ds) <= 5:
            raise ToolErr("calc_bad_args")
        f = _ONE
        for p in ds:
            f *= _ONE - _dec(p, 0, 100) / _HUND
        final = _q(amt * f)
        return [("amount", amt), ("final", final), ("discount_total", amt - final)]
    rate, y, n = _dec(a["rate"]), a["years"], a["per_year"]
    if type(y) is not int or not 1 <= y <= 100 or type(n) is not int or n not in (1, 2, 4, 12, 365):
        raise ToolErr("calc_bad_args")
    fv = _q(amt * (_ONE + rate / _HUND / n) ** (n * y))
    return [("principal", amt), ("fv", fv), ("interest", fv - amt)]


def _calc(a: dict) -> str:
    op = a.get("op")
    if op not in _FIELDS:
        raise ToolErr("calc_bad_args")
    req, opt = _FIELDS[op]
    if not req <= set(a) or not set(a) <= req | opt | {"op"}:
        raise ToolErr("calc_bad_args")
    if "wht_rate" in a and a["wht_rate"] not in ("1", "2", "3", "5"):
        raise ToolErr("calc_bad_args")
    if "include_vat" in a and not isinstance(a["include_vat"], bool):
        raise ToolErr("calc_bad_args")
    with localcontext(_CTX):
        rows = _eval(a) if op == "eval" else _thai(op, a)
        return "\n".join(f"{k}: {_f(v)}" for k, v in rows)


def _log(env, op, error) -> None:
    try:  # spec 10.3: op and error only, never the expression or numbers
        env.app.log.write_log("tools", "tools.calc", "ERROR" if error else "INFO", op=str(op)[:16], error=error)
    except Exception:  # logging never breaks a call
        pass


async def run(args: dict, env) -> ToolResult:
    try:
        try:
            r = ToolResult(ok=True, content=_calc(args))
        except ToolErr:
            raise
        except DivisionByZero:
            raise ToolErr("calc_div_zero") from None
        except RecursionError:
            raise ToolErr("calc_syntax") from None
        except (ArithmeticError, ValueError, TypeError, KeyError):  # InvalidOperation, Overflow, anything else numeric
            raise ToolErr("calc_overflow") from None
    except ToolErr as e:
        _log(env, args.get("op"), e.token)
        raise
    _log(env, args.get("op"), None)
    return r
