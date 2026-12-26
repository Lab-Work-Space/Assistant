"""Split a total in whole satang into installments; the remainder goes to the first ones."""
import json
import sys

MAX_INSTALLMENTS = 1000
MAX_TOTAL = 10 ** 17 - 1  # 999,999,999,999,999.99 baht in satang


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def split(total: int, n: int) -> list[int]:
    base, rem = divmod(total, n)
    return [base + 1] * rem + [base] * (n - rem)


def main() -> dict:
    try:
        args = json.loads(sys.stdin.readline())["args"]
    except Exception:
        return {"ok": False, "error": "bad_input"}
    if not isinstance(args, dict):
        return {"ok": False, "error": "bad_input"}
    if "total_satang" not in args:
        return {"ok": False, "error": "missing_total"}
    if "installments" not in args:
        return {"ok": False, "error": "missing_installments"}
    total, n = args["total_satang"], args["installments"]
    if not _is_int(total) or total <= 0:
        return {"ok": False, "error": "invalid_total"}
    if total > MAX_TOTAL:
        return {"ok": False, "error": "total_too_large"}
    if not _is_int(n) or n < 1:
        return {"ok": False, "error": "invalid_installments"}
    if n > MAX_INSTALLMENTS:
        return {"ok": False, "error": "too_many_installments"}
    if n > total:
        # Some installments would be 0 satang.
        return {"ok": False, "error": "total_too_small"}
    return {"ok": True, "content": json.dumps(split(total, n))}


if __name__ == "__main__":
    print(json.dumps(main()))
