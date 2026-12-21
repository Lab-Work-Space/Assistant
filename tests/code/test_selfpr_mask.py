"""TASK-089 T89-03: mask_ids / mask_gap (N3: secrets first, cut after masking)."""
import pytest

from core.code import selfpr as S

TOK = "github_pat_" + "A" * 30


@pytest.mark.parametrize("t", ["<@123>", "<@!123>", "<@&123>", "<#123>", "12345678901234567", "12345678901234567890"])
def test_mask_ids_forms(t):
    assert S.mask_ids(f"a {t} b") == "a [id] b"


def test_mask_ids_leaves_short_and_long_digit_runs():
    assert S.mask_ids("123456789012345 and 123456789012345678901") == "123456789012345 and 123456789012345678901"


def test_mask_gap_webhook_no_token_chars():
    tok = "abcDEF123_-" * 7
    out = S.mask_gap(f"see https://discord.com/api/webhooks/1234567890123456789/{tok} ok", 500)
    assert "abcDEF" not in out and "1234567890123456789" not in out


def test_mask_gap_cut_after_masking():
    t = "x" * 30 + TOK
    out = S.mask_gap(t, 40)       # the cut would fall inside the token if applied first
    assert "github_pat" not in out and "AAAA" not in out and len(out) <= 40


def test_mask_gap_pii_ids_and_empty():
    out = S.mask_gap("mail a@b.co id <@123456789012345678> tel 0812345678", 200)
    assert "a@b.co" not in out and "123456789012345678" not in out and "0812345678" not in out
    assert S.mask_gap(None, 10) == ""
