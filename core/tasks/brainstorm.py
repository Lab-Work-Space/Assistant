"""Brainstorm orchestrator and thread turn accounting (spec 3.6). Surface-neutral: all I/O goes through ThreadPort.
Loop guard: agents run only from here while the row is open; round robin with n>=2 never repeats a speaker."""
import asyncio
from pathlib import Path

from core.agents.untrusted import wrap_untrusted
from core.docs.work import work_hint
from core.functions.logs.masking import mask_secrets
from core.provider.registry import parse_model

from core.agent_tools.registry import _allows
from core.approvals.depts import slug_of
from core.config import PROJECT_ROOT
from core.interfaces import AgentRequest
from core.tasks.ports import default_embed
from core.tasks.repo import Repo

KNOWLEDGE_TOOLS = ("knowledge_read_index", "knowledge_read", "knowledge_search")
# *_TOKENS include the model's thinking, so they sit far above the text length the prompts ask for
SUMMARY_TOKENS, HISTORY, SUMMARY_HISTORY = 8192, 20, 50
BOARD_CAP, OWN_CAP, MSG_CAP, BOARD_TOKENS, BOARD_TIMEOUT_S, NUDGE_EVERY = 1500, 3000, 1500, 4096, 60, 2  # TASK-071
SUMMARY_TIMEOUT_S, SUMMARY_WAIT_S = 420, 20  # the summary is the only record of the meeting: a long run, and a second try after a pause
PRIOR_CAP = 4000  # the earlier session's summary (the prompt asks for at most 3000)
PAUSE_CLOSE_S, SWEEP_POST_S, MAX_ROSTER = 3600, 15, 6  # TASK-068: close after a loop-breaker pause (not a turn cap)


class ThreadError(Exception):
    def __init__(self, code: str, **data):
        super().__init__(code)
        self.code, self.data = code, data  # data: counts or a thread id only, never user text


class _PassSink:
    """Holds a turn's text until the turn ends: a pass (brainstorm_pass) then posts nothing, with no half message."""

    def __init__(self, sink, passed):
        self._s, self._passed, self._buf = sink, passed, []

    async def write(self, delta: str) -> None:
        self._buf.append(delta)

    async def finish(self):
        if not self._passed():
            for d in self._buf:
                await self._s.write(d)
        return await self._s.finish()  # empty text: the sink deletes its placeholder

    def __getattr__(self, n):
        return getattr(self._s, n)


class Orchestrator:
    def __init__(self, ctx, repo: Repo | None = None, embed=default_embed):
        self.ctx, self.repo, self.embed = ctx, repo or Repo(ctx.db), embed
        self._jobs: dict[str, asyncio.Task] = {}
        self._passed: set[str] = set()  # brainstorm ids whose current turn called brainstorm_pass
        self._by_human: set[str] = set()  # ids closed by /huddle end: a normal close for the project report (spec 4.1)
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
        # a continued brainstorm reuses its key: a job that ends late must not drop the new one
        t.add_done_callback(lambda _: self._jobs.pop(key) if self._jobs.get(key) is t else None)

    async def wait_idle(self) -> None:
        while self._jobs:
            await asyncio.gather(*list(self._jobs.values()), return_exceptions=True)

    def _check_permissions(self, port, channel_id, ids, owner) -> None:
        """TASK-086: refuse before any DB row when a client lacks a Discord permission (Discord port only; the CLI has none)."""
        missing = getattr(port, "missing_permission", None)
        if missing is None:
            return
        checks = [(None, "Praw", ("create_public_threads", "send_messages"))]
        for i in ids:
            need = ("view_channel", "send_messages", "embed_links") if i == owner else ("view_channel", "send_messages_in_threads")
            checks.append((self.ctx.personas.get(i), self.ctx.personas.get(i).name, need))
        for p, name, need in checks:
            if (perm := missing(channel_id, p, need)) is not None:
                self._log("brainstorm.missing_permission", "WARNING", persona=p.id if p else "intake", perm=perm)
                raise ThreadError("missing_permission", persona=name, perm=perm)

    def _roster_ok(self, ids) -> bool:
        off = getattr(getattr(self.ctx, "settings", None), "is_disabled", lambda _: False)
        return (2 <= len(ids) <= MAX_ROSTER and len(set(ids)) == len(ids)
                and not any(self.ctx.personas.get(i) is None or off(i) for i in ids))

    async def start(self, *, guild_id, channel_id, topic, participants, caller, kind, by_id,
                    task_id=None, exclusive=False) -> dict:
        ids = list(participants)
        if not self._roster_ok(ids):
            raise ThreadError("invalid_participants")
        port = self._port()
        owner = caller if caller in ids else ids[0]
        self._check_permissions(port, channel_id, ids, owner)
        await self.sweep()
        async with self._lock:  # check and insert together: one open huddle per channel (G068-04)
            if exclusive and (o := await self.repo.open_in_channel(channel_id)) is not None:
                raise ThreadError("huddle_open", thread_id=o["thread_id"])
            row = await self.repo.create_brainstorm(
                guild_id=guild_id, channel_id=channel_id, topic=topic, owner=owner, participants=ids,
                kind=kind, by_id=by_id, task_id=task_id)
        rid = str(row["id"])
        step = "send_embed"
        try:
            persona = self.ctx.personas.get(owner)
            mid = await port.sink_for(channel_id, persona).send_embed(self.embed(
                "Brainstorm", topic, [("Participants", ", ".join(ids))], 0x5865F2))
            step = "create_thread"
            thread_id = await port.create_thread(channel_id, mid, f"Brainstorm {topic}"[:100])
            step = "set_thread"
            await self.repo.set_thread(row["id"], thread_id)
        except BaseException as e:  # also a tool timeout: an open row without a job blocks a mapped channel until a restart (G2BC-03)
            await self.repo.abort(row["id"], "error")
            self._log("brainstorm.aborted", "ERROR", id=rid, exc_type=type(e).__name__, step=step, persona=owner)
            if not isinstance(e, Exception):
                raise
            raise ThreadError("discord_error") from None
        self._log("brainstorm.started", id=rid, owner=owner, kind=kind)
        self.spawn(rid, self._loop(row["id"], thread_id))
        return {"brainstorm": rid, "thread_id": thread_id}

    async def resume(self, row_id, *, topic, participants, caller, kind, by_id, exclusive=False) -> dict:
        """Continue a closed brainstorm in its own thread, starting from its last summary. No participants: the same ones."""
        await self.sweep()
        self._by_human.discard(str(row_id))
        row = await self.repo.get(row_id)
        ids = list(participants) or row["participants"]
        if not self._roster_ok(ids):
            raise ThreadError("invalid_participants", previous=row["participants"])
        port, tid, parent = self._port(), row["thread_id"], row["parent_channel_id"]
        owner = next(i for i in (caller, row["owner_agent"], ids[0]) if i in ids)
        self._check_permissions(port, parent, ids, owner)
        rid, prior = str(row_id), ""
        try:
            if row["summary_message_id"] and (read := getattr(port, "summary_text", None)) is not None:
                prior = (await read(tid, row["summary_message_id"]))[:PRIOR_CAP]
        except Exception as e:
            self._log("brainstorm.prior_failed", "WARNING", id=rid, exc_type=type(e).__name__)
        async with self._lock:  # same check as start: one open huddle per department channel
            if exclusive and (o := await self.repo.open_in_channel(parent)) is not None:
                raise ThreadError("huddle_open", thread_id=o["thread_id"])
            # a cancel (tool timeout) does not undo a write already on the DB thread: wait for it, then close the row again (G2BC-01)
            write = asyncio.ensure_future(self.repo.reopen_brainstorm(row_id, topic=topic, owner=owner, participants=ids))
            try:
                opened = await asyncio.shield(write)
            except asyncio.CancelledError:
                if await write is not None:
                    await self.repo.abort(row_id, "error")
                raise
            if opened is None:
                raise ThreadError("huddle_open", thread_id=tid)
        try:
            await port.sink_for(tid, self.ctx.personas.get(owner)).send_embed(self.embed(
                "Brainstorm continued", topic, [("Participants", ", ".join(ids))], 0x5865F2))
        except BaseException as e:  # as in start
            await self.repo.abort(row_id, "error")
            self._log("brainstorm.aborted", "ERROR", id=rid, exc_type=type(e).__name__, step="send_embed", persona=owner)
            if not isinstance(e, Exception):
                raise
            raise ThreadError("discord_error") from None
        self._log("brainstorm.continued", id=rid, owner=owner, kind=kind, by=by_id, prior=len(prior))
        self.spawn(rid, self._loop(row_id, tid, prior))
        return {"brainstorm": rid, "thread_id": tid, "participants": ids, "prior": bool(prior)}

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
        await self._project_hook(r["id"], False)

    async def _project_hook(self, row_id, normal: bool) -> None:
        """Tell the project report that a meeting closed. Never raises into the closing path (spec 4.1)."""
        rid = str(row_id)
        px = getattr(self.ctx, "projects", None)
        try:
            if px is None:
                return
            row = await self.repo.get(row_id)
            if row and row["kind"] == "brainstorm" and row["thread_id"]:
                await px.report.meeting_closed(dict(row), normal)
        except Exception as e:
            self._log("brainstorm.project_hook_failed", "ERROR", id=rid, exc_type=type(e).__name__)
        finally:
            self._by_human.discard(rid)

    def _tools_for(self, persona, owner: bool) -> tuple[str, ...]:
        t = tuple(k for k in KNOWLEDGE_TOOLS if any(_allows(e, k) for e in persona.tools)) + ("brainstorm_pass",)
        return t + ("brainstorm_end",) if owner else t

    def mark_pass(self, row_id) -> None:
        self._passed.add(str(row_id))

    async def _board(self, row, board: str, msgs: list[tuple[str, str]]) -> str:
        """One cheap-model call per full round: previous board + the round's messages in, new board out. Failure keeps the old one."""
        rid, owner = str(row["id"]), self.ctx.personas.get(row["owner_agent"])
        try:
            prov, model = parse_model(owner.cheap_model)
            adapter = self.ctx.providers.get(prov)
            if adapter is None:
                raise LookupError("provider")
            prompt = (f"Topic:\n{wrap_untrusted(row['topic'], 'topic')}\n\nPrevious board:\n{wrap_untrusted(board or '(empty)', 'board')}\n\nLatest round:\n"
                      + "\n".join(wrap_untrusted(t[:MSG_CAP], "chat", author_name=n) for n, t in msgs))
            out, usage = await asyncio.wait_for(adapter.complete(
                model=model, system=self._prompt("brainstorm-board.md"), prompt=prompt,
                max_output_tokens=BOARD_TOKENS, timeout_s=BOARD_TIMEOUT_S), BOARD_TIMEOUT_S + 1)
        except Exception as e:
            self._log("brainstorm.board_failed", "WARNING", id=rid, exc_type=type(e).__name__)
            return board
        try:
            await self.ctx.budget.record(owner.id, prov, model, usage, "summary", ref=f"board:{rid}")
        except Exception as e:
            self._log("brainstorm.board_cost_failed", "WARNING", id=rid, exc_type=type(e).__name__)
        new = (out or "").strip()[:BOARD_CAP]
        self._log("brainstorm.board_updated", id=rid, msgs=len(msgs), chars=len(new))
        return new or board

    def _prompt(self, name: str) -> str:
        root = Path(self.ctx.config.prompts_dir)
        root = root if root.is_absolute() else PROJECT_ROOT / root
        return (root / "_system" / name).read_text(encoding="utf-8")

    @staticmethod
    def _turn_text(row, persona, rnd: int, owner: bool, board: str, own: list[str], prior: str = "") -> str:
        t = f"Topic: {row['topic']}\nYou are {persona.name}. Round {rnd}."
        if prior:
            t += ("\n\nSummary of the earlier session in this thread. Build on it. If you use a different figure or decision, "
                  f"say so and why:\n{wrap_untrusted(prior, 'earlier_summary')}")
        if board:
            t += f"\n\nBoard so far (notes of the discussion):\n{wrap_untrusted(board, 'board')}"
        mine = ""
        for m in reversed(own):  # newest kept, oldest dropped by the cap
            if len(mine) + len(m) > OWN_CAP:
                break
            mine = m + ("\n---\n" + mine if mine else "")
        if mine:
            t += f"\n\nWhat you already said (newest last):\n{wrap_untrusted(mine, 'own_messages')}"
        t += ("\n\nContribute your next message only if you have something new to add. If not, call brainstorm_pass "
              "and write nothing. Write at most 1200 characters and finish your last sentence.")
        if owner and rnd % NUDGE_EVERY == 0:
            t += (f"\n\nThis is round {rnd}. Check the board: if the topic is covered, call brainstorm_end to close with the summary.")
        return t

    async def _loop(self, row_id, thread_id, prior: str = "") -> None:
        c, port, errors = self.ctx.config, self._port(), 0
        lg, i, me = getattr(self.ctx, "loopguard", None), 0, asyncio.current_task()
        speaker = None
        board, own, rmsgs, rpass = "", {}, [], 0  # TASK-071: board, each speaker's messages, this round's messages and passes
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
                if self._jobs.get(str(row_id), me) is not me:  # ended and continued during the wait: the newer loop runs it (G2BC-02)
                    return
                row = await self.repo.get(row_id)  # always re-read after a wait (G068-03)
                if timed_out and row["status"] == "open":
                    self._log("huddle.pause_closed", id=str(row_id), scope=getattr(lg, "global_rule", None) is None)
                    if getattr(lg, "global_rule", None) is not None:
                        await self.repo.abort(row_id, "cancelled")
                        await self._project_hook(row_id, False)
                        return
                    await self.repo.begin_summary(row_id, "cancelled")
                    row = await self.repo.get(row_id)
                if row["status"] != "open":
                    break
                n = len(row["participants"])
                speaker = row["participants"][i % n]
                persona = self.ctx.personas.get(speaker)
                self._passed.discard(str(row_id))
                try:  # a failed history read is one failed turn, not the end of the meeting
                    docs = await self.ctx.docs.readers(persona) if getattr(self.ctx, "docs", None) else ()  # TASK-101
                    req = AgentRequest(
                        agent_id=speaker, trigger="brainstorm_turn", guild_id=row["guild_id"], channel_id=thread_id,
                        thread_id=thread_id, human_user_id=None, origin=self.ctx.surface,
                        text=self._turn_text(row, persona, i // n + 1, speaker == row["owner_agent"], board, own.get(speaker, []), prior),
                        context=await port.history(thread_id, HISTORY),
                        sink=_PassSink(port.sink_for(thread_id, persona), lambda: str(row_id) in self._passed),
                        thread_record_id=str(row_id), max_output_tokens=c.brainstorm_turn_max_output_tokens,
                        start_tainted=True, tools_override=self._tools_for(persona, speaker == row["owner_agent"]) + docs,
                        system_extra=work_hint(docs, "brainstorm_turn"))
                    res = await self.ctx.engine.run(req)
                    used, ok, text = res.usage.input_tokens + res.usage.output_tokens, res.ok, res.text
                    if res.error == "loop_paused":  # not an error, no turn taken: back to wait() (G067-02)
                        continue
                except Exception as e:
                    self._log("brainstorm.turn_failed", "WARNING", id=str(row_id), persona=speaker, exc_type=type(e).__name__)
                    used, ok, text = 0, False, ""
                i += 1
                if str(row_id) in self._passed:
                    self._passed.discard(str(row_id))
                    rpass += 1
                elif ok and text.strip():  # masked like the posted copy (G2T071-01)
                    text = mask_secrets(text.strip())
                    own.setdefault(speaker, []).append(text[:MSG_CAP])
                    rmsgs.append((persona.name, text))
                errors = 0 if ok else errors + 1
                row = await self.repo.add_turn(row_id, used) or await self.repo.get(row_id)
                if row["status"] == "summarising":  # owner called brainstorm_end
                    break
                if errors >= 2:
                    await self.repo.abort(row_id, "error")
                    self._log("brainstorm.aborted", "ERROR", id=str(row_id), reason="error")
                    await self._project_hook(row_id, False)
                    return
                if i % n == 0:  # a full round: passes count as turns
                    if rpass == n:  # nobody has anything new: close with the owner's summary at once
                        if await self.repo.begin_summary(row_id, "turn_limit") is not None:
                            self._log("huddle.all_pass_closed", id=str(row_id))
                        break
                    if rmsgs and getattr(lg, "global_rule", None) is None:  # no paid board call during a global pause (G2T071-03)
                        board = await self._board(row, board, rmsgs)
                    rmsgs, rpass = [], 0
            row = await self.repo.get(row_id)
            if row["status"] == "summarising":
                if lg is not None and getattr(lg, "global_rule", None) is not None:  # no paid summary during a global pause (G068-03)
                    await self.repo.abort(row_id, "cancelled")
                    await self._project_hook(row_id, False)
                    return
                await self.summarise(row, board, prior)
                row = await self.repo.get(row_id)
                await self._project_hook(row_id, row["close_reason"] in ("owner_ended", "turn_limit", "token_budget")
                                         or str(row_id) in self._by_human)
        except asyncio.CancelledError:
            try:
                await self.repo.abort(row_id, "cancelled")
            except RuntimeError:  # process shutdown: the DB executor is gone; the startup sweep closes the row as 'restart'
                pass
            raise
        except Exception as e:
            await self.repo.abort(row_id, "error")
            self._log("brainstorm.aborted", "ERROR", id=str(row_id), exc_type=type(e).__name__,
                      step="turn_post", persona=speaker)  # speaker: the last persona whose turn began (None before the first)
            await self._project_hook(row_id, False)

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

    async def summarise(self, row, board: str = "", prior: str = "") -> None:
        """Owner summary; allowed over budget; status is already 'summarising'. Two tries; without a summary the board is posted instead."""
        port, tid, owner = self._port(), row["thread_id"], self.ctx.personas.get(row["owner_agent"])
        prompt = self._prompt("brainstorm-summary.md")
        mid = res = None
        text = f"Topic: {row['topic']}"
        if prior:
            text += f"\n\nSummary of the earlier session:\n{wrap_untrusted(prior, 'earlier_summary')}"
        if board:
            text += f"\n\nBoard:\n{wrap_untrusted(board, 'board')}"
        for last in (False, True):
            sink = port.sink_for(tid, owner)
            try:
                context = await port.history(tid, SUMMARY_HISTORY)
            except Exception as e:
                self._log("brainstorm.history_failed", "WARNING", id=str(row["id"]), exc_type=type(e).__name__)
                context = []  # the board holds the points
            try:
                res = await self.ctx.engine.run(AgentRequest(
                    agent_id=owner.id, trigger="brainstorm_summary", guild_id=row["guild_id"], channel_id=tid,
                    thread_id=tid, human_user_id=None, origin=self.ctx.surface, text=text,
                    context=context, sink=sink, thread_record_id=str(row["id"]),
                    max_output_tokens=SUMMARY_TOKENS, tools_override=(), system_extra=prompt, timeout_s=SUMMARY_TIMEOUT_S))
                why = None if res.ok and res.text.strip() else res.error or "empty"
            except Exception as e:
                res, why = None, type(e).__name__
            if why is None:
                break
            res = None
            self._log("brainstorm.summary_failed", "ERROR" if last else "WARNING", id=str(row["id"]), error=why)
            if not last:
                await asyncio.sleep(SUMMARY_WAIT_S)
        try:
            mid = res.message_ids[0] if res and res.message_ids else None
            if mid and row["task_id"] and row["kind"] != "task":
                t = await self.repo.task_by_id(row["task_id"])
                if t and t["thread_id"]:
                    s = port.sink_for(t["thread_id"], owner)
                    await s.start()
                    await s.write(res.text)
                    await s.finish()
        except Exception as e:
            self._log("brainstorm.task_copy_failed", "WARNING", id=str(row["id"]), exc_type=type(e).__name__)
        try:
            if res is None:
                await sink.send_embed(self.embed("No summary / ไม่มีสรุปการประชุม", "The summary could not be written. The last notes of the meeting: / "
                                                 "เขียนสรุปไม่สำเร็จ บันทึกล่าสุดของการประชุม:\n\n" + (mask_secrets(board) or "-"), []))
        except Exception as e:
            self._log("brainstorm.board_post_failed", "WARNING", id=str(row["id"]), exc_type=type(e).__name__)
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
        self._by_human.add(str(row["id"]))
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
            if t is not asyncio.current_task():
                await asyncio.wait([t])  # the loop's CancelledError handler writes the abort; the hook needs the closed row
        else:
            await self.repo.abort(row_id, "cancelled")
        await self._project_hook(row_id, False)
