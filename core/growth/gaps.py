"""Self-grow loop (TASK-089): constants and pure rules (spec 3.2, 3.3, 3.12), then GapService (gap_report, signals)."""
import asyncio
import hashlib
import re
import threading
import time
from collections import OrderedDict, deque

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
                             "tools.access_invalid", "mcp.config_invalid",
                             "spend.alert_cents"})  # last one: a setting key the scan meets on the line after spend.tick_failed, not an event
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


DAY_S, KEYS_MAX = 86400, 500
_SYS_RE, _EVENT_RE = re.compile(r"[a-z][a-z0-9_.-]{0,39}"), re.compile(r"[a-z][a-z0-9_.]{0,63}")
_TOOL_ERR = re.compile(r"tool_error:([A-Za-z_][A-Za-z0-9_]{0,63})")
N1 = "Tool {name} failed with {exc} 3 times in 24 hours."
N2 = "{system} logged {event} at ERROR 3 times in 24 hours."
_RECENT = f"SELECT 1 FROM gaps WHERE signal_key=?1 AND {_DAY}"
_GROUP = "INSERT INTO gap_groups (slug, kind, signal_key) VALUES ('sig-' || ?2, 'bug', ?1) ON CONFLICT (signal_key) DO NOTHING"
_SIGNAL = ("INSERT INTO gaps (group_id, kind, source, need, run_trigger, tainted, signal_key) "
           "VALUES (?1,'bug',?2,?3,'signal',0,?4)")
_BUMP = ("UPDATE gap_groups SET updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), "
         "status=CASE status WHEN 'live' THEN 'open' ELSE status END WHERE id=?1")
_AUDIT = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
          "VALUES ('code',?1,'set','status','live','open','cli:system')")


def _refused(code):
    return ToolResult(ok=False, error=f"gap_refused:{code}")


class GapService:
    def __init__(self, ctx):
        self.ctx = ctx
        self._runs: OrderedDict = OrderedDict()  # run_id LRU: one gap per run
        self._builtin, self._loop, self._now, self._tasks = frozenset(), None, time.monotonic, set()
        self._guard = threading.local()
        self._lock, self._fired, self._hits = threading.Lock(), OrderedDict(), OrderedDict()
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

    # ---- system signals (3.2). shortcut: counters live in memory, a restart resets them (only under-counts).
    def on_tool_fail(self, name, error) -> None:
        m = _TOOL_ERR.fullmatch(error) if isinstance(error, str) else None
        if m and m.group(1) in TOOL_FAIL_CLASSES and name in self._builtin and name not in TOOL_EXCLUDE and not name.startswith("self_"):
            self._count(f"tool:{name}:{m.group(1)}")

    def on_log(self, system, event) -> None:
        """Any thread. The guard stops a log line written while handling this one (record_signal failures) from counting."""
        g = self._guard
        if getattr(g, "busy", False):
            return
        g.busy = True
        try:
            if (isinstance(system, str) and isinstance(event, str) and _SYS_RE.fullmatch(system) and _EVENT_RE.fullmatch(event)
                    and event in COUNTED_EVENTS and system not in EXCLUDED_SYSTEMS):
                self._count(f"log:{system}:{event}")
        finally:
            g.busy = False

    def _count(self, key) -> None:
        now, fire = self._now(), False
        with self._lock:
            f = self._fired.get(key)
            if f is not None and now - f < DAY_S:
                return
            h = self._hits.get(key)
            if h is None:
                h = self._hits[key] = deque(maxlen=3)
                if len(self._hits) > KEYS_MAX:
                    self._hits.popitem(last=False)
            h.append(now)
            if len(h) == 3 and h[-1] - h[0] <= DAY_S:
                h.clear()
                self._fired[key] = now
                if len(self._fired) > KEYS_MAX:
                    self._fired.popitem(last=False)
                fire = True
        if fire:
            try:
                self._loop.call_soon_threadsafe(self._spawn, key)
            except Exception:  # no loop or a closed loop: the event is dropped
                pass

    def _spawn(self, key) -> None:
        t = asyncio.get_running_loop().create_task(self.record_signal(key))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def record_signal(self, key) -> None:
        try:
            kind, a, b = key.split(":", 2)
            src, need = ("tool_fail", N1.format(name=a, exc=b)) if kind == "tool" else ("log_error", N2.format(system=a, event=b))
            async with self.ctx.db.transaction() as tx:
                if await tx.fetchval(_RECENT, key):
                    return
                await tx.execute(_GROUP, key, hashlib.sha256(key.encode()).hexdigest()[:12])
                gid, status = (lambda r: (r["id"], r["status"]))(await tx.fetchrow("SELECT id, status FROM gap_groups WHERE signal_key=?1", key))
                await tx.execute(_SIGNAL, gid, src, need[:200], key)
                await tx.execute(_BUMP, gid)
                if status == "live":
                    await tx.execute(_AUDIT, f"GG-{gid}")
            self._log("gap.signal_recorded")
        except Exception as e:
            self._log("gap.signal_failed", "WARNING", error=type(e).__name__)
