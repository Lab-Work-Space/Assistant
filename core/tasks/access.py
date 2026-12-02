"""Who may change a bot task (shared by /task commands, the Cancel button and Praw's task tools)."""
import re

TASK_CODE_RE = re.compile(r"^([A-Z]{2,4}-[0-9]{4,}|TASK-[0-9]+)$")
CODE_MAX = 24


def is_task_creator(t, user_id: str) -> bool:
    return t["created_by_kind"] == "human" and t["created_by_id"] == user_id


async def may_manage_task(t, user_id: str, actor, policy) -> tuple[bool, str]:
    """Creator first (no member fetch), then a fresh approver check. Fails closed."""
    if is_task_creator(t, user_id):
        return True, "creator"
    try:
        return (True, "approver") if await policy.is_approver(actor) else (False, "not_allowed")
    except Exception:
        return False, "approver_check_failed"
