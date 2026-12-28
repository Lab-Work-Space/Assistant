"""Model-facing project tools (spec 6.2, 6.5, 9.8): `project_step` (rounds and checks), `project_plan` (report job),
`project_findings` (lens runs, TASK-098), and the allowlist of a round. All are override_only: no persona list reaches them. Never logs text."""
import sqlite3

from core.agent_tools.registry import _allows
from core.code.git import UPSTREAM
from core.interfaces import ToolResult, ToolSpec
from core.mcp.gateway import SERVICES
from core.projects import plan as P
from core.staff.members import can_work
from core.tasks.brainstorm import KNOWLEDGE_TOOLS
from core.tools_builtin.net import urls_in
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
    "budget_usd": {"type": "number", "minimum": 1, "maximum": 1000},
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

# the schema is wide on purpose: the handler checks the real limits, so one character too many gives a named code
_WIDE = {"type": "string", "maxLength": 4000}
_FINDINGS = {"type": "object", "additionalProperties": False, "required": ["findings"], "properties": {
    "findings": {"type": "array", "maxItems": 40, "items": {
        "type": "object", "additionalProperties": False, "required": ["level", "place", "problem", "how"], "properties": {
            "level": {"type": "string", "enum": ["must_fix", "suggestion"]}, "place": _WIDE, "problem": _WIDE, "how": _WIDE}}}}}
_FINDING_MAX = (("place", 120), ("problem", 500), ("how", 300))
FINDINGS_MAX, SEEN_MAX, SEEN_CHARS = 8, 20, 8000


def _seen(step: dict, allowed) -> list[str]:
    """G1T098-01: addresses written in this round that the run itself could open."""
    out, size = [], 0
    for u in sorted(urls_in(step.get("note", ""), step.get("result", "")) & set(allowed)):
        if len(out) < SEEN_MAX and size + len(u) <= SEEN_CHARS:
            out.append(u)
            size += len(u)
    return out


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
        if a["action"] in ("propose", "need_tool") and getattr(getattr(tctx, "agent", None), "member", False):
            return _no("project_step_refused:member_action")  # TASK-098 6.5: both lead to company writes or a build
        for f in need:
            if not (a.get(f) or "").strip():
                return _no(f"project_step_refused:missing_field field={f}")
        # args_json stays raw: a lone surrogate is stored escaped and refused later by the call check (G1T094-11)
        s = {k: (clean_text(v).strip() if k in _TEXT else v) for k, v in a.items() if k != "seen"}  # `seen` is the host's
        if r["kind"] == "round" and (seen := _seen(s, getattr(tctx, "urls", ()))):
            s["seen"] = seen
        try:
            if not await ctx.projects.repo.set_step(tctx.run_id, s):
                return _no("project_step_refused:already_called")
        except sqlite3.IntegrityError:  # the 60000-character CHECK of the step column
            return _no("project_step_refused:too_large")
        return ToolResult(ok=True, content="Recorded. Stop now.")

    async def findings(tctx, a):
        if await run_of(tctx, "project_task", ("lens",)) is None:
            return _no("project_findings_refused:not_in_project")
        if len(a["findings"]) > FINDINGS_MAX:
            return _no(f"project_findings_refused:too_many max={FINDINGS_MAX}")
        out = []
        for i, f in enumerate(a["findings"], 1):
            g = {"level": f["level"]}
            for k, most in _FINDING_MAX:
                g[k] = v = clean_text(P.hidden(f[k])).strip()  # G1T098-03
                if not v:
                    return _no(f"project_findings_refused:missing_field field={k} item={i}")
                if len(v) > most:
                    return _no(f"project_findings_refused:too_long field={k} item={i} max={most}")
            out.append(g)
        if not await ctx.projects.repo.set_step(tctx.run_id, {"action": "findings", "findings": out}):
            return _no("project_findings_refused:already_called")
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
        enabled = {x.id for x in ctx.personas.all() if can_work(ctx, x.id)}
        out, errs = P.check(a, personas=enabled, owner=p["owner_agent"] if p["owner_agent"] in enabled else "praw", carried=carried,
                            own_repos={UPSTREAM[1], "/".join(UPSTREAM)},
                            members=frozenset(x.id for x in ctx.personas.all() if getattr(x, "member", False)))
        if errs:
            tries = await repo.plan_failed_try(pid, v["n"], errs[0].token)
            if tries >= 3:
                return _no("project_plan_failed")
            lines = "\n".join(f"{e.token} task={e.num}: {e.hint}" for e in errs)
            return _no(f"project_plan_refused\n{lines}\nFix these and call project_plan again. Tries left: {3 - tries}.")
        out["carried"] = sorted(carried)  # before the hash: approve compares it
        named = int((a.get("budget_usd") or 0) * 1_000_000)
        if named and await repo.name_budget(pid, v["n"], named):  # it can only lower the budget, and the card names it
            v["budget_micro"] = out["budget_named"] = named
        sha = P.plan_sha(pid, v["n"], v["budget_micro"], out)
        if not await repo.store_plan(pid, v["n"], out, sha):
            return _no("already_accepted")
        return ToolResult(ok=True, content="Plan accepted. Stop now.")

    return [ToolSpec("project_step", "End your turn on a project task with exactly one call: continue, done, need_owner, "
                     "propose (a company-tool call for a Founder to approve), need_tool (a small calculation or conversion tool is missing), "
                     "or, in a check, accept or return.",
                     _STEP, step, timeout_s=10, override_only=True),
            ToolSpec("project_findings", "Hand in the findings of your review with exactly one call. An empty list means that nothing is wrong.",
                     _FINDINGS, findings, timeout_s=10, override_only=True),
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
    if getattr(ctx, "docs", None):  # TASK-101: three readers, public documents only
        out += await ctx.docs.readers(persona)
    if ctx.mcp:
        got = {t.name for t in await ctx.mcp.initial(persona, text)}
        for svc in SERVICES:
            out += [tp.registered for tp in ctx.mcp.host.active(svc).values()
                    if tp.registered in got and tp.cls == "read" and not tp.dispatch]
    deny = getattr(persona, "deny", ())
    return tuple(dict.fromkeys(n for n in out if n not in deny)) + ("project_step",)
