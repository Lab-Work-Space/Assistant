"""Pure reminder rules (TASK-066 spec 3.1, 3.2, 5.5): recurrence, local time, render. No I/O."""
import re
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import discord

TZ = "Asia/Bangkok"
DOW = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DOW_TH = ("จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์")


TICK_S = 30
MIN_AHEAD_S = 60
MAX_AHEAD = timedelta(days=365)
LATE_MAX = timedelta(hours=24)
LATE_MARK_S = 120
LEASE_S = 120
SEND_TIMEOUT_S = 15
MAX_ATTEMPTS = 3
BACKOFF_S = (60, 300)
CLAIM_BATCH = 25
RETAIN_CLOSED_DAYS = 90
RETAIN_MARKS_DAYS = 35


class RuleError(ValueError):
    pass


def normalize(rule: str | None) -> str:
    """Closed set: none | daily | weekdays | weekly:<dow,..> (stored in mon..sun order) | monthly:<1-31>."""
    r = (rule or "none").strip().lower()
    if r in ("none", "daily", "weekdays"):
        return r
    if r.startswith("weekly:"):
        days = r[7:].split(",")
        if not days or any(d not in DOW for d in days) or len(set(days)) != len(days):
            raise RuleError("repeat_invalid")
        return "weekly:" + ",".join(d for d in DOW if d in days)
    if r.startswith("monthly:") and r[8:].isdigit() and 1 <= int(r[8:]) <= 31:
        return f"monthly:{int(r[8:])}"
    raise RuleError("repeat_invalid")


def matches(rule: str, d: date) -> bool:
    if rule == "daily":
        return True
    if rule == "weekdays":
        return d.weekday() < 5
    if rule.startswith("weekly:"):
        return DOW[d.weekday()] in rule[7:].split(",")
    n = int(rule[8:])  # monthly: clamp to the month's last day, computed per month (no drift after February)
    return d.day == min(n, monthrange(d.year, d.month)[1])


def at_utc(d: date, hhmm: str, tz: str = TZ) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def next_after(rule: str, hhmm: str, after: datetime, tz: str = TZ, inclusive: bool = False) -> datetime:
    """Earliest occurrence > after (>= when inclusive). From the rule and wall time only, never from the last next_at."""
    d = after.astimezone(ZoneInfo(tz)).date()
    for _ in range(400):
        if matches(rule, d):
            t = at_utc(d, hhmm, tz)
            if t > after or (inclusive and t == after):
                return t
        d += timedelta(days=1)
    raise RuleError("repeat_invalid")


def parse_local(s: str, tz: str = TZ) -> datetime:
    """'YYYY-MM-DDTHH:MM' wall time in tz -> aware UTC. Calendar-checked (2027-02-29 refused)."""
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        raise RuleError("at_format") from None


def defuse(s: str) -> str:
    return re.sub(r"(?m)^(\s*)(-?#)", r"\1\\\2", discord.utils.escape_markdown(s)).replace("@", "@​")  # G066-08: no headings inside the quote


def render(code: str, local: str, text: str, ping: tuple[int, ...], late: str | None) -> str:
    head = f"**Reminder / แจ้งเตือน {code}** · {local}" + (" " + " ".join(f"<@{u}>" for u in ping) if ping else "")
    if late:
        head += f" (late / ล่าช้า, scheduled {late})"
    return head + "\n" + "\n".join("> " + ln for ln in defuse(text).split("\n"))
