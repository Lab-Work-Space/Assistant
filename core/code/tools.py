"""Agent tool code_task (spec 5.1). Override-only."""
import re

from core.interfaces import ToolSpec

CODE_TASK_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "repo": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,100}$"},
    "goal": {"type": "string", "minLength": 10, "maxLength": 4000},
    "base": {"type": "string", "pattern": r"^(?!-)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,100}$"},
    "task": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "target": {"type": "string", "enum": ["self"]},
    "gap_group": {"type": "string", "pattern": "^[a-z][a-z0-9-]{2,39}$"}}}
DESCRIPTION = ("Start or continue a code task on a company GitHub repo: a sandboxed worker edits the code and runs "
               "the tests, then the change is opened as a pull request for a human to review and merge. "
               "Use target \"self\" (Praw only, on a Founder's request) to change this bot's own repository. "
               "Refused with tainted_run once this run has read outside content (web, files, tool results); "
               "tell the human to ask again in a new message.")


def validate_args(a: dict) -> bool:
    """Schema plus code rules: new task needs repo+goal; follow-up (task) forbids repo/base."""
    if not isinstance(a, dict):
        return False
    p = CODE_TASK_SCHEMA["properties"]
    for k, v in a.items():
        s = p.get(k)
        if s is None or not isinstance(v, str) or (
                "pattern" in s and not re.fullmatch(s["pattern"], v)) or not s.get("minLength", 0) <= len(v) <= s.get(
                "maxLength", 1 << 30) or ("enum" in s and v not in s["enum"]):
            return False
    if "gap_group" in a:  # grow-run path: the host builds the goal
        return set(a) == {"target", "gap_group"}
    if "target" in a:  # self change: goal only
        return "goal" in a and not {"repo", "base", "task"} & a.keys()
    if "task" in a:
        return "repo" not in a and "base" not in a
    return "repo" in a and "goal" in a


def specs(svc) -> list[ToolSpec]:
    async def handler(ctx, a):
        return await svc.request(ctx, a)

    return [ToolSpec("code_task", DESCRIPTION, CODE_TASK_SCHEMA, handler, timeout_s=30, override_only=True)]
