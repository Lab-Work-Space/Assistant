"""brainstorm_start / brainstorm_end tools (spec 3.4, 3.6; TASK-068 department huddles)."""
import uuid

from core.approvals.depts import DEPT_CODES, DEPT_SLUGS
from core.interfaces import ToolContext, ToolResult, ToolSpec
from core.tasks.brainstorm import ThreadError

_ID = "^[a-z][a-z0-9_-]{1,31}$"
START = {"type": "object", "additionalProperties": False, "required": ["topic"],
         "properties": {"topic": {"type": "string", "minLength": 1, "maxLength": 200},
                        "dept": {"type": "string", "pattern": "^[A-Za-z]{2,12}$"},
                        "participants": {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True,
                                         "items": {"type": "string", "pattern": _ID}}}}
END = {"type": "object", "additionalProperties": False, "properties": {"reason": {"type": "string", "maxLength": 200}}}
BLOCKED = ("brainstorm_turn", "brainstorm_summary")


def make_tools(ctx_app, orch) -> list[ToolSpec]:
    async def start(ctx: ToolContext, a: dict) -> ToolResult:
        if ctx.trigger in BLOCKED:
            return ToolResult(ok=False, error="not_allowed_here")
        if ctx.tainted:  # G068-05: a tainted run never spawns a huddle (same pattern as task_create)
            return ToolResult(ok=False, error="tainted_run")
        c = ctx_app.config
        dept, extra = a.get("dept"), a.get("participants") or []
        old = await orch.repo.by_thread(ctx.thread_id) if dept is None and ctx.thread_id is not None else None
        if old is not None and old["kind"] != "brainstorm":  # a task thread: a new brainstorm in the tasks channel
            old = None
        if dept is None and old is None and len(extra) < 2:
            return ToolResult(ok=False, error="invalid_participants")
        kind, by = (("human", str(ctx.human_user_id)) if ctx.human_user_id and ctx.trigger == "human_message"
                    else ("agent", ctx.agent.id))
        channel = ctx.channel_id if ctx.guild_id is not None and ctx.thread_id is None else c.tasks_channel_id
        if old is not None:
            channel = old["parent_channel_id"]
        st = getattr(ctx_app, "settings", None)
        try:
            if dept is not None:  # the head of that department only, fresh check; its own mapped channel only
                low = dept.lower()
                code = next((DEPT_CODES[x] for x in DEPT_SLUGS if low in (x, DEPT_CODES[x].lower())), None)
                if code is None or await ctx_app.settings.head(code) != ctx.agent.id:
                    return ToolResult(ok=False, error="not_allowed_here")
                r = await orch.start_huddle(guild_id=ctx.guild_id or c.discord_guild_id, code=code, topic=a["topic"],
                                            extras=extra, kind=kind, by_id=by)
            else:  # participants-only form: any untainted persona in the calling channel, but a mapped department channel is the head's (G2T068-01)
                mapped_code = await st.dept_for_channel(channel) if st is not None else None
                if mapped_code is not None and await st.head(mapped_code) != ctx.agent.id:
                    return ToolResult(ok=False, error="not_allowed_here")
                if old is not None:
                    r = await orch.resume(old["id"], topic=a["topic"], participants=extra, caller=ctx.agent.id, kind=kind, by_id=by,
                                          exclusive=mapped_code is not None)
                    return ToolResult(ok=True, data=r, content=f"brainstorm continued in this thread with: {', '.join(r['participants'])}"
                                      + ("" if r["prior"] else "; no earlier summary was found, so only the latest messages are known"))
                r = await orch.start(guild_id=ctx.guild_id or c.discord_guild_id, channel_id=channel, topic=a["topic"],
                                     participants=extra, caller=ctx.agent.id, kind=kind, by_id=by,
                                     exclusive=mapped_code is not None)  # G068-04
        except ThreadError as e:
            prev = e.data.get("previous")
            return ToolResult(ok=False, error=e.code, data=e.data, content=f"previous participants: {', '.join(prev)}" if prev else "")
        return ToolResult(ok=True, content="brainstorm started", data=r)

    async def end(ctx: ToolContext, a: dict) -> ToolResult:
        if ctx.trigger != "brainstorm_turn" or not ctx.thread_record_id:
            return ToolResult(ok=False, error="not_in_brainstorm")
        row = await orch.repo.get(str(uuid.UUID(ctx.thread_record_id)))
        if row is None or row["kind"] != "brainstorm" or row["owner_agent"] != ctx.agent.id:
            return ToolResult(ok=False, error="not_owner")
        if not await orch.end(row["id"]):
            return ToolResult(ok=False, error="not_open")
        return ToolResult(ok=True, content="ending")

    async def pas(ctx: ToolContext, a: dict) -> ToolResult:
        if ctx.trigger != "brainstorm_turn" or not ctx.thread_record_id:
            return ToolResult(ok=False, error="not_in_brainstorm")
        row = await orch.repo.get(str(uuid.UUID(ctx.thread_record_id)))
        if row is None or row["kind"] != "brainstorm" or ctx.agent.id not in row["participants"]:
            return ToolResult(ok=False, error="not_participant")
        orch.mark_pass(row["id"])
        return ToolResult(ok=True, content="passed: nothing is posted this turn")

    return [ToolSpec("brainstorm_start", "Start a multi-agent brainstorm thread. As a department head, pass dept to start a huddle in your department channel "
                     "(participants then names extra cross-department agents). Call it before reading files, knowledge or the web in this run; "
                     "after a read it returns tainted_run. Put sources to read in the topic. "
                     "Inside a closed brainstorm thread it continues there from the last summary: leave dept out, and leave "
                     "participants out to keep the same ones, or give the full new list.",
                     START, start, 30.0),
            ToolSpec("brainstorm_end", "Owner only, inside an open brainstorm: end it and write the summary.",
                     END, end, 10.0),
            ToolSpec("brainstorm_pass", "Inside an open brainstorm: pass this turn when you have nothing new to add. Nothing you write is posted.",
                     {"type": "object", "additionalProperties": False, "properties": {}}, pas, 10.0)]


def init(ctx) -> None:
    for s in make_tools(ctx, ctx.task_service.orch):
        ctx.tools.register(s)
