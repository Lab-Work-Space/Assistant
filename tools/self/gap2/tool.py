"""Convert a numeric amount to Thai Baht text (BAHTTEXT style)."""
import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

DIGITS = ["ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
PLACES = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
LIMIT = Decimal(10) ** 15  # up to 999,999,999,999,999.99


def _group(n: int, has_high: bool = False) -> str:
    """Words for 0 < n < 1,000,000; has_high means millions precede it (1,000,001 -> ...ล้านเอ็ด)."""
    out = []
    s = str(n)
    size = len(s)
    for i, ch in enumerate(s):
        d = int(ch)
        pos = size - 1 - i
        if d == 0:
            continue
        if pos == 0 and d == 1 and (n > 1 or has_high):
            out.append("เอ็ด")
        elif pos == 1 and d == 1:
            out.append("สิบ")
        elif pos == 1 and d == 2:
            out.append("ยี่สิบ")
        else:
            out.append(DIGITS[d] + PLACES[pos])
    return "".join(out)


def words(n: int) -> str:
    """Words for n >= 1, using ล้าน for every six digits."""
    if n < 1_000_000:
        return _group(n)
    high, low = divmod(n, 1_000_000)
    return words(high) + "ล้าน" + (_group(low, True) if low else "")


def bahttext(amount: Decimal) -> str:
    q = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    neg = q < 0
    q = abs(q)
    baht = int(q)
    satang = int((q - baht) * 100)
    if baht == 0 and satang == 0:
        return "ศูนย์บาทถ้วน"
    text = ""
    if baht:
        text = words(baht) + "บาท"
    text += words(satang) + "สตางค์" if satang else "ถ้วน"
    return ("ลบ" if neg else "") + text


def parse(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return Decimal(repr(raw)) if raw == raw and raw not in (float("inf"), float("-inf")) else None
    if isinstance(raw, str):
        s = raw.strip().replace(",", "").replace(" ", "")
        if len(s) > 40 or not NUM_RE.fullmatch(s):
            return None
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def main() -> dict:
    try:
        args = json.loads(sys.stdin.readline())["args"]
    except Exception:
        return {"ok": False, "error": "bad_input"}
    if not isinstance(args, dict) or "amount" not in args:
        return {"ok": False, "error": "missing_amount"}
    amount = parse(args["amount"])
    if amount is None:
        return {"ok": False, "error": "invalid_amount"}
    if abs(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) >= LIMIT:
        return {"ok": False, "error": "amount_too_large"}
    return {"ok": True, "content": bahttext(amount)}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
