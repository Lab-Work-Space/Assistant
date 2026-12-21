"""Self-grow loop (TASK-089): constants and pure rules (spec 3.2, 3.3, 3.12), then GapService (gap_report, signals)."""
import re
from collections import OrderedDict

from core.approvals.depts import code_of
from core.approvals.service import is_owner
from core.code import selfpr as SP
from core.interfaces import ToolResult, ToolSpec

GROW_OPEN_MAX, GROW_DAY_MAX, GROW_SIGNAL_DAY_MAX, GROUP_ATTEMPTS_MAX = 2, 3, 1, 2
RETENTION_DAYS, GAP_PER_PERSON_DAY, GAP_ALL_DAY, CORROBORATE_MIN = 90, 10, 200, 0.6

WORD_RE = re.compile(r"[a-z0-9]+")


def words(need):
    """N1a: non-ASCII text never corroborates; every ASCII token counts (no stop words, 1-2 char tokens kept)."""
    if not need.isascii():
        return frozenset()
    return frozenset(WORD_RE.findall(need.casefold()))


def near(a, b):
    return bool(a and b) and len(a & b) / len(a | b) >= CORROBORATE_MIN


TOOL_FAIL_CLASSES = frozenset({"TypeError", "KeyError", "AttributeError", "IndexError", "ValueError", "AssertionError",
                               "ZeroDivisionError", "NameError", "UnboundLocalError"})  # allowlist (C-13)
TOOL_EXCLUDE = frozenset({"code_task", "gap_report", "gap_list", "gap_group"})

COUNTED_EVENTS = frozenset("""
growth.overlay_failed approval.review_failed approval.handler_failed approval.sweep_failed
artifact.audit_failed artifact.initial_failed artifact.budget_record_failed artifact.enable_failed
artifact.refresh_failed artifact.activate_failed budget.record_failed spend.tick_failed
button.handler_failed brainstorm.sweep_failed brainstorm.aborted brainstorm.summary_failed
command.failed task.followup_failed task.failed task.run_failed persona.set_failed
persona.reload_failed library.tick_failed library.index_failed reminder.initial_failed
reminder.tick_failed reminder.row_failed tools.load_failed tools.initial_failed tools.audit_failed""".split())

# Outage, config, external, integrity alert or the pipeline itself; used by the inventory test (C-14a), never at runtime.
EXCLUDED_SYSTEMS = frozenset({"discord", "voice", "provider", "mcp", "logforward", "code", "selftools", "gaps", "loop"})
EXCLUDED_EVENTS = frozenset({"lib.log", "tool.error", "agent.run_failed", "mcp.server_down", "library.drive", "artifact.worker_pin_mismatch",
                             "artifact.changed", "artifact.disabled", "persona.refused", "persona.template_invalid",
                             "tools.access_invalid", "mcp.config_invalid"})
EXCLUDED_PREFIXES = ("code.", "selfpr.", "self_tool.", "growth.self_grow.", "gap.", "provider.", "mcp.", "tts.", "stt.", "voice.",
                     "loop.", "log.", "startup.", "client.", "listener.")
EXCLUDED_SUFFIXES = ("present_failed", "attach_failed", "notify_failed", "notice_failed", "notice_dropped", "spawn_failed")

RUN_LRU = 1000
DESC_R = ("Record that you could not do what was asked: kind tool (a capability is missing), bug (something that should work failed) "
          "or access (a permission, account or secret is missing). Call it once per request, then tell the person plainly. "
          "need: one English line naming the missing capability, with no names or personal data. "
          "example: optional sample input that should have worked.")
SCHEMA_R = {"type": "object", "additionalProperties": False, "required": ["kind", "need"], "properties": {
    "kind": {"type": "string", "enum": ["tool", "bug", "access"]},
    "need": {"type": "string", "minLength": 5, "maxLength": 200},
    "example": {"type": "string", "minLength": 1, "maxLength": 1000}}}
R1 = "Recorded as GAP-{id}. Tell the person you cannot do this yet; the team reviews missing capabilities daily."
R2 = "Already recorded for this request."
_DAY = "created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')"
_INSERT = ("INSERT INTO gaps (kind, source, need, example, persona, dept, channel_id, thread_id, requester_id, is_founder, run_trigger, tainted) "
           "VALUES (?1,'agent',?2,?3,?4,?5,?6,?7,?8,?9,?10,?11) RETURNING id")


def _refused(code):
    return ToolResult(ok=False, error=f"gap_refused:{code}")


class GapService:
    def __init__(self, ctx):
        self.ctx = ctx
        self._runs: OrderedDict = OrderedDict()  # run_id LRU: one gap per run
        self.report_spec = ToolSpec("gap_report", DESC_R, SCHEMA_R, self._report, 10.0, override_only=True)

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("gaps", event, level, **f)

    async def initial(self, persona, text) -> list:
        return [self.report_spec]

    async def _report(self, ctx, a) -> ToolResult:
        need = SP.mask_gap(a.get("need"), 200)
        example = SP.mask_gap(a.get("example"), 1000) or None
        if not need:
            return _refused("gap_invalid")
        if ctx.run_id in self._runs:
            self._runs.move_to_end(ctx.run_id)
            return ToolResult(ok=True, content=R2)
        uid = ctx.human_user_id
        eligible = ctx.trigger == "human_message" and not ctx.tainted and uid is not None  # C-19
        try:
            founder = int(bool(await is_owner(self.ctx.config, self.ctx.approver_policy, ctx.human_actor)))
        except Exception:
            founder = 0
        async with self.ctx.db.transaction() as tx:
            if uid is not None and await tx.fetchval(f"SELECT count(*) FROM gaps WHERE requester_id=?1 AND {_DAY}", uid) >= GAP_PER_PERSON_DAY:
                return _refused("gap_rate")
            if await tx.fetchval(f"SELECT count(*) FROM gaps WHERE source='agent' AND {_DAY}") >= GAP_ALL_DAY:
                return _refused("gap_rate")
            gid = await tx.fetchval(_INSERT, a["kind"], need, example, ctx.agent.id, code_of(ctx.agent.dept), ctx.channel_id,
                                    ctx.thread_id, uid, founder, ctx.trigger, 0 if eligible else 1)
        self._runs[ctx.run_id] = True
        if len(self._runs) > RUN_LRU:
            self._runs.popitem(last=False)
        self._log("gap.recorded", id=gid, kind=a["kind"], source="agent", tainted=0 if eligible else 1)
        return ToolResult(ok=True, content=R1.format(id=gid))
