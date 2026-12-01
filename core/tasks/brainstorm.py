"""Brainstorm orchestrator and thread turn accounting (spec 3.6). Surface-neutral: all I/O goes through ThreadPort.
Loop guard: agents run only from here while the row is open; round robin with n>=2 never repeats a speaker."""
import asyncio
from pathlib import Path

from core.agent_tools.registry import _allows
from core.approvals.depts import slug_of
from core.config import PROJECT_ROOT
from core.interfaces import AgentRequest
from core.tasks.ports import default_embed
from core.tasks.repo import Repo

KNOWLEDGE_TOOLS = ("knowledge_read_index", "knowledge_read", "knowledge_search")
SUMMARY_TOKENS, HISTORY, SUMMARY_HISTORY = 1024, 20, 50
PAUSE_CLOSE_S, SWEEP_POST_S, MAX_ROSTER = 3600, 15, 6  # TASK-068: close after a loop-breaker pause (not a turn cap)


class ThreadError(Exception):
    def __init__(self, code: str, **data):
        super().__init__(code)
        self.code, self.data = code, data  # data: counts or a thread id only, never user text


class Orchestrator:
    def __init__(self, ctx, repo: Repo | None = None, embed=default_embed):
        self.ctx, self.repo, self.embed = ctx, repo or Repo(ctx.db), embed
        self._jobs: dict[str, asyncio.Task] = {}
        self._lock, self._sweep_lock, self._swept = asyncio.Lock(), asyncio.Lock(), False

    def _port(self):
        p = getattr(self.ctx, "threads", None)
        if p is None:
            raise ThreadError("no_thread_port")
        return p

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("tasks", event, level, **f)

    def spawn(self, key: str, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._jobs[key] = t
        t.add_done_callback(lambda _: self._jobs.pop(key, None))

    async def wait_idle(self) -> None:
        while self._jobs:
            await asyncio.gather(*list(self._jobs.values()), return_exceptions=True)

    async def start(self, *, guild_id, channel_id, topic, participants, caller, kind, by_id,
                    task_id=None, exclusive=False) -> dict:
        ids = list(participants)
        off = getattr(getattr(self.ctx, "settings", None), "is_disabled", lambda _: False)
        if not 2 <= len(ids) <= MAX_ROSTER or len(set(ids)) != len(ids) \
                or any(self.ctx.personas.get(i) is None or off(i) for i in ids):
            raise ThreadError("invalid_participants")
        port = self._port()
        owner = caller if caller in ids else ids[0]
        await self.sweep()
        async with self._lock:  # check and insert together: one open huddle per channel (G068-04)
            if exclusive and (o := await self.repo.open_in_channel(channel_id)) is not None:
                raise ThreadError("huddle_open", thread_id=o["thread_id"])
            row = await self.repo.create_brainstorm(
                guild_id=guild_id, channel_id=channel_id, topic=topic, owner=owner, participants=ids,
                kind=kind, by_id=by_id, task_id=task_id)
        rid = str(row["id"])
        try:
            persona = self.ctx.personas.get(owner)
            mid = await port.sink_for(channel_id, persona).send_embed(self.embed(
                "Brainstorm", topic, [("Participants", ", ".join(ids))], 0x5865F2))
            thread_id = await port.create_thread(channel_id, mid, f"Brainstorm {topic}"[:100])
            await self.repo.set_thread(row["id"], thread_id)
        except Exception as e:
            await self.repo.abort(row["id"], "error")
            self._log("brainstorm.aborted", "ERROR", id=rid, exc_type=type(e).__name__)
            raise ThreadError("discord_error") from None
        self._log("brainstorm.started", id=rid, owner=owner, kind=kind)
        self.spawn(rid, self._loop(row["id"], thread_id))
        return {"brainstorm": rid, "thread_id": thread_id}

    async def _roster(self, code: str, extras) -> tuple[list[str], str]:
        """Department huddle roster (D3, §11): head, other enabled members by id, then the named extras. Praw only if named."""
        st, slug = self.ctx.settings, slug_of(code)
        off = st.is_disabled
        head = await st.head(code) if slug else None
        members = sorted(p.id for p in self.ctx.personas.all() if p.dept == slug and not off(p.id)) if slug else []
        if head in members:
            members.remove(head)
            members.insert(0, head)
        extras = [e for e in dict.fromkeys(extras) if e not in members]
        if any(self.ctx.personas.get(e) is None or off(e) for e in extras):
            raise ThreadError("invalid_participants")
        if len(members) + len(extras) > MAX_ROSTER:
            if extras:  # never silently drop a human's explicit pick
                raise ThreadError("too_many_participants", fit=max(0, MAX_ROSTER - len(members)))
            self._log("huddle.roster_truncated", dept=code, total=len(members))
            members = members[:MAX_ROSTER]
        ids = members + extras
        if len(ids) < 2:
            raise ThreadError("invalid_participants", need_extra=True)
        return ids, head if head in ids else ids[0]

    async def start_huddle(self, *, guild_id, code, topic, extras, kind, by_id, channel_id=None) -> dict:
        """Start a huddle in the department's mapped chat channel. channel_id (slash path) must equal the mapping."""
        mapped = await self.ctx.settings.dept_channel(code)
        if mapped is None or (channel_id is not None and channel_id != mapped):
            raise ThreadError("not_dept_channel")
        ids, owner = await self._roster(code, extras)
        r = await self.start(guild_id=guild_id, channel_id=mapped, topic=topic, participants=ids, caller=owner,
                             kind=kind, by_id=by_id, exclusive=True)
        self._log("huddle.started", id=r["brainstorm"], dept=code, count=len(ids), kind=kind)
        return r

    async def sweep(self) -> None:
        """Once per Discord process, before the first start: rows left open by the last process become aborted/restart (G068-01)."""
        if self._swept or self.ctx.surface != "discord":
            return
        async with self._sweep_lock:
            if self._swept:
                return
            rows = await self.repo.sweep_brainstorms()
            self._swept = True
        for r in rows:
            self._log("brainstorm.restart_swept", id=str(r["id"]))
            if r["thread_id"]:
                self.spawn(f"sweep-{r['id']}", self._swept_post(r))

    async def _swept_post(self, r) -> None:
        try:
            sink = self._port().sink_for(r["thread_id"], self.ctx.personas.get(r["owner_agent"]))
            await asyncio.wait_for(sink.send_embed(self.embed("Brainstorm closed", r["topic"], [("Reason", "restart")])), SWEEP_POST_S)
        except Exception as e:
            self._log("brainstorm.restart_post_failed", "WARNING", id=str(r["id"]), exc_type=type(e).__name__)

    def _tools_for(self, persona, owner: bool) -> tuple[str, ...]:
        t = tuple(k for k in KNOWLEDGE_TOOLS if any(_allows(e, k) for e in persona.tools))
        return t + ("brainstorm_end",) if owner else t

    async def _loop(self, row_id, thread_id) -> None:
        c, port, errors = self.ctx.config, self._port(), 0
        lg, i = getattr(self.ctx, "loopguard", None), 0
        try:
            while True:  # ends only on owner_ended, cancel, 2 consecutive errors, restart or pause-close (TASK-067/068)
                timed_out = False
                # a repeat trip in a brainstorm means it goes in circles: close it with the owner's summary instead of
                # pausing for an hour (no summary is written during a global pause, below)
                if (lg is not None and getattr(lg, "global_rule", None) is None
                        and getattr(lg, "scope_rule", lambda s: None)(thread_id) == "repeat"):
                    if await self.repo.begin_summary(row_id, "turn_limit") is not None:
                        self._log("huddle.repeat_closed", id=str(row_id))
                    lg.clear(thread_id, "brainstorm_closed")
                if lg is not None:
                    try:
                        await asyncio.wait_for(lg.wait(thread_id), PAUSE_CLOSE_S)
                    except asyncio.TimeoutError:
                        timed_out = lg.blocked(thread_id)
                row = await self.repo.get(row_id)  # always re-read after a wait (G068-03)
                if timed_out and row["status"] == "open":
                    self._log("huddle.pause_closed", id=str(row_id), scope=getattr(lg, "global_rule", None) is None)
                    if getattr(lg, "global_rule", None) is not None:
                        await self.repo.abort(row_id, "cancelled")
                        return
                    await self.repo.begin_summary(row_id, "cancelled")
                    row = await self.repo.get(row_id)
                if row["status"] != "open":
                    break
                speaker = row["participants"][i % len(row["participants"])]
                persona = self.ctx.personas.get(speaker)
                req = AgentRequest(
                    agent_id=speaker, trigger="brainstorm_turn", guild_id=row["guild_id"], channel_id=thread_id,
                    thread_id=thread_id, human_user_id=None, origin=self.ctx.surface,
                    text=f"Topic: {row['topic']}\nYou are {persona.name}. Contribute your next message."
                         + ("\nWhen the team agrees or the topic is covered, call brainstorm_end."
                            if speaker == row["owner_agent"] else ""),
                    context=await port.history(thread_id, HISTORY), sink=port.sink_for(thread_id, persona),
                    thread_record_id=str(row_id), max_output_tokens=c.brainstorm_turn_max_output_tokens,
                    start_tainted=True, tools_override=self._tools_for(persona, speaker == row["owner_agent"]))
                try:
                    res = await self.ctx.engine.run(req)
                    used, ok = res.usage.input_tokens + res.usage.output_tokens, res.ok
                    if res.error == "loop_paused":  # not an error, no turn taken: back to wait() (G067-02)
                        continue
                except Exception:
                    used, ok = 0, False
                i += 1
                errors = 0 if ok else errors + 1
                row = await self.repo.add_turn(row_id, used) or await self.repo.get(row_id)
                if row["status"] == "summarising":  # owner called brainstorm_end
                    break
                if errors >= 2:
                    await self.repo.abort(row_id, "error")
                    self._log("brainstorm.aborted", "ERROR", id=str(row_id), reason="error")
                    return
            row = await self.repo.get(row_id)
            if row["status"] == "summarising":
                if lg is not None and getattr(lg, "global_rule", None) is not None:  # no paid summary during a global pause (G068-03)
                    await self.repo.abort(row_id, "cancelled")
                    return
                await self.summarise(row)
        except asyncio.CancelledError:
            try:
                await self.repo.abort(row_id, "cancelled")
            except RuntimeError:  # process shutdown: the DB executor is gone; the startup sweep closes the row as 'restart'
                pass
            raise
        except Exception as e:
            await self.repo.abort(row_id, "error")
            self._log("brainstorm.aborted", "ERROR", id=str(row_id), exc_type=type(e).__name__)

    async def after_task_turn(self, thread_id, tokens) -> None:
        """After every agent run in a task thread (turn already taken via reserve_turn): adds tokens."""
        row = await self.repo.by_thread(thread_id)
        if row is None or row["kind"] != "task":
            return
        await self.repo.add_tokens(row["id"], tokens)

    async def reserve_turn(self, thread_id) -> bool:
        """Take one task-thread turn before a run; False when the thread is closed."""
        row = await self.repo.by_thread(thread_id)
        return row is not None and row["kind"] == "task" and await self.repo.reserve_turn(row["id"]) is not None

    async def summarise(self, row) -> None:
        """Owner summary; allowed over budget; status is already 'summarising'."""
        port, tid, owner = self._port(), row["thread_id"], self.ctx.personas.get(row["owner_agent"])
        root = Path(self.ctx.config.prompts_dir)
        root = root if root.is_absolute() else PROJECT_ROOT / root
        prompt = (root / "_system" / "brainstorm-summary.md").read_text(encoding="utf-8")
        sink = port.sink_for(tid, owner)
        mid = None
        try:
            res = await self.ctx.engine.run(AgentRequest(
                agent_id=owner.id, trigger="brainstorm_summary", guild_id=row["guild_id"], channel_id=tid,
                thread_id=tid, human_user_id=None, origin=self.ctx.surface, text=f"Topic: {row['topic']}",
                context=await port.history(tid, SUMMARY_HISTORY), sink=sink, thread_record_id=str(row["id"]),
                max_output_tokens=SUMMARY_TOKENS, tools_override=(), system_extra=prompt))
            mid = res.message_ids[0] if res.message_ids else None
            if mid and row["task_id"] and row["kind"] != "task":
                t = await self.repo.task_by_id(row["task_id"])
                if t and t["thread_id"]:
                    s = port.sink_for(t["thread_id"], owner)
                    await s.start()
                    await s.write(res.text)
                    await s.finish()
        except Exception as e:
            self._log("brainstorm.summary_failed", "ERROR", id=str(row["id"]), exc_type=type(e).__name__)
        try:
            await sink.send_embed(self.embed("Brainstorm closed", row["topic"],
                                             [("Reason", row["close_reason"] or ""), ("Turns", str(row["turns_used"])),
                                              ("Tokens", str(row["tokens_used"]))]))
        except Exception:
            pass
        await self.repo.close(row["id"], mid)
        self._log("brainstorm.closed", id=str(row["id"]), reason=row["close_reason"], turns=row["turns_used"])

    async def end(self, row_id) -> bool:
        """brainstorm_end: the loop notices the status change and runs the summary."""
        return await self.repo.begin_summary(row_id, "owner_ended") is not None

    async def end_by_human(self, row, by: str) -> None:
        """/huddle end: begin_summary is the atomic winner. A blocked loop sits in wait(), so cancel it and post the embed here."""
        if await self.repo.begin_summary(row["id"], "cancelled") is None:
            raise ThreadError("not_open")
        self._log("huddle.ended", id=str(row["id"]), by=by)
        lg = getattr(self.ctx, "loopguard", None)
        if lg is not None and lg.blocked(row["thread_id"]):
            await self.cancel(row["id"])
            try:
                sink = self._port().sink_for(row["thread_id"], self.ctx.personas.get(row["owner_agent"]))
                await sink.send_embed(self.embed("Brainstorm closed", row["topic"], [("Reason", "cancelled")]))
            except Exception:
                pass

    def cancel_task_jobs(self, task_id) -> bool:
        """Cancel the running job of a task (by its short id); True if one was running."""
        job = self._jobs.get(f"task-{task_id}")
        if job:
            job.cancel()
        return job is not None

    async def cancel(self, row_id) -> None:
        t = self._jobs.get(str(row_id))
        if t:
            t.cancel()
        else:
            await self.repo.abort(row_id, "cancelled")
