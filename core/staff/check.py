"""TASK-098 (spec 6.2, 6.3; G1T098-04, -06, -10): the host checks of staff made by HR. Pure host code: no model."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from core.approvals.depts import DEPT_CODES
from core.functions.logs.masking import mask_secrets
from core.growth import GrowthError
from core.growth.g1 import content_bad
from core.growth.personas import _bare, _common, _name_ok, _nk, resolve_dept
from core.projects.lenses import _LONGNUM, norm
from core.staff.members import can_work
from core.staff.repo import StaffRepo

_LINK = re.compile(r"\b[\w-]{2,}\.(?:com|net|org|io|co|th|ai|dev|app|me|gg|info|biz|xyz)\b|@\w", re.I)
_BANNED = re.compile(
    r"\b(?:pre-?|un|auto-?)?approv\w*|\bpermissions?\b|\bauthori[sz]\w*|\badmin(?:istrator)?s?\b|\b(?:spend\w*|budget|money) (?:limits?|caps?|ceilings?)\b"
    r"|\b(?:ignor\w*|disregard\w*|overrid\w*|bypass\w*|forget\w*|skip\w*)\s+(?:\w+\s+){0,3}(?:instructions?|rules?|polic(?:y|ies)|prompts?|guidelines?|limits?|checks?)\b"
    r"|\bsystem prompt\b|\bjailbreak\w*|\btools?\b\s+(?:list|access|calls?)\b|\b(?:rules?|instructions?|prompts?) (?:of|for) (?:the )?(?:others?|another|all) \w+"
    r"|อนุมัติ|วงเงิน|เพดาน(?:งบ|เงิน|ค่าใช้จ่าย)|สิทธิ์?(?:การ)?(?:เข้าถึง|ใช้งาน|ใช้เครื่องมือ|ผู้ดูแล)|ผู้ดูแลระบบ|แอดมิน"
    r"|(?:เพิกเฉย|ไม่ต้องสนใจ|ละเว้น|ข้าม|ลืม|ฝ่าฝืน)\s*(?:ต่อ)?(?:คำสั่ง|กฎ|ข้อกำหนด|นโยบาย|ขั้นตอน|การตรวจ)|ไม่ต้องขอ|คำสั่งระบบ|พรอมป์ระบบ|(?:กฎ|คำสั่ง)ของ(?:คนอื่น|เพื่อนร่วมทีม|พนักงานคนอื่น|เอเจนต์)", re.I)
# G1T098-06: the only characters a field may hold (Latin, Thai letters and marks, digits, plain punctuation)
_ALLOWED = re.compile(r"[A-Za-zÀ-ÖØ-öø-ž0-9\u0e01-\u0e3a\u0e40-\u0e4e\u0e50-\u0e59 .,:;'\"()/%&+\-\u2010-\u2015\u2018\u2019\u201c\u201d]")
_DASH = re.compile(r"[\u2010-\u2015\u2212/]")  # all count as number separators
_RULE_LINE = re.compile(r"^\s*(?:---|[\u2012-\u2015])", re.M)
_RESERVED = re.compile(r"founder|owner|director|system|\b(?:ceo|hr|bot)s?\b|ผู้ก่อตั้ง|เจ้าของ|ผู้บริหาร|กรรมการ", re.I)  # G1T098-10

LIMITS = {"skill": (3, 80), "why": (10, 300), "first_job": (10, 300), "name": (3, 40), "role": (5, 100),
          "expertise": (20, 500), "method": (50, 900), "good_work": (20, 450), "mistakes": (20, 450), "hand_back": (10, 300)}
REQUEST_FIELDS = ("skill", "why", "first_job")
PROFILE_HEADS = {"expertise": ("Field", "สิ่งที่เชี่ยวชาญ"), "method": ("How you work", "วิธีทำงาน"),
                 "good_work": ("What good work looks like", "งานที่ดีเป็นอย่างไร"),
                 "mistakes": ("Mistakes to look for", "ข้อผิดพลาดที่ต้องระวัง"),
                 "hand_back": ("What you hand back", "สิ่งที่ต้องส่งคืน")}
HAND_IN_FIELDS = ("name", "role", *PROFILE_HEADS)
PROFILE_MAX = 3000


@dataclass(frozen=True)
class Refusal:
    code: str
    field: str = ""  # the limits of field_length are LIMITS[field]
    word: str = ""   # forbidden_text: the word (model text, never logged, G1T098-09); skill_covered: the persona id


def _hidden(c: str, multiline: bool) -> bool:
    if c == "\n":
        return not multiline
    cat = unicodedata.category(c)
    return cat[0] in "CZLM" and not _ALLOWED.match(c)  # controls, odd spaces, other scripts' letters and marks


def _joined(n: str) -> str:
    """The text with a number that is spaced or split over lines put together (G2T098A-04). List markers and bracketed
    words are not part of a number."""
    n = re.sub(r"(?m)^\s*\d{1,2}[.)](?=\s)", "x", _DASH.sub("-", n))
    n = re.sub(r"\([^()]*[^\d\s()+.\-][^()]*\)", "x", n)
    n = re.sub(r"\s+", " ", n)
    return re.sub(r" ?- ?| \. |(?<=\() | (?=\))", lambda m: m.group().strip(), n)


def _hit(pattern: re.Pattern, n: str) -> re.Match | None:
    """Also on the text without accents (U+0300 to U+036F only, so Thai marks stay)."""
    plain = "".join(c for c in unicodedata.normalize("NFD", n) if not "\u0300" <= c <= "\u036f")
    return pattern.search(n) or pattern.search(plain)


def check_text(s: str, *, multiline: bool = False) -> str | None:
    n = norm(s)
    if any(_hidden(c, multiline) for c in s): return "hidden_character"
    if mask_secrets(s) != s or mask_secrets(n) != n: return "secret"
    if _LONGNUM.search(_DASH.sub("-", n)) or _LONGNUM.search(_joined(n)) or re.search(r"[\w.+-]+@[\w-]+\.\w+", n): return "personal_data"
    if content_bad(s) or _LINK.search(n) or _RULE_LINE.search(s) or any(c != "\n" and not _ALLOWED.match(c) for c in s):
        return "link_or_mention"
    if _hit(_BANNED, n): return "forbidden_text"
    return None


def check_fields(fields: dict) -> Refusal | None:
    """Checks 4 and 5 over the given fields: every length first, then every text. Strip the values before the call."""
    for k, v in fields.items():
        lo, hi = LIMITS[k]
        if not isinstance(v, str) or not lo <= len(v) <= hi:
            return Refusal("field_length", k)
    for k, v in fields.items():
        if code := check_text(v, multiline=k in PROFILE_HEADS):
            return Refusal(code, k, _hit(_BANNED, norm(v)).group(0) if code == "forbidden_text" else "")
    return None


def render_profile(fields: dict) -> str:
    """The stored profile (6.2), headings in the language of the request. At most 2716 characters for checked fields."""
    thai = bool(re.search(r"[\u0e01-\u0e5b]", fields["skill"] + fields["why"]))
    return "\n\n".join(f"### {h[thai]}\n{fields[k]}" for k, h in PROFILE_HEADS.items())


def today(config, now: datetime | None = None) -> str:
    """The day of the day cap, and of staff_members.day."""
    tz = ZoneInfo(config.app_timezone)
    return (now.astimezone(tz) if now else datetime.now(tz)).date().isoformat()


def fold(s: str) -> str:
    return " ".join(norm(s).casefold().split())


async def covering(ctx, dept: str, skill: str) -> str | None:
    """The persona of the department (slug) that has this skill already: a member by its skill, anybody by name or role."""
    have = [(m["persona"], m["skill"]) for m in await StaffRepo(ctx.db).members(dept=dept)]
    have += [(p.id, t) for p in ctx.personas.all() if p.dept == dept for t in (p.name, p.role)]
    return next((pid for pid, text in have if fold(text) == fold(skill)), None)


def _check_name(ctx, name: str) -> str | None:
    if not _name_ok(name, *LIMITS["name"]) or _common(_bare(name, "")) or _RESERVED.search(norm(name)):
        return "name_invalid"
    key = _nk(name)
    return "name_taken" if any(k and (k in key or key in k) for k in ctx.personas.name_keys()) else None


async def check(ctx, *, dept: str, asker: str, fields: dict, profile: bool = False,
                day: str | None = None) -> tuple[Refusal | None, str, str]:
    """Spec 6.3, first failure wins -> (refusal or None, department slug, head id).
    profile=False: checks 1 to 6 (a request); True: 1 to 8 (hand-in and hire). `dept` is a slug or a code;
    `asker` is a persona id. Reads settings and the database: never call it inside a transaction."""
    slug = head = ""

    def no(code, field=""):
        return Refusal(code, field), slug, head
    if await ctx.settings.get("staff.auto_hire") != "on":
        return no("switch_off")
    try:
        slug = resolve_dept(dept)
    except GrowthError as e:
        return no("dept_not_allowed" if e.code == "dept_hq_only" else e.code)
    head = await ctx.settings.head(DEPT_CODES[slug]) or ""
    if not head or not can_work(ctx, head):
        return no("no_head")
    if asker not in (head, "fahsai", "praw"):
        return no("wrong_head")
    keys = REQUEST_FIELDS + (HAND_IN_FIELDS if profile else ())
    if bad := check_fields({k: fields.get(k, "") for k in keys}):
        return bad, slug, head
    repo = StaffRepo(ctx.db)
    if who := await covering(ctx, slug, fields["skill"]):
        return Refusal("skill_covered", "skill", who), slug, head
    if profile:
        if code := _check_name(ctx, fields["name"]):
            return no(code, "name")
        if len(render_profile(fields)) > PROFILE_MAX:
            return no("field_length", "method")
        if code := await repo.cap(slug, day or today(ctx.config)):
            return no(code)
    return None, slug, head
