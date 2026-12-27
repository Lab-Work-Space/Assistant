"""Voice talk mode (TASK-070): a spoken utterance that starts with a persona name becomes that member's typed turn.
Everything else is discarded: never stored, posted, logged or buffered. Log fields are ids, codes and ms only."""
import types
import unicodedata
from types import SimpleNamespace

import discord

from core.agents.persona import _ZW, normalise
from core.functions.logs.masking import mask_secrets
from core.gate.reply_gate import COMMON_NAMES, VOCATIVES, _standalone
from datetime import datetime, timezone

from core.voice import transcript
from core.voice.session import sanitize_name

ARM_S = 8  # a name said alone (then a pause) makes the same member's next utterance count for this long
# G1T070-01: role words name a job, not a person ("Backend is down" is not a call), so they never trigger by voice.
ROLE_WORDS = {normalise(w) for w in ("backend", "frontend", "devops", "dev ops", "dewop", "qa", "tester", "tech lead", "techlead")}
# G1T070-01: these bare Thai names are everyday words (rain, queue, gem, hairpin, pomelo, banknote); the honorific
# forms (น้องฝน, พี่คิว ...) and the English names still trigger.
COMMON_WORDS = COMMON_NAMES


HONORIFICS = ("น้อง", "พี่", "คุณ")  # DEFECT-001: STT may or may not put a space after the honorific


def _names(personas, suffix: str) -> list[tuple[str, str]]:
    suf = normalise(suffix or "")
    out = set()
    for p in personas.all():
        for n in p.call_names:
            n = normalise(n).replace(suf, "").strip() if suf else normalise(n)
            if not n or n in ROLE_WORDS:
                continue
            if n.isascii():
                if n not in COMMON_WORDS:
                    out.add((n, p.id))
                continue
            for h in HONORIFICS:  # reduce a Thai alias to its bare name, then rebuild every honorific form
                if n.startswith(h):
                    n = n[len(h):].strip()
            if n and n not in ROLE_WORDS:
                out.update((f"{h}{sp}{n}", p.id) for h in HONORIFICS for sp in ("", " "))
                if n not in COMMON_WORDS:
                    out.add((n, p.id))
    return sorted(out, key=lambda x: len(x[0]), reverse=True)


def _punct(c: str) -> bool:
    return c.isspace() or unicodedata.category(c)[0] == "P"


def _lstrip(s: str) -> str:
    i = 0
    while i < len(s) and _punct(s[i]):
        i += 1
    return s[i:]


def _unvoc(s: str) -> str | None:
    """s without one leading vocative word, or None when there is none."""
    i = 0
    while i < len(s) and not _punct(s[i]):
        i += 1
    return _lstrip(s[i:]) if 0 < i < len(s) and s[:i].casefold() in VOCATIVES else None


GREETINGS = ("หวัดดี", "สวัสดี")  # "หวัดดีพราว ..." / "สวัสดี พราว ...": a greeting may open a call, glued or not


def _ungreet(s: str) -> str | None:
    for g in GREETINGS:
        if s.startswith(g):
            rest = s[len(g):]
            for p in ("ครับ", "ค่ะ", "คะ", "จ้า"):
                if rest.startswith(p):
                    rest = rest[len(p):]
            rest = _lstrip(rest)
            return rest or None
    return None


def address(text: str, personas, suffix: str) -> tuple[str, str] | None:
    """(persona id, body) when the utterance starts with a persona name, else None. body may be empty (name only)."""
    base = _lstrip(" ".join(_ZW.sub("", unicodedata.normalize("NFC", text)).split()))
    names = _names(personas, suffix)
    for b in (base, _unvoc(base), _ungreet(base)):
        for n, pid in names if b else ():
            if b[:len(n)].casefold() != n:
                continue
            rest = b[len(n):]
            if n.isascii():  # "Praw's idea" talks ABOUT Praw (G2T070-05)
                if rest and (rest[0].isalnum() or (rest[0] in "'’" and rest[1:2].isalpha())):
                    continue
                return pid, _lstrip(rest)
            if _standalone(rest):
                return pid, _lstrip(rest)
    return None


def nearest(text: str, personas, suffix: str) -> tuple[str | None, int]:
    """(persona id, similarity 0-100) of the name closest to the utterance's opening, for alias tuning logs."""
    import difflib
    base = _lstrip(" ".join(_ZW.sub("", unicodedata.normalize("NFC", text)).split())).casefold()
    best = (None, 0)
    for n, pid in _names(personas, suffix):
        r = int(difflib.SequenceMatcher(None, base[:len(n) + 2], n).ratio() * 100)
        if r > best[1]:
            best = (pid, r)
    return best


def glued_start(text: str, personas, suffix: str) -> tuple[str, str] | None:
    """A Thai name glued to the next word at the start ("พราวได้ยินไหม"): only a candidate, the caller asks Tier 2
    (Thai has no spaces, so "เทคโนโลยี" also starts with a name). Bare everyday-word names are never candidates."""
    if address(text, personas, suffix) is not None:
        return None
    base = _lstrip(" ".join(_ZW.sub("", unicodedata.normalize("NFC", text)).split()))
    for b in (base, _unvoc(base), _ungreet(base)):
        for n, pid in _names(personas, suffix) if b else ():
            if not n.isascii() and b[:len(n)].casefold() == n and len(b) > len(n):
                return pid, _lstrip(b[len(n):])
    # live 2026-12-01: STT keeps hearing "พราว" as these everyday sounds; only a Tier 2 candidate, never a clear call
    for w in PRAW_SOUNDALIKES:
        if base.casefold().startswith(w) and len(base) > len(w) and personas.get("praw") is not None:
            return "praw", _lstrip(base[len(w):])
    return None


PRAW_SOUNDALIKES = ("อ้าว", "อ่าว", "ฮาว", "how")
SOUNDALIKE_NOTE = ("This is a voice transcript. Speech-to-text often writes the name พราว (praw) as อ้าว, อ่าว, ฮาว or how "
                   "at the start of a sentence; treat that opening as the name when the rest reads as speaking to her.")


async def confirm_turn(mgr, s, uid: int, clean: str, pid: str, body: str, end_ts: float) -> None:
    """Glued-name candidate: the reply gate's Tier 2 classifier decides; anything but this persona is discarded."""
    gate, member = getattr(mgr.ctx, "reply_gate", None), s.guild.get_member(uid)
    if gate is None or member is None or not s.is_allowed(uid):
        return
    try:
        note = (SOUNDALIKE_NOTE if pid == "praw" and clean.casefold().startswith(PRAW_SOUNDALIKES) else "")
        ok = await gate.tier2(s.voice_channel.id, types.SimpleNamespace(content=clean, author=member), [pid], note) == pid
    except Exception:
        ok = False
    if ok:
        await turn(mgr, s, uid, clean, pid, body, end_ts)


async def turn(mgr, s, uid: int, clean: str, pid: str, body: str, end_ts: float) -> None:
    ctx, sid = mgr.ctx, s.id
    try:
        def live() -> str | None:
            if mgr.session is not s or s.stopping:
                return "stopped"
            lg = getattr(ctx, "loopguard", None)  # G2T070-01: engine only blocks agent triggers, so a tripped echo loop stops here
            if lg is not None and lg.blocked(s.voice_channel.id):
                return "loop_paused"
            m = s.guild.get_member(uid)
            if m is None or getattr(getattr(getattr(m, "voice", None), "channel", None), "id", None) != s.voice_channel.id:
                return "not_present"
            if not s.voice_channel.permissions_for(m).send_messages:  # G2T070-04: the post must not speak for a muted member
                return "no_send"
            return None if s.is_allowed(uid) else "optout"

        why = live()
        if why is None:
            member = s.guild.get_member(uid)
            who, persona = sanitize_name(member.display_name), ctx.personas.get(pid)
            pname = persona.name if persona else pid
            transcript.append(ctx, s.voice_channel.id, who, pname, clean)
            why = live()  # G1T070-06: an opt-out or a stop right before dispatch
        if why is not None:
            mgr.log("voice.talk_dropped", session=sid, user=uid, reason=why)
            return
        # G1T070-09: no loopguard.human() here, so a TTS echo loop can still trip R1
        m = SimpleNamespace(id=discord.utils.time_snowflake(datetime.now(timezone.utc)), author=member, channel=s.voice_channel, guild=s.guild, content=body, mentions=[],
                            reference=None, attachments=[], embeds=[], webhook_id=None, type=None)
        res = await ctx.reply_gate.dispatch(mgr.app, m, pid, "voice_name", voice=True)
        if res is not None and getattr(res, "ok", False):
            own = mgr.app.client_for(pid) or getattr(ctx.personas.get(pid), "member", False)  # a member has no bot but answers itself
            ans = ctx.personas.get(pid if own else mgr.app.intake_persona)  # a disabled persona is answered by Praw
            transcript.append(ctx, s.voice_channel.id, ans.name if ans else pid, who, res.text)
        mgr.log("voice.talk_turn", session=sid, user=uid, agent=pid, ms=int((mgr.clock() - end_ts) * 1000))
    except Exception as e:
        mgr.log("voice.talk_failed", "ERROR", session=sid, error=type(e).__name__)
