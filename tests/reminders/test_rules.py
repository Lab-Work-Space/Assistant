from datetime import date, datetime, timedelta, timezone

import pytest

from core.reminders.rules import RuleError, defuse, next_after, normalize, parse_local, render

U = timezone.utc


def test_normalize():
    assert normalize(None) == "none" and normalize(" Daily ") == "daily"
    assert normalize("weekly:thu,mon") == "weekly:mon,thu"
    assert normalize("monthly:05") == "monthly:5"
    for bad in ("weekly:mon,mon", "weekly:xx", "monthly:0", "monthly:32", "yearly", "weekly:"):
        with pytest.raises(RuleError):
            normalize(bad)


def test_monthly_no_drift():
    a = next_after("monthly:31", "09:00", datetime(2027, 1, 31, 5, tzinfo=U))
    assert a.astimezone(timezone(timedelta(hours=7))).date() == date(2027, 2, 28)
    b = next_after("monthly:31", "09:00", a)
    assert b.astimezone(timezone(timedelta(hours=7))).date() == date(2027, 3, 31)
    c = next_after("monthly:29", "09:00", datetime(2028, 2, 1, tzinfo=U))
    assert c.astimezone(timezone(timedelta(hours=7))).date() == date(2028, 2, 29)


def test_weekdays_and_weekly():
    fri = datetime(2026, 12, 4, 5, tzinfo=U)  # Fri 12:00 local
    assert next_after("weekdays", "09:00", fri).astimezone(timezone(timedelta(hours=7))).date() == date(2026, 12, 7)
    assert next_after("weekly:mon,thu", "09:00", fri).astimezone(timezone(timedelta(hours=7))).date() == date(2026, 12, 7)


def test_inclusive_and_utc_roundtrip():
    t = parse_local("2026-12-01T00:30")
    assert t == datetime(2026, 11, 30, 17, 30, tzinfo=U)  # previous UTC day
    assert next_after("daily", "00:30", t, inclusive=True) == t
    assert next_after("daily", "00:30", t) == t + timedelta(days=1)


def test_parse_local():
    assert parse_local("2028-02-29T09:00")
    for bad in ("2027-02-29T09:00", "2027-01-01T09:00:00", "2027-01-01T09:00+07:00", None):
        with pytest.raises(RuleError):
            parse_local(bad)


def test_defuse_and_render():
    s = defuse("@everyone <@123456789012345678> @here\n# big\n-# small")
    assert "@everyone" not in s and "<@1" not in s and "@here" not in s
    assert "\\# big" in s and "\\-# small" in s
    r = render("RM-0001", "x", "hi", (5, 6), "t")
    assert r.startswith("**Reminder / แจ้งเตือน RM-0001** · x <@5> <@6> (late") and r.endswith("> hi")
