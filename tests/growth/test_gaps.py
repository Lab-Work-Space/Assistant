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
