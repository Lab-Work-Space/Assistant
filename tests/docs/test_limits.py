"""T100-10: the Thai tests of the limits (spec 13). Also: test_split.py (part), test_search.py (extract, read)."""
import types
from datetime import datetime, timezone

import pytest

from core.db.sqlite import open_database
from core.docs import embed, search as S
from core.docs.service import DocsService
from core.docs.split import split_page
from core.tools_builtin.service import ToolErr
from tests.conftest import make_db_path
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
