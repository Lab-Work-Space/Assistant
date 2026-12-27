"""Tool registry (spec 3.4 as amended by 10.4.1-2). Never logs arguments, messages or exception text."""
import asyncio
import os
import re
import time
import traceback

import jsonschema
from jsonschema.exceptions import best_match

from core.interfaces import Persona, ToolCall, ToolContext, ToolResult, ToolSpec

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_EXC = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$")


# TASK-087 G1T087-04: allowlist of tools the owner may grant with /persona set tools +x (live registry intersects it).
# Every registered tool that is not override_only must be in exactly one of the two sets (a test enforces it).
GRANTABLE = frozenset({"respond", "knowledge_read_index", "knowledge_read", "knowledge_search", "knowledge_write",
                       "task_create", "task_update", "task_edit", "task_cancel", "brainstorm_start", "brainstorm_end",
                       "brainstorm_pass", "pull_user", "image_generate"})
NOT_GRANTABLE = frozenset({"approval_request", "screen_capture"})
NEVER_DENY = frozenset({"respond"})  # the reply path

# G1T100-01 (widened in build): after a run read a private document, only the tools judged safe here still run. Every
# other name is refused, also one nobody listed. A test fails when a tool is in neither set.
_READS = "reads or computes; posts nothing that others can read"
_HERE = "posts only in this room; a question it takes goes to the vision provider only"
PRIVATE_SAFE = {
    "respond": "finer check in its handler: here, or a DM to the asker",
    "knowledge_write": "finer check in its handler: drafts only",
    "approval_request": "accepted at Gate 1: the approvers of the department see the text",
    "web_search": "accepted at Gate 1: today's rule for any tainted run",
    "docs_propose": "its handler refuses after any tool result",
    "tool_use": "only loads tools; each call is checked here", "mcp_use": "only loads tools; each call is checked here",
    **dict.fromkeys(("docs_search", "docs_contents", "docs_read", "knowledge_read_index", "knowledge_read",
                     "knowledge_search", "skill_use", "gap_list", "calc", "analysis_pdf", "analysis_docs",
                     "analysis_audio", "analysis_link", "analysis_code", "data_analyze", "analysis_security",
                     "security_code", "security_site"), _READS),
    "brainstorm_pass": "posts nothing",
    **dict.fromkeys(("analysis_image", "analysis_video", "browser_chrome", "compression", "doc_create", "file_send"), _HERE),
    "file_library": "posts only in this room; saving, also by template_fill, is refused after any tool result",
}
# self_*: sandboxed, no network. mcp_*: company services, the gateway refuses their writes in a tainted run.
PRIVATE_SAFE_PREFIXES = ("self_", "mcp_")
PRIVATE_BLOCKED = frozenset({  # model-written text to a task or brainstorm thread, another person, HQ, GitHub or Google
    "task_create", "task_update", "task_edit", "task_cancel", "brainstorm_start", "brainstorm_end", "reminder",
    "pull_user", "image_generate", "artifact_request", "code_task", "gap_report", "gap_group", "approval_decide",
    "approval_escalate", "project_step", "project_findings", "project_plan", "staff_need",
    "staff_request", "staff_profile", "cmd", "screen_capture", "discord_music"})
# G2T100-02: after a words-only read the card's "not sent to Google" also covers a question that a tool takes to a
# provider. The company web search does too (G2T100-08), and two tools only with one argument.
WORDS_ONLY_BLOCKED = frozenset({"web_search", "analysis_image", "analysis_video", "browser_chrome", "image_generate"})
WORDS_ONLY_ARGS = {"analysis_docs": "media", "analysis_audio": "hint"}
PRIVATE_HINT = ("This run, or a recent one in this room, read a private document, so this tool is off here. Answer here; "
                "a person can ask for this in another room, or here after a while with no persona answer here.")


def _allows(entry: str, name: str) -> bool:
    return entry == "*" or entry == name or (entry.endswith("_*") and name.startswith(entry[:-1]))


class Registry:
    """Implements interfaces.ToolRegistry."""

    def __init__(self, log):
        self._log = log
        self.on_fail = None  # TASK-089: (name, error) callback for failed calls; set by GapService
        self._tools: dict[str, ToolSpec] = {}
        self._validators: dict[str, jsonschema.Draft202012Validator] = {}

    def register(self, spec: ToolSpec) -> None:
        if not _NAME.fullmatch(spec.name):
            raise ValueError("bad_tool_name")
        if spec.name in self._tools:
            raise ValueError("duplicate_tool")
        if spec.parameters.get("additionalProperties") is not False:
            raise ValueError("schema_must_forbid_additional_properties")
        jsonschema.Draft202012Validator.check_schema(spec.parameters)
        self._tools[spec.name] = spec
        self._validators[spec.name] = jsonschema.Draft202012Validator(spec.parameters)

    def unregister(self, name: str) -> None:
        """Idempotent. In-flight runs holding the old spec get tool_not_allowed via the `is spec` check."""
        self._tools.pop(name, None)
        self._validators.pop(name, None)

    def listed(self) -> frozenset[str]:
        """Registered tools a persona list can offer (not override_only)."""
        return frozenset(n for n, s in self._tools.items() if not s.override_only)

    def grantable(self) -> frozenset[str]:
        return self.listed() & GRANTABLE

    def is_override_only(self, name: str) -> bool | None:
        s = self._tools.get(name)
        return None if s is None else s.override_only

    def for_agent(self, persona: Persona, override: tuple[str, ...] | None = None) -> list[ToolSpec]:
        entries = persona.tools if override is None else override
        deny = getattr(persona, "deny", ())  # G1T087-01: the block list narrows every offer, including tools_override
        # override-only tools (approval_decide/escalate) match an exact name in the override, never a wildcard
        return [s for n, s in self._tools.items() if n not in deny
                and (override is not None and n in entries if s.override_only else any(_allows(e, n) for e in entries))]

    def _log_call(self, ctx: ToolContext, name: str, ok: bool, error: str | None, t0: float) -> None:
        self._log.write_log("tools", "tool.call", agent=ctx.agent.id, run=ctx.run_id, name=name, ok=ok,
                            error=error, ms=int((time.monotonic() - t0) * 1000))

    async def invoke(self, ctx: ToolContext, call: ToolCall, allowed: list[ToolSpec]) -> ToolResult:
        t0 = time.monotonic()
        spec = next((s for s in allowed if s.name == call.name), None)
        res = await self._invoke(ctx, call, spec)
        name_logged = call.name if _NAME.fullmatch(call.name) else "invalid"
        self._log_call(ctx, name_logged, res.ok, res.error, t0)
        cb = self.on_fail
        if cb is not None and not res.ok:
            try:
                cb(name_logged, res.error)
            except Exception:
                pass
        return res

    async def _invoke(self, ctx: ToolContext, call: ToolCall, spec: ToolSpec | None) -> ToolResult:
        if call.name in getattr(getattr(ctx, "agent", None), "deny", ()):  # G1T087-01a: the single dispatch; holds on every offer path
            self._log.write_log("tools", "agent.tool_denied", "WARNING", id=ctx.agent.id, tool=call.name)
            return ToolResult(ok=False, error="tool_denied")
        if spec is None or self._tools.get(spec.name) is not spec:
            return ToolResult(ok=False, error="tool_not_allowed")
        private = ctx.private_read and spec.name not in PRIVATE_SAFE and not spec.name.startswith(PRIVATE_SAFE_PREFIXES)
        words = ctx.words_only_read and (spec.name in WORDS_ONLY_BLOCKED or spec.name.startswith("mcp_search_")
                                         or WORDS_ONLY_ARGS.get(spec.name) in call.arguments)
        if private or words:
            self._log.write_log("tools", "agent.tool_denied", "WARNING", id=ctx.agent.id, tool=spec.name)
            return ToolResult(ok=False, error="private_source", content=PRIVATE_HINT)
        if call.cut:
            return ToolResult(ok=False, error="input_cut_off: the tool input was incomplete and nothing ran. Call again with a shorter input.")
        err = best_match(self._validators[spec.name].iter_errors(call.arguments))
        if err is not None:
            path = "/".join(map(str, err.absolute_path)) or "$"
            self._log.write_log("tools", "tool.invalid_arguments", agent=ctx.agent.id, run=ctx.run_id,
                                name=spec.name, path=path, validator=err.validator)
            return ToolResult(ok=False, error=f"invalid_arguments path={path} validator={err.validator}")
        if spec.needs_human_trigger and ctx.human_user_id is None:
            return ToolResult(ok=False, error="needs_human")
        try:
            res = await asyncio.wait_for(spec.handler(ctx, call.arguments), spec.timeout_s)
            if not isinstance(res, ToolResult):
                raise TypeError("bad_tool_result")
            return res
        except asyncio.TimeoutError:
            return ToolResult(ok=False, error="tool_timeout")
        except Exception as e:
            tn = type(e).__name__ if _EXC.fullmatch(type(e).__name__) else "Exception"
            frames = [f"{f.filename}:{f.lineno}:{f.name}" for f in traceback.extract_tb(e.__traceback__)]
            fields = {"name": spec.name, "exc_type": tn, "frames": frames}
            if os.environ.get("LOG_LEVEL") == "DEBUG":
                fields["message"] = str(e)  # Log masks every field
            self._log.write_log("tools", "tool.error", level="ERROR", **fields)
            return ToolResult(ok=False, error=f"tool_error:{tn}")
