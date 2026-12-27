"""TASK-099 T99-11 (spec 15.1): sends the rows of fix_posts, one thread per fault group. The text is stored masked and
escaped; nothing here logs it, and no fix state waits for a post."""
import asyncio
from datetime import datetime, timedelta, timezone

import discord

from core.discord.project_cards import DiscordSurface
from core.growth.fixes import _iso

WAITS = (60, 300, 3600)  # seconds after the 1st, 2nd and every later failure
_HAS_THREAD = 160004  # Discord: "A thread has already been created for this message"


class FixSurface:
    _chan, _ping = DiscordSurface._chan, DiscordSurface._ping  # the gate check and the only mention, as project cards

    def __init__(self, app):
        self.app, self._lock = app, asyncio.Lock()
        self.now = lambda: datetime.now(timezone.utc)

    def _log(self, **f):
        self.app.log.write_log("fixes", "fix.post_failed", "WARNING", **f)

    async def drain(self) -> None:
        """Every due row, oldest first. The `open` and thread rows of a group stop at the first one that has to wait."""
        async with self._lock:
            try:
                now, waiting = _iso(self.now()), set()
                for r in await self.app.ctx.db.fetch("SELECT * FROM fix_posts WHERE status='unsent' ORDER BY created_at, rowid"):
                    lane = r["key"] if r["place"] == "hq" else r["group_id"]  # an HQ row waits for nothing else
                    if lane not in waiting and ((r["next_at"] or "") > now or not await self._one(r)):
                        waiting.add(lane)
            except Exception as e:  # noqa: BLE001
                self._log(error=type(e).__name__)

    async def _one(self, r) -> bool:
        """False: the row stays unsent."""
        db, status = self.app.ctx.db, "sent"
        try:
            if r["place"] == "hq":
                await self._send(self.app.cfg.approval_channel_id, r)
            else:
                g = await db.fetchrow("SELECT id, system, event, message_id, thread_id FROM fix_groups WHERE id=?1", r["group_id"])
                if r["place"] == "open":
                    if not g["thread_id"]:
                        await self._open(r, g)
                elif g["thread_id"]:
                    try:
                        await self._send(g["thread_id"], r)
                    except (discord.Forbidden, discord.NotFound):
                        if not r["ping"]:
                            raise
                        await self._send(self.app.cfg.approval_channel_id, r)  # a call for a Founder is never lost with its thread
                elif await db.fetchval("SELECT status FROM fix_posts WHERE key=?1", f"{g['id']}:open") == "gone":
                    if r["ping"]:  # no thread will ever exist
                        await self._send(self.app.cfg.approval_channel_id, r)
                    else:
                        status = "gone"
                else:
                    return False
        except (discord.Forbidden, discord.NotFound) as e:
            self._log(key=r["key"], error=type(e).__name__)
            status = "gone"
        except Exception as e:  # noqa: BLE001
            self._log(key=r["key"], error=type(e).__name__)
            await db.execute("UPDATE fix_posts SET tries=tries+1, next_at=?2 WHERE key=?1", r["key"],
                             _iso(self.now() + timedelta(seconds=WAITS[min(r["tries"], len(WAITS) - 1)])))
            return False
        await db.execute("UPDATE fix_posts SET status=?2 WHERE key=?1", r["key"], status)
        return True

    async def _send(self, channel_id: int, r) -> int:
        ch = await self._chan(channel_id)
        # shortcut: Discord drops a repeated nonce for some minutes only; a process that dies right after a send and stays
        # down longer posts that one row again
        return (await ch.send(**self._ping(r["text"], bool(r["ping"])), nonce=r["nonce"], enforce_nonce=True)).id

    async def _open(self, r, g) -> None:
        """The HQ message, then its thread. Each id is stored as soon as it exists, so a restart goes on from there."""
        db, hq, mid = self.app.ctx.db, self.app.cfg.approval_channel_id, g["message_id"]
        if not mid:
            mid = await self._send(hq, r)
            await db.execute("UPDATE fix_groups SET message_id=?2 WHERE id=?1", g["id"], mid)
        try:
            ch = await self._chan(hq)
            tid = (await ch.create_thread(name=f"FG-{g['id']} {g['system']} {g['event']}"[:90],
                                          message=discord.Object(id=mid))).id
        except discord.HTTPException as e:
            if e.code != _HAS_THREAD:
                raise
            tid = mid  # a thread made from a message has the message's id (spec 19, A-5)
        await db.execute("UPDATE fix_groups SET thread_id=?2 WHERE id=?1", g["id"], tid)
