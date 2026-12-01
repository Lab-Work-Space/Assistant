"""Voice extension (spec 12.12). Intake client only (Praw). Everything is behind VOICE_ENABLED and the S12-03 gate."""
import asyncio
import ctypes.util
import sys
import types

import discord

from core.discord import strings
from core.interfaces import Actor
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr
from core.voice import notice, pycord_patch
from core.voice.session import VoiceManager
from core.voice.tts import Speaker


def init(ctx) -> None:
    if not ctx.config.voice_enabled:
        ctx.voice = None
        return
    ctx.voice_manager = VoiceManager(ctx)
    ctx.voice = Speaker(ctx, ctx.voice_manager)


def load_opus() -> bool:
    """12.12.11: on failure voice is disabled for the process; text keeps running."""
    try:
        if not discord.opus.is_loaded():
            # S1212-10: on Linux load the soname directly; find_library spawns ldconfig/gcc through PATH
            discord.opus.load_opus("libopus.so.0" if sys.platform.startswith("linux") else ctypes.util.find_library("opus") or "libopus.so.0")
        return bool(discord.opus.is_loaded())
    except Exception:
        return False


class Commands:
    """Handlers take the interaction. The global intake check (S12-03) has already run for the text channel."""

    def __init__(self, app, mgr):
        self.app, self.mgr = app, mgr
        self._play_lock = asyncio.Lock()  # G2T069-01: one join+queue at a time

    async def _say(self, i, code: str) -> None:
        await i.response.send_message(strings.voice_reply(code), ephemeral=True)

    async def _is_approver(self, i) -> bool:
        try:
            return await self.app.ctx.approver_policy.is_approver(Actor("discord", str(i.user.id), getattr(i.user, "display_name", "")))
        except Exception:
            return False

    async def _guard(self, i, fn):
        try:
            return await fn()
        except Exception as e:  # voice errors never reach the intake client
            self.mgr.log("voice.command_failed", "ERROR", error=type(e).__name__)
            try:
                await self._say(i, "internal_error")
            except Exception:
                pass

    async def join(self, i) -> None:
        async def run():
            await self._say(i, await self.mgr.join(i.user) or ("ok_join_talk" if (s := self.mgr.session) is not None and s.talk else "ok_join"))
        await self._guard(i, run)

    async def _member_or_approver(self, i) -> bool:
        s = self.mgr.session
        vc = getattr(getattr(i.user, "voice", None), "channel", None)
        return s is not None and (getattr(vc, "id", None) == s.voice_channel.id or await self._is_approver(i))

    async def leave(self, i) -> None:
        async def run():
            if self.mgr.session is None:
                return await self._say(i, "no_session")
            if not await self._member_or_approver(i):
                return await self._say(i, "not_allowed")
            await self._say(i, "ok_leave")
            self.mgr.request_stop("command", leave=True)
        await self._guard(i, run)

    async def _music(self, i, fn) -> None:
        """/music skip|stop|queue|volume: same in-channel rule as the tool, plus tools.music.enabled. Ephemeral, no model."""
        async def run():
            s = self.mgr.session
            if s is None:
                return await self._say(i, "no_session")
            if not await self.app.ctx.settings.tool_enabled("tools.music.enabled"):
                return await self._say(i, "music_off")
            if getattr(getattr(getattr(i.user, "voice", None), "channel", None), "id", None) != s.voice_channel.id:
                return await self._say(i, "not_allowed")
            await fn(i)
        await self._guard(i, run)

    async def music_play(self, i, song: str) -> None:
        """/music play song: an http(s) link (the human's own input counts as provenance for this call) or a YouTube search by name.
        Same gates as the tool (it runs the tool's own handler), so the bot joins the caller's channel like the tool does."""
        async def run():
            if not await self.app.ctx.settings.tool_enabled("tools.music.enabled"):
                return await self._say(i, "music_off")
            svc = getattr(self.app.ctx, "tools_builtin", None)
            if svc is None or "discord_music" not in svc.tools:
                return await self._say(i, "music_unavailable")
            await i.response.defer(ephemeral=True)
            text, args, urls = song.strip(), {"action": "play"}, set()
            if text[:8].lower() == "https://" or text[:7].lower() == "http://":
                try:
                    urls.add(net.check_url(text)[0])
                except ValueError:
                    return await i.followup.send(strings.voice_reply("bad_url"), ephemeral=True)
                args["url"] = text
            else:
                args["query"] = text
            env = types.SimpleNamespace(app=self.app.ctx, svc=svc, tctx=types.SimpleNamespace(
                trigger="human_message", human_user_id=i.user.id, guild_id=i.guild_id, urls=urls, attachments=()))
            try:
                async with self._play_lock:
                    msg = (await svc.tools["discord_music"][1].run(args, env)).content
            except ToolErr as e:
                msg = strings.voice_reply(e.token)
            except Exception as e:  # the interaction is already deferred: reply through followup
                self.mgr.log("voice.command_failed", "ERROR", error=type(e).__name__)
                msg = strings.voice_reply("internal_error")
            await i.followup.send(msg, ephemeral=True)
        await self._guard(i, run)

    async def music_skip(self, i) -> None:
        async def fn(i):
            await self._say(i, "ok_music_skip" if self.mgr.music.skip() else "nothing_playing")
        await self._music(i, fn)

    async def music_stop(self, i) -> None:
        async def fn(i):
            await self._say(i, "ok_music_stop" if self.mgr.music.stop() else "nothing_playing")
        await self._music(i, fn)

    async def music_queue(self, i) -> None:
        async def fn(i):  # public so everyone in the room sees it; titles are safe_title()d and mentions are off
            await i.response.send_message(self.mgr.music.listing(), allowed_mentions=notice.NONE, suppress_embeds=True)
        await self._music(i, fn)

    async def music_volume(self, i, level: int | None) -> None:
        async def fn(i):
            m = self.mgr.music
            await i.response.send_message(f"volume {m.volume if level is None else m.set_volume(level)}%", ephemeral=True)
        await self._music(i, fn)

    async def record_start(self, i) -> None:
        async def run():
            await self._say(i, await self.mgr.record_start(i.user) or "ok_record_start")
        await self._guard(i, run)

    async def record_stop(self, i) -> None:
        async def run():
            s = self.mgr.session
            if s is None or not s.recording:
                return await self._say(i, "no_session")
            if not await self._member_or_approver(i):
                return await self._say(i, "not_allowed")
            await self._say(i, "ok_record_stop")
            self.mgr.request_notes_stop("command")
        await self._guard(i, run)

    async def optout(self, i) -> None:
        async def run():
            await self.mgr.optout(i.guild_id, i.user.id, "command")
            await self._say(i, "ok_optout")
        await self._guard(i, run)

    async def optin(self, i) -> None:
        async def run():
            await self.mgr.optin(i.guild_id, i.user.id)
            await self._say(i, "ok_optin")
        await self._guard(i, run)


def make_button_handler(app, mgr):
    async def handler(interaction, action: str, _sid: str) -> None:
        """S1212-08: acts only on the clicking user."""
        if interaction.guild_id != app.cfg.discord_guild_id or action not in ("optout", "optin"):
            return
        uid = interaction.user.id
        if action == "optout":
            await mgr.optout(interaction.guild_id, uid, "button")
        else:
            await mgr.optin(interaction.guild_id, uid)
        await interaction.followup.send(strings.voice_reply("ok_" + action), ephemeral=True)
    return handler


def _probe(mgr):
    def probe(member, before, after):
        s = mgr.session
        ch = next((x for x in (after.channel, before.channel) if x is not None and s is not None and x.id == s.voice_channel.id),
                  after.channel or before.channel)
        return types.SimpleNamespace(channel=ch, guild=getattr(ch, "guild", None), author=member)
    return probe


def register(app, mgr) -> Commands:
    cmds = Commands(app, mgr)
    g = discord.SlashCommandGroup("voice", "Voice channel")
    rec = g.create_subgroup("record", "Live transcription")

    @g.command(name="join", description="Join your voice channel (listens for persona names after a notice)")
    async def join(ctx):
        await cmds.join(ctx.interaction)

    @g.command(name="leave", description="Leave the voice channel")
    async def leave(ctx):
        await cmds.leave(ctx.interaction)

    @rec.command(name="start", description="Start live transcription (a notice is posted first)")
    async def start(ctx):
        await cmds.record_start(ctx.interaction)

    @rec.command(name="stop", description="Stop transcription and write the note")
    async def stop(ctx):
        await cmds.record_stop(ctx.interaction)

    @g.command(name="optout", description="Never record my voice")
    async def optout(ctx):
        await cmds.optout(ctx.interaction)

    @g.command(name="optin", description="Allow recording my voice again")
    async def optin(ctx):
        await cmds.optin(ctx.interaction)

    m = discord.SlashCommandGroup("music", "Music in the voice channel")

    @m.command(name="play", description="Play a song by name (YouTube search) or from a link")
    async def mplay(ctx, song: discord.Option(str, "song name or https link", min_length=1, max_length=2048)):
        await cmds.music_play(ctx.interaction, song)

    @m.command(name="skip", description="Skip the current track")
    async def mskip(ctx):
        await cmds.music_skip(ctx.interaction)

    @m.command(name="stop", description="Stop and clear the queue")
    async def mstop(ctx):
        await cmds.music_stop(ctx.interaction)

    @m.command(name="queue", description="Show the queue")
    async def mqueue(ctx):
        await cmds.music_queue(ctx.interaction)

    @m.command(name="volume", description="Show or set the music volume (0-150%, applies right away)")
    async def mvolume(ctx, level: discord.Option(int, "percent, 0-150", min_value=0, max_value=150, required=False)):
        await cmds.music_volume(ctx.interaction, level)

    app.intake.add_application_command(g)
    app.intake.add_application_command(m)
    return cmds


def setup_discord(app) -> None:
    mgr = app.ctx.voice_manager
    mgr.app = app
    mgr.opus_ok = load_opus()
    pycord_patch.INTAKE_ID = lambda: getattr(getattr(app.intake, "user", None), "id", None)  # G1T072-01: only the intake records
    pycord_patch.apply()  # recording guard + receive fixes for py-cord 2.8.1 (DAVE order, one bad packet)
    register(app, mgr)
    app.router.register("rec", make_button_handler(app, mgr))
    app.listen("on_voice_state_update", mgr.on_voice_state, probe=_probe(mgr))

    async def startup() -> None:
        try:
            await app.ready.wait()
            await mgr.recover()  # G2T072-02: before any follow can open a session row that recover() would mark failed
            g = app.intake.get_guild(app.cfg.discord_guild_id)
            if g is not None:
                mgr.resolve_founder(g)
            mgr._schedule_next()  # once at startup: follow a founder who is already in voice (counts toward the hourly cap)
            if not mgr.opus_ok:
                mgr.log("voice.disabled", "ERROR", reason="opus_not_loaded")
                await mgr.admin("voice_disabled:opus_not_loaded")
        except Exception as e:
            mgr.log("voice.startup_failed", "ERROR", error=type(e).__name__)
    def role_event(role) -> None:
        if getattr(getattr(role, "guild", None), "id", None) == app.cfg.discord_guild_id:
            mgr.resolve_founder(role.guild)

    async def on_role(*roles) -> None:  # the update event carries (before, after): the guild is the same
        role_event(roles[-1])
    for ev in ("on_guild_role_create", "on_guild_role_update", "on_guild_role_delete"):
        app._ungated(ev, on_role, app.intake_persona)
    mgr._spawn(startup())
