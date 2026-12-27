"""T98-05: the pure lens choice rule (spec 4.2) and G1T098-02."""
import time
from pathlib import Path

import pytest

from core.projects.lenses import LENSES, choose, norm

F, G, S, U = "facts", "figures", "security", "user"
PLAIN, FIG, SEC, ALL = (F, U), (F, G, U), (F, S, U), (F, G, S, U)
EXAMPLES = [  # spec 4.2, one row each
    ("Write a how-to for booking a meeting room.", PLAIN),
    ("1. Open the page\n2. Press Save\nStep 3: close it", PLAIN),
    ("Summary of the 2026-12-26 meeting", PLAIN),
    ("Trends in 2026 for home cooks", PLAIN),
    ("Compare the price of three printers", FIG),
    ("The room holds 40 people", FIG),
    ("Sales grew 12%", FIG),
    ("Total: 1,250.00 baht", FIG),
    ("A budget of 2000 baht", FIG),
    ("Draft a reply to a customer", SEC),
    ("Check the contract terms", SEC),
    ("Who has access to the shared drive", SEC),
    ("Call 02-123-4567", ALL),
    ("Quote for the customer: 5,000 THB", ALL),
    ("เขียนวิธีจองห้องประชุม", PLAIN),
    ("ขั้นตอนที่ 1 เปิดหน้าเว็บ ขั้นตอนที่ 2 กดบันทึก", PLAIN),
    ("บทบาทของหัวหน้าทีม", PLAIN),
    ("บรรยากาศสงบและอบอุ่น", PLAIN),
    ("เพิ่มประสิทธิภาพการประชุม", PLAIN),
    ("ตรวจสัญญาณอินเทอร์เน็ต", PLAIN),
    ("แนวโน้มปี 2569", PLAIN),
    ("สรุปประชุมวันที่ 26/12/2569", PLAIN),
    ("งบทำการตลาดไตรมาสหน้า", FIG),
    ("ค่าห้องคืนละ ๑,๕๐๐ บาท", FIG),
    ("คำนวณภาษีมูลค่าเพิ่ม", FIG),
    ("มีผู้เข้าร่วม 35 คน", FIG),
    ("ช่วยคำนวณให้หน่อย", FIG),
    ("ร่างข้อความตอบลูกค้า", SEC),
    ("ตรวจสัญญาเช่า", SEC),
    ("ใครมีสิทธิ์เข้าถึงโฟลเดอร์กลาง", SEC),
    ("นโยบายข้อมูลส่วนบุคคล", SEC),
    ("ใบเสนอราคาให้ลูกค้า 20,000 บาท", ALL),
    ("See https://example.com/a/123456789012 for the guide", PLAIN),
]
PERSONAL = [
    # G1T098-02
    "Send the file to somchai@example.com",
    "รายชื่อผู้สมัคร: นายสมชาย ใจดี ที่อยู่ ถนนสุขุมวิท",
    "เงินเดือนของทีม", "Salary list of the team",
    "Home address and date of birth", "NDA for the supplier", "Refund policy", "ข้อมูลผู้ป่วย",
    # one per added word
    "ที่อยู่: 99/1", "กรอกชื่อและที่อยู่", "ขอที่อยู่จัดส่ง", "บันทึกที่อยู่\nแล้วส่ง", "วันเกิดของทีม", "วัน เดือน ปีเกิด",
    "ขอคืนเงิน", "ประวัติคนไข้", "รายชื่อผู้สมัคร", "Collect each member's address", "List the applicants",
    "Patient records", "Payroll run", "Staff birthdays", "Sign the non-disclosure form",
]
ORDINARY = [
    "ร้านที่อยู่ใกล้สำนักงาน", "สิ่งที่อยู่ในกล่อง", "ปัญหาที่อยู่ตรงหน้า", "คนที่อยู่ในทีม", "สรุปวันเกิดเหตุ",
    "ปีเกิดการเปลี่ยนแปลง", "ทุกวันเกิดปัญหาเดิม", "This page addresses the problem", "Address each comment in turn",
    "Explain the agenda", "Update the standard", "A patiently written guide",
]


@pytest.mark.parametrize("text,want", EXAMPLES)
def test_spec_examples(text, want):
    assert choose(text) == want


@pytest.mark.parametrize("text", PERSONAL)
def test_personal_data_picks_security(text):
    assert "security" in choose(text)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_words_do_not_pick_security(text):
    assert choose(text) == PLAIN


def test_every_part_counts_and_none_is_skipped():
    assert choose("Plan", None, "", "for the customer", "5 rooms") == ALL


def test_sara_am_matches_after_norm():
    assert norm("คำนวณ น้ำ ｔｏｔａｌ") == "คำนวณ น้ำ total"
    assert choose("จำนวนเงินเดือน") == SEC


def test_names_equal_the_checklists():
    root = Path(__file__).resolve().parents[2] / "prompts" / "_system"
    assert tuple(LENSES) == ALL
    for key, (en, th) in LENSES.items():
        assert (root / f"qa-{key}.md").read_text(encoding="utf-8").splitlines()[0] == f"# {en} / {th}"


@pytest.mark.parametrize("unit", ["a", "1", "1 ", " ", "\n", "a.", "a@", "ที่อยู่ ", "address ", "วันเกิด"])
def test_long_input_is_fast(unit):
    text = (unit * 26000)[:26000]
    start = time.monotonic()
    choose(text)
    assert time.monotonic() - start < 1
