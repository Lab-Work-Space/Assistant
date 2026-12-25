"""Model-facing project tools (spec 6.2, 6.5, 9.8): `project_step` (rounds and checks), `project_plan` (report job),
and the allowlist of a round. Both tools are override_only: no persona list reaches them. Never logs text."""
import sqlite3

from core.agent_tools.registry import _allows
from core.code.git import UPSTREAM
from core.interfaces import ToolResult, ToolSpec
from core.mcp.gateway import SERVICES
from core.projects import plan as P
from core.tasks.brainstorm import KNOWLEDGE_TOOLS
from core.tools_builtin.service import clean_text

READ_BUILTIN = ("web_search", "analysis_link", "analysis_pdf", "analysis_docs", "analysis_image", "data_analyze", "calc")
_ROUND = {"continue": ("note",), "done": ("result",), "need_owner": ("question",),
          "propose": ("service", "tool", "args_json", "why"), "need_tool": ("need", "note")}
_CHECK = {"accept": (), "return": ("note",)}
_TEXT = ("note", "title", "result", "question", "service", "tool", "why", "need")
_STEP = {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
    "action": {"type": "string", "enum": [*_ROUND, *_CHECK]},
    "note": {"type": "string", "maxLength": 4000}, "title": {"type": "string", "maxLength": 200},
    "result": {"type": "string", "maxLength": 20000}, "question": {"type": "string", "maxLength": 1500},
    "service": {"type": "string", "maxLength": 16}, "tool": {"type": "string", "maxLength": 64},
    "args_json": {"type": "string", "maxLength": 20000}, "why": {"type": "string", "maxLength": 1000},
    "need": {"type": "string", "maxLength": 200}}}
_STR = {"type": "string", "maxLength": 8000}
_PLAN = {"type": "object", "additionalProperties": False,
         "required": ["about", "structure", "decisions", "tasks", "risks", "unknowns", "finished", "sources"], "properties": {
    "about": {"type": "string", "minLength": 20, "maxLength": 6000}, "structure": _STR, "decisions": _STR,
    "risks": {"type": "string", "minLength": 1, "maxLength": 6000}, "unknowns": {"type": "string", "minLength": 1, "maxLength": 6000},
    "finished": {"type": "string", "minLength": 5, "maxLength": 3000}, "sources": {"type": "string", "minLength": 1, "maxLength": 4000},
    "tasks": {"type": "array", "maxItems": 40, "items": {
        "type": "object", "additionalProperties": False, "required": ["num", "title", "kind", "what", "done_when", "maker"],
        "properties": {
            "num": {"type": "integer", "minimum": 1, "maximum": 99}, "title": {"type": "string", "maxLength": 300},
            "kind": {"type": "string", "enum": ["work", "code"]}, "what": {"type": "string", "maxLength": 6000},
            "done_when": {"type": "string", "maxLength": 3000}, "maker": {"type": "string", "maxLength": 32},
            "checker": {"type": "string", "maxLength": 32},
            "needs": {"type": "array", "maxItems": 40, "items": {"type": "integer"}},
            "repo": {"type": "string", "maxLength": 100}, "use_results": {"type": "boolean"},
            "outside": {"type": "object", "additionalProperties": False, "required": ["kind", "what"], "properties": {
                "kind": {"type": "string", "enum": ["call", "owner"]}, "what": {"type": "string", "maxLength": 600}}}}}}}}


def _no(token: str) -> ToolResult:
    return ToolResult(ok=False, error=token)


def make_project_tools(ctx) -> list[ToolSpec]:
    async def run_of(tctx, trigger, kinds):
        repo = ctx.projects.repo if ctx.projects else None
        r = await repo.run(tctx.run_id) if repo and tctx.trigger == trigger else None
        return r if r and r["status"] == "running" and r["kind"] in kinds else None

    async def step(tctx, a):
        r = await run_of(tctx, "project_task", ("round", "check"))
        if r is None:
            return _no("project_step_refused:not_in_project")
        need = (_ROUND if r["kind"] == "round" else _CHECK).get(a["action"])
        if need is None:
            return _no("project_step_refused:wrong_action")
        for f in need:
            if not (a.get(f) or "").strip():
                return _no(f"project_step_refused:missing_field field={f}")
        # args_json stays raw: a lone surrogate is stored escaped and refused later by the call check (G1T094-11)
        s = {k: (clean_text(v).strip() if k in _TEXT else v) for k, v in a.items()}
        try:
            if not await ctx.projects.repo.set_step(tctx.run_id, s):
                return _no("project_step_refused:already_called")
        except sqlite3.IntegrityError:  # the 60000-character CHECK of the step column
            return _no("project_step_refused:too_large")
        return ToolResult(ok=True, content="Recorded. Stop now.")

    async def plan(tctx, a):
        r = await run_of(tctx, "project_report", ("report",))
        if r is None:
            return _no("project_plan_refused:not_in_project")
        repo, pid = ctx.projects.repo, r["project_id"]
        p, v = await repo.get(pid), await repo.open_version(pid)
        if p is None or v is None or v["status"] != "drafting":
            return _no("project_plan_refused:not_in_project")
        if v["plan"] is not None:
            return _no("already_accepted")
        carried = {t["num"] for t in await repo.tasks(pid) if t["status"] == "done"}
        enabled = {x.id for x in ctx.personas.all() if not ctx.settings.is_disabled(x.id)}
        out, errs = P.check(a, personas=enabled, owner=p["owner_agent"] if p["owner_agent"] in enabled else "praw", carried=carried,
                            own_repos={UPSTREAM[1], "/".join(UPSTREAM)})
        if errs:
            tries = await repo.plan_failed_try(pid, v["n"], errs[0].token)
            if tries >= 3:
                return _no("project_plan_failed")
            lines = "\n".join(f"{e.token} task={e.num}: {e.hint}" for e in errs)
            return _no(f"project_plan_refused\n{lines}\nFix these and call project_plan again. Tries left: {3 - tries}.")
        out["carried"] = sorted(carried)  # before the hash: approve compares it
        sha = P.plan_sha(pid, v["n"], v["budget_micro"], out)
        if not await repo.store_plan(pid, v["n"], out, sha):
            return _no("already_accepted")
        return ToolResult(ok=True, content="Plan accepted. Stop now.")

    return [ToolSpec("project_step", "End your turn on a project task with exactly one call: continue, done, need_owner, "
                     "propose (a company-tool call for a Founder to approve), need_tool (a small calculation or conversion tool is missing), "
                     "or, in a check, accept or return.",
                     _STEP, step, timeout_s=10, override_only=True),
            ToolSpec("project_plan", "Hand in the project plan. Call it once with the whole plan; fix refusals and call again.",
                     _PLAN, plan, timeout_s=10, override_only=True)]


async def round_tools(ctx, persona, text) -> tuple[str, ...]:
    """6.2: reading, search, knowledge and calculation tools, company tools of class read, the self-made tools
    (sandboxed, read-only, no network), and project_step. Never a writer."""
    out = [k for k in KNOWLEDGE_TOOLS if any(_allows(e, k) for e in persona.tools)]
    if ctx.tools_builtin:
        out += [t.name for t in await ctx.tools_builtin.initial(persona, text) if t.name in READ_BUILTIN]
    if getattr(ctx, "selftools", None):
        out += [s.name for s in await ctx.selftools.for_project(persona)]
    if ctx.mcp:
        got = {t.name for t in await ctx.mcp.initial(persona, text)}
        for svc in SERVICES:
            out += [tp.registered for tp in ctx.mcp.host.active(svc).values()
                    if tp.registered in got and tp.cls == "read" and not tp.dispatch]
    deny = getattr(persona, "deny", ())
    return tuple(dict.fromkeys(n for n in out if n not in deny)) + ("project_step",)
