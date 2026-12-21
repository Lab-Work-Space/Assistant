"""Self-grow loop: constants and pure rules (TASK-089 spec 3.2, 3.3, 3.12). No I/O, no state."""
import re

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
