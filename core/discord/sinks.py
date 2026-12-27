"""DiscordReplySink and SinkFactory (spec 3.3, 10.11.2, 12.7 S12-01, 12.10).
A persona speaks through its own client; a disabled persona (no token, login failed) is routed through the intake client (S1210-07, no webhooks)."""
import asyncio
import secrets
import io
import os
import re

import discord

from core.discord import strings
from core.discord.embeds import mask_embed
from core.discord.streaming import StreamWriter
from core.functions.logs.masking import mask_secrets
from core.interfaces import Persona, TargetError

NONE = discord.AllowedMentions.none()
_FILE = re.compile(r"[^A-Za-z0-9._-]")


def _can_post(ch, *also: str) -> bool:
    """A bot's cache also holds rooms it may not open, so finding the channel is not enough."""
    try:
        p = ch.permissions_for(ch.guild.me)
    except (discord.ClientException, AttributeError):  # parent or guild not in the cache yet: let the send decide
        return True
    return bool(p.view_channel and (p.send_messages_in_threads if getattr(ch, "parent_id", None) else p.send_messages)
                and all(getattr(p, n) for n in also))


class _Bot:
    def __init__(self, channel):
        self.channel = channel

    async def send(self, content, nonce=None):
        once = {"nonce": nonce, "enforce_nonce": True} if nonce else {}  # a lost reply: Discord returns the first message instead of a second one
        return await self.channel.send(content=content, **once, allowed_mentions=NONE, suppress_embeds=True)  # G061-05: no unfurl of persona-written URLs

    async def edit(self, m, content):
        await m.edit(content=content, suppress_embeds=True)

    async def delete(self, m):
        await m.delete()

    async def typing(self):
        await self.channel.trigger_typing()


class DiscordReplySink:
    """open: async () -> (transport, bot_channel, prefix). Resolved lazily so for_* stay synchronous."""

    def __init__(self, open_, cfg, log=None, channel_id: int | None = None):
        self._log = log
        self._cid = channel_id  # G1T083-04b: the channel this sink posts to (None for DMs)
        self._open, self.cfg, self._t, self._w = open_, cfg, None, None
        self._typing, self._prefix = None, ""

    @property
    def channel_id(self) -> int | None:
        return self._cid

    async def _ensure(self):
        if self._t is None:
            self._t, self._chan, self._prefix = await self._open()
        return self._t

    async def start(self) -> None:
        t = await self._ensure()
        live = getattr(self.cfg, "stream_mode", "typing") == "edit"
        key = secrets.token_hex(8)
        self._w = StreamWriter(lambda c: t.send(c, f"{key}-{len(self._w.msgs)}"), t.edit, t.delete, interval=self.cfg.stream_edit_interval_s,
                               max_messages=self.cfg.stream_max_messages, prefix=self._prefix, live=live,
                               on_deleted=lambda: self._log and self._log.write_log("discord", "stream.target_deleted", "WARNING"),
                               on_error=lambda e: self._log and self._log.write_log("discord", "stream.send_failed", "WARNING",
                                                                                    error=type(e).__name__))
        if live:
            self._w.adopt(await t.send(strings.PLACEHOLDER), strings.PLACEHOLDER)
        elif hasattr(t, "typing"):
            self._typing = asyncio.ensure_future(self._keep_typing(t))

    async def _keep_typing(self, t) -> None:
        """Discord shows 'X is typing…' for ~10 s per trigger; renew until the reply is sent."""
        while True:
            try:
                await t.typing()
            except Exception:  # cosmetic only: never break a reply over the indicator
                pass
            await asyncio.sleep(8)

    def _stop_typing(self) -> None:
        if self._typing is not None:
            self._typing.cancel()
            self._typing = None

    async def write(self, delta: str) -> None:
        if self._w is None:
            await self.start()
        await self._w.write(delta)

    def abort(self) -> None:
        """The run ended without a reply (error or cancel): 'is typing…' must not stay on."""
        self._stop_typing()

    async def finish(self) -> list[int]:
        self._stop_typing()
        return await self._w.finish() if self._w else []

    async def fail(self, user_text: str) -> None:
        if self._w is None:
            await self.start()
        self._stop_typing()
        await self._w.finish()
        text = (self._prefix + mask_secrets(user_text))[:2000]
        if self._w.msgs and not self._w.text.strip():
            await self._t.edit(self._w.msgs[0], text)
        else:
            await self._t.send(text)

    async def send_embed(self, embed, view=None) -> int:
        await self._ensure()
        m = await self._chan.send(content=self._prefix.strip() or None, embed=mask_embed(embed), view=view, allowed_mentions=NONE)  # suppress_embeds would hide this very embed; it carries no model-written content text; components: bot account only
        return m.id

    async def send_file(self, filename: str, data: bytes, content: str = "") -> int:
        await self._ensure()
        name = _FILE.sub("_", os.path.basename(filename))[:100] or "file.bin"
        m = await self._chan.send(content=(self._prefix + mask_secrets(content))[:2000], file=discord.File(io.BytesIO(data), filename=name),
                                  allowed_mentions=NONE, suppress_embeds=True)
        return m.id

    async def send_notice(self, content: str, user_ids: tuple[int, ...] = ()) -> int:
        """TASK-066 reminders only: pings exactly user_ids (code-built), never everyone/here/roles; no unfurl."""
        await self._ensure()
        am = discord.AllowedMentions(everyone=False, roles=False, replied_user=False,
                                     users=[discord.Object(id=u) for u in user_ids[:6]])
        m = await self._chan.send(content=(self._prefix + mask_secrets(content))[:2000], allowed_mentions=am, suppress_embeds=True)
        return m.id


class NullSink:
    async def start(self): pass
    async def write(self, delta): pass
    async def finish(self): return []
    async def fail(self, user_text): pass
    async def send_embed(self, embed, view=None): return 0
    async def send_file(self, filename, data, content=""): return 0
    async def send_notice(self, content, user_ids=()): return 0


class DiscordSinkFactory:
    def __init__(self, app):
        self.app = app

    # -- opening -----------------------------------------------------------------------------------------
    async def _channel_for(self, client, cid: int):
        ch = client.get_channel(cid)
        if ch is None:
            try:
                ch = await client.fetch_channel(cid)
            except Exception:
                raise TargetError("discord_not_found") from None
        return ch

    def _open_channel(self, channel_id: int, persona: Persona, fallback: bool = False):
        """fallback: Praw posts, with the name shown, when the persona's own bot has no access to the room. Only for a message the
        system sends back to its stored origin or HQ; never for a room that a person or the model just chose.
        A persona without a bot of its own always posts through Praw (S1210-07)."""
        async def open_():
            app = self.app
            client = app.client_for(persona.id)
            if client is not None:
                try:
                    ch = await self._channel_for(client, channel_id)
                    if not fallback or client is app.intake or _can_post(ch):
                        return _Bot(ch), ch, ""
                except TargetError:
                    if not fallback or client is app.intake:
                        raise
            # S1210-07: a disabled persona (no token / login failed), or one whose bot has no access to this room,
            # is routed through Praw's client, name shown in text
            ch = await self._channel_for(app.intake, channel_id)
            return _Bot(ch), ch, f"**{persona.name}:** "
        return open_

    def _open_dm(self, user_id: int, persona: Persona):
        async def open_():
            app = self.app
            if not await app.gate.dm_ok(user_id):  # S12-01
                raise TargetError("target_not_allowed")
            client = app.client_for(persona.id) or app.intake  # only intake can reach a DM for a disabled persona
            try:
                u = client.get_user(user_id) or await client.fetch_user(user_id)
                ch = await u.create_dm()
            except Exception:
                raise TargetError("discord_not_found") from None
            return _Bot(ch), ch, "" if client is not app.intake or persona.id == app.intake_persona else f"**{persona.name}:** "
        return open_

    # -- SinkFactory -------------------------------------------------------------------------------------
    def for_channel(self, channel, persona: Persona, fallback: bool = False) -> DiscordReplySink:
        cid = channel if isinstance(channel, int) else channel.id
        obj = self.app.intake.get_channel(cid) if isinstance(channel, int) else channel
        if obj is None or not self.app.gate.channel_ok(obj):  # S12-01
            raise TargetError("target_not_allowed")
        return DiscordReplySink(self._open_channel(cid, persona, fallback), self.app.cfg, self.app.log, channel_id=cid)

    def for_dm(self, user, persona: Persona) -> DiscordReplySink:
        uid = user if isinstance(user, int) else user.id
        return DiscordReplySink(self._open_dm(uid, persona), self.app.cfg, self.app.log)

    def null(self) -> NullSink:
        return NullSink()

    async def for_target(self, kind, target_id: int, persona: Persona, ctx):
        app, c = self.app, self.app.cfg
        if ctx.human_user_id is None:
            raise TargetError("target_not_allowed")
        human = await app.gate.member(ctx.human_user_id)
        if human is None:
            raise TargetError("target_not_allowed")
        if kind == "dm":
            m = await app.gate.member(target_id)
            if m is None or getattr(m, "bot", False) or not await app.gate.dm_ok(target_id):
                raise TargetError("target_not_allowed")
            return self.for_dm(target_id, persona)
        ch = app.intake.get_channel(target_id)
        if ch is None:
            try:
                ch = await app.intake.fetch_channel(target_id)
            except Exception:
                raise TargetError("discord_not_found") from None
        if getattr(getattr(ch, "guild", None), "id", None) != c.discord_guild_id or not app.gate.channel_ok(ch):
            raise TargetError("target_not_allowed")
        if {c.approval_channel_id, c.admin_notify_channel_id} & ({ch.id, getattr(ch, "parent_id", None)}):
            raise TargetError("target_not_allowed")
        perms = ch.permissions_for(human)
        need = perms.send_messages_in_threads if getattr(ch, "parent_id", None) else perms.send_messages
        if not (perms.view_channel and need):
            raise TargetError("target_not_allowed")
        return self.for_channel(ch, persona)
