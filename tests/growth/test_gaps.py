"""TASK-089 T89-07: pure rules of core/growth/gaps.py (test #49, RF-04)."""
import pytest

from core.growth import gaps as G

BASE = "Convert PDF invoices to CSV rows"


def test_constants():
    assert (G.GROW_OPEN_MAX, G.GROW_DAY_MAX, G.GROW_SIGNAL_DAY_MAX, G.GROUP_ATTEMPTS_MAX, G.RETENTION_DAYS,
            G.GAP_PER_PERSON_DAY, G.GAP_ALL_DAY, G.CORROBORATE_MIN) == (2, 3, 1, 2, 90, 10, 200, 0.6)
    assert G.TOOL_EXCLUDE == {"code_task", "gap_report", "gap_list", "gap_group"} and "ValueError" in G.TOOL_FAIL_CLASSES


def test_counted_events_not_excluded():
    for e in G.COUNTED_EVENTS:
        assert e not in G.EXCLUDED_EVENTS and not e.startswith(G.EXCLUDED_PREFIXES) and not e.endswith(G.EXCLUDED_SUFFIXES), e
    assert not set(G.COUNTED_EVENTS) & set(G.EXCLUDED_SYSTEMS) and len(G.COUNTED_EVENTS) == 30


def test_no_stop_word_filter_short_tokens_kept():
    assert G.words("a to of PDF") == {"a", "to", "of", "pdf"}
    assert G.words("Convert PDF-to-CSV") == {"convert", "pdf", "to", "csv"}


def test_stop_word_tail_not_near():  # A3
    assert not G.near(G.words(BASE), G.words(BASE + " you should then use this tool when you want"))
    assert not G.near(G.words(BASE), G.words(BASE + " if it is ok, do so, as we all do it, you should not"))


def test_thai_never_corroborates():
    assert G.words("แปลง PDF เป็น CSV") == frozenset() and G.words("ภาษาไทยล้วน") == frozenset()
    assert not G.near(G.words(BASE), G.words(BASE + " ขอบคุณครับ"))
    assert not G.near(G.words("ไทย"), G.words("ไทย"))


def test_jaccard_boundary():
    a = frozenset(map(str, range(100)))
    assert G.near(a, frozenset(map(str, range(60)))) and not G.near(a, frozenset(map(str, range(59))))  # 0.60 near, 0.59 not


def test_words_odd_inputs():  # RF-04
    assert G.words("\u212a") == frozenset() and G.words("\u0130 PDF") == frozenset()
    assert G.words("pdf_to_csv") == {"pdf", "to", "csv"} and G.words("2024 12") == {"2024", "12"}
    assert G.words("") == frozenset()


def test_near_two_empty_false():
    assert G.near(frozenset(), frozenset()) is False and G.near(frozenset("a"), frozenset()) is False


# ---- T89-08: GapService.gap_report (#06-#09, RF-05)
import types

import sqlite3

from core.growth import gaps as GG
from core.interfaces import Actor, ToolContext
from core.approvals import service as appsvc

FOUNDER = "12345678901234567"


class Log:
    def __init__(self):
        self.recs = []

    def write_log(self, system, event, level="INFO", **f):
        self.recs.append(dict(system=system, event=event, level=level, **f))


def svc(db):
    ctx = types.SimpleNamespace(db=db, log=Log(), config=types.SimpleNamespace(owner_discord_user_id=int(FOUNDER)), approver_policy=None)
    return GG.GapService(ctx)


def tc(run="r1", trigger="human_message", uid=int(FOUNDER), tainted=False, actor=...):
    a = Actor("discord", str(uid)) if actor is ... else actor
    ag = types.SimpleNamespace(id="praw", dept="engineering")
    return ToolContext(agent=ag, run_id=run, guild_id=1, channel_id=10, thread_id=None, trigger=trigger, human_user_id=uid,
                       sink=None, origin="discord", human_actor=a, tainted=tainted)


NEED = {"kind": "tool", "need": "Convert PDF invoices to CSV"}


async def rows(db):
    return await db.fetch("SELECT * FROM gaps ORDER BY id")


async def test_initial_offers_override_only_spec(db):
    (s,) = await svc(db).initial(None, "x")
    assert s.name == "gap_report" and s.override_only and s.parameters["additionalProperties"] is False


async def test_eligible_report_stores_untainted_and_logs_no_text(db):
    s = svc(db)
    r = await s._report(tc(), NEED)
    assert r.ok and r.content == GG.R1.format(id=1)
    (row,) = await rows(db)
    assert (row["tainted"], row["requester_id"], row["is_founder"], row["source"], row["run_trigger"], row["persona"], row["group_id"]) == \
        (0, int(FOUNDER), 1, "agent", "human_message", "praw", None)
    (rec,) = s.ctx.log.recs
    assert rec == dict(system="gaps", event="gap.recorded", level="INFO", id=1, kind="tool", source="agent", tainted=0)


@pytest.mark.parametrize("kw", [dict(trigger=t) for t in ("task_assigned", "brainstorm_turn", "brainstorm_summary", "approval_decided",
                                                         "approval_review", "self_grow", "voice_note")]
                         + [dict(tainted=True), dict(uid=None, actor=None)])
async def test_ineligible_matrix_tainted(db, kw):
    await svc(db)._report(tc(**kw), NEED)
    assert (await rows(db))[0]["tainted"] == 1


async def test_check_refuses_untainted_voice_note_row(db):
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute("INSERT INTO gaps (kind,source,need,persona,channel_id,run_trigger,tainted) VALUES ('tool','agent','n','praw',1,'voice_note',0)")


async def test_masking_at_store(db):
    s = svc(db)
    bad = "mail a@b.co id <@123456789012345678> <#123456789012345678> 1234567890123456789 ghp_" + "a" * 36
    await s._report(tc(), {"kind": "bug", "need": bad, "example": "sk-ant-api03-" + "x" * 40})
    (row,) = await rows(db)
    for t in ("a@b.co", "123456789012345678", "ghp_aaaa"):
        assert t not in row["need"]
    assert "xxxx" not in row["example"]


async def test_webhook_and_straddle_masked(db):
    s = svc(db)
    hook = "https://discord.com/api/webhooks/123456789012345678/" + "A1b2" * 17
    await s._report(tc(run="a"), {"kind": "bug", "need": "see " + hook})
    tok = "ghp_" + "Z" * 36
    await s._report(tc(run="b"), {"kind": "bug", "need": "x" * 190 + tok})
    for row in await rows(db):
        assert "A1b2A1b2" not in row["need"] and "ZZZZ" not in row["need"] and "ghp_" not in row["need"]


async def test_empty_need_invalid(db):
    r = await svc(db)._report(tc(), {"kind": "bug", "need": " \x00\x07   "})
    assert not r.ok and r.error == "gap_refused:gap_invalid"
    assert await rows(db) == []


async def test_once_per_run_and_person_rate(db):
    s = svc(db)
    await s._report(tc(), NEED)
    r = await s._report(tc(), NEED)
    assert r.ok and r.content == GG.R2 and len(await rows(db)) == 1
    for i in range(9):
        assert (await s._report(tc(run=f"x{i}"), NEED)).ok
    r = await s._report(tc(run="x10"), NEED)
    assert not r.ok and r.error == "gap_refused:gap_rate"


async def test_gap_rate_overall_200(db):  # RF-05
    for i in range(200):
        await db.execute("INSERT INTO gaps (kind,source,need,persona,channel_id,requester_id,run_trigger,tainted) "
                         "VALUES ('tool','agent','n','praw',1,?1,'human_message',0)", 100 + i)
    r = await svc(db)._report(tc(uid=12345678901234999), NEED)
    assert r.error == "gap_refused:gap_rate"


async def test_run_lru_evicts_oldest(db):  # RF-05
    s = svc(db)
    s.ctx.config.owner_discord_user_id = None
    for i in range(GG.RUN_LRU + 1):
        s._runs[f"r{i}"] = True
        if len(s._runs) > GG.RUN_LRU:
            s._runs.popitem(last=False)
    await s._report(tc(run="new", uid=12345678901234998), NEED)
    assert len(s._runs) == GG.RUN_LRU and "r0" not in s._runs and "new" in s._runs


async def test_report_is_owner_exception_stores_zero(db, monkeypatch):  # RF-05
    async def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(GG, "is_owner", boom)
    await svc(db)._report(tc(), NEED)
    assert (await rows(db))[0]["is_founder"] == 0
