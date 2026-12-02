"""task_create / task_update tools (spec 3.4, 3.6). Not callable from brainstorm runs (loop guard)."""
from core.interfaces import ToolContext, ToolResult, ToolSpec
from core.functions.logs.masking import mask_secrets
from core.tasks.access import CODE_MAX, TASK_CODE_RE, may_manage_task
from core.tasks.brainstorm import ThreadError

_ID = "^[a-z][a-z0-9_-]{1,31}$"
CREATE = {"type": "object", "additionalProperties": False, "required": ["assignee_agent_id", "title"],
          "properties": {"assignee_agent_id": {"type": "string", "pattern": _ID},
                         "title": {"type": "string", "minLength": 1, "maxLength": 200},
                         "description": {"type": "string", "maxLength": 4000},
                         "priority": {"enum": ["low", "normal", "high", "urgent"]},
                         "due": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"},
                         "value_thb": {"type": "integer", "minimum": 0, "maximum": 1000000000}}}
UPDATE = {"type": "object", "additionalProperties": False, "required": ["status"],
          "properties": {"status": {"enum": ["in_progress", "done", "failed"]},
                         "report": {"type": "string", "maxLength": 4000}}}
_CODE = {"type": "string", "maxLength": CODE_MAX, "pattern": TASK_CODE_RE.pattern}
EDIT = {"type": "object", "additionalProperties": False, "required": ["code", "field", "value"],
        "properties": {"code": _CODE, "field": {"enum": ["title", "description", "priority", "due", "value_thb"]},
                       "value": {"type": "string", "minLength": 1, "maxLength": 4000}}}
CANCEL = {"type": "object", "additionalProperties": False, "required": ["code"],
          "properties": {"code": _CODE, "reason": {"type": "string", "maxLength": 200}}}
BLOCKED = ("brainstorm_turn", "brainstorm_summary")


def make_tools(svc) -> list[ToolSpec]:
    async def create(ctx: ToolContext, a: dict) -> ToolResult:
        if ctx.trigger in BLOCKED:
            return ToolResult(ok=False, error="not_allowed_here")
        if ctx.tainted:  # G061-06d: an assignee never starts from tainted text
            return ToolResult(ok=False, error="tainted_run")
        try:
            r = await svc.create(ctx, a)
        except ThreadError as e:
            return ToolResult(ok=False, error=e.code)
        return ToolResult(ok=True, content=f"{r['task']} created", data=r)

    async def update(ctx: ToolContext, a: dict) -> ToolResult:
        try:
            r = await svc.update(ctx, a)
        except ThreadError as e:
            return ToolResult(ok=False, error=e.code)
        return ToolResult(ok=True, content=f"{r['task']} {r['status']}", data=r)

    async def manage(ctx: ToolContext, a: dict, kind: str) -> ToolResult:
        """Shared gates for task_edit / task_cancel (spec 3.2 + G1T076-02/04); first failure returns, tokens only."""
        def no(tok):
            return ToolResult(ok=False, error=tok)
        if ctx.agent.id != svc.ctx.config.intake_persona:  # G1T076-02: Praw only, not just via tools "*"
            return no("not_allowed_here")
        if ctx.trigger != "human_message" or ctx.thread_record_id is not None:
            return no("not_allowed_here")
        if ctx.human_user_id is None or ctx.human_actor is None:
            return no("needs_human")
        if ctx.tainted:
            return no("tainted_run")
        t = await svc.repo.task_by_code(a["code"].strip().upper())
        actor = f"{ctx.human_actor.ref} via agent:{ctx.agent.id}"
        # policy read at call time: client.py swaps DenyAll after init (G1T076-03)
        ok, why = (False, "not_found") if t is None else await may_manage_task(
            t, str(ctx.human_user_id), ctx.human_actor, svc.ctx.approver_policy)
        if not ok:
            svc.ctx.log.write_log("tasks", "task.tool_denied", "INFO", kind=kind, by=actor, reason=why)
            return no("not_found_or_not_allowed")
        if kind == "edit":
            try:
                n = await svc.edit(t, a["field"], a["value"], actor)
            except ThreadError as e:
                return no(e.code)
            return no("task_closed") if n is None else ToolResult(
                ok=True, content=f"{n['code']} updated: {a['field']}", data={"task": n["code"], "field": a["field"]})
        n = await svc.cancel(t, actor, mask_secrets(a.get("reason") or "")[:200])
        return no("task_closed") if n is None else ToolResult(
            ok=True, content=f"{n['code']} cancelled", data={"task": n["code"], "status": "cancelled"})

    async def edit(ctx, a):
        return await manage(ctx, a, "edit")

    async def cancel(ctx, a):
        return await manage(ctx, a, "cancel")

    return [ToolSpec("task_create", "Delegate a task to another agent; opens a task thread and runs the assignee. Call it before reading files, "
                     "knowledge or the web in this run; after a read it returns tainted_run. Put sources to read in the description.",
                     CREATE, create, 30.0),
            ToolSpec("task_update", "As the task assignee inside its thread: set status in_progress|done|failed "
                     "with an optional report.", UPDATE, update, 30.0),
            ToolSpec("task_edit", "Change one field (title, description, priority, due, value_thb) of a bot task the human "
                     "created, or any task for an approver. Call it before reading anything in this run.",
                     EDIT, edit, 30.0, needs_human_trigger=True),
            ToolSpec("task_cancel", "Cancel a bot task the human created, or any task for an approver, with an optional "
                     "short reason. Call it before reading anything in this run.",
                     CANCEL, cancel, 30.0, needs_human_trigger=True)]


def init(ctx) -> None:
    for s in make_tools(ctx.task_service):
        ctx.tools.register(s)
