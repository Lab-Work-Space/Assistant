"""TASK-070 independent acceptance additions: edge cases the builder suite does not pin, and open defects as strict xfails."""
import pytest

from core.voice import talk
from tests.voice.test_talk import posts, say, talking
from tests.voice.vfakes import PEOPLE, U1


@pytest.mark.parametrize("text,want", [
    ("Praw.", ("praw", "")), ("praw!!!", ("praw", "")), ("พราว,", ("praw", "")), ("pRaW play", ("praw", "play")),
    ("  ​พราว  เปิดเพลง ", ("praw", "เปิดเพลง")), ("น้อง พราว ช่วยหน่อย", ("praw", "ช่วยหน่อย")),
    ("", None), ("   ", None), ("...", None), ("สวัสดีครับ พราว", ("praw", ""))  # owner 2026-12-01: a greeting may open a call, ("พราวมาก", None), ("Bank, status", ("bank", "status")),
])
def test_address_edges(text, want):
    assert talk.address(text, PEOPLE, "") == want


@pytest.mark.parametrize("text,pid", [
    ("พี่ คิว เช็คหน่อย", "qew"), ("น้อง ฝน ช่วยหน่อย", "fon"), ("พี่ฝน ช่วยหน่อย", "fon"), ("คุณคิว เช็คหน่อย", "qew"),
    ("น้องแบงค์ จ่ายเงิน", "bank"), ("คุณ ส้มโอ หวาน", "somo"),
])
def test_honorific_forms_trigger(text, pid):
    assert talk.address(text, PEOPLE, "")[0] == pid


@pytest.mark.parametrize("text", ["ฝนตกหนัก", "คิวยาวมาก", "นี่ ฝน ตก", "เฮ้ คิว ยาว", "ฝน", "คิว ที่ 5", "นี่ ส้มโอ หวาน"])
def test_common_words_do_not_trigger(text):
    assert talk.address(text, PEOPLE, "") is None


def test_real_persona_files():
    from core.agents.persona import FilePersonaRegistry
    reg = FilePersonaRegistry.load("prompts", "praw", "x")
    for text, pid in [("พี่ คิว เช็คหน่อย", "qin"), ("คุณฝน ช่วยหน่อย", "fon"), ("น้องส้มโอ หวาน", "somo"), ("พี่แบงค์ จ่ายเงิน", "bank")]:
        assert talk.address(text, reg, "")[0] == pid
    for text in ("ฝนตกหนัก", "คิวยาวมาก", "นี่ ฝน ตก", "เฮ้ คิว ยาว", "Praw's idea", "Praw’s idea"):
        assert talk.address(text, reg, "") is None
    assert talk.address("Praw, play X", reg, "") == ("praw", "play X")


def test_possessive_is_about_the_persona_not_a_call():
    assert talk.address("Praw's idea", PEOPLE, "") is None
    assert talk.address("Praw’s idea", PEOPLE, "") is None
    assert talk.address("Praw, play X", PEOPLE, "") == ("praw", "play X")
    assert talk.address("Praw' ", PEOPLE, "") == ("praw", "")


async def test_music_talk_notes_all_on(w):
    """Music playing + talk + notes: the utterance is noted, posted and dispatched; unaddressed speech is noted but never posted."""
    s = await talking(w)
    assert await w.mgr.record_start(w.mem[U1]) is None
    w.clock.t = s.notes_after + 1
    w.mgr.music.playing = True
    await say(w, s, U1, "พราว เปิดเพลง X")
    await say(w, s, U1, "คุยกันเรื่องอื่น")
    assert [x.text for x in s.segments] == ["พราว เปิดเพลง X", "คุยกันเรื่องอื่น"]
    assert len(posts(w)) == 1 and [c["pid"] for c in w.rg.calls] == ["praw"]
    w.mgr.music.playing = False  # the fake VC has no stop()
    await w.mgr.stop("x", leave=True)


async def test_empty_transcript_is_ignored(w):
    s = await talking(w)
    await say(w, s, U1, "")
    assert not posts(w) and not w.rg.calls and not s.armed
    await w.mgr.stop("x", leave=True)


async def test_member_without_send_messages_is_dropped(w):
    s = await talking(w)
    w.vch.permissions_for = lambda member: type("P", (), {"send_messages": False})()
    await say(w, s, U1, "พราว สรุปให้หน่อย")
    assert not posts(w) and not w.engine.reqs
    assert any(f.get("reason") == "no_send" for e, f in w.log.rows if e == "voice.talk_dropped")
    await w.mgr.stop("command", leave=True)
