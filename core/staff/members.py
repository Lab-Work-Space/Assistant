"""TASK-098 (spec 6.5): what a member made by HR may do, and when it counts as able to work."""

STAFF_MODEL = "anthropic/claude-sonnet-5-6"  # member rows and profile runs; no tool or command sets AgentRequest.model

MEMBER_LISTED = ("respond", "knowledge_read_index", "knowledge_read", "knowledge_search", "knowledge_write", "task_update")
MEMBER_BUILTIN = ("web_search", "analysis_link", "analysis_pdf", "analysis_docs", "analysis_image", "data_analyze", "calc")
MEMBER_TURN = ("project_step", "brainstorm_pass", "tool_use")  # no power of their own
MEMBER_TOOLS = (*MEMBER_LISTED, *MEMBER_BUILTIN, *MEMBER_TURN)


class DenyAllBut(tuple):
    """A block list that contains every tool name except the kept ones. Iterates over the names an owner blocked."""
    def __new__(cls, blocked, keep):
        s = super().__new__(cls, blocked)
        s.keep = frozenset(keep) - set(blocked)
        return s

    def __getnewargs__(self):
        return tuple(self), self.keep

    def __contains__(self, name):
        return name not in self.keep

    def __bool__(self):
        return True


def can_work(ctx, pid: str) -> bool:
    """Active, and either a member (no bot of its own) or not disabled."""
    p = ctx.personas.get(pid)
    return p is not None and (getattr(p, "member", False) or not ctx.settings.is_disabled(p.id))
