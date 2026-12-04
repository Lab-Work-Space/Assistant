"""TASK-072 tester additions: ext.setup_discord wiring (startup follow scan, role events) that the builder tests skip."""
import asyncio
from types import SimpleNamespace as NS

from core.voice import ext, pycord_patch
from tests.voice.test_own_accounts import FR, EVERYONE, U3, VC_OTHER, enter, follow_world, founder


async def test_startup_resolves_the_role_then_follows_a_founder_already_in_voice_and_role_events_re_resolve(w, monkeypatch):
    follow_world(w, roles=[EVERYONE])  # role missing at first
    w.mgr.founder_role_id, w.mgr._founder_state = None, None
    monkeypatch.setattr(ext, "register", lambda app, mgr: None)
    monkeypatch.setattr(ext, "make_button_handler", lambda app, mgr: None)
    monkeypatch.setattr(ext, "load_opus", lambda: True)
    monkeypatch.setattr(pycord_patch, "apply", lambda: True)
    ev, listeners, ready = {}, [], asyncio.Event()
    w.app.ctx = NS(voice_manager=w.mgr)
    w.app.cfg = NS(discord_guild_id=w.guild.id)
    w.app.router = NS(register=lambda *a: None)
    w.app.listen = lambda name, fn, probe=None: listeners.append(name)
    w.app._ungated = lambda name, fn, pid: ev.__setitem__(name, fn)
    w.app.ready = ready
    f = founder(w, U3, w.c2)  # already in voice when the bot starts (holds FR, which does not exist yet)
    ext.setup_discord(w.app)
    assert "on_voice_state_update" in listeners and set(ev) == {"on_guild_role_create", "on_guild_role_update", "on_guild_role_delete"}
    assert pycord_patch.INTAKE_ID() == getattr(w.app.intake.user, "id", None)
    w.guild.roles = [EVERYONE, FR]  # the role exists at ready
    ready.set()
    await asyncio.sleep(0)
    for _ in range(5):
        await asyncio.wait_for(asyncio.gather(*w.mgr.bg), 5)
    assert w.mgr.founder_role_id == FR.id and w.mgr.session is not None and w.mgr.session.voice_channel is w.c2 and w.mgr.session.origin == "follow"
    # role event: a second "Founder" role appears -> follow off
    dup = NS(id=FR.id + 1, name=FR.name, managed=False, guild=w.guild)
    w.guild.roles = [EVERYONE, FR, dup]
    await ev["on_guild_role_create"](dup)
    assert w.mgr.founder_role_id is None


async def test_founder_with_other_roles_is_a_founder_and_ping_pong_inside_the_gap_ends_with_one_join_on_the_last_channel(w):
    from tests.voice.test_own_accounts import tick
    follow_world(w)
    w.vch.members = []
    f = founder(w, U3, None, roles=(NS(id=77, name="Staff", managed=False), FR))
    await enter(w, f, w.c2)
    assert w.mgr.session.voice_channel is w.c2
    w.clock.t += 5
    await enter(w, f, w.c3)  # session channel emptied -> stop(empty) -> next move is held back by the 30 s gap
    await tick()
    await enter(w, f, w.c2)  # ping-pong inside the gap
    await tick()
    assert w.mgr.session is None and w.mgr._follow_task is not None
    w.mgr._follow_task.cancel()
    w.mgr._follow_task = None
    w.clock.t += 31
    w.mgr._schedule_next()
    for _ in range(200):  # wait for the join to be logged (Linux CI needs more than a fixed number of loop turns)
        if len(w.log.events("voice.follow_joined")) == 2:
            break
        await asyncio.sleep(0.01)
    assert w.mgr.session.voice_channel is w.c2 and len(w.log.events("voice.follow_joined")) == 2


async def test_no_persona_client_and_cap_zero_fall_back_without_a_connect_attempt(w):
    from tests.voice.test_own_accounts import talk_world, started
    from tests.voice.test_tts import Adapter, say, speaker
    talk_world(w, ["kawin"])
    w.app.client_for = lambda pid: None
    await started(w)
    sp = await speaker(w, Adapter())
    await say(sp, w, pid="kawin")
    assert len(w.vc.played) == 1 and not w.mgr.talkers.links
