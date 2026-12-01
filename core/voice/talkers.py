"""Talkers (TASK-072): a persona speaks in the voice channel with its own Discord account, a send-only connection.
Never records: Praw's intake connection is the only one that captures audio (also enforced at runtime by pycord_patch).
Every failure falls back to Praw speaking with the persona's voice. Log fields are ids, reasons and the class name."""
import asyncio
import time
from dataclasses import dataclass, field

CONNECT_TIMEOUT_S, FAIL_COOLDOWN_S, MIN_LINK_AGE_S = 10, 600, 60


@dataclass
class Link:
    vc: object
    born: float
    last_spoke: float
    idle_task: asyncio.Task | None = field(default=None, repr=False)


class Talkers:
    def __init__(self, mgr):
        self.mgr = mgr
        self.links: dict[str, Link] = {}
        self.cool: dict[str, float] = {}
        self.reason = ""  # why the last get() returned None

    def _now(self) -> float:
        return self.mgr.clock()

    def _arm(self, pid: str, link: Link) -> None:
        if link.idle_task is not None:
            link.idle_task.cancel()
        link.idle_task = self.mgr._spawn(self._idle(pid, link))

    async def _idle(self, pid: str, link: Link) -> None:
        await self.mgr.sleep(self.mgr.ctx.config.voice_persona_idle_min * 60)
        if self.links.get(pid) is link:
            await self._drop(pid, "idle")

    def touch(self, pid: str) -> None:
        link = self.links.get(pid)
        if link is not None:
            link.last_spoke = self._now()
            self._arm(pid, link)

    async def _drop(self, pid: str, reason: str) -> None:
        link = self.links.pop(pid, None)
        if link is None:
            return
        if link.idle_task is not None and link.idle_task is not asyncio.current_task():
            link.idle_task.cancel()
        try:
            await link.vc.disconnect()  # G1T072-08: a link is disconnected, never only forgotten
        except Exception:
            pass
        self.mgr.log("voice.persona_left", persona=pid, reason=reason)

    async def close_all(self, reason: str) -> None:
        for pid in list(self.links):
            await self._drop(pid, reason)

    def _fail(self, pid: str, reason: str, cool: bool = False, ex: Exception | None = None):
        if cool:
            self.cool[pid] = self._now() + FAIL_COOLDOWN_S
        if reason in ("no_permission", "timeout", "error"):
            self.mgr.log("voice.persona_connect_failed", "WARNING", persona=pid, reason=reason,
                         **({"error": type(ex).__name__} if ex is not None else {}))
        self.reason = reason
        return None

    async def get(self, pid: str):
        """The persona's own voice connection in the session channel, or None (Praw speaks; see `reason`)."""
        m = self.mgr
        s, c, app = m.session, m.ctx.config, m.app
        self.reason = "intake" if pid == app.intake_persona else "disabled"
        if pid == app.intake_persona or s is None or not s.connected() or c.voice_max_persona_links == 0:
            return None
        link = self.links.get(pid)
        if link is not None:
            if link.vc.is_connected() and getattr(getattr(link.vc, "channel", None), "id", None) == s.voice_channel.id:
                self._arm(pid, link)
                return link.vc
            await self._drop(pid, "disconnected")
        if self.cool.get(pid, 0) > self._now():
            return self._fail(pid, "cooldown")
        client = app.client_for(pid)
        if client is None:
            return self._fail(pid, "no_client")
        g = client.get_guild(s.guild.id)
        ch = g.get_channel(s.voice_channel.id) if g is not None else None  # the persona's own view of the channel
        if ch is None:
            return self._fail(pid, "no_channel")
        p = ch.permissions_for(g.me)
        if not (p.connect and p.speak):
            return self._fail(pid, "no_permission", cool=True)
        if len(self.links) >= c.voice_max_persona_links:
            old = [(k, v) for k, v in self.links.items() if self._now() - v.born >= MIN_LINK_AGE_S]  # G1T072-07b
            if not old:
                return self._fail(pid, "cap")
            await self._drop(min(old, key=lambda kv: kv[1].last_spoke)[0], "evicted")
        t0 = self._now()
        try:
            vc = await asyncio.wait_for(ch.connect(timeout=CONNECT_TIMEOUT_S, reconnect=False), CONNECT_TIMEOUT_S + 5)
        except asyncio.TimeoutError as e:
            await self._quiet_disconnect(getattr(g, "voice_client", None))  # G2T072-03: no untracked half-open connection
            return self._fail(pid, "timeout", cool=True, ex=e)
        except Exception as e:
            await self._quiet_disconnect(getattr(g, "voice_client", None))
            return self._fail(pid, "error", cool=True, ex=e)
        try:
            await g.change_voice_state(channel=ch, self_deaf=True)
        except Exception as e:
            await self._quiet_disconnect(vc)
            return self._fail(pid, "error", cool=True, ex=e)
        if m.session is not s or s.stopping:
            await self._quiet_disconnect(vc)
            return self._fail(pid, "stopped")
        link = self.links[pid] = Link(vc, self._now(), self._now())
        self._arm(pid, link)
        m.log("voice.persona_joined", persona=pid, channel=s.voice_channel.id, ms=int((self._now() - t0) * 1000))
        return vc

    @staticmethod
    async def _quiet_disconnect(vc) -> None:
        if vc is None:
            return
        try:
            await vc.disconnect()
        except Exception:
            pass
