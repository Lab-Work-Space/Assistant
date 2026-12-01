"""TASK-072: personas speak with their own accounts (talkers), per-persona voices, founder follow, recording guard."""
from core.voice.session import FLUSH_TICK_S
import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace as NS

import discord
import pytest

from core.agents.persona import FilePersonaRegistry, _parse
from core.config import Config, ConfigError
from core.discord import strings
from core.voice import notice, pycord_patch, talk
from core.voice.session import FOLLOW_MAX_PER_HOUR
from core.voice.talkers import MIN_LINK_AGE_S
from core.voice.tts import TTS_VOICES
from tests.discord_fakes import G, persona
from tests.test_discord_layer import denv
from tests.voice.test_tts import Adapter, say, speaker
from tests.voice.vfakes import PEOPLE, U1, U3, U4, VC, VC_ID, VC_OTHER, VC_OUT, VChan, Mem, started


async def tick(n=30):
    for _ in range(n):
        await asyncio.sleep(0)


async def drain(w):
    """Let the manager's background tasks (follow, delayed capture start) finish."""
    for _ in range(3):
        await asyncio.wait_for(asyncio.gather(*w.mgr.bg), 5)


# ---- persona voice (3a)
def _fm(tmp_path, extra):
    (tmp_path / "x").mkdir(exist_ok=True)
    p = tmp_path / "x" / "a.md"
    p.write_text('---\nid: aa\nname: Aa\naliases: ["aa", "ab"]\nrole: r\ndept: dd\nmodel: anthropic/m\neffort: low\ntools: []\ntraits: []\nfragments: []\n'
                 f'color: "#112233"\n{extra}---\nbody\n', encoding="utf-8")
    return p


@pytest.mark.parametrize("extra,want", [("voice: Kore\n", "Kore"), ("voice: NotAVoice\n", None), ("", None), ("voice: 5\n", None)])
def test_persona_voice_parse(tmp_path, caplog, extra, want):
    assert _parse(_fm(tmp_path, extra), tmp_path, "anthropic/c", None).voice == want
    assert ("persona.voice_unknown" in caplog.text) == bool(extra and want is None)


def test_prompt_files_use_distinct_voices():
    reg = FilePersonaRegistry.load("prompts", "praw", "anthropic/claude-haiku-5-5")
    voiced = [p.voice for p in reg.all() if p.id != "praw"]
    assert reg.get("praw").voice is None and len(voiced) == 19 and set(voiced) <= TTS_VOICES and len(set(voiced)) == 19
    assert len(TTS_VOICES) == 30


async def test_speak_uses_persona_voice_else_default(w):
    await started(w)
    ad = Adapter()
    sp = await speaker(w, ad)
    w.ctx.personas = NS(get=lambda pid: dataclasses.replace(persona(pid), voice="Kore" if pid == "kawin" else None))
    await say(sp, w, pid="kawin")
    await say(sp, w, pid="praw")
    assert [c[2] for c in ad.calls] == ["Kore", w.cfg.tts_voice]


# ---- talkers (3b) and routing (3c)
class PVC:
    def __init__(self, ch):
        self.channel, self.connected, self.played, self.disc = ch, True, [], 0

    def is_connected(self): return self.connected
    def play(self, src, after=None): self.played.append(src); after and after(None)
    def start_recording(self, *a, **k): raise AssertionError("a talker must never record")
    async def disconnect(self): self.connected = False; self.disc += 1


class PCh:
    def __init__(self, cid, perms=True, hook=None, err=None):
        self.id, self.perms, self.hook, self.err, self.calls, self.vcs = cid, perms, hook, err, [], []

    def permissions_for(self, me): return NS(connect=self.perms, speak=self.perms)

    async def connect(self, **kw):
        self.calls.append(kw)
        if self.hook:
            await self.hook()
        if self.err:
            raise self.err
        self.vcs.append(PVC(self))
        return self.vcs[-1]


def talk_world(w, pids, **kw):
    """Persona clients for pids; idle sleep (IDLE_MIN*60 s) waits for w.idle, every other sleep is instant."""
    w.idle, w.pch, w.states = asyncio.Event(), {}, []
    for pid in pids:
        w.pch[pid] = PCh(VC_ID, **kw)
    gs = {pid: NS(me=NS(id=1), get_channel=lambda cid, pid=pid: w.pch[pid], change_voice_state=lambda **k: _rec(w.states, k)) for pid in pids}
    w.app.client_for = lambda pid: NS(get_guild=lambda gid: gs[pid]) if pid in gs else None

    async def sleep(s):
        if s == w.cfg.voice_persona_idle_min * 60:
            await w.idle.wait()
        elif s in (1, FLUSH_TICK_S):
            await asyncio.Event().wait()
        await asyncio.sleep(0)
    w.mgr.sleep = sleep
    return w


async def _rec(lst, k):
    lst.append(k)


def reasons(w):
    return [e["reason"] for e in w.log.events("voice.persona_fallback")]


async def test_talker_connects_reuses_and_self_deafens(w):
    talk_world(w, ["kawin"])
    await started(w)
    sp = await speaker(w)
    await say(sp, w, pid="kawin")
    await say(sp, w, pid="kawin")
    [vc] = w.pch["kawin"].vcs
    assert len(vc.played) == 2 and w.vc.played == [] and len(w.pch["kawin"].calls) == 1  # reused, Praw's own vc silent
    assert w.pch["kawin"].calls[0] == {"timeout": 10, "reconnect": False} and w.states[0]["self_deaf"] is True
    assert w.log.events("voice.persona_joined") and reasons(w) == []


async def test_talker_idle_close_all_and_keep_after_stop_without_leave(w):
    talk_world(w, ["kawin", "bank"])
    await started(w)
    sp = await speaker(w)
    await say(sp, w, pid="kawin")
    await say(sp, w, pid="bank")
    await w.mgr.stop("x")  # no leave: talkers stay until idle
    assert set(w.mgr.talkers.links) == {"kawin", "bank"}
    w.idle.set()
    await tick()
    assert not w.mgr.talkers.links and {e["reason"] for e in w.log.events("voice.persona_left")} == {"idle"}
    assert all(c.vcs[0].disc == 1 for c in w.pch.values())
    w.idle.clear()
    await w.mgr.join(w.mem[U1])
    await say(sp, w, pid="kawin")
    await w.mgr.stop("command", leave=True)  # session end closes every talker
    assert not w.mgr.talkers.links and w.pch["kawin"].vcs[-1].disc == 1
    assert w.log.events("voice.persona_left")[-1]["reason"] == "session_end"


@pytest.mark.parametrize("case", ["no_client", "no_permission", "timeout", "error", "disabled"])
async def test_fallback_to_praw_with_the_persona_voice(w, case):
    talk_world(w, ["kawin"], perms=case != "no_permission", err={"timeout": asyncio.TimeoutError(), "error": RuntimeError("x")}.get(case))
    if case == "no_client":
        w.app.client_for = lambda pid: None
    if case == "disabled":
        w.ctx.config.voice_max_persona_links = 0
    await started(w)
    ad = Adapter()
    sp = await speaker(w, ad)
    w.ctx.personas = NS(get=lambda pid: dataclasses.replace(persona(pid), voice="Sadaltager"))
    await say(sp, w, pid="kawin")
    assert len(w.vc.played) == 1 and ad.calls[0][2] == "Sadaltager" and reasons(w) == [case]
    if case in ("no_permission", "timeout", "error"):
        assert w.log.events("voice.persona_connect_failed")[0]["reason"] == case
        await say(sp, w, pid="kawin")  # failure cooldown: no second connect attempt
        assert reasons(w) == [case, "cooldown"] and len(w.pch["kawin"].calls) <= 1


async def test_stale_session_after_connect_disconnects(w):
    talk_world(w, ["kawin"])

    async def hook():
        w.mgr.session.stopping = True
    w.pch["kawin"].hook = hook
    await started(w)
    assert await w.mgr.talkers.get("kawin") is None
    assert w.pch["kawin"].vcs[0].disc == 1 and not w.mgr.talkers.links


async def test_cap_protects_young_links_and_evicts_the_least_recent_old_one(w):
    ids = ["a1", "a2", "a3", "a4", "a5"]
    talk_world(w, ids)
    w.ctx.config.voice_max_persona_links = 4
    await started(w)
    got = [await w.mgr.talkers.get(p) for p in ids]  # five personas within 60 s
    assert [g is not None for g in got] == [True] * 4 + [False] and w.mgr.talkers.reason == "cap"
    assert sum(len(c.calls) for c in w.pch.values()) == 4
    w.clock.t += MIN_LINK_AGE_S
    w.mgr.talkers.touch("a1")  # a2 is now the least recently spoken
    assert await w.mgr.talkers.get("a5") is not None
    assert "a2" not in w.mgr.talkers.links and w.pch["a2"].vcs[0].disc == 1
    assert [e["reason"] for e in w.log.events("voice.persona_left")] == ["evicted"]


async def test_link_moved_to_another_channel_is_disconnected(w):
    talk_world(w, ["kawin"])
    await started(w)
    vc = await w.mgr.talkers.get("kawin")
    vc.channel = NS(id=VC_OTHER)  # someone with Move Members dragged it
    assert await w.mgr.talkers.get("kawin") is not vc  # a fresh connection in the right channel
    assert vc.disc == 1 and w.log.events("voice.persona_left")[0]["reason"] == "disconnected"


async def test_talker_never_records_and_talkers_source_has_no_receive_calls(w):
    talk_world(w, ["kawin"])
    await started(w)
    sp = await speaker(w)
    await say(sp, w, pid="kawin")  # PVC.start_recording raises if anything called it
    src = Path("core/voice/talkers.py").read_text(encoding="utf-8")
    assert not any(k in src for k in ("start_recording", ".listen(", ".recv(", "on_voice_state"))


async def test_music_started_while_connecting_skips_the_speech(w):
    talk_world(w, ["kawin"])
    await started(w)
    w.pch["kawin"].hook = lambda: _music_on(w)
    sp = await speaker(w)
    await say(sp, w, pid="kawin")
    assert w.pch["kawin"].vcs[0].played == [] and w.vc.played == []


async def _music_on(w):
    w.mgr.music.playing = True



# ---- founder follow (3e)
FR = NS(id=7001, name="Founder", managed=False)
EVERYONE = NS(id=G, name="@everyone", managed=False)


def follow_world(w, roles=None):
    """Channels: vch (VC_ID), c2 (VC_OTHER), c3 (allowlisted), out (not allowlisted). Founder role resolved."""
    w.c2, w.c3, w.out = (VChan(i, guild=w.guild) for i in (VC_OTHER, VC_OTHER + 1, VC_OUT))
    w.out.category_id = 1
    w.guild.voice_channels = [w.vch, w.c2, w.c3, w.out]
    w.guild.roles = roles if roles is not None else [EVERYONE, FR]
    w.app.intake.get_guild = lambda gid: w.guild
    w.gate = asyncio.Event()
    w.gate.set()
    w.sleeps = []

    async def sleep(s):
        w.sleeps.append(s)
        if s == 10:
            await w.gate.wait()  # the notice delay
        else:
            await asyncio.Event().wait() if s not in (0,) else await asyncio.sleep(0)
        await asyncio.sleep(0)
    w.mgr.sleep = sleep
    w.mgr.resolve_founder(w.guild)
    return w


def founder(w, uid, ch, roles=(FR,)):
    m = w.mem[uid] = Mem(uid, f"f{uid % 100}", ch, roles=roles)
    if ch is not None:
        ch.members.append(m)
    return m


async def enter(w, m, ch):
    old = m.voice.channel
    if old is not None:
        old.members.remove(m)
    ch.members.append(m)
    m.voice = NS(channel=ch)
    await w.mgr.on_voice_state(m, NS(channel=old), NS(channel=ch))


async def leave(w, m):
    old = m.voice.channel
    old.members.remove(m)
    m.voice = NS(channel=None)
    await w.mgr.on_voice_state(m, NS(channel=old), NS(channel=None))


def skips(w):
    return [e["reason"] for e in w.log.events("voice.follow_skipped")]


async def test_follow_posts_the_notice_and_waits_the_delay_before_capture(w):
    follow_world(w)
    w.vch.members = []
    w.gate.clear()
    f = founder(w, U3, None)
    await enter(w, f, w.c2)
    s = w.mgr.session
    assert s.origin == "follow" and s.voice_channel is w.c2 and len(w.c2.sent) == 1 and "Praw may join on her own" in w.c2.sent[0].embed.description
    assert not w.c2.vc.recording and U3 in s.allowed  # notice is out, the delay has not run yet
    w.gate.set()
    await asyncio.gather(*s.tasks)
    assert w.c2.vc.recording and w.log.events("voice.follow_joined")[0]["channel"] == VC_OTHER


async def test_follow_skips_a_target_outside_the_allowlist(w):
    follow_world(w)
    await enter(w, founder(w, U3, None), w.out)
    assert w.mgr.session is None and skips(w) == ["target_not_allowed"]


async def test_follow_never_moves_a_manual_session_or_music_or_notes(w):
    follow_world(w)
    await w.mgr.join(w.mem[U1])  # /voice join: origin command
    await enter(w, founder(w, U3, None), w.c2)
    assert w.mgr.session.voice_channel is w.vch and skips(w) == ["manual"]
    await w.mgr.stop("x", leave=True)
    w.clock.t += 100
    f = w.mem[U3]
    w.c2.members.clear()
    f.voice = NS(channel=w.vch)
    w.vch.members = [f]
    await w.mgr.join(f, origin="follow")
    s = w.mgr.session
    w.vch.members = []
    for why, setup in (("busy_music", lambda: setattr(w.mgr.music, "playing", True)), ("busy_notes", lambda: (setattr(w.mgr.music, "playing", False), setattr(s, "recording", True)))):
        setup()
        await enter(w, founder(w, U4 + len(skips(w)), None), w.c2)
        assert skips(w)[-1] == why and w.mgr.session is s
    s.recording = False
    w.vch.members.append(f)
    await enter(w, founder(w, U4 + 9, None), w.c2)
    assert skips(w)[-1] == "founder_present" and w.mgr.session is s


async def test_follow_moves_after_the_founder_leaves_and_respects_the_gap(w):
    follow_world(w)
    w.vch.members = []
    a, b = founder(w, U3, None), founder(w, U4, None)
    await enter(w, a, w.c2)
    s1 = w.mgr.session
    await enter(w, b, w.c3)
    assert skips(w) == ["founder_present"] and w.mgr.session is s1
    await leave(w, a)  # empty -> stop(empty) -> next follow, but only 30 s after the last move
    await tick()
    assert w.mgr.session is None and w.mgr._follow_task is not None and 30 in [round(x) for x in w.sleeps]
    n = len(w.mgr.bg)
    w.mgr._schedule_next()
    assert len(w.mgr.bg) == n  # at most one pending
    w.mgr._follow_task.cancel()
    w.mgr._follow_task = None
    w.clock.t += 31
    w.mgr._schedule_next()
    await tick()
    assert w.mgr.session.voice_channel is w.c3 and w.mgr.session.origin == "follow"


async def test_two_founders_two_channels_concurrently_one_move(w):
    follow_world(w)
    w.vch.members = []
    a = founder(w, U3, None)
    await enter(w, a, w.c2)
    w.clock.t += 100
    w.vch.members, w.c2.members = [], []  # the session channel is empty and its founder is moving on
    calls = []
    stop, join = w.mgr.stop, w.mgr.join

    async def stop2(reason, leave=False): calls.append(("stop", reason)); await stop(reason, leave)
    async def join2(m, notes=False, origin="command"): calls.append(("join", m.id)); return await join(m, notes, origin)
    w.mgr.stop, w.mgr.join = stop2, join2
    b = founder(w, U4, None)
    a.voice = NS(channel=w.vch)
    w.vch.members.append(a)
    b.voice = NS(channel=w.c3)
    w.c3.members.append(b)
    await asyncio.gather(w.mgr._follow(a, NS(channel=w.c2), NS(channel=w.vch)), w.mgr._follow(b, NS(channel=None), NS(channel=w.c3)))
    assert [c for c in calls if c[0] == "stop"] == [("stop", "follow_move")] and len([c for c in calls if c[0] == "join"]) == 1


async def test_follow_next_picks_most_founders_then_lowest_channel_and_founder(w):
    follow_world(w)
    w.vch.members = []
    founder(w, U4, w.c2)
    founder(w, U3 + 5, w.c3)
    founder(w, U3 + 4, w.c3)
    w.mgr._schedule_next()  # startup scan
    await drain(w)
    assert w.mgr.session.voice_channel is w.c3 and w.log.events("voice.follow_joined")[0]["user"] == U3 + 4
    await w.mgr.stop("x", leave=True)
    w.clock.t += 100
    founder(w, U3 + 6, w.c2)  # now c2 and c3 both hold two founders: the lower channel id wins
    w.mgr._schedule_next()
    await drain(w)
    assert w.mgr.session.voice_channel is w.c2


async def test_mute_after_leave_and_after_disconnect_until_the_founder_leaves(w):
    follow_world(w)
    w.vch.members = []
    f = founder(w, U3, None)
    await enter(w, f, w.c2)
    await w.mgr.stop("command", leave=True)  # /voice leave
    await tick()
    assert w.c2.id in w.mgr.follow_mute and w.mgr.session is None  # _follow_next did not bring her back
    g = founder(w, U4, w.c3)
    await enter(w, g, w.c2)  # a second founder walks in: still muted
    assert w.mgr.session is None and skips(w)[-1] == "muted"
    await leave(w, g)
    assert w.c2.id in w.mgr.follow_mute  # f is still in there
    await leave(w, f)
    assert w.c2.id not in w.mgr.follow_mute
    w.clock.t += 100
    await enter(w, f, w.c2)
    assert w.mgr.session.voice_channel is w.c2
    await w.mgr.on_voice_state(NS(id=900, bot=True), NS(channel=w.c2), NS(channel=None))  # a human kicked Praw
    await tick()
    assert w.c2.id in w.mgr.follow_mute and w.mgr.session is None


async def test_rate_cap_pauses_follow_with_one_admin_line(w):
    follow_world(w)
    w.mgr._moves = [w.clock.t - 100] * FOLLOW_MAX_PER_HOUR
    await enter(w, founder(w, U3, None), w.c2)
    await enter(w, founder(w, U4, None), w.c3)
    assert skips(w) == ["rate", "rate"] and w.mgr.session is None
    assert len([a for a in w.admin if "follow_paused" in a]) == 1
    w.clock.t += 3601
    w.mgr._moves = [w.clock.t - 100] * 3
    await enter(w, founder(w, U4 + 1, None), w.c3)
    assert w.mgr.session is not None


@pytest.mark.parametrize("roles,state", [
    ([EVERYONE], "missing"), ([EVERYONE, FR, NS(id=7002, name="Founder", managed=False)], "invalid"),
    ([NS(id=7003, name="Founder", managed=True)], "invalid"), ([NS(id=G, name="Founder", managed=False)], "invalid")])
async def test_bad_founder_role_turns_follow_off_with_an_admin_line(w, roles, state):
    follow_world(w, roles)
    await tick()
    assert w.mgr.founder_role_id is None and w.admin == [f"voice.founder_role_{state} matches={len(w.guild.roles) - 1 if state == 'invalid' and len(roles) == 3 else 1 if roles != [EVERYONE] else 0} follow=off"]
    assert w.log.events(f"voice.founder_role_{'missing' if state == 'missing' else 'invalid'}")
    await enter(w, founder(w, U3, None), w.c2)
    assert w.mgr.session is None and skips(w) == []
    w.mgr.resolve_founder(w.guild)  # unchanged state: no second line
    await tick()
    assert len(w.admin) == 1


async def test_blank_role_name_is_off_and_a_same_named_role_with_another_id_is_no_founder(w):
    w.ctx.config.founder_role_name = " "
    follow_world(w)
    await tick()
    assert w.mgr.founder_role_id is None and w.admin == []
    w.ctx.config.founder_role_name = "Founder"
    w.mgr.resolve_founder(w.guild)
    assert w.mgr.is_founder(Mem(5, roles=[FR])) and not w.mgr.is_founder(Mem(5, roles=[NS(id=9999, name="Founder")]))
    assert not w.mgr.is_founder(Mem(5, roles=[FR], bot=True))


async def test_role_events_re_resolve_once(w):
    follow_world(w)
    assert w.mgr.founder_role_id == FR.id
    w.guild.roles.append(NS(id=7009, name="Founder", managed=False))  # someone minted a second one
    w.mgr.resolve_founder(w.guild)
    await tick()
    assert w.mgr.founder_role_id is None and len(w.admin) == 1


# ---- recording guard (G1T072-01)
def test_recording_guard_raises_for_a_persona_vc_and_passes_the_intake_vc(monkeypatch):
    from discord.voice.client import VoiceClient
    pycord_patch.apply()
    pycord_patch.apply()  # idempotent
    monkeypatch.setattr(pycord_patch, "INTAKE_ID", lambda: 900)
    sink = []
    persona_vc = NS(client=NS(user=NS(id=901)))
    with pytest.raises(RuntimeError, match="recording_not_allowed"):  # the real patched method, a vc owned by a persona bot
        VoiceClient.start_recording(persona_vc, sink)
    with pytest.raises(RuntimeError, match="recording_not_allowed"):
        VoiceClient.start_listening(persona_vc, sink)
    seen = []
    ok = pycord_patch._guard(lambda self, *a, **k: seen.append((self, a)))
    praw_vc = NS(client=NS(user=NS(id=900)))
    ok(praw_vc, "sink")
    assert seen == [(praw_vc, ("sink",))]
    monkeypatch.setattr(pycord_patch, "INTAKE_ID", None)  # unknown intake: fails closed
    with pytest.raises(RuntimeError):
        ok(praw_vc, "sink")
    monkeypatch.setattr(pycord_patch, "INTAKE_ID", lambda: None)
    with pytest.raises(RuntimeError):
        ok(praw_vc, "sink")


async def test_consent_sink_receives_nothing_from_a_persona_vc(w, monkeypatch):
    from discord.voice.client import VoiceClient
    pycord_patch.apply()
    monkeypatch.setattr(pycord_patch, "INTAKE_ID", lambda: 900)
    s = await started(w)
    w.vc.client = NS(user=NS(id=901))
    w.vc.start_recording = lambda sink, cb: VoiceClient.start_recording(w.vc, sink, cb)
    await w.mgr._begin(s)  # the manager's only recording call, now on a persona-owned vc
    assert w.log.events("voice.start_failed") and not s.buffers


# ---- transcript, notice, config
async def test_transcript_names_the_answering_persona(w, monkeypatch):
    rows = []
    monkeypatch.setattr(talk.transcript, "append", lambda ctx, ch, a, b, c: rows.append((a, b)))
    s = await started(w)
    w.ctx.personas = PEOPLE
    for pid, client in (("fon", True), ("fon", False)):  # a disabled persona is answered by Praw
        w.app.client_for = (lambda p: object()) if client else (lambda p: None)
        await talk.turn(w.mgr, s, U1, "ฝน hi", pid, "hi", 0)
    assert rows[1][0] == "ฝน" and rows[3][0] == "พราว"  # rows: question, answer, question, answer
    assert w.app.client_for("fon") is None
    w.app.client_for = lambda p: object()  # talker fallback: Praw voices it, the transcript still names the persona
    await talk.turn(w.mgr, s, U1, "ฝน hi", "fon", "hi", 0)
    assert rows[-1][0] == "ฝน"


def test_notice_names_the_auto_join_in_both_languages_and_fits():
    for prov in ("gemini", "google-stt"):
        en, th, *_ = strings.voice_talk_notice_text(prov).split("\n")
        assert "Praw may join on her own to follow a Founder." in en and "พราวอาจเข้ามาเองเพื่อติดตาม Founder" in th
        cfg = NS(stt_provider=prov, knowledge_meetings_retention_days=3650)
        url = "https://discord.com/channels/" + "1" * 19 + "/" + "2" * 19 + "/" + "3" * 19
        assert len(notice.late_joiner_text(2 ** 60, cfg, url, False)) <= 2000 and len(notice.late_joiner_text(2 ** 60, cfg, url, True)) <= 2000


@pytest.mark.parametrize("name,val,ok", [("VOICE_PERSONA_IDLE_MIN", "0", False), ("VOICE_PERSONA_IDLE_MIN", "121", False), ("VOICE_PERSONA_IDLE_MIN", "120", True),
                                         ("VOICE_MAX_PERSONA_LINKS", "-1", False), ("VOICE_MAX_PERSONA_LINKS", "20", False), ("VOICE_MAX_PERSONA_LINKS", "0", True),
                                         ("VOICE_MAX_PERSONA_LINKS", "19", True)])
def test_config_bounds(tmp_path, name, val, ok):
    env = denv(tmp_path, **{name: val})
    if ok:
        assert Config.load(env)
    else:
        with pytest.raises(ConfigError, match=f"bounds:{name}"):
            Config.load(env)


def test_config_defaults(tmp_path):
    c = Config.load(denv(tmp_path))
    assert (c.founder_role_name, c.voice_persona_idle_min, c.voice_max_persona_links) == ("Founder", 10, 4)


def test_founder_follow_is_off_by_default(tmp_path):  # owner 2026-12-01: Praw waits to be called or told which room
    from core.voice.session import VoiceManager
    c = Config.load(denv(tmp_path))
    assert c.voice_founder_follow is False
    mgr = VoiceManager(NS(config=c, log=NS(write_log=lambda *a, **k: None)))
    role = NS(id=5, name="Founder", managed=False)
    mgr.resolve_founder(NS(id=1, roles=[role]))
    assert mgr.founder_role_id is None
