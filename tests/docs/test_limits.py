"""T100-10: the Thai tests of the limits (spec 13). Also: test_split.py (part), test_search.py (extract, read)."""
import types
from datetime import datetime, timezone

import pytest

from core.db.sqlite import open_database
from core.discord import docs_cards as C
from core.discord import docs_commands as D
from core.docs import embed, search as S
from core.docs.service import DocsService
from core.docs.split import split_page
from core.tools_builtin.service import ToolErr
from tests.conftest import make_db_path
from tests.discord.test_docs_cards import card, w  # noqa: F401  (w is a fixture)
from tests.discord.test_docs_commands import run
from tests.docs._service_env import doc
from tests.docs.test_search import add, find, one, svc  # noqa: F401  (svc is a fixture)

TH = "การเก็บรหัสผ่านของผู้ใช้อย่างปลอดภัย"


def thai(n):
    return (TH * (n // len(TH) + 1))[:n]


def test_thai_vector_text_never_cut():
    body = thai(20_000)
    parts = split_page("k", thai(500), f"# {thai(500)}\n\n## {thai(500)}\n\n{body}")
    assert len(parts) > 1 and "".join(p.body for p in parts) == body
    for p in parts:
        assert len(embed.doc_text(p.title, p.head, p.body).encode()) < embed.MAX_BYTES


def test_thai_heading_cut():
    head = thai(400)
    (part,) = split_page("k", "t", f"# {head}\n\nbody")
    assert head.startswith(part.head) and len(part.head) <= 300
    assert 697 < len(part.head.encode()) <= 700  # the bytes are reached first, between two characters


def test_thai_title_limit():
    title = thai(200)
    (part,) = split_page("k", title, "body")
    assert title.startswith(part.title) and len(part.title) <= 120
    assert 197 < len(part.title.encode()) <= 200
    (latin,) = split_page("k", "a" * 200, "body")
    assert latin.title == "a" * 120


async def test_thai_query_limit(svc):
    await add(svc, 1, one(TH))
    assert (await find(svc, thai(300))).hits and (await find(svc, thai(3))).hits
    for bad in (thai(301), thai(1)):
        with pytest.raises(ToolErr, match="invalid_arguments"):
            await find(svc, bad)


async def test_thai_long_query_capped(svc):
    text = "".join(chr(c) for c in range(0x0E01, 0x0E2F)) + "".join(chr(c) for c in range(0x0E2E, 0x0E00, -1))
    grams = S.thai_grams(text)
    assert len(grams) == S.TH_GRAMS == 60
    await add(svc, 1, one(text[-10:]))  # words past the cap are not searched
    assert (await find(svc, text)).hits == ()


async def test_thai_notice_fits(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    service = DocsService.__new__(DocsService)  # `_post` needs the clock only
    service.clock = lambda: datetime(2026, 12, 27, tzinfo=timezone.utc)
    await service._post(db, "live", "room", 1, thai(1801))
    row = types.SimpleNamespace(**await db.fetchrow("SELECT text FROM docs_posts"))
    assert row.text == thai(1800)
    await db.close()


async def test_thai_card_fits(w):
    url = "https://docs.example.com/" + "_*" * 230
    w.web[url] = doc(("หัวข้อ", "*_[การเก็บรหัสผ่าน]" * 400), title="*ก" * 100)
    _, _, m = await card(w, url)
    stored = (await w.ctx.db.fetchrow("SELECT address, title FROM docs_sources"))
    e = m.kw["embeds"][0]
    assert f"`{stored['address']}`" in e.description  # the final address is never cut
    assert len(e.description) <= 4000 and len(e.title) <= 256 and e.description.index(C.LATER) > 0  # nothing fell off the end
    first = e.description.split("บรรทัดแรก ยังไม่ได้ตรวจ:\n")[1].split("\n")[0]
    assert len(first) <= 300


async def test_thai_list_fits(w, monkeypatch):
    rows = [{"id": n, "title": "ก*" * 60, "state": "live", "held": True, "parts": 99999, "have": 99999, "want": 99999,
             "date": "2026-12-27"} for n in range(1, 21)]

    async def listing(scopes=None):
        return rows
    monkeypatch.setattr(w.svc, "listing", listing)
    i = await run(w, D.docs_list)
    msgs = [c for c, _ in i.followup.said]
    assert all(len(m) <= 2000 for m in msgs)
    lines = "\n".join(msgs).split("\n")
    assert len(lines) == 20 and all(x.startswith("D") and x.endswith("(มีเวอร์ชันใหม่รออนุมัติ)") for x in lines)


async def test_long_list_shows_the_newest_and_says_how_many_are_left(w, monkeypatch):
    rows = [{"id": n, "title": "t", "state": "live", "held": False, "parts": 1, "have": 0, "want": 0,
             "date": "2026-12-27"} for n in range(1, 131)]

    async def listing(scopes=None):
        return rows
    monkeypatch.setattr(w.svc, "listing", listing)
    i = await run(w, D.docs_list)
    lines = "\n".join(c for c, _ in i.followup.said).split("\n")
    assert lines[0].startswith("D31 ") and lines[99].startswith("D130 ") and lines[100:] == [D.MORE.format(n=30)]
