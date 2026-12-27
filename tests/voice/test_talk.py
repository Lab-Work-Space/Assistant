"""TASK-070 voice talk: name matching, the discard guarantee, the addressed turn, join auto-start, notes on top, Gate 1 G1T070-01..09."""
import asyncio
import json
import re
import logging
import stat
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.discord import strings
from core.functions.logs import logsystem
from core.gate.conversation import Conversation
from core.gate.reply_gate import ReplyGate
from core.voice import notice, session, talk, transcript
from tests.discord_fakes import G
from tests.test_loop_breaker import mk as mk_loopguard
from tests.voice.test_session import settle
from tests.voice.vfakes import PEOPLE, U1, U2, U3, Mem, VChan, FakeEngine, speak

MARK = "MARKERZQ7731"
SECRET_TALK = f"ตกลงตามนั้น {MARK} เรื่องลับ"  # names no persona


async def talking(w, member=U1, notes=False):
    assert await w.mgr.join(w.mem[member]) is None
    s = w.mgr.session
    await asyncio.gather(*s.tasks)
    return s


async def say(w, s, uid, text):
    w.stt.script.append(text)
    speak(w.vc.sink, uid, 1)
    w.clock.t += 2
    await s.tick()
    await settle(w, s)
    for _ in range(3):
        await asyncio.sleep(0)
    await asyncio.gather(*list(w.mgr.bg))


def tdir(w):
    return Path(w.cfg.database_path).parent / "voice-transcripts"


def lines(w):
    """Every transcript line written so far (speaker lines and persona replies)."""
    return [ln for f in sorted(tdir(w).glob("*.txt")) for ln in f.read_text(encoding="utf-8").splitlines()] if tdir(w).exists() else []


def posts(w):
    """The speaker lines only (the fake persona is named Praw)."""
    return [ln for ln in lines(w) if "\u2192 Praw:" in ln]


# ---- address (spec 3.4, G1T070-01)
@pytest.mark.parametrize("text,want", [
    ("พราว เปิดเพลง X", ("praw", "เปิดเพลง X")),
    ("Praw, play X", ("praw", "play X")),
    ("PRAW play Song X", ("praw", "play Song X")),
    ("hey Praw what time is it", ("praw", "what time is it")),
    ("น้องพราว ช่วยดูหน่อย", ("praw", "ช่วยดูหน่อย")),
    ("พราว", ("praw", "")),
    ("พราวมาก", None), ("เปิดเพลง พราว", None), ("praws", None), ("hello there", None),
    # G1T070-01: role words are never triggers
    ("Backend is down again", None), ("backend ล่มอีกแล้ว", None), ("QA ready?", None), ("tester please look", None),
    ("tech lead says no", None), ("devops is on it", None),
    # bare common Thai names are not triggers; honorific and English names are
    ("ฝน ตกหนัก", None), ("ฝนตก", None), ("คิว ที่ 5", None), ("แบงค์ ห้าร้อย", None), ("ส้มโอ หวาน", None),
    ("น้องฝน ช่วยหน่อย", ("fon", "ช่วยหน่อย")), ("พี่คิว เช็คหน่อย", ("qew", "เช็คหน่อย")), ("พี่แบงค์ จ่ายเงิน", ("bank", "จ่ายเงิน")),
    ("Fon, check this", ("fon", "check this")), ("bank pay it", ("bank", "pay it")), ("som o hi", ("somo", "hi")),
])
def test_address(text, want):
    assert talk.address(text, PEOPLE, "") == want


def test_address_lists_are_module_constants():
    for w in ("backend", "frontend", "devops", "dev ops", "dewop", "qa", "tester", "tech lead", "techlead"):
        assert w in talk.ROLE_WORDS
    for w in ("ฝน", "คิว", "พลอย", "ปิ่น", "ส้มโอ", "แบงค์"):
        assert w in talk.COMMON_WORDS


# ---- addressed turn (spec 3.5)
async def test_addressed_turn_writes_transcript_and_dispatches(w):
    s = await talking(w)
    w.rg.reply = "ได้เลย\nเปิดแล้ว"
    await say(w, s, U1, "พราว เปิดเพลง X")
    [a, b] = lines(w)
    who = session.sanitize_name(w.mem[U1].display_name)
    assert re.fullmatch(rf"\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ \| ch {w.vch.id} \| {who} \u2192 Praw: พราว เปิดเพลง X", a)
    assert b.endswith(f"| Praw \u2192 {who}: ได้เลย เปิดแล้ว")
    [f] = tdir(w).glob("*.txt")
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE(tdir(w).stat().st_mode) == 0o700
    assert not [m for m in w.vch.sent if "🎙" in (m.content or "")]
    [c] = w.rg.calls
    assert (c["pid"], c["rule"], c["voice"]) == ("praw", "voice_name", True)
    assert c["m"].content == "เปิดเพลง X" and c["m"].author.id == U1 and c["m"].channel is w.vch and isinstance(c["m"].id, int)
    [t] = w.log.events("voice.talk_turn")
    assert set(t) == {"session", "user", "agent", "ms"} and t["agent"] == "praw"
    assert w.log.events("voice.talk_started")[0]["notes"] is False
    await w.mgr.stop("command", leave=True)


async def test_failed_run_writes_no_reply_line(w):
    s = await talking(w)
    w.rg.reply = None
    await say(w, s, U1, "พราว hi")
    assert len(lines(w)) == 1
    await w.mgr.stop("command", leave=True)


async def test_sanitising_name_and_text(w):
    s = await talking(w)
    w.mem[U1].display_name = "**@everyone <@&123456789012345678>**\n@here"
    await talk.turn(w.mgr, s, U1, "line1\r\nline2\nsk-ant-api03-" + "a" * 40 + " " + "x" * 3000, "praw", "b", w.clock())
    [a, _] = lines(w)
    assert "\r" not in a and "sk-ant-api03" not in a and "line1  line2" in a.replace("line1 line2", "line1  line2") and len(a) < 2200
    assert "\n" not in a and "[" not in a.split("|")[2] and ":" not in a.split("|")[2].split("\u2192")[0]
    assert w.rg.calls
    await w.mgr.stop("command", leave=True)


async def test_transcript_failure_never_raises_nor_logs_text(w):
    s = await talking(w)
    tdir(w).parent.joinpath("voice-transcripts").write_text("x")  # a file where the directory should be
    await talk.turn(w.mgr, s, U1, "พราว " + MARK, "praw", MARK, w.clock())
    es = w.log.events("voice.transcript_failed")
    assert es and all(e["error"] and MARK not in json.dumps(e) for e in es) and w.rg.calls
    await w.mgr.stop("command", leave=True)


async def test_turn_not_present_or_stopped(w):
    s = await talking(w)
    w.mem[U1].voice.channel = None
    await talk.turn(w.mgr, s, U1, "x", "praw", "x", w.clock())
    assert w.log.events("voice.talk_dropped")[-1]["reason"] == "not_present" and not w.rg.calls and not posts(w)
    s.stopping = True
    await talk.turn(w.mgr, s, U1, "x", "praw", "x", w.clock())
    assert w.log.events("voice.talk_dropped")[-1]["reason"] == "stopped"
    s.stopping = False
    await w.mgr.stop("command", leave=True)


# ---- opt-out (G1T070-06)
async def test_optout_before_stt_makes_no_call(w):
    s = await talking(w)
    s.allowed.discard(U1)
    await s._process(session.Chunk(U1, "n", 0.0, bytes(64000), 1))
    assert w.stt.calls == [] and not posts(w)
    await w.mgr.stop("command", leave=True)


async def test_optout_during_stt_writes_nothing(w):
    s = await talking(w)
    real = w.stt.transcribe

    async def slow(pcm):
        await w.mgr.optout(G, U1, "command")
        return await real(pcm)
    w.stt.transcribe = slow
    await say(w, s, U1, "พราว เปิดเพลง")
    assert not posts(w) and not w.rg.calls
    await w.mgr.stop("command", leave=True)


async def test_optout_between_stt_and_write_writes_nothing(w):
    s = await talking(w)
    s.drop_user(U1)
    await talk.turn(w.mgr, s, U1, "พราว เปิดเพลง", "praw", "เปิดเพลง", w.clock())
    assert w.log.events("voice.talk_dropped") == [{"session": s.id, "user": U1, "reason": "optout"}] and not posts(w) and not w.rg.calls
    await w.mgr.stop("command", leave=True)


async def test_optout_right_before_dispatch_is_not_dispatched(w):
    s = await talking(w)
    orig = transcript.append

    def app(*a, **k):
        orig(*a, **k)
        s.drop_user(U1)  # the member clicks Opt out right after the line is written
    transcript.append = app
    try:
        await say(w, s, U1, "พราว เปิดเพลง")
    finally:
        transcript.append = orig
    assert w.log.events("voice.talk_dropped") == [{"session": s.id, "user": U1, "reason": "optout"}] and not w.rg.calls
    await w.mgr.stop("command", leave=True)


# ---- arm (G1T070-04)
async def test_name_only_arm(w):
    s = await talking(w)
    await say(w, s, U1, "พราว")
    assert not posts(w) and not w.rg.calls and U1 in s.armed
    await say(w, s, U1, "เปิดเพลง Y")  # within ARM_S
    assert [c["m"].content for c in w.rg.calls] == ["เปิดเพลง Y"] and w.rg.calls[0]["pid"] == "praw"
    await say(w, s, U1, "เปิดเพลง Z")  # the arm is spent
    assert len(w.rg.calls) == 1
    await say(w, s, U1, "พราว")
    w.clock.t += talk.ARM_S + 1
    await say(w, s, U1, "หลังจากนั้น")  # expired
    assert len(w.rg.calls) == 1
    await say(w, s, U1, "พราว")
    await say(w, s, U2, "คำพูดของคนอื่น")  # another member
    assert len(w.rg.calls) == 1
    await say(w, s, U1, "พราว")
    await w.mgr.optout(G, U1, "command")
    assert U1 not in s.armed
    await w.mgr.stop("command", leave=True)



async def test_arm_window_uses_speech_time(w):  # G2T070-03: STT return time must not stretch or cut the 8 s window
    s = await talking(w)
    s.armed[U1] = ("praw", w.clock() + 1.5)  # speech starts now; STT returns 2 s later, past the deadline
    await say(w, s, U1, "เปิดเพลง Y")
    assert [c["m"].content for c in w.rg.calls] == ["เปิดเพลง Y"]
    s.armed[U1] = ("praw", w.clock() - 0.5)  # spoken after the deadline
    await say(w, s, U1, "เรื่องส่วนตัว")
    assert len(w.rg.calls) == 1
    await w.mgr.stop("command", leave=True)

# ---- discard guarantee and log content (G1T070-08)
def _dump_db(db):
    async def run():
        out = []
        for t in await db.fetch("SELECT name FROM sqlite_master WHERE type='table'"):
            out += [str(tuple(r)) for r in await db.fetch(f"SELECT * FROM {t['name']}")]
        return "\n".join(out)
    return run()


async def test_unaddressed_is_discarded_and_never_logged(w, db, tmp_path, capsys, caplog, monkeypatch):
    log = logsystem.Log(str(tmp_path / "real.jsonl"))
    w.ctx.log = w.mgr.ctx.log = log
    h = logsystem.install_logging(log, "DEBUG")
    caplog.set_level(logging.DEBUG)
    try:
        s = await talking(w)
        for name in ("httpx", "google_genai", "google.genai"):
            logging.getLogger(name).debug("probe")  # the real handler path is live
        await say(w, s, U1, SECRET_TALK)
        await say(w, s, U2, SECRET_TALK)
        # the same marker through failing code paths
        real_addr = talk.address
        monkeypatch.setattr(talk, "address", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(MARK)))
        await say(w, s, U1, "พราว " + SECRET_TALK)
        monkeypatch.setattr(talk, "address", real_addr)

        async def boom():
            raise RuntimeError(MARK)
        w.rg.hook = boom
        await say(w, s, U1, "พราว " + SECRET_TALK)
        await w.mgr.stop("command", leave=True)
    finally:
        logging.getLogger().removeHandler(h)
    assert w.mgr.session is None and not s.segments and w.rg.calls and w.rg.calls[0]["m"].content.endswith("เรื่องลับ")
    out = capsys.readouterr()
    file = (tmp_path / "real.jsonl").read_text()
    assert "voice.talk_started" in file and "voice.talk_failed" in file and "voice.stt_failed" in file  # real output was captured
    for stream in (out.out, out.err, file, caplog.text, await _dump_db(db)):
        assert MARK not in stream and json.dumps(MARK, ensure_ascii=True).strip('"') not in stream
        assert json.dumps("เรื่องลับ").strip('"') not in stream
    assert len(posts(w)) == 1  # only the addressed line whose dispatch raised; the unaddressed ones were never written
    assert sum(MARK in ln for ln in lines(w)) == 1  # the one addressed line; unaddressed speech and failed-address calls never reach the dir


async def test_unaddressed_no_send_no_segment_no_buffer(w, db):
    w.ctx.conversation, w.ctx.sinks.for_channel = Conversation(db), lambda ch, p: "sink"
    gate = w.ctx.reply_gate = ReplyGate(w.ctx)
    s = await talking(w)
    before = len(w.vch.sent)
    await say(w, s, U1, SECRET_TALK)
    assert len(w.vch.sent) == before and not s.segments and not s.armed and not w.engine.reqs
    assert gate.buffer.read_full(w.vch.id) == []  # nothing buffered for later turns
    assert not any(MARK in json.dumps(f, ensure_ascii=False, default=str) for _, f in w.log.rows)
    await w.mgr.stop("command", leave=True)


# ---- G1T070-09 + dispatch shape through the real ReplyGate
async def test_voice_turns_keep_the_loop_breaker_armed(w, db):
    lg, lctx = mk_loopguard()

    class Eng(FakeEngine):
        async def run(self, req):
            r = await super().run(req)
            await lg.after_turn(req, r.text)
            return r
    eng = Eng("Praw says the quarterly plan needs a decision on pricing before Friday, please confirm.")
    w.ctx.engine, w.ctx.conversation, w.ctx.loopguard = eng, Conversation(db), lg
    w.ctx.sinks.for_channel = lambda ch, p: "sink"
    w.ctx.reply_gate = ReplyGate(w.ctx)
    w.app.persona_by_user_id, w.app.client_for, w.app.intake_persona = {}, lambda pid: object(), "praw"
    humans = []
    lg.human = lambda scope: humans.append(scope)
    s = await talking(w)
    for i in range(3):
        await say(w, s, U1, f"พราว สรุปให้หน่อย {i}")
    assert len(eng.reqs) == 3 and humans == []  # voice turns never call loopguard.human
    r = eng.reqs[0]
    assert (r.trigger, r.attachments, r.link_previews, r.agent_id, r.text) == ("human_message", (), (), "praw", "สรุปให้หน่อย 0")
    assert r.human_user_id == U1 and r.channel_id == w.vch.id
    assert lg.blocked(w.vch.id) and lg.notices == [(w.vch.id, "repeat")] and lctx.log.events("loop.tripped")[0]["rule"] == "repeat"
    assert len(lines(w)) == 6  # real ReplyGate.dispatch returns the AgentResult: a reply line follows each speaker line
    sent = len(posts(w))
    await say(w, s, U1, "พราว สรุปให้หน่อย 9")  # G2T070-01: a tripped scope stops further voice turns (the echo)
    assert len(eng.reqs) == 3 and len(posts(w)) == sent
    assert any(f.get("reason") == "loop_paused" for e, f in w.log.rows if e == "voice.talk_dropped")
    await w.mgr.stop("command", leave=True)


# ---- join auto-start (spec 3.2, 6.1)
async def test_join_opens_talk_notice_first_then_capture_after_delay(w, db):
    assert await w.mgr.join(w.mem[U1]) is None
    s = w.mgr.session
    assert s.talk and not s.recording and w.vc.sink is None and w.vc.recording is False
    n = w.vch.sent[0]
    assert n.embed is not None and "voice talk mode" in n.embed.description and "retention" not in n.embed.description
    await asyncio.gather(*s.tasks)
    assert w.vc.sink is not None and w.vc.recording
    row = await db.fetchrow("SELECT status, recording FROM voice_sessions WHERE id=?1", s.id)
    assert (row["status"], row["recording"]) == ("active", 0)
    await w.mgr.stop("leave", leave=True)
    assert w.vc.stopped == 1 and w.vc.recording is False
    row = await db.fetchrow("SELECT status, note_path FROM voice_sessions WHERE id=?1", s.id)
    assert (row["status"], row["note_path"]) == ("done", None) and not w.engine.reqs  # no note when notes are off


async def test_join_without_capture_when_a_check_fails(w, tmp_path):
    w.mgr.live_capture = False
    assert await w.mgr.join(w.mem[U1]) is None and not w.mgr.session.talk and not w.vch.sent
    await w.mgr.stop("x", leave=True)
    w.mgr.live_capture = True
    w.cfg.gemini_paid_tier_confirmed = False
    assert await w.mgr.join(w.mem[U1]) is None and not w.mgr.session.talk and not w.vch.sent
    await w.mgr.stop("x", leave=True)
    w.cfg.gemini_paid_tier_confirmed = True
    (tmp_path / "data" / "consent_gap").touch()
    assert await w.mgr.join(w.mem[U1]) is None and not w.mgr.session.talk and w.admin
    assert "Recording is off" in w.vch.sent[0].embed.title or "off" in w.vch.sent[0].embed.title.lower()  # re-ask, not a talk notice
    await w.mgr.stop("x", leave=True)
    (tmp_path / "data" / "consent_gap").unlink()
    w.vch.fail_send = True
    assert await w.mgr.join(w.mem[U1]) is None and not w.mgr.session.talk and w.vc.sink is None
    assert w.log.events("voice.notice_failed")
    assert not w.mgr.session.allowed and not w.mgr.session.tasks


def test_reset_capture_clears_talk_fields(w):
    s = session.VoiceSession(w.mgr, w.guild, w.vch, U1)
    s.talk, s.armed, s.notes_after, s.notes_noticed = True, {1: ("praw", 5.0)}, 3.0, {1}
    s.reset_capture()
    assert (s.talk, s.armed, s.notes_after, s.notes_noticed) == (False, {}, None, set())


# ---- late joiners (G1T070-02, -03)
async def test_late_joiner_gets_talk_text_and_is_admitted_after_the_delay(w):
    s = await talking(w)
    n = Mem(U3, "late", w.vch)
    w.guild_members = w.mem[U3] = n
    w.vch.members.append(n)
    w.app.gate.dm_ok = lambda uid: _true()
    await w.mgr.on_voice_state(n, NS(channel=None), NS(channel=w.vch))
    t = w.vch.sent[-1].content
    assert t.startswith(f"<@{U3}>") and "voice talk mode" in t and "retention" not in t and "meeting note" not in t and len(t) <= 2000
    assert U3 not in s.allowed
    dm = w.dms[0]
    assert "voice talk mode" in dm.description and "retention" not in dm.description and "meeting note" not in dm.description  # G1T070-03
    await asyncio.gather(*s.tasks)
    assert U3 in s.allowed
    await w.mgr.stop("x", leave=True)


async def _true():
    return True


async def test_rejoin_after_notes_start_needs_the_notes_notice(w):
    s = await talking(w)
    x = w.mem[U2]  # got the talk notice, then leaves
    w.vch.members.remove(x)
    await w.mgr.on_voice_state(x, NS(channel=w.vch), NS(channel=None))
    assert U2 not in s.allowed
    assert await w.mgr.record_start(w.mem[U1]) is None  # notes on top of the running talk
    assert s.recording and U2 not in s.notes_noticed
    w.vch.members.append(x)
    await w.mgr.on_voice_state(x, NS(channel=None), NS(channel=w.vch))
    t = w.vch.sent[-1].content
    assert t.startswith(f"<@{U2}>") and "meeting note" in t and len(t) <= 2000 and U2 not in s.allowed  # notes text, delay pending
    speak(w.vc.sink, U2, 2)
    assert not s.buffers.get(U2)  # not admitted: the sink drops the audio
    await asyncio.gather(*s.tasks)
    assert U2 in s.allowed and U2 in s.notes_noticed
    await w.mgr.stop("x", leave=True)


async def test_allowed_member_without_notes_notice_gets_no_segment(w):
    s = await talking(w)
    await w.mgr.record_start(w.mem[U1])
    s.notes_noticed.discard(U2)
    w.clock.t = s.notes_after + 1
    await say(w, s, U2, SECRET_TALK)
    await say(w, s, U1, SECRET_TALK)
    assert [x.user_id for x in s.segments] == [U1]
    await w.mgr.stop("x", leave=True)


# ---- notes on top of talk (spec 3.2)
async def test_notes_start_and_stop_while_talking(w, db):
    s = await talking(w)
    sid = s.id
    await say(w, s, U1, SECRET_TALK)
    assert not s.segments
    assert await w.mgr.record_start(w.mem[U2]) is None
    assert s.recording and w.vc.recording and w.vc.stopped == 0 and s.id == sid
    notice_msg = w.vch.sent[-1]
    assert notice_msg.view is None and "meeting note" in notice_msg.embed.description and f"/{s.notice_message_id}" in notice_msg.embed.description
    assert (await db.fetchrow("SELECT recording, started_by FROM voice_sessions WHERE id=?1", sid))["recording"] == 1
    await say(w, s, U1, "ก่อนหน้านี้")  # inside the notice delay: not noted
    assert not s.segments
    w.clock.t = s.notes_after + 1
    await say(w, s, U1, "หลังจากนั้น")
    assert [x.text for x in s.segments] == ["หลังจากนั้น"]
    await w.mgr.notes_stop("command")
    assert w.vc.recording and not s.recording and s.talk and w.vc.stopped == 0 and s.segments == []
    row = await db.fetchrow("SELECT status, recording, note_path FROM voice_sessions WHERE id=?1", sid)
    assert (row["status"], row["recording"]) == ("active", 0) and row["note_path"].startswith("meetings/")
    await w.mgr.stop("leave", leave=True)
    assert w.vc.stopped == 1 and (await db.fetchrow("SELECT status FROM voice_sessions WHERE id=?1", sid))["status"] == "done"


async def test_notes_start_notice_failure_keeps_talk(w):
    s = await talking(w)
    w.vch.fail_send = True
    assert await w.mgr.record_start(w.mem[U1]) == "notice_failed"
    assert s.talk and not s.recording
    w.vch.fail_send = False
    await w.mgr.stop("x", leave=True)


async def test_record_start_without_session_opens_one_capture_with_notes(w, db):
    assert await w.mgr.record_start(w.mem[U1]) is None
    s = w.mgr.session
    assert s.talk and s.recording and s.notes_noticed == {U1, U2}
    await asyncio.gather(*s.tasks)
    assert (await db.fetchrow("SELECT recording FROM voice_sessions WHERE id=?1", s.id))["recording"] == 1
    assert await w.mgr.record_start(w.mem[U1]) == "voice_busy"
    await w.mgr.stop("x", leave=True)


async def test_guard_only_trips_with_notes(w):
    s = await talking(w)
    w.clock.t += session.GUARD_S + 1
    await s.tick()
    assert w.mgr.live_capture and w.vc.recording and not w.admin  # talk-only: silent listeners are fine
    await w.mgr.stop("x", leave=True)



async def test_guard_counts_from_notes_start(w):  # G2T070-02
    s = await talking(w)
    w.clock.t += session.GUARD_S + 1  # silent talk capture
    assert await w.mgr.record_start(w.mem[U1]) is None
    await s.tick()
    assert w.mgr.live_capture and s.recording  # not tripped by the silence before the notes
    w.clock.t = s.notes_after + session.GUARD_S + 1
    await s.tick()
    assert not w.mgr.live_capture  # still trips when the notes hear nothing

# ---- strings (G1T070-05, spec 5.3)
def test_notice_wording_and_sizes():
    for prov in ("gemini", "google-stt"):
        talk_text = strings.voice_talk_notice_text(prov)
        en, th, en2, th2 = talk_text.split("\n")
        for k in ("up to 30 s", "until you pause", "within 8 s", "stay if you opt out", "outside Thailand", "in memory"):
            assert k in en + en2
        for k in ("ไม่เกิน 30 วินาที", "จนกว่าจะหยุดพัก", "ภายใน 8 วินาที", "แม้คุณ opt out", "นอกประเทศไทย", "หน่วยความจำ"):
            assert k in th + th2
        assert "sentence" not in talk_text and "ประโยค" not in talk_text
        cfg = NS(stt_provider=prov, knowledge_meetings_retention_days=3650)
        for notes in (False, True):
            full = notice.late_joiner_text(2 ** 60, cfg, "https://discord.com/channels/" + "1" * 19 + "/" + "2" * 19 + "/" + "3" * 19, notes)
            assert len(full) <= 2000 and len(notice.notice_text(cfg, notes)) <= 4096
        assert "meeting note" in notice.notice_text(cfg, True) and "within 8 s" in notice.notice_text(cfg, True)
        assert "meeting note" not in notice.notice_text(cfg, False)
    assert strings.voice_reply("ok_join_talk").startswith("ok_join_talk") and strings.voice_reply("ok_join").startswith("ok_join:")


# ---- glued Thai name at the start (owner 2026-12-01: "พราวได้ยินไหม" works like "พราว ได้ยินไหม")
def test_glued_start_is_only_a_candidate():
    from tests.voice.vfakes import _people
    pers = NS(all=_people)
    assert talk.address("พราวได้ยินไหม", pers, "") is None                     # never a clear call
    assert talk.glued_start("พราวได้ยินไหม", pers, "") == ("praw", "ได้ยินไหม")
    assert talk.glued_start("ฝนตกหนัก", pers, "") is None                      # everyday-word name
    assert talk.glued_start("พราว ได้ยินไหม", pers, "") is None                # already a clear call
    assert talk.glued_start("ตกลงตามนั้น", pers, "") is None


@pytest.mark.parametrize("verdict,posted", [("praw", 1), (None, 0)])
async def test_glued_start_goes_through_tier2(w, verdict, posted):
    seen = []

    async def tier2(channel_id, m, ids, note=""):
        seen.append((channel_id, m.content, m.author.id, ids))
        return verdict
    w.rg.tier2 = tier2
    s = await talking(w)
    await say(w, s, U1, "พราวได้ยินไหม")
    assert seen == [(w.vch.id, "พราวได้ยินไหม", U1, ["praw"])] and len(posts(w)) == posted
    if posted:
        assert w.rg.calls[0]["m"].content == "ได้ยินไหม"
    await w.mgr.stop("command", leave=True)


async def test_debug_transcript_only_for_the_chosen_user_and_near_miss_has_no_text(w):
    w.mgr.ctx.config.voice_debug_transcript_user = U1
    s = await talking(w)
    await say(w, s, U1, "ปราว สวัสดี")             # STT misspelling: no trigger
    await say(w, s, U2, SECRET_TALK)                # another member: never logged
    [d] = w.log.events("voice.debug_transcript")
    assert d["user"] == U1 and d["text"] == "ปราว สวัสดี"
    nm = w.log.events("voice.unaddressed")
    assert len(nm) == 2 and all(set(e) == {"session", "chars", "nearest", "ratio"} for e in nm)
    assert nm[0]["nearest"] == "praw" and nm[0]["ratio"] >= 60
    assert MARK not in json.dumps(w.log.records if hasattr(w.log, "records") else [d, *nm], ensure_ascii=False)
    await w.mgr.stop("command", leave=True)


@pytest.mark.parametrize("text,want", [
    ("หวัดดีพราว พราวได้ยินไหม", ("praw", "พราวได้ยินไหม")), ("สวัสดีครับ พราว ช่วยหน่อย", ("praw", "ช่วยหน่อย")),
    ("สวัสดี พราว", ("praw", "")), ("สวัสดี", None), ("หวัดดีทุกคน", None)])
def test_greeting_may_open_a_call(text, want):  # live 2026-12-01: "หวัดดีพราว ..." got no answer
    from tests.voice.vfakes import _people
    assert talk.address(text, NS(all=_people), "") == want


async def test_praw_soundalike_goes_to_tier2_with_a_note(w):  # live: "พราว" transcribed as "อ้าว ..."
    seen = []

    async def tier2(channel_id, m, ids, note=""):
        seen.append((m.content, ids, note))
        return "praw"
    w.rg.tier2 = tier2
    from tests.voice.vfakes import _people
    assert talk.glued_start("อ้าว เมื่อกี้หายไปไหนมา", NS(all=_people, get=lambda p: NS(id=p)), "") == ("praw", "เมื่อกี้หายไปไหนมา")
    assert talk.glued_start("อ้าว", NS(all=_people, get=lambda p: NS(id=p)), "") is None
    s = await talking(w)
    await say(w, s, U1, "อ้าว เมื่อกี้หายไปไหนมา")
    assert seen and seen[0][1] == ["praw"] and "อ้าว" in seen[0][2] and w.rg.calls[0]["m"].content == "เมื่อกี้หายไปไหนมา"
    await w.mgr.stop("command", leave=True)


async def test_the_transcript_names_a_member_that_answers(w):  # G2T098A-06
    s = await talking(w)
    w.rg.reply = "done"
    reg = w.mgr.ctx.personas
    get = reg.get
    member = NS(name="Lexa Quill", member=True)
    reg.get = lambda i: member if i == "legal-s1" else get(i)
    old = w.mgr.app.client_for
    w.mgr.app.client_for = lambda i: None if i == "legal-s1" else old(i)
    await talk.turn(w.mgr, s, U1, "legal-s1 check this", "legal-s1", "check this", w.clock())
    who = session.sanitize_name(w.mem[U1].display_name)
    assert lines(w)[-1].endswith(f"| Lexa Quill \u2192 {who}: done")
    await w.mgr.stop("command", leave=True)
