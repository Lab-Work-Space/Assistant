from core.projects.notes import next_stale, same

A = "the quick brown fox jumps over the lazy dog " * 5


def test_identical_and_whitespace_case():
    assert same(A, A)
    assert same("Hello   World", "hello world")


def test_nearly_same_and_different():
    assert same(A, A + "x")
    assert not same(A, "completely different text about budgets and tax")


def test_empty_new_is_same_as_anything_missing_prev_is_nothing():
    assert same(A, "") and same(A, "   ") and same(None, "")
    assert not same(None, "something")
    assert not same("", "something")


def test_boundary_at_090():
    prev = "a" * 100
    assert same(prev, "a" * 90 + "b" * 0 + "")  # ratio 2*90/190 = 0.947
    assert same("a" * 90 + "b" * 10, "a" * 90 + "c" * 10)  # ratio exactly 0.90
    assert not same("a" * 90 + "b" * 11, "a" * 90 + "c" * 11)  # just under 0.90


def test_next_stale_third_note_and_reset():
    s = 1
    s = next_stale(s, A, A)
    assert s == 2
    s = next_stale(s, A, A)
    assert s == 3  # caller turns 3 into stuck no_progress
    assert next_stale(s, A, "something else entirely, new result") == 1
    assert next_stale(0, None, "first note") == 1
