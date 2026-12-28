"""Agent engine (spec 3.2 as amended by 10.1, 10.2.5, 10.4, 10.5, 10.11). Writes only to a ReplySink.
Logs ids, lengths and codes only; never message text, tool arguments or exception text."""
import asyncio
import dataclasses
import json
import math
import re
import time
import uuid

from core.agents import messages as strings
from core.budget.loop import AGENT_TRIGGERS
from core.agents.prompt_builder import PromptError, build_system
from core.agents.untrusted import _TOOL, wrap_tool_result, wrap_untrusted
from core.functions.logs.masking import mask_secrets
from core.interfaces import (CLI_HUMAN_IDS, AgentRequest, AgentResult, AppContext, ChatMessage, ProviderError,
                             ToolContext, Usage)
from core.provider.registry import parse_model
from core.staff.members import MEMBER_TURN, DenyAllBut
from core.tools_builtin.net import urls_in

_SOURCE = {"task_assigned": "task", "brainstorm_turn": "brainstorm", "brainstorm_summary": "brainstorm",
           "approval_decided": "approval", "voice_note": "voice", "approval_review": "approval", "self_grow": "self_grow",
           "project_report": "project", "project_task": "project", "log_fix": "log_fix",
           "staff": "staff"}
_CUT = {"run_timeout", "provider_timeout", "provider_unavailable", "rate_limited", "auth", "model_not_found",
        "safety", "bad_request"}
# G061-06 (D9): every tool result taints the run EXCEPT these. Default is tainted, so a new tool taints until listed here.
# `cmd` output taints too (G2T061-04); cmd itself refuses in a tainted run (`tainted_run`).
UNTAINTED = frozenset({"respond", "task_update", "calc", "task_edit", "task_cancel", "tool_use", "file_send", "gap_report", "gap_list", "gap_group"})  # G1T080-04: file_send result is server text from validated args. G1T078 (G-Q1): tool_use returns fixed server text; a loaded tool taints by its own result. G2T061-04: memory reads and cmd output can carry steering text, so they taint
UNTAINTED_PREFIX = ("approval_", "brainstorm_")
# G1T083-02: results of these file_library actions hold only ids, numbers, fixed text, the fixed-list ext and this call's own args
LIB_UNTAINTED = frozenset({"save", "send", "delete", "recent", "template_fill"})


def untainted(name: str, args: dict | None = None) -> bool:
    if name == "reminder":  # G066-01a: create and cancel results are code-built; list returns stored user text, so it taints
        return isinstance(args, dict) and args.get("action") in ("create", "cancel", "edit")
    if name == "code_task":  # TASK-089 3.4.9: the grow call (target + gap_group only) has no free text; any other shape taints
        return isinstance(args, dict) and set(args) == {"target", "gap_group"}
    if name == "file_library":  # TASK-083: search/list/info/categories/templates/template_fields show stored free text, so they taint
        return isinstance(args, dict) and args.get("action") in LIB_UNTAINTED
    return name in UNTAINTED or name.startswith(UNTAINTED_PREFIX)


PROJECT_TRIGGERS = frozenset({"project_report", "project_task", "log_fix", "staff"})  # TASK-094, TASK-099, TASK-098
FIRST_EVENT_X = 5  # the first event may take this many idle timeouts: headers and silent thinking come before it
REFUSED = frozenset({"rate_limited", "auth", "bad_request", "model_not_found"})  # with no event before it: nothing was read, nothing is billed
MARK_SLACK_S = 60  # the gate stores the answer a little after the run ends
RETRY_S = 2.0  # wait before the one retry of a model round that failed on a transient provider error
LAST_TOOL = ("Your tool turns are used up. Call {} now, with everything you found so far and its sources. "
             "No other tool works any more.")
CONTINUE = ("Your last message was cut off by a connection error. Continue exactly from where it stopped. "
            "Do not repeat any of it and do not mention the interruption.")
_ERR = {"timeout": "provider_timeout", "unavailable": "provider_unavailable"}
# owner 2026-12-01: voice replies were 8-14 s; spoken turns use the persona's cheap model and short answers
VOICE_MAX_TOKENS = 150
VOICE_NOTE = ("## Voice\nYou are speaking aloud in a voice channel. Answer in one or two short spoken sentences, "
              "in the language you were addressed in. No lists, headings, markdown, links or emoji. If the full answer is "
              "long, give the key point and offer to send details in chat.")


class _CountingSink:
    """Delegates to the real sink and counts streamed characters (model text and respond-here chat).
    round: the text of the current model round. t0/wait_ms: when the run was asked for and its wait for a free slot."""

    def __init__(self, sink):
        self._s, self.chars, self.round, self.stop = sink, 0, "", None
        self.t0, self.wait_ms = time.monotonic(), 0

    def ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    async def write(self, delta: str) -> None:
        self.chars += len(delta)
        self.round += delta
        await self._s.write(delta)

    def __getattr__(self, n):
        return getattr(self._s, n)


def check_actor(req: AgentRequest) -> None:
    a = req.human_actor
    ok = (req.human_user_id is None) == (a is None)
    if ok and a is not None:
        ok = a.kind == req.origin and (str(req.human_user_id) == a.user_id if a.kind == "discord"
                                       else req.human_user_id == CLI_HUMAN_IDS.get(a.user_id))
    if not ok:
        raise ValueError("actor_mismatch")


class Engine:
    """Implements interfaces.AgentEngine."""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._sem = asyncio.Semaphore(ctx.config.agent_max_concurrency)
        self._warned_lg = False
        self._active, self._draining = 0, False
        self._idle = asyncio.Event()
        # G2T100-02: room -> (private until, words-only until). In memory, as the gate's context: a restart drops both.
        self._marks: dict[int, tuple[float, float]] = {}
        self.clock = time.monotonic

    def _recall(self, tctx: ToolContext, since: float) -> None:
        """An answer of this room that used a private document may be in this run's context, or may be about to be.
        `since`: when that context was taken; a mark that has ended since then still counts."""
        if tctx.trigger == "approval_review":  # its text is the approval, not the room (G2T100-09)
            return
        private, words = self._marks.get(tctx.thread_id or tctx.channel_id, (0, 0))
        tctx.private_read |= since < private
        tctx.words_only_read |= since < words

    def _mark(self, tctx: ToolContext) -> None:
        """Counted from now, also for an inherited mark: the answer of this run enters the context again."""
        if tctx.private_read or tctx.words_only_read:
            room = tctx.thread_id or tctx.channel_id
            until = self.clock() + getattr(self.ctx.config, "context_buffer_ttl_s", math.inf) + MARK_SLACK_S
            private, words = self._marks.get(room, (0, 0))
            self._marks[room] = (until if tctx.private_read else private, until if tctx.words_only_read else words)

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("agents", event, level, **f)

    async def run(self, req: AgentRequest) -> AgentResult:
        check_actor(req)
        run_id = req.run_id or uuid.uuid4().hex
        persona = self.ctx.personas.get(req.agent_id)
        sink = req.sink or (self.ctx.sinks.null() if self.ctx.sinks else None)
        if persona is None or sink is None:
            return AgentResult(False, "", [], Usage(), [], run_id, "unknown_agent" if persona is None else "no_sink")
        if getattr(persona, "member", False):
            persona = await self._cut(persona)
        if self._draining and req.trigger == "human_message":
            await sink.fail(strings.RESTARTING)
            self._log("agent.refused", agent=persona.id, reason="restarting")
            return AgentResult(False, "", [], Usage(), [], run_id, "restarting")
        if self._draining and req.trigger in PROJECT_TRIGGERS:  # nothing is written: the host settles it as not started
            self._log("agent.refused", agent=persona.id, reason="restarting")
            return AgentResult(False, "", [], Usage(), [], run_id, "restarting")
        if self._draining and req.trigger in ("brainstorm_turn", "brainstorm_summary"):  # nothing new starts: the startup sweep closes the meeting as 'restart'
            await asyncio.Event().wait()  # until the process exits; an error here would abort the meeting as 'error'
        sink = _CountingSink(sink)
        self._active += 1
        try:
            async with self._sem:
                sink.wait_ms = sink.ms()
                try:
                    return await self._run(req, persona, sink, run_id)
                except BaseException as e:
                    if isinstance(e, Exception):
                        self._log("agent.run_failed", "ERROR", agent=persona.id, run=run_id, error=type(e).__name__, ms=sink.ms())
                        try:
                            await sink.fail(strings.INTERNAL_ERROR)
                        except Exception:
                            pass  # the first error is the one to report
                    if abort := getattr(sink._s, "abort", None):
                        abort()
                    raise
        finally:
            self._active -= 1
            if not self._active:
                self._idle.set()

    async def _cut(self, persona):
        """TASK-098 6.5: a member is narrowed to its head at each run. Without a working ctx.hr it only answers (G1T098-07)."""
        try:
            return await self.ctx.hr.cut(persona)
        except Exception as e:
            self._log("agent.member_cut_failed", "ERROR", agent=persona.id, error=type(e).__name__)
            return dataclasses.replace(persona, deny=DenyAllBut(tuple(persona.deny), ("respond", *MEMBER_TURN)))

    async def drain(self, timeout_s: float) -> None:
        """Process shutdown: refuse new questions and let the runs in progress finish, for at most timeout_s."""
        self._draining = True
        if not self._active:
            return
        self._idle.clear()
        self._log("agent.draining", active=self._active)
        try:
            await asyncio.wait_for(self._idle.wait(), timeout_s)
        except TimeoutError:
            self._log("agent.drain_timeout", "WARNING", active=self._active)

    async def _over_ceiling(self, req) -> bool:
        """Daily spend ceiling reached and the human is not a Founder. Fails open: a broken check must not stop the bot."""
        fn = getattr(self.ctx.budget, "over_ceiling", None)
        try:
            if fn is None or not await fn():
                return False
            from core.approvals.service import is_owner  # lazy: keeps the approvals chain out of module import
            return not await is_owner(self.ctx.config, self.ctx.approver_policy, req.human_actor)
        except Exception as e:
            self._log("spend.ceiling_check_failed", "ERROR", error=type(e).__name__)
            return False

    async def _run(self, req, persona, sink, run_id) -> AgentResult:
        c = self.ctx.config
        res = AgentResult(True, "", [], Usage(), [], run_id)
        model = req.model or (persona.cheap_model if req.voice and persona.cheap_model else persona.model)  # voice: speed over depth
        lg = self.ctx.loopguard
        agent_turn = req.trigger in AGENT_TRIGGERS or req.voice
        if lg is None and agent_turn and not self._warned_lg:
            self._warned_lg = True
            self._log("loop.unavailable", "WARNING")
        if lg is not None and agent_turn and lg.blocked(req.thread_id or req.channel_id):
            res.ok, res.error = False, "loop_paused"
            self._log("loop.blocked", agent=persona.id, scope=req.thread_id or req.channel_id, trigger=req.trigger)
            return res
        if req.trigger in PROJECT_TRIGGERS and lg is not None and lg.global_rule is not None:  # the thread rule is not checked
            res.ok, res.error = False, "loop_paused"
            self._log("loop.blocked", agent=persona.id, scope=req.thread_id or req.channel_id, trigger=req.trigger)
            return res
        if req.trigger == "human_message" and await self._over_ceiling(req):  # RT-B-06
            res.ok, res.error = False, "spend_ceiling"
            await sink.fail(strings.SPEND_CEILING)
            self._log("agent.refused", agent=persona.id, reason="spend_ceiling")
            return res
        await sink.start()
        overlay = ""
        if self.ctx.growth is not None and req.trigger != "approval_review" and not req.model:  # a reviewer is not shaped by lessons
            try:
                overlay = await self.ctx.growth.overlays.prompt_block(persona) or ""
            except Exception as e:
                overlay = ""
                self._log("growth.overlay_failed", "ERROR", agent=persona.id, run=run_id, error=type(e).__name__)
        tctx = ToolContext(agent=persona, run_id=run_id, guild_id=req.guild_id, channel_id=req.channel_id,
                           thread_id=req.thread_id, trigger=req.trigger, human_user_id=req.human_user_id,
                           sink=sink, origin=req.origin, human_actor=req.human_actor,
                           thread_record_id=req.thread_record_id, approval_id=req.approval_id,
                           attachments=req.attachments, previews=req.preview_refs, tainted=req.start_tainted or bool(req.link_previews))
        since = req.context_at if req.context_at is not None else self.clock()
        self._recall(tctx, since)
        # G2T100-14: the card may hold a private answer whose mark has ended or was lost in a restart
        if req.reply_to_card and getattr(self.ctx, "docs", None) and await self.ctx.docs.private_live(tctx):
            tctx.private_read = tctx.words_only_read = True
        # G061-04 / G2T061-01: human-authored text only. Other triggers carry persona or MCP text (approval title, task, replay output)
        tctx.urls = (urls_in(req.text, *req.human_context) if req.trigger == "human_message"
                     else urls_in(*req.human_context) if req.trigger == "project_task" else set())  # TASK-094 6.3
        tctx.urls.update(req.open_urls)  # TASK-098 G1T098-01: filled by host code only
        tctx.mention_ids = (frozenset(int(x) for x in re.findall(r"<@!?([0-9]{17,20})>", req.text))
                            if req.trigger == "human_message" else frozenset())  # TASK-066: the human's own text only
        tctx.human_text = req.text if req.trigger == "human_message" else ""  # G1T076-01b: the human's own words only
        src = _SOURCE.get(req.trigger, "chat")
        body = [wrap_untrusted(t, "chat", author_name=n) for n, t in req.context]
        text = req.text
        if req.attachments:  # one wrapper: filenames are attacker-controlled
            text += "\n\n[attachments]\n" + "\n".join(
                f"{a.id}: {a.filename} ({a.content_type or 'unknown type'}, {a.size} bytes)" for a in req.attachments)
        if req.link_previews:  # site-written text; same wrapper, and the run starts tainted
            text += "\n\n[link previews made by Discord]\n" + "\n".join(req.link_previews)
        body.append(wrap_untrusted(text, src, str(req.human_user_id or ""), req.author_name))
        msgs = [ChatMessage("user", "\n".join(body))]
        deny = getattr(persona, "deny", ())  # TASK-087: owner-set block list (G1T087-01)
        allowed = self.ctx.tools.for_agent(persona, req.tools_override) if self.ctx.tools else []
        rctx, catalog = [], []  # rctx: message-matched MCP tools, offered after the stable prefix (TASK-078)
        if req.tools_override is None:  # R-CTX (G040-05): tctx.offered aliases `allowed`, also when no module is present
            tctx.offered = allowed
            if self.ctx.mcp:  # one call, partitioned: mcp_use is stable, message-matched tools are not
                got = await self.ctx.mcp.initial(persona, req.text)
                allowed += [t for t in got if t.name == "mcp_use"]
                rctx = [t for t in got if t.name != "mcp_use"]
            if self.ctx.artifacts:  # TASK-050: artifact_request / skill_use
                allowed += await self.ctx.artifacts.initial(persona, req.text)
            if self.ctx.code:  # TASK-060: code_task
                allowed += await self.ctx.code.initial(persona, req.text)
            if self.ctx.tools_builtin:  # TASK-061: analysis_* / cmd; TASK-078: catalog tools wait behind tool_use
                tb = self.ctx.tools_builtin
                got, cat = [t for t in await tb.initial(persona, req.text) if t.name not in deny], getattr(tb, "catalog", frozenset())
                allowed += [t for t in got if t.name not in cat]
                catalog = [t for t in got if t.name in cat]
                if catalog and getattr(tb, "use_spec", None) is not None:
                    if tb.use_spec.name in deny:  # tool_use is blocked: the catalog stays unloadable and is not described
                        catalog = []
                    else:
                        allowed.append(tb.use_spec)
                else:
                    allowed += catalog  # no loader: keep today's behaviour, nothing is hidden
                    catalog = []
            if getattr(self.ctx, "reminders", None):  # TASK-066: reminder
                allowed += await self.ctx.reminders.initial(persona, req.text)
            if getattr(self.ctx, "selftools", None):  # TASK-088: self_* tools; their results taint (not in UNTAINTED)
                allowed += await self.ctx.selftools.initial(persona, req.text)
            if getattr(self.ctx, "gaps", None):  # TASK-089: gap_report (override_only; every persona; deny filter below)
                allowed += await self.ctx.gaps.initial(persona, req.text)
            if req.trigger == "human_message" and getattr(self.ctx, "hr", None) is not None:  # TASK-098: staff_request
                from core.staff.request import offer  # lazy: the staff modules import the project ones
                allowed += await offer(self.ctx, persona)
            if getattr(self.ctx, "docs", None):  # TASK-100: docs_* tools, only while docs.enabled is on
                allowed += self.ctx.tools.for_agent(persona, tuple(await self.ctx.docs.initial(persona, req.text)))
        if deny:  # G1T087-01b: in place (tctx.offered aliases `allowed`); covers module initial() and message-matched tools
            allowed[:] = [t for t in allowed if t.name not in deny]
            rctx = [t for t in rctx if t.name not in deny]
        stable_tools = len(allowed)
        allowed += rctx
        try:
            system, stable_chars = build_system(persona, self.ctx.personas.all(), c, req, overlay=overlay, catalog=catalog,
                                                voice_note=VOICE_NOTE if req.voice else "")
        except PromptError as e:
            self._log("agent.run_failed", "ERROR", agent=persona.id, run=run_id, error=e.code)
            await sink.fail(strings.INTERNAL_ERROR)
            res.ok, res.error = False, e.code
            return res
        model_chars = 0
        try:
            async with asyncio.timeout(req.timeout_s or c.agent_run_timeout_s):
                for rnd in range(c.agent_max_tool_rounds):
                    calls, text = await self._round(req, persona, model, system, msgs, allowed, sink,
                                                    res, run_id, rnd, stable_chars, stable_tools)
                    model_chars += len(text)
                    res.text += text
                    if not calls:
                        break
                    msgs.append(ChatMessage("assistant", text, calls))
                    for call in calls:
                        self._recall(tctx, since)  # another persona of the room may have read since this run began
                        r = await self.ctx.tools.invoke(tctx, call, allowed)
                        self._mark(tctx)
                        res.tool_calls.append(call.name)
                        if not untainted(call.name, call.arguments):
                            tctx.tainted = tctx.tool_tainted = True
                        raw = r.content if r.ok else "\n".join(x for x in (r.error, r.content) if x)
                        name = call.name if _TOOL.fullmatch(call.name) else "invalid"
                        msgs.append(ChatMessage("tool", wrap_tool_result(name, r.ok, mask_secrets(raw or "")),
                                                tool_call_id=call.id, name=name))
                else:
                    res.ok, res.error = False, "max_tool_rounds"
                    # one last round without tools: the user still gets an answer; a run with last_tool hands in its work
                    last = [t for t in allowed if t.name == req.last_tool]
                    if last:
                        msgs.append(ChatMessage("user", LAST_TOOL.format(req.last_tool)))
                    calls, text = await self._round(req, persona, model, system, msgs, last, sink, res, run_id,
                                                    c.agent_max_tool_rounds, stable_chars, 0)
                    for call in calls if last else ():
                        self._recall(tctx, since)
                        await self.ctx.tools.invoke(tctx, call, last)
                        res.tool_calls.append(call.name)
                    model_chars += len(text)
                    res.text += text
                    if not text.strip():  # model returned nothing: never leave the user without a reply
                        await sink.write(strings.MAX_ROUNDS)
        except TimeoutError:
            res.ok, res.error = False, "run_timeout"
        except ProviderError as e:
            res.ok, res.error = False, _ERR.get(e.code, e.code)
        res.tainted = tctx.tainted
        if res.error in _CUT:
            if sink.chars:
                await sink.write(strings.CUT_OFF)
            else:
                await sink.fail(strings.PROVIDER_FAILED)
                self._log("agent.run_failed", "ERROR", agent=persona.id, run=run_id, error=res.error,
                          ms=sink.ms(), wait_ms=sink.wait_ms)
                return res
        elif sink.stop == "max_tokens" and sink.chars and not req.voice:
            await sink.write(strings.TOO_LONG)  # a cut answer must not look complete
        res.message_ids = await sink.finish()  # empty text: the sink deletes the placeholder (TASK-008 contract)
        self._mark(tctx)
        if model_chars:
            self._log("tool.respond", agent=persona.id, run=run_id, type="chat", implicit=True,
                      msgs=len(res.message_ids))
        self._log("agent.run_done", agent=persona.id, run=run_id, ok=res.ok, error=res.error, ms=sink.ms(), wait_ms=sink.wait_ms,
                  input_tokens=res.usage.input_tokens, output_tokens=res.usage.output_tokens,
                  cache_read_tokens=res.usage.cache_read_tokens, cache_write_tokens=res.usage.cache_write_tokens)
        if lg is not None and agent_turn:
            try:
                await lg.after_turn(req, res.text)
            except Exception as e:  # the breaker must never fail a finished run
                self._log("loop.check_failed", "ERROR", agent=persona.id, run=run_id, error=type(e).__name__)
        return res

    async def _round(self, req, persona, model, system, msgs, allowed, sink, res, run_id, rnd, stable_chars, stable_tools):
        """One model round. A transient provider failure is tried once more; text already sent stays and the model continues it.
        No tool has run at this point (calls run after the round), so nothing is done twice."""
        sink.round = ""
        try:
            return await self._provider_round(req, persona, model, system, msgs, allowed, sink, res, run_id, rnd,
                                              stable_chars, stable_tools)
        except ProviderError as e:
            if not e.retryable:
                raise
            sent = sink.round
            self._log("agent.retry", "WARNING", agent=persona.id, run=run_id, error=_ERR.get(e.code, e.code), sent=len(sent))
        await asyncio.sleep(RETRY_S)
        if sent.strip():
            msgs = [*msgs, ChatMessage("assistant", sent), ChatMessage("user", CONTINUE)]
        calls, text = await self._provider_round(req, persona, model, system, msgs, allowed, sink, res, run_id, rnd,
                                                 stable_chars, stable_tools)
        return calls, sent + text

    async def _provider_round(self, req, persona, model, system, msgs, allowed, sink, res, run_id, rnd, stable_chars=0,
                              stable_tools=0):
        prov, mid = parse_model(model)
        adapter = self.ctx.providers.get(prov)
        if adapter is None:
            raise ProviderError("unavailable")
        c = self.ctx.config
        text, calls, got_usage, out_chars, seen, free = "", [], False, 0, False, False
        sink.stop = None
        idle = c.provider_idle_timeout_s  # a third of the run at most, so that the retry still fits; a speaker is not kept waiting
        first = idle if req.voice else max(idle, min(idle * FIRST_EVENT_X, (req.timeout_s or c.agent_run_timeout_s) / 3))
        stream = adapter.stream(model=mid, system=system, messages=msgs, tools=allowed,
                                max_output_tokens=req.max_output_tokens or (VOICE_MAX_TOKENS if req.voice else c.agent_max_output_tokens),
                                effort=persona.effort, timeout_s=c.provider_idle_timeout_s,
                                stable_chars=stable_chars, stable_tools=stable_tools)
        try:
            it = stream.__aiter__()
            while True:
                try:
                    ev = await asyncio.wait_for(it.__anext__(), idle if seen else first)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    raise ProviderError("timeout", retryable=True) from None
                except ProviderError as e:
                    free = not seen and e.code in REFUSED
                    raise
                seen = True
                if ev.kind == "text":
                    text += ev.text
                    out_chars += len(ev.text)
                    await sink.write(ev.text)
                elif ev.kind == "tool_call" and ev.tool_call:
                    calls.append(ev.tool_call)
                    out_chars += len(json.dumps(ev.tool_call.arguments))
                elif ev.kind == "usage" and ev.usage:
                    got_usage = True
                    res.usage.input_tokens += ev.usage.input_tokens
                    res.usage.output_tokens += ev.usage.output_tokens
                    res.usage.cache_read_tokens += ev.usage.cache_read_tokens
                    res.usage.cache_write_tokens += ev.usage.cache_write_tokens
                    await self.ctx.budget.record(persona.id, prov, mid, ev.usage, "chat", ref=f"{run_id}:{rnd}")
                elif ev.kind == "done":
                    sink.stop = ev.stop_reason
            # after a tool round an empty end is normal: the work was the tool call
            if not calls and not text.strip() and sink.stop is not None and (rnd == 0 or sink.stop != "end"):
                raise ProviderError("safety") if sink.stop == "safety" else ProviderError("unavailable", retryable=True)
        finally:
            if not got_usage and not free:  # 10.2.5: aborted stream is billed by estimate, stricter than char/4 (Thai)
                in_chars = len(system) + sum(len(m.content) for m in msgs)
                est = Usage(math.ceil(in_chars / 2), out_chars)
                res.usage.input_tokens += est.input_tokens
                res.usage.output_tokens += est.output_tokens
                await self.ctx.budget.record(persona.id, prov, mid, est, "chat", ref=f"{run_id}:est")
            aclose = getattr(stream, "aclose", None)
            if aclose:
                await aclose()
        return calls, text
