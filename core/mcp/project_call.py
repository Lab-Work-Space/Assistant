"""Outside calls of projects (spec 7.2, 7.3, 9.10): check a proposal, and after a Founder's click make exactly the stored call as Praw.
Host-only (Gateway.project_check / project_run), never a ToolSpec. Arguments and answers are never logged; the audit row holds the 16-hex hash."""
import asyncio
import json
import re
import unicodedata

import jsonschema

from core.code import git as G
from core.functions.logs.masking import mask_secrets
from core.mcp import policy as P
from core.mcp.host import HostError
from core.projects.plan import hidden

SERVICES = ("github", "clickup", "google")  # not hostinger: it can wipe the bot's own server (G1T094-06)
PROPOSABLE = ("write", "delete_recoverable", "irreversible")
ARGS_MAX, ANSWER_MAX = 16000, 2000


BLANK = re.compile(r"(?:\s|\\[nrt]){51,}")  # G2T094-06: text below or beside a long gap is not seen; \n is an escape in this text


def _repo_names(args):
    """Every value under a key that names a repository, at any depth (G2T094-08)."""
    for k, v in args.items() if isinstance(args, dict) else enumerate(args):
        if isinstance(v, (dict, list)):
            yield from _repo_names(v)
        if isinstance(k, str) and k.casefold().endswith(
                ("repo", "repos", "repository", "repositories", "repo_name", "repository_name", "repository_url", "full_name")):
            for x in v if isinstance(v, list) else [v]:
                if isinstance(x, str):
                    n = x.casefold().strip(" ./").removesuffix(".git")
                    yield n.rsplit("/", 1)[-1]
                    yield n


def _own_repo(args: dict) -> bool:
    """The bot's own repository or its fork, any owner, any case, with or without `.git` (G1T094-06)."""
    names = set(_repo_names(args))
    return G.UPSTREAM[1].casefold() in names or f"{G.UPSTREAM[0]}/{G.UPSTREAM[1]}".casefold() in names \
        or f"{G.FORK_OWNER}/{G.UPSTREAM[1]}".casefold() in names


def _problem(err) -> str:
    return f"{'/'.join(str(x) for x in err.absolute_path) or '(root)'}: {err.validator}"


async def check(gw, asker, service: str, tool: str, args_json: str) -> dict | tuple[str, str]:
    """7.2, first refusal wins. Returns the payload (without why, planned) or (token, detail)."""
    if not await gw.enabled():
        return "mcp_disabled", ""
    if service not in SERVICES:
        return "not_allowed", ""
    if gw.ctx.personas.get("praw") is None or gw._st.is_disabled("praw"):
        return "disabled", ""
    if gw.host.state(service) != "running":
        return "service_unavailable", ""
    live = gw.host.active(service)
    tp = live.get(tool)
    if tp is None or gw.policies.get(service, {}).get(tool) is not tp:
        names = sorted(n for n, t in live.items() if t.cls in PROPOSABLE and gw.policies.get(service, {}).get(n) is t)[:40]
        return "tool_blocked", ", ".join(names)
    try:
        schema = P.offered_schema(tp, gw.host.live_tools(service)[tool]["inputSchema"])
        args = json.loads(args_json)
        json.dumps(args, ensure_ascii=False, allow_nan=False).encode("utf-8")  # G1T094-11: storable
    except P.PolicyError:
        return "tool_blocked", ""
    except (ValueError, TypeError, RecursionError):
        return "invalid_args", "args_json is not storable JSON"
    if not isinstance(args, dict) or not await gw.ctx.db.fetchval("SELECT json_valid(?1)", '{"args": ' + args_json + "}"):
        return "invalid_args", "args_json must be a JSON object"
    err = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(args))
    if err is not None:
        return "invalid_args", f"{_problem(err)}\n{json.dumps(schema)[:3000]}"
    try:
        eff = P.effective_args(tp, args, asker.name, gw.variables)
    except P.PolicyError as e:
        return ("tool_blocked" if e.code == "force_unresolved" else "invalid_args"), ""
    try:
        cls, final = P.classify(tp, eff)
    except P.PolicyError:
        return "invalid_id", ""
    if cls == "read":
        return "use_read_tool", ""
    if cls not in PROPOSABLE:
        return f"class_{cls}", ""
    if _own_repo(final):
        return "own_repository", ""
    text = P.canonical(final)
    if len(text) > ARGS_MAX:
        return "args_too_large", ""
    if any(unicodedata.category(c) in ("Cf", "Cc") for c in text) or hidden(text) != text or mask_secrets(text) != text \
            or BLANK.search(text):
        return "args_unreviewable", ""
    from core.mcp.gateway import args_sha
    return {"service": service, "tool": tool, "cls": cls, "args": final, "args_sha256": args_sha(service, tool, "praw", final),
            "tool_sha256": tp.tool_sha256, "asker": asker.id}


async def _audit_refusal(gw, m, op, token):
    praw = gw.ctx.personas.get("praw")
    if praw is not None:
        await gw._audit(praw, str(m.get("service")), str(m.get("tool")), "call", str(m.get("cls")), f"refused:{token}",
                        args=m.get("args"), op=op)


async def run(gw, m: dict, op: str) -> tuple[str, str]:
    """7.3: the second check, then ONE call with the stored arguments. ("sent"|"failed"|"refused"|"unsent"|"unknown", text or token).
    Text is the tool's answer: untrusted, masked, cut; the caller puts it only in the task feedback."""
    from core.mcp.gateway import args_sha
    svc, tool, args = m.get("service"), m.get("tool"), m.get("args")
    praw = gw.ctx.personas.get("praw")

    async def no(token, kind="refused"):
        await _audit_refusal(gw, m, op, token)
        return kind, token  # "unsent" = nothing went out and the card may be pressed again
    if not await gw.enabled():
        return await no("mcp_disabled")
    if praw is None or gw._st.is_disabled("praw"):
        return await no("disabled")
    if not isinstance(args, dict) or not isinstance(svc, str) or not isinstance(tool, str) or svc not in SERVICES:
        return await no("not_allowed")
    if m.get("args_sha256") != args_sha(svc, tool, "praw", args):
        return await no("hash")
    if gw.host.state(svc) != "running":
        return await no("service_unavailable", "unsent")
    tp = gw.host.active(svc).get(tool)
    if tp is None or gw.policies.get(svc, {}).get(tool) is not tp or tp.tool_sha256 != m.get("tool_sha256"):
        return await no("tool_sha256")
    try:
        cls, norm = P.classify(tp, args)
    except P.PolicyError:
        return await no("class")
    if cls != m.get("cls") or cls not in PROPOSABLE or norm != args:
        return await no("class")
    if _own_repo(args):
        return await no("own_repository")
    cfg, w = gw.host.config(svc), gw._window(("*", svc))
    if len(w) >= cfg.rate_per_min:
        return await no("rate_limited", "unsent")
    w.append(gw.clock())
    t0 = gw.clock()
    try:
        ok, text = await gw.host.call(svc, tool, args, replay=True)
        out, state = ("sent", "ok") if ok else ("failed", f"error:{'auth_required' if text == 'auth_required' else 'service_error'}")
        text = mask_secrets(text)[:ANSWER_MAX]
    except HostError as e:
        if e.code == "service_unavailable":
            return await no(e.code, "unsent")
        out, state, text = "unknown", f"error:{e.code}", e.code
    except (TimeoutError, asyncio.TimeoutError):
        out, state, text = "unknown", "error:tool_timeout", "tool_timeout"
    except Exception as e:  # anything else after the call went out is unknown, never sent again
        out, state, text = "unknown", "error:unexpected", type(e).__name__
    ms = int((gw.clock() - t0) * 1000)
    gw._log("mcp.call", "INFO" if out == "sent" else "WARNING", agent="praw", run=op, service=svc, tool=tool, kind=cls,
            status=state, ms=ms)
    await gw._audit(praw, svc, tool, "call", cls, state, args=args, ms=ms, op=op)
    return out, text
