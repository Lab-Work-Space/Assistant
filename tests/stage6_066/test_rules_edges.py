"""Stage 6 exploratory edges for TASK-066 recurrence (pure rules, Bangkok = UTC+7, no DST)."""
from datetime import date, datetime, timedelta, timezone
import pytest
from core.reminders import rules as R

U = timezone.utc


def u(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=U)


def local(dt):
    return dt.astimezone(R.ZoneInfo(R.TZ)).strftime("%Y-%m-%d %H:%M")


def chain(rule, hhmm, start, n):
    out, cur = [], start
    for i in range(n):
        cur = R.next_after(rule, hhmm, cur, inclusive=(i == 0))
        out.append(local(cur))
    return out


def test_monthly31_no_drift_and_leap():
    got = chain("monthly:31", "09:00", u(2027, 1, 30), 5)
    assert got == ["2027-01-31 09:00", "2027-02-28 09:00", "2027-03-31 09:00", "2027-04-30 09:00", "2027-05-31 09:00"]
    assert chain("monthly:29", "09:00", u(2028, 2, 1), 2) == ["2028-02-29 09:00", "2028-03-29 09:00"]
    assert chain("monthly:29", "09:00", u(2027, 2, 1), 2) == ["2027-02-28 09:00", "2027-03-29 09:00"]
    assert chain("monthly:30", "09:00", u(2027, 1, 31, 5), 2)[0] == "2027-02-28 09:00"


def test_leap_day_one_off_and_year_end():
    assert R.parse_local("2028-02-29T09:00") == u(2028, 2, 29, 2)
    for bad in ("2027-02-29T09:00", "2028-02-29T09:00:00", "2028-02-29T09:00+07:00", "2028-02-30T09:00", "2028-02-29 09:00", "", None):
        with pytest.raises(R.RuleError):
            R.parse_local(bad)
    assert chain("daily", "09:00", u(2027, 12, 31, 1), 2) == ["2027-12-31 09:00", "2028-01-01 09:00"]


def test_weekdays_over_weekend_and_weekly_order():
    # Fri 2027-01-01 10:00 local -> next weekdays slot Monday
    assert chain("weekdays", "09:00", u(2027, 1, 1, 3), 2) == ["2027-01-04 09:00", "2027-01-05 09:00"]
    assert R.normalize("weekly:thu,mon") == "weekly:mon,thu"
    assert chain("weekly:mon,thu", "09:00", u(2027, 1, 4, 3), 3) == ["2027-01-07 09:00", "2027-01-11 09:00", "2027-01-14 09:00"]
    for bad in ("weekly:", "weekly:mon,mon", "weekly:xyz", "monthly:0", "monthly:32", "monthly:", "monthly:-1", "monthly:1.5", "yearly", "weekly:mon,"):
        with pytest.raises(R.RuleError):
            R.normalize(bad)
    assert R.normalize("monthly:05") == "monthly:5" and R.normalize(None) == "none" and R.normalize(" DAILY ") == "daily"


def test_bangkok_midnight_crosses_utc_day():
    t = R.next_after("daily", "00:30", u(2027, 3, 1, 16, 0))  # = 23:00 local Mar 1
    assert t == u(2027, 3, 1, 17, 30) and local(t) == "2027-03-02 00:30"
    # exactly at the slot: exclusive gives next day, inclusive gives same instant
    s = u(2027, 3, 1, 17, 30)
    assert R.next_after("daily", "00:30", s) == s + timedelta(days=1)
    assert R.next_after("daily", "00:30", s, inclusive=True) == s
    # 23:59 local stays on its local day although UTC is 16:59
    assert local(R.next_after("daily", "23:59", u(2027, 3, 1, 16, 58))) == "2027-03-01 23:59"
    assert R.next_after("daily", "23:59", u(2027, 3, 1, 17, 0)) == u(2027, 3, 2, 16, 59)


def test_restart_recompute_is_from_rule_not_last_next_at():
    # a row a week overdue advances to the first slot strictly after now, not stepwise
    now = u(2027, 1, 20, 1, 0)
    assert local(R.next_after("daily", "09:00", now)) == "2027-01-20 09:00"
    assert local(R.next_after("monthly:15", "09:00", now)) == "2027-02-15 09:00"
