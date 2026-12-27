"""Which QA lenses run for a task (spec 4.1, 4.2; widened by G1T098-02). Pure host code: no model."""
import re
import unicodedata


def norm(s):
    """NFKC splits Thai sara am (ำ) into two characters; put it back, or no word with it matches."""
    return unicodedata.normalize("NFKC", s).replace("\u0e4d\u0e32", "\u0e33")


LENSES = {  # key: (English, Thai); order is the output order, checklist is prompts/_system/qa-<key>.md
    "facts": ("Facts and sources", "ข้อเท็จจริงและแหล่งที่มา"),
    "figures": ("Figures and money", "ตัวเลขและเงิน"),
    "security": ("Security, privacy and law", "ความปลอดภัย ข้อมูลส่วนบุคคล และกฎหมาย"),
    "user": ("The user's view", "มุมมองผู้ใช้"),
}
_URL = re.compile(r"https?://\S+")
_PLAIN_NUM = re.compile(
    r"^[ \t]*(?:[-*#]+[ \t]*)?\d{1,2}[.)](?=[ \t])"                         # list marks
    r"|\bT\d{1,2}\b"                                                          # task numbers
    r"|(?:step|ขั้นตอนที่|ขั้นที่|ข้อที่|ข้อ)[ \t]*\d{1,2}\b"                    # step labels
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{1,2}[:.]\d{2}[ \t]*(?:น\.|am\b|pm\b)"  # dates, times
    r"|\b(?:19|20|25)\d{2}\b(?![.,]?\d)(?![ \t]*(?:บาท|baht|thb|usd|%))",     # years
    re.I | re.M)
_FIG = re.compile(
    r"\d|[$฿€£%]|(?<!บท)บาท|(?<!ส)งบ|ราคา|ต้นทุน|ภาษี|กำไร|ขาดทุน|ร้อยละ|เปอร์เซ็นต์|ยอดรวม|ผลรวม|คำนวณ|ค่าใช้จ่าย|ส่วนลด|ประมาณการ"
    r"|\b(?:prices?|pricing|costs?|budgets?|tax(?:es)?|vat|totals?|sums?|percent(?:age)?|calculat\w*|estimates?|profits?|revenue|discounts?|figures?|formulas?)\b", re.I)
_SEC = re.compile(
    r"ข้อมูลส่วน(?:บุคคล|ตัว)|ลูกค้า|เบอร์โทร|อีเมล|บัตรประชาชน|สัญญา(?!ณ)|ข้อตกลง|กฎหมาย|ลิขสิทธิ์|ใบอนุญาต|(?<!ประ)สิทธิ|รหัสผ่าน|เข้าสู่ระบบ|เข้าถึง|ความลับ|ความปลอดภัย|รับประกัน|รับรอง|พนักงาน"
    r"|\b(?:pdpa|gdpr|privacy|personal data|customers?|clients?|e-?mails?|phone|passports?|contracts?|agreements?|terms|legal|laws?|licen[cs]\w*|copyrights?|"
    r"permissions?|access|passwords?|log-?ins?|credentials?|tokens?|api keys?|confidential|security|guarantees?|warrant\w*|promises?|employees?)\b", re.I)
_LONGNUM = re.compile(r"\d(?:[ .\-()]{0,2}\d){8,}")
# G1T098-02: personal data. Thai has no word boundaries and "ที่อยู่" also means "that is at",
# so it is an address unless a place or state word follows; unsure counts as an address.
_PII = re.compile(
    r"(?<=[\w.+-])@[\w-]{1,63}\.[a-z]{2}"
    r"|ที่อยู่(?![ \t]*(?:ใน(?!การ)|ใกล้|ไกล|ห่าง|ตรง|บน|ใต้|ข้าง|หน้า|หลัง|นอก|ด้าน|ระหว่าง|แถว|รอบ|กับ|ด้วย|ที่|แล้ว|ได้|ไม่|มา))"
    r"|(?:วัน|ปี)เกิด(?!เหตุ|ขึ้น|การ|ปัญหา)|เงินเดือน|ผู้สมัคร|ผู้ป่วย|คนไข้|คืนเงิน"
    r"|\b(?:address(?:es)?(?![ \t]+(?:the|this|that|these|those|each|all|our|a|an)\b)|birth[ -]?dates?|dates? of birth|birthdays?|dob"
    r"|salar(?:y|ies)|payroll|wages?|applicants?|patients?|refund\w*|ndas?|non-disclosure)\b", re.I | re.M)


def choose(*parts):
    raw = norm("\n".join(p for p in parts if p))
    text = _URL.sub(" ", raw)
    out = ["facts"]
    if _FIG.search(_PLAIN_NUM.sub(" ", text)): out.append("figures")
    if _SEC.search(text) or _PII.search(text) or _LONGNUM.search(text): out.append("security")
    return (*out, "user")


def task_block(t: dict) -> str:
    """The trusted part of a round, a check and a review: only Founder-approved or Founder-written text. The founder's words can change
    the criterion, so everyone who judges the result must see them (live 2026-12-27: a check kept asking for a test the founder had answered)."""
    return (f"## Approved task\n{t['title']}\n{t['what']}\nDone when: {t['done_when']}"
            + (f"\nPlanned outside step ({t['step_kind']}): {t['step_what']}" if t["step_kind"] else "")
            + ("\n\n## Words of the founder\n" + ("[older words cut]\n" if len(t["owner_words"]) >= 4000 else "") + t["owner_words"]
               if t["owner_words"] else ""))
