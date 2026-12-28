"""ArtifactService (TASK-050 spec 3.3-3.9, 5.5): request -> build job -> HQ card -> enable of the exact approved hash ->
activation behind the Phase 2A gateway. Nothing runs before a human approved the exact content hash; any hash change
disables the artifact; narrowing and rollback can never widen what a human approved (G050-03/14).
"""
import asyncio
import copy
import dataclasses
import hashlib
import json
import math
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import jsonschema

from core.agents.untrusted import wrap_untrusted
from core.approvals.depts import code_of
from core.artifacts import checks, manifest
from core.artifacts.hashing import tree_sha256
from core.artifacts.store import Store
from core.artifacts.tools import REQUEST_SCHEMA, specs
from core.artifacts.toolhost import PYRUN, base_python
from core.interfaces import ToolResult, Usage
from core.mcp import policy as P
from core.mcp.host import ServerConfig, node_permission_flag
from core.sandbox import get_backend

GATE = ("read", "write", "delete_recoverable", "irreversible", "blocked")  # D6: settings/payment are never settable
_RANK = {c: i for i, c in enumerate(GATE)}
ARTIFACT_DAY_MAX = 3
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
CARD_MAX = 3900
DESC_CAP, DESC_BUDGET = 150, 1200  # G2-03: per-tool description cap and the total the card spends on them
GRANT_PH = "\x1fGRANT\x1f"  # a control character: clean() can never let worker text forge it
SYSTEM = "cli:system"


TAINT_LINE = "Source: requested from a run that read untrusted content (web/video)"
CUT_MARK = "… (excerpt; full text in the review file)"


class _Refused(Exception):
    pass


# G2T099B-09: the only values `artifact.build_failed` logs as a reason. The log feeds the fix pipeline, and a build result can
# hold text that model-written code chose; the full text stays in the database row.
_BUILD_REASONS = frozenset("""job:failed job:timed_out job:cancelled build_failed check_failed hash_mismatch approval_failed
internal_error worker_failed worker_timeout workspace_too_large sandbox_unavailable kind_not_allowed no_output copy_failed
too_large:file too_large:files too_large:total too_large:manifest too_large:deps too_large:parts too_large:card forbidden_file
symlink_escape special_file layout_invalid deps_source_forbidden deps_unpinned deps_unverified deps_vulnerable deps_install_failed
core_secret_ref secret_found worker_key_found forbidden_call manifest_invalid name_invalid name_mismatch name_reserved name_taken
tests_missing tests_failed tests_timeout node_missing mcp_start_failed mcp_tools_mismatch skill_unreviewable too_many_hosts host_invalid
secret_name_invalid class_forbidden schema_invalid language_invalid""".split())


def _build_reason(err) -> str:
    t = str(err)
    if t.startswith("part_failed:"):
        t = t.split(":", 2)[-1]  # the part's name is the model's
    if t in _BUILD_REASONS:
        return t
    head = t.split(":", 1)[0]  # what follows these is a package, a field or an exception name
    return head if head in ("approval_failed", "deps_vulnerable", "forbidden_call", "manifest_invalid") else "other"


def usage_from(res, path) -> tuple[Usage, int]:
    """Worker usage from the job result, else from the ApiForward meter file at `path`. Shared with the code service."""
    u = (res or {}).get("usage")
    if not isinstance(u, dict):
        try:
            u = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            u = {}
    if "input_tokens" in u:
        return Usage(int(u["input_tokens"]), int(u.get("output_tokens", 0))), int(u.get("cost_micro_usd", 0))
    i, cc, cr, o = (int(u.get(k, 0) or 0) for k in ("input", "cache_creation", "cache_read", "output"))
    return Usage(i + math.ceil(1.25 * cc) + math.ceil(0.1 * cr), o), int(u.get("cost_micro_usd", 0) or 0)


def _j(v):
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def clean(s) -> str:
    """Control characters out and mentions defused; markdown is escaped once, in the embed (core.discord.embeds._esc)."""
    return "".join(c if c in "\n" or c.isprintable() else " " for c in str(s)).replace("@", "@\u200b")


def art_registered(svc: str, tool: str) -> str | None:
    """art_<name> for tools (the tool is the artifact), art_<name>_<tool> for MCP tools; never mcp_* (G050-13)."""
    r = P.registered_name(svc, tool)
    return None if r is None else "art_" + r[4:]


def grant_sha(granted: dict) -> str:
    return hashlib.sha256(P.canonical(granted).encode()).hexdigest()


def within(granted, declared) -> bool:
    """granted may only be a subset of declared, except classes (any D6 class) and allow (valid, non-empty)."""
    try:
        if set(granted) != {"parts", "allow"} or set(granted["parts"]) != set(declared["parts"]):
            return False
        al = granted["allow"]
        if not isinstance(al, list) or not 1 <= len(al) <= 20 or not all(
                isinstance(x, str) and manifest.ALLOW_RE.fullmatch(x) for x in al):
            return False
        for n, g in granted["parts"].items():
            d = declared["parts"][n]
            if set(g) != set(d) or g["type"] != d["type"] or g["tool_sha256"] != d["tool_sha256"]:
                return False
            if not set(g["hosts"]) <= set(d["hosts"]) or not set(g["secrets"]) <= set(d["secrets"]):
                return False
            if set(g["tools"]) != set(d["tools"]) or any(c not in _RANK for c in g["tools"].values()):
                return False
        return True
    except (KeyError, TypeError, AttributeError):
        return False


def intersect(a: dict, b: dict) -> dict:
    """G050-14: rollback/restore never re-applies a wider grant than the current one."""
    out = copy.deepcopy(a)
    out["allow"] = [x for x in a["allow"] if x in b["allow"]]
    for n, g in out["parts"].items():
        c = b["parts"].get(n)
        if c is None:
            continue
        g["hosts"] = [h for h in g["hosts"] if h in c["hosts"]]
        g["secrets"] = [s for s in g["secrets"] if s in c["secrets"]]
        for t, cls in g["tools"].items():
            o = c["tools"].get(t)
            if o is not None and _RANK.get(o, 0) > _RANK.get(cls, 0):
                g["tools"][t] = o  # the more gated of the two
    return out


def access_of(granted: dict) -> list[str]:
    out = []
    for n, g in granted["parts"].items():
        for t, c in g["tools"].items():
            out.append(f"class:{(art_registered(n, t) if g['type'] == 'mcp' else f'art_{n}')}={c}")
        out += [f"net:{h}" for h in g["hosts"]] + [f"secret:{s}" for s in g["secrets"]]
    return out + [f"allow:{x}" for x in granted["allow"]]


@dataclass
class _Act:
    name: str
    kind: str                  # skill | tool | mcp
    version: int
    sha: str                   # approved hash of the whole version tree
    vroot: str
    root: str                  # this part's directory
    granted: dict              # part grant
    allow: list
    description: str
    plugin: str | None = None
    text: str = ""


class ArtifactService:
    def __init__(self, ctx, *, store: Store | None = None, backend="auto", toolhost=None, pin_check=None, environ=None):
        self.ctx = ctx
        self.store = store or Store(Path(ctx.config.database_path).parent)
        self.backend = get_backend() if backend == "auto" else backend
        self.toolhost, self.pin_check = toolhost, pin_check
        self.environ = os.environ if environ is None else environ
        self._act: dict[str, _Act] = {}
        self._specs = specs(self)
        self._tasks: set = set()
        self.generic = None  # the generic approval handler (set by ext)

    # ---- helpers
    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("artifacts", event, level=level, **f)

    async def _audit(self, ref, action, field=None, old=None, new=None, actor=SYSTEM, db=None):
        try:
            await (db or self.ctx.db).execute(
                "INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
                "VALUES ('artifact', ?1, ?2, ?3, ?4, ?5, ?6)", str(ref)[:64], action, field and str(field)[:64],
                None if old is None else str(old)[:4000], None if new is None else str(new)[:4000], actor)
        except Exception as e:
            self._log("artifact.audit_failed", "ERROR", error=type(e).__name__)

    async def audit_refuse(self, name, token):  # G050-16 (replay refusals)
        await self._audit(name, "refuse", "refused", None, token)

    def _spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    @property
    def _gw(self):
        return self.ctx.mcp

    # ---- read API used by the gateway
    def services(self) -> dict[str, str]:
        return {n: a.kind for n, a in self._act.items() if a.kind in ("tool", "mcp")}

    def names(self) -> list[str]:
        return list(self._act)

    def version(self, name) -> int:
        return self._act[name].version

    def content_sha(self, name) -> str:
        return self._act[name].sha if name in self._act else ""

    def _head_codes(self):
        from core.settings.service import KEYS
        return [k.rsplit(".", 1)[1] for k in KEYS if k.startswith("approval.head.")]

    async def _is_requester(self, p) -> bool:
        if p.id == "praw":
            return True
        for c in self._head_codes():
            if await self.ctx.settings.head(c) == p.id:
                return True
        return False

    async def allowed(self, persona, name: str) -> bool:
        a = self._act.get(name)
        st = self.ctx.settings
        if a is None or not await st.artifact_enabled() or st.is_disabled(persona.id):
            return False
        for e in a.allow:
            if e == "praw":
                if persona.id == "praw":
                    return True
            elif e.startswith("head:") and await st.head(e[5:]) == persona.id:
                return True
        return False

    async def initial(self, persona, text: str) -> list:
        try:
            st = self.ctx.settings
            if st.is_disabled(persona.id) or not await st.artifact_enabled():
                return []
            out = []
            if await self._is_requester(persona):
                out.append(self._specs[0])
            for n, a in self._act.items():
                if a.kind == "skill" and await self.allowed(persona, n):
                    out.append(self._specs[1])
                    break
            return out
        except Exception as e:
            self._log("artifact.initial_failed", "ERROR", error=type(e).__name__)
            return []

    # ---- request (3.3 step 1)
    async def request(self, ctx, args) -> ToolResult:
        p = ctx.agent

        async def refuse(tok):
            if tok == "not_allowed":
                await self._audit(args.get("name") or "-", "refuse", "request", None, tok, f"agent:{p.id}")
            self._log("artifact.refused", agent=p.id, status=tok)
            return ToolResult(ok=False, error=f"artifact_refused:{tok}")

        if not await self._is_requester(p) or self.ctx.settings.is_disabled(p.id):
            return await refuse("not_allowed")
        st = self.ctx.settings
        if not await st.artifact_enabled():
            return await refuse("artifacts_disabled")
        if self.backend is None:
            return await refuse("sandbox_unavailable")
        c = self.ctx.config
        venv = c.artifact_worker_venv
        if not c.artifact_worker_model or not venv or not os.path.isfile(os.path.join(venv, "bin", "python")):
            return await refuse("worker_not_configured")
        if self.pin_check is not None and self.pin_check():
            await asyncio.sleep(0)
            self._log("artifact.worker_pin_mismatch", "ERROR")
            return await refuse("worker_pin_mismatch")
        if not isinstance(args, dict) or not jsonschema.Draft202012Validator(REQUEST_SCHEMA).is_valid(args):
            return await refuse("invalid_args")
        typ, name, purpose = args["type"], args["name"], args["purpose"]
        needs = args.get("needs") or {}
        if not manifest.NAME_RE.fullmatch(name):
            return await refuse("name_invalid")
        if any(not s.startswith(f"ART_{name.upper()}_") for s in needs.get("secrets", ())):
            return await refuse("invalid_args")
        if typ in ("tool", "mcp") and self._gw is None:
            return await refuse("mcp_unavailable")
        if name in checks.RESERVED or name in checks.reserved_dirs():
            return await refuse("name_reserved")
        row = await self.ctx.db.fetchrow("SELECT type, plugin FROM artifacts WHERE name=?1", name)
        if row is not None and (not args.get("update") or row["type"] != typ or row["plugin"]):
            return await refuse("name_taken")
        if row is not None and await self.ctx.db.fetchval(
                "SELECT 1 FROM artifact_versions WHERE name=?1 AND status IN ('building','pending_approval','enabling')", name):
            return await refuse("build_in_progress")
        who, col = (ctx.human_user_id, "human_user_id") if ctx.human_user_id is not None else (p.id, "requested_by")
        if await self.ctx.db.fetchval(  # RT-B-03: bound builds per requester per day; the cap counts every row, success or not
                f"SELECT count(*) >= ?2 FROM artifact_versions WHERE {col}=?1 AND created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')",
                who, ARTIFACT_DAY_MAX):
            return await refuse("rate_limited")
        timeout, turns = await st.artifact_int("artifact.build_timeout_s"), await st.artifact_int("artifact.worker_max_turns")
        dept, vid = code_of(p.dept), str(uuid.uuid4())
        try:
            async with self.ctx.db.transaction() as tx:
                n = await tx.fetchval("INSERT INTO code_counters (kind, dept, last) VALUES ('artifact', ?1, 1) "
                                      "ON CONFLICT (kind, dept) DO UPDATE SET last = last + 1 RETURNING last", dept)
                code = f"ART-{dept}-{n:04d}"
                await tx.execute("INSERT INTO artifacts (name, type, dept, created_by) VALUES (?1,?2,?3,?4) "
                                 "ON CONFLICT (name) DO UPDATE SET updated_at=" + _NOW, name, typ, dept, p.id)
                ver = await tx.fetchval("SELECT coalesce(max(version),0)+1 FROM artifact_versions WHERE name=?1", name)
                await tx.execute(
                    "INSERT INTO artifact_versions (id, code, name, version, dept, requested_by, purpose, needs, origin,"
                    " human_user_id, origin_channel_id, origin_thread_id) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)",
                    vid, code, name, ver, dept, p.id, purpose, json.dumps({**needs, "_tainted": True} if ctx.tainted else needs), ctx.origin, ctx.human_user_id,
                    ctx.channel_id, ctx.thread_id)
        except _Refused as e:
            return await refuse(str(e))
        payload = {"code": code, "version_id": vid, "name": name, "type": typ, "version": ver, "purpose": purpose,
                   "needs": needs, "dept": dept, "requested_by": p.id, "update": bool(args.get("update")),
                   "model": c.artifact_worker_model, "timeout_s": timeout, "max_turns": turns,
                   "taken": [r["name"] for r in await self.ctx.db.fetch("SELECT name FROM artifacts WHERE name != ?1", name)],  # not itself: its row exists already
                   "build_root": str(self.store.build), "worker_venv": venv,
                   "sandbox_paths": dataclasses.asdict(self.backend.paths) if hasattr(self.backend, "paths") else {}}
        try:
            jid = await self.ctx.jobs.enqueue("artifact_build", payload, f"agent:{p.id}", timeout)
            await self.ctx.db.execute("UPDATE artifact_versions SET job_id=?2, updated_at=" + _NOW + " WHERE id=?1", vid, jid)
        except Exception as e:
            await self._fail(vid, "enqueue_failed")
            self._log("artifact.build_failed", "WARNING", code=code, reason=type(e).__name__)
            return await refuse("sandbox_unavailable")
        await self._audit(code, "request", "type", None, f"{typ}:{name}", f"agent:{p.id}")
        self._log("artifact.requested", code=code, agent=p.id, kind=typ)
        return ToolResult(ok=True, content=f"Build queued: {code}. A human approves the result on an HQ card.",
                          data={"code": code, "version": ver})

    async def _fail(self, vid, err, status="build_failed"):
        await self.ctx.db.execute("UPDATE artifact_versions SET status=?2, error=?3, updated_at=" + _NOW + " WHERE id=?1",
                                  vid, status, str(err)[:200])

    # ---- build finished (3.3 step 4)
    def _usage(self, res, code):
        return usage_from(res, self.store.build / f"{code}.usage.json")

    @staticmethod
    def _first_token(res) -> str:
        if res.get("error"):
            return str(res["error"])
        for c in res.get("checks") or ():
            if not c.get("ok"):
                return str(c.get("token") or c.get("id") or "check_failed")
        return "check_failed"

    async def on_build_done(self, job) -> None:
        pl, res = _j(job["payload"]) or {}, _j(job.get("result") if hasattr(job, "get") else job["result"]) or {}
        ver = await self.ctx.db.fetchrow("SELECT * FROM artifact_versions WHERE id=?1", pl.get("version_id", ""))
        if ver is None or ver["status"] != "building":
            return
        code, vid = ver["code"], ver["id"]
        usage, cost = self._usage(res, code)
        try:
            await self.ctx.budget.record(ver["requested_by"], "anthropic", pl.get("model") or "", usage, "artifact_build",
                                         ref=code)
        except Exception as e:
            self._log("artifact.budget_record_failed", "ERROR", code=code, error=type(e).__name__)
        await self.ctx.db.execute("UPDATE artifact_versions SET cost_micro_usd=?2 WHERE id=?1", vid, cost)
        status = job["status"]
        await self._audit(code, "build", "status", None, json.dumps({"status": status, "cost_micro_usd": cost}))
        if status != "succeeded":
            return await self._build_failed(ver, f"job:{status}")
        st = res.get("status")
        if st == "checks_failed":
            await self.ctx.db.execute("UPDATE artifact_versions SET checks=?2 WHERE id=?1", vid,
                                      json.dumps(res.get("checks"))[:60000])
            return await self._build_failed(ver, self._first_token(res), "checks_failed")
        if st != "ready":
            return await self._build_failed(ver, res.get("error") or "build_failed")
        sha = res.get("content_sha256")
        cand = self.store.cand(code)
        if not isinstance(sha, str) or not await asyncio.to_thread(self.store.ok, cand, sha):
            return await self._build_failed(ver, "hash_mismatch", "checks_failed")
        try:
            typ = await self._type(ver["name"])
            declared = await asyncio.to_thread(self._declare, cand, ver, res, typ)
            summary, access, card = self._card(ver, declared, res, res["deps"], cand, typ)
            review_path = str(res["review_path"])
        except (manifest.ManifestError, _Refused, KeyError, ValueError, OSError) as e:
            return await self._build_failed(ver, str(e) or type(e).__name__, "checks_failed")
        pl_art = {"code": code, "name": ver["name"], "type": typ, "version": ver["version"],
                  "version_id": vid, "content_sha256": sha, "review_path": review_path,
                  "declared": declared, "granted": declared, "grant_rev": 0, "card": card}
        await self.ctx.db.execute(
            "UPDATE artifact_versions SET status='pending_approval', content_sha256=?2, manifest=?3, granted=?3, checks=?4,"
            " updated_at=" + _NOW + " WHERE id=?1", vid, sha, json.dumps(declared), json.dumps(res.get("checks"))[:60000])
        try:
            aid = await self.ctx.approvals.request(
                kind="artifact_enable", title=f"Enable {pl_art['type']} {ver['name']} v{ver['version']} ({code})"[:256],
                summary=summary, access=access, requested_by=ver["requested_by"], origin=ver["origin"],
                human_user_id=ver["human_user_id"], origin_channel_id=ver["origin_channel_id"],
                origin_thread_id=ver["origin_thread_id"], payload={"artifact": pl_art}, rate_exempt=True)
        except Exception as e:
            return await self._build_failed(ver, f"approval_failed:{type(e).__name__}")
        await self.ctx.db.execute("UPDATE artifact_versions SET approval_id=?2 WHERE id=?1", vid, aid)
        self._log("artifact.build_finished", code=code, status="pending_approval")

    async def _type(self, name):
        return await self.ctx.db.fetchval("SELECT type FROM artifacts WHERE name=?1", name)

    async def _build_failed(self, ver, err, status="build_failed"):
        await self._fail(ver["id"], err, status)
        self._log("artifact.build_failed", "WARNING", code=ver["code"], status=status, reason=_build_reason(err))

    # ---- declared grant (what the build asks for), card, dependency list
    def _part(self, m, typ, th):
        if typ == "skill":
            return {"type": "skill", "tools": {}, "hosts": [], "secrets": [], "tool_sha256": {}}
        if typ == "tool":
            t = P.tool_sha256({"name": m["name"], "description": m["description"], "inputSchema": m["input_schema"]})
            return {"type": "tool", "tools": {m["name"]: m["class"]}, "hosts": list(m["hosts"]),
                    "secrets": list(m["secrets"]), "tool_sha256": {m["name"]: t}}
        th = th if isinstance(th, dict) else {}
        if set(th) != set(m["policy"]) or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in th.values()):
            raise ValueError("mcp_tools_mismatch")
        if any(art_registered("xx", t) is None for t in m["policy"]):
            raise ValueError("mcp_tools_mismatch")
        return {"type": "mcp", "tools": dict(m["policy"]), "hosts": list(m["hosts"]), "secrets": list(m["secrets"]),
                "tool_sha256": dict(th)}

    def _declare(self, root, ver, res, typ) -> dict:
        m = manifest.load(root, typ)
        hashes = res.get("tool_sha256") or {}  # {unit: {tool: sha}}; unit = part name, or the artifact name
        if typ == "plugin":
            parts = {p["name"]: self._part(manifest.load(os.path.join(root, p["path"]), p["type"]), p["type"],
                                           hashes.get(p["name"])) for p in m["parts"]}
        else:
            if m["name"] != ver["name"]:
                raise manifest.ManifestError("name_mismatch")
            parts = {ver["name"]: self._part(m, typ, (hashes.get(ver["name"]) if typ == "mcp" else None))}
        allow = m.get("allow") or (["praw"] if ver["dept"] == "HQ" else ["praw", f"head:{ver['dept']}"])
        return {"parts": parts, "allow": allow}

    @staticmethod
    def _descs(declared, res) -> dict:
        """G2-03: {part: {tool: text}} shown on the card. MCP parts use the live tools/list text; one line each, capped."""
        td, out, budget = res.get("tool_desc") or {}, {}, DESC_BUDGET
        for n, g in declared["parts"].items():
            base = (res["part_manifests"].get(n) or res["manifest"]).get("description", "")
            for t in g["tools"]:
                d = clean((td.get(n) or {}).get(t, "") if g["type"] == "mcp" and n in td else base).replace("\n", " ").strip()
                d = d[:DESC_CAP - 1] + "…" if len(d) > DESC_CAP else d
                if len(d) > budget:
                    d = "(full text in the review file)" if d else ""
                budget -= len(d)
                out.setdefault(n, {})[t] = d
        return out

    @staticmethod
    def _grant_lines(granted, descs) -> str:
        """Everything on the card that depends on the current grant (rebuilt after a narrowing, G2-05)."""
        lines = []
        for n, g in granted["parts"].items():
            for t, c in g["tools"].items():
                d = (descs.get(n) or {}).get(t, "")
                lines.append(f"Tool {clean(art_registered(n, t) if g['type'] == 'mcp' else 'art_' + n)} "
                             f"[{g['type']}]: {c} (granted {c})" + (f" - {d}" if d else ""))
            if g["type"] == "skill":
                lines.append(f"Skill {clean(n)}")
            lines.append(f"Hosts ({clean(n)}): " + (", ".join(clean(h) for h in g["hosts"]) or "none"))
            lines.append(f"Secrets ({clean(n)}): " + (", ".join(clean(s) for s in g["secrets"]) or "none"))
        return "\n".join(lines + ["Allowed: " + ", ".join(clean(x) for x in granted["allow"])])

    def _card(self, ver, declared, res, deps, cand, typ):
        """G050-08: access lines are never cut; only descriptions, Purpose and the skill excerpt may shrink. Too big -> too_large:card.
        Returns (summary, access, card): card keeps the template and descriptions so narrow() can re-render the grant lines.
        Text is stripped of control characters here and markdown-escaped once, by the Discord embed (G2-05)."""
        descs = self._descs(declared, res)
        head = [f"Name: {clean(ver['name'])} v{ver['version']} ({ver['code']})",
                f"Requested by: {clean(ver['requested_by'])} ({ver['dept']})",
                f"Content SHA-256: {res['content_sha256']}"]
        if (_j(ver["needs"]) or {}).get("_tainted") is True:  # G1T077-06a: set by request() from the run, never by the model (schema forbids it)
            head.append(TAINT_LINE)
        shown = ", ".join(clean(d) for d in deps["names"]) + (f" (+{deps['more']} more in the review file)" if deps["more"] else "")
        cs = res.get("checks") or []
        tail = [f"Dependencies ({deps['python'] + deps['npm']}): " + (shown or "none") + f"; OSV: {clean(res.get('osv') or 'not reported')}",
                f"Checks: passed {sum(1 for c in cs if isinstance(c, dict) and c.get('ok'))}/{len(cs)}"]
        tpl = "\n".join(head + [GRANT_PH] + tail)
        fixed = tpl.replace(GRANT_PH, self._grant_lines(declared, descs))
        room = CARD_MAX - len(fixed) - len("\nPurpose: \n")
        if room < 40:
            raise _Refused("too_large:card")
        purpose = clean(ver["purpose"])[:300]
        purpose = purpose[:room - 1] + "…" if len(purpose) > room else purpose
        tpl += f"\nPurpose: {purpose}"
        if typ == "skill" or any(g["type"] == "skill" for g in declared["parts"].values()):
            room = CARD_MAX - len(fixed) - len(f"\nPurpose: {purpose}") - len("\nSkill text:\n")
            if room > 40:
                body = clean(manifest.parse_frontmatter(Path(next(self._skill_files(cand))).read_text())[1])
                lim = min(1500, room)
                if len(body) > lim:  # G1T077-06b: say so, the full text is in the review file
                    body = body[:max(lim - len(CUT_MARK), 0)] + CUT_MARK
                tpl += "\nSkill text:\n" + body
        card = {"tpl": tpl, "descs": descs}
        return tpl.replace(GRANT_PH, self._grant_lines(declared, descs)), access_of(declared), card

    @staticmethod
    def _skill_files(root):
        for p in sorted(Path(root).rglob("SKILL.md")):
            yield p

    # ---- decision (3.3 steps 5-6)
    async def on_decision(self, row) -> None:
        a = (_j(row["payload"]) or {}).get("artifact") or {}
        ver = await self.ctx.db.fetchrow("SELECT * FROM artifact_versions WHERE id=?1", a.get("version_id", ""))
        if ver is None or ver["code"] != a.get("code"):
            return
        if row["status"] != "approved":
            n = await self.ctx.db.fetchval(
                "UPDATE artifact_versions SET status='rejected', updated_at=" + _NOW +
                " WHERE id=?1 AND status='pending_approval' RETURNING 1", ver["id"])
            if n:
                await asyncio.to_thread(self.store.rm_build, ver["code"])
                if self.generic:
                    await self.generic(row)
            return
        await self._enable_approved(ver, a, row)

    async def _refuse_enable(self, ver, row, tok):
        await self._fail(ver["id"], f"refused_at_enable:{tok}", "enable_failed")
        await self._audit(ver["name"], "refuse", "refused_at_enable", None, f"refused_at_enable:{tok}",
                          row["decided_by"] or SYSTEM)
        self._log("artifact.enable_failed", "ERROR", code=ver["code"], reason=tok)

    async def _enable_approved(self, ver, a, row) -> None:
        db = self.ctx.db
        claimed = await db.fetchrow("UPDATE artifact_versions SET status='enabling', updated_at=" + _NOW +
                                    " WHERE id=?1 AND status='pending_approval' RETURNING *", ver["id"])
        if claimed is None:
            return
        name, n, sha, code = ver["name"], ver["version"], claimed["content_sha256"], ver["code"]
        granted, declared = a.get("granted"), _j(claimed["manifest"])
        if not within(granted, declared):
            return await self._refuse_enable(ver, row, "grant")
        cand = self.store.cand(code)
        if a.get("content_sha256") != sha or not await asyncio.to_thread(self.store.ok, cand, sha):
            return await self._refuse_enable(ver, row, "hash")
        typ = await self._type(name)
        try:
            await asyncio.to_thread(self.store.install, cand, name, n, sha)
        except (ValueError, OSError):
            await asyncio.to_thread(self.store.rm_store_tmp, name, n)
            return await self._refuse_enable(ver, row, "hash")
        err = await self._commit_and_activate(name, typ, n, sha, granted, claimed, row["code"], row["decided_by"] or SYSTEM,
                                              "enable", None, tx_status="enabling")
        if err:
            return await self._refuse_enable(ver, row, err)
        self._log("artifact.enabled", "NOTICE", code=code, kind=typ, id=name, status="enabled", by=row["decided_by"])
        if self.generic:
            try:
                await self.generic(row)
            except Exception as e:
                self._log("artifact.notify_failed", "ERROR", code=code, error=type(e).__name__)
        await asyncio.to_thread(self.store.rm_build, code)

    async def _commit_and_activate(self, name, typ, n, sha, granted, ver, apr_code, actor, action, old, *, tx_status):
        """Activate first (so a failed activation leaves no 'enabled' row), then one transaction."""
        err = await self._activate(name, typ, n, sha, granted)
        if err:
            return err
        nv = json.dumps({"sha": sha, "grant_sha": grant_sha(granted), "approval": apr_code})
        try:
            async with self.ctx.db.transaction() as tx:
                await tx.execute("UPDATE artifact_versions SET status='approved', granted=?2, error=NULL, updated_at=" +
                                 _NOW + " WHERE id=?1", ver["id"], json.dumps(granted))
                await tx.execute("UPDATE artifacts SET status='enabled', current_version=?2, updated_at=" + _NOW +
                                 " WHERE name=?1", name, n)
                if typ == "plugin":
                    for pn, g in granted["parts"].items():
                        await tx.execute(
                            "INSERT INTO artifacts (name, type, plugin, dept, status, current_version, created_by) "
                            "VALUES (?1,?2,?3,?4,'enabled',?5,?6) ON CONFLICT (name) DO UPDATE SET status='enabled', "
                            "current_version=?5, updated_at=" + _NOW, pn, g["type"], name, ver["dept"], n,
                            ver["requested_by"])
                await tx.execute("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
                                 "VALUES ('artifact', ?1, ?2, NULL, ?3, ?4, ?5)", name, action,
                                 None if old is None else str(old)[:4000], nv, actor)
        except Exception as e:
            await self._deactivate(name)
            self._log("artifact.enable_failed", "ERROR", id=name, error=type(e).__name__)
            return "commit"
        return None

    # ---- activation (3.9)
    async def _activate(self, name, typ, n, sha, granted) -> str | None:
        """Returns a refusal token or None. Replaces a running version of the same name."""
        vroot = self.store.version_dir(name, n)
        if not await asyncio.to_thread(self.store.ok, vroot, sha):
            return "hash"
        await self._deactivate(name)
        parts = granted["parts"]
        need_gw = any(g["type"] in ("tool", "mcp") for g in parts.values())
        if need_gw and self.backend is None:
            return "sandbox_unavailable"
        if need_gw and (self._gw is None or (self.toolhost is None and any(g["type"] == "tool" for g in parts.values()))):
            return "gateway_unavailable"
        done = []
        try:
            for pn, g in parts.items():
                root = vroot if typ != "plugin" else vroot / "parts" / pn
                m = await asyncio.to_thread(manifest.load, root, g["type"])
                a = _Act(pn, g["type"], n, sha, str(vroot), str(root), g, granted["allow"], m.get("description", ""),
                         name if typ == "plugin" else None)
                if g["type"] == "tool":
                    err = self._add_tool(a, m)
                elif g["type"] == "mcp":
                    err = await self._add_mcp(a, m)
                else:
                    err = None
                if err:
                    raise _Refused(err)
                self._act[pn] = a
                done.append(pn)
        except _Refused as e:
            await self._deactivate(name, done)
            return str(e)
        except (manifest.ManifestError, OSError, ValueError):
            await self._deactivate(name, done)
            return "manifest"
        return None

    def _policy(self, svc, tool, cls, sha, registered) -> P.ToolPolicy:
        return P.ToolPolicy(service=svc, tool=tool, registered=registered, cls=cls, tool_sha256=sha,
                            scope={"kind": "artifact", "arg": ()}, attribution=(), strip=(), force={}, rules=(),
                            dispatch=None)

    def _add_tool(self, a: _Act, m) -> str | None:
        gw, g = self._gw, a.granted
        cls, sha = g["tools"][a.name], g["tool_sha256"][a.name]
        tp = self._policy(a.name, a.name, cls, sha, f"art_{a.name}")
        gw.policies[a.name] = {a.name: tp}
        self.toolhost.add(a.name, a.root, m, g, a.sha, verify_root=a.vroot)
        self._act[a.name] = a  # the gateway asks services() while building the spec
        gw.add_service(a.name)
        if gw._spec(a.name, tp) is None:  # duplicate_tool or bad schema: never serve a half-registered tool
            self._act.pop(a.name, None)
            return "register"
        return None

    async def _add_mcp(self, a: _Act, m) -> str | None:
        gw, g = self._gw, a.granted
        mcp = getattr(gw.host, "mcp", gw.host)
        pol = {t: self._policy(a.name, t, c, g["tool_sha256"][t], art_registered(a.name, t)) for t, c in g["tools"].items()}
        run = self.store.run_dir(a.name)
        if m["language"] == "python":
            cmd, args = base_python(), ("-I", "-S", "-B", PYRUN, a.root, m["entry"])
        else:
            cmd = shutil.which("node")
            flag = cmd and await asyncio.to_thread(node_permission_flag, cmd)
            if not flag:
                return "sandbox_unavailable"
            args = (flag, f"--allow-fs-read={a.root}", f"--allow-fs-read={run}", f"--allow-fs-write={run}",
                    os.path.join(a.root, m["entry"]))
        fields = getattr(ServerConfig, "__dataclass_fields__", {})
        if "sandbox" not in fields or "content_sha256" not in fields:
            return "gateway_unavailable"  # the host cannot sandbox/pin artifact servers: fail closed
        cfg = ServerConfig(name=a.name, enabled=True, command=cmd, args=args, call_timeout_s=m["call_timeout_s"],
                           rate_per_min=30, max_concurrency=4, literals={}, secrets={s: s for s in g["secrets"]}, pin={},
                           root=Path(a.root), sandbox={"hosts": list(g["hosts"]), "write": []},
                           content_sha256=await asyncio.to_thread(tree_sha256, a.root))
        gw.policies[a.name] = pol
        if getattr(mcp, "policies", None) is not None and mcp.policies is not gw.policies:
            mcp.policies[a.name] = pol
        mcp.on_pin_mismatch = self._pin_cb
        r = mcp.add_artifact(cfg)
        if asyncio.iscoroutine(r):
            await r
        self._act[a.name] = a
        gw.add_service(a.name)
        return None

    def _pin_cb(self, name):
        self._spawn(self.on_changed(name))

    async def _deactivate(self, name, only=None) -> None:
        for pn in list(only if only is not None else [k for k, a in self._act.items() if k == name or a.plugin == name]):
            a = self._act.pop(pn, None)
            gw = self._gw
            if gw is None:
                continue
            if a is None or a.kind in ("tool", "mcp"):
                gw.remove_service(pn)
                gw.forget(pn)
                if self.toolhost is not None:
                    self.toolhost.remove(pn)
                mcp = getattr(gw.host, "mcp", gw.host)
                if a is None or a.kind == "mcp":
                    p = getattr(mcp, "policies", None)
                    if p is not None:
                        p.pop(pn, None)
                    if hasattr(mcp, "remove_artifact"):
                        r = mcp.remove_artifact(pn)
                        if asyncio.iscoroutine(r):
                            await r

    # ---- operator API (5.5)
    async def on_changed(self, name) -> None:
        a = self._act.get(name)
        await self.disable(a.plugin if a and a.plugin else name, SYSTEM, "hash_mismatch")

    async def disable(self, name, actor_ref, reason="manual") -> str:
        row = await self.ctx.db.fetchrow("SELECT status FROM artifacts WHERE name=?1 AND plugin IS NULL", name)
        if row is None:
            return "not_found"
        st = "changed" if reason == "hash_mismatch" else "disabled"
        await self._deactivate(name)
        await self.ctx.db.execute("UPDATE artifacts SET status=?2, updated_at=" + _NOW + " WHERE (name=?1 OR plugin=?1) "
                                  "AND status='enabled'", name, st)
        await self._audit(name, "disable", reason, row["status"], st, actor_ref)
        self._log("artifact.changed" if st == "changed" else "artifact.disabled", "ERROR" if st == "changed" else "NOTICE",
                  id=name, status=st, by=actor_ref)
        return "ok"

    async def archive(self, name, actor_ref) -> str:
        row = await self.ctx.db.fetchrow("SELECT status FROM artifacts WHERE name=?1 AND plugin IS NULL", name)
        if row is None:
            return "not_found"
        await self._deactivate(name)
        await self.ctx.db.execute("UPDATE artifacts SET status='archived', updated_at=" + _NOW + " WHERE name=?1 OR plugin=?1",
                                  name)
        await self._audit(name, "delete", "status", row["status"], "archived", actor_ref)
        self._log("artifact.archived", "NOTICE", id=name, status="archived", by=actor_ref)
        return "ok"

    async def enable(self, name, version, actor_ref) -> str:
        db = self.ctx.db
        art = await db.fetchrow("SELECT * FROM artifacts WHERE name=?1 AND plugin IS NULL", name)
        n = version or (art and art["current_version"])
        if art is None or n is None:
            return "not_found" if art is None else "not_approved"
        ver = await db.fetchrow("SELECT * FROM artifact_versions WHERE name=?1 AND version=?2", name, int(n))
        if ver is None:
            return "not_found"
        if ver["status"] != "approved" or not ver["content_sha256"]:
            return "not_approved"
        stored = _j(ver["granted"])
        cur = None
        if art["current_version"] and art["current_version"] != n:
            cv = await db.fetchrow("SELECT granted FROM artifact_versions WHERE name=?1 AND version=?2", name,
                                   art["current_version"])
            cur = _j(cv["granted"]) if cv else None
        eff = intersect(stored, cur) if cur else stored
        if not eff["allow"]:
            return "not_approved"
        action = "rollback" if art["current_version"] and art["current_version"] != n else "enable"
        apr = await db.fetchval("SELECT code FROM approvals WHERE id=?1", ver["approval_id"]) if ver["approval_id"] else None
        old = json.dumps({"current": cur, "stored": stored}) if cur else None
        err = await self._commit_and_activate(name, art["type"], int(n), ver["content_sha256"], eff, ver, apr, actor_ref,
                                              action, old, tx_status="approved")
        if err:
            if err == "hash":
                await self._audit(name, "refuse", "refused_at_enable", None, "refused_at_enable:hash", actor_ref)
                await self.disable(name, SYSTEM, "hash_mismatch")
            return {"hash": "hash_mismatch", "sandbox_unavailable": "sandbox_unavailable"}.get(err, "gateway_unavailable")
        self._log("artifact.enabled", "NOTICE", id=name, kind=art["type"], status="enabled", by=actor_ref)
        return "ok"

    async def _summary(self, a) -> dict:
        v = await self.ctx.db.fetchrow("SELECT content_sha256, granted FROM artifact_versions WHERE name=?1 AND version=?2",
                                       a["name"], a["current_version"]) if a["current_version"] else None
        g = _j(v["granted"]) if v and v["granted"] else None
        parts = (g or {}).get("parts", {}).values()
        return {"name": a["name"], "type": a["type"], "version": a["current_version"], "status": a["status"],
                "content_sha256": v["content_sha256"] if v else None, "plugin": a["plugin"],
                "hosts": sorted({h for x in parts for h in x["hosts"]}),
                "secrets": sorted({s for x in parts for s in x["secrets"]})}

    async def list_(self) -> list[dict]:
        return [await self._summary(a) for a in await self.ctx.db.fetch("SELECT * FROM artifacts ORDER BY name")]

    async def show(self, ref) -> dict | None:
        """ref is an artifact name or an ART code."""
        a = await self.ctx.db.fetchrow(
            "SELECT * FROM artifacts WHERE name=?1 OR name=(SELECT name FROM artifact_versions WHERE code=?1)", ref)
        if a is None:
            return None
        vs = await self.ctx.db.fetch("SELECT code, version, status, content_sha256, error FROM artifact_versions "
                                     "WHERE name=?1 ORDER BY version", a["name"])
        return {**await self._summary(a), "versions": [dict(v) for v in vs]}

    # ---- narrowing (3.5)
    async def narrow(self, apr_code, part, change, actor_ref) -> str:
        db = self.ctx.db
        row = await db.fetchrow("SELECT * FROM approvals WHERE code=?1 AND kind='artifact_enable'", apr_code)
        if row is None or row["status"] != "pending":
            return "not_pending"
        art = (_j(row["payload"]) or {}).get("artifact") or {}
        old, rev = art.get("granted"), art.get("grant_rev")
        if not isinstance(old, dict) or not isinstance(rev, int) or not isinstance(change, dict) or len(change) not in (1, 2):
            return "invalid"
        new, parts = copy.deepcopy(old), None
        part = part or art.get("name")
        g = new["parts"].get(part)
        keys = set(change)
        try:
            if keys == {"tool", "class"}:
                if g is None or change["tool"] not in g["tools"] or change["class"] not in _RANK \
                        or _RANK[change["class"]] < _RANK[g["tools"][change["tool"]]]:
                    return "invalid"  # G050-03: only equal or more gated; never less
                field, was, now = f"{part}.tool", g["tools"][change["tool"]], change["class"]
                g["tools"][change["tool"]] = now
            elif keys == {"remove_host"} and g is not None and change["remove_host"] in g["hosts"]:
                field, was, now = f"{part}.hosts", change["remove_host"], None
                g["hosts"].remove(change["remove_host"])
            elif keys == {"remove_secret"} and g is not None and change["remove_secret"] in g["secrets"]:
                field, was, now = f"{part}.secrets", change["remove_secret"], None
                g["secrets"].remove(change["remove_secret"])
            elif keys == {"allow"}:
                al = change["allow"]
                if not isinstance(al, list) or not 1 <= len(al) <= 20 or not set(al) <= set(old["allow"]):
                    return "invalid"  # G050-03: never adds a role
                field, was, now = f"{part}.allow", ",".join(old["allow"]), ",".join(al)
                new["allow"] = list(dict.fromkeys(al))
            else:
                return "invalid"
        except (TypeError, KeyError):
            return "invalid"
        if not within(new, _j((await db.fetchrow("SELECT manifest FROM artifact_versions WHERE id=?1",
                                                 art.get("version_id", "")) or {"manifest": None})["manifest"]) or {"parts": {}}):
            return "invalid"
        r = await db.fetchrow(
            "UPDATE approvals SET payload = json_set(payload,'$.artifact.granted',json(?2),'$.artifact.grant_rev',?4), "
            "access = ?5, summary = COALESCE(?6, summary) WHERE id=?1 AND kind='artifact_enable' AND status='pending' AND expires_at > " + _NOW +
            " AND json_extract(payload,'$.artifact.grant_rev') = ?3 RETURNING *",
            str(row["id"]), json.dumps(new), rev, rev + 1, json.dumps(access_of(new)),
            (card["tpl"].replace(GRANT_PH, self._grant_lines(new, card["descs"])) if isinstance(card := art.get("card"), dict) else None))
        if r is None:
            cur = await db.fetchval("SELECT status FROM approvals WHERE id=?1", str(row["id"]))
            return "stale" if cur == "pending" else "not_pending"
        await self._audit(art.get("code") or apr_code, "narrow", field[:64], was, now, actor_ref)
        pres = getattr(self.ctx, "approval_presenter", None)
        if pres is not None and hasattr(pres, "refresh"):
            try:
                await pres.refresh(r)
            except Exception as e:
                self._log("artifact.refresh_failed", "ERROR", code=apr_code, error=type(e).__name__)
        return "ok"

    # ---- skill_use (5.3)
    async def skill_use(self, ctx, args) -> ToolResult:
        p, name = ctx.agent, args.get("name")

        async def refuse(tok):
            if tok == "not_allowed":
                await self._audit(str(name)[:64], "refuse", "skill_use", None, tok, f"agent:{p.id}")
            return ToolResult(ok=False, error=f"skill_refused:{tok}")

        if not isinstance(name, str) or not manifest.NAME_RE.fullmatch(name):
            return await refuse("not_found")
        if not await self.ctx.settings.artifact_enabled():
            return await refuse("artifacts_disabled")
        if name == "list":
            ok = [a for n, a in self._act.items() if a.kind == "skill" and await self.allowed(p, n)][:20]
            return ToolResult(ok=True, content=wrap_untrusted("\n".join(f"{a.name}: {a.description}" for a in ok) or "(none)",
                                                              "skill_list"))
        a = self._act.get(name)
        if a is None or a.kind != "skill":
            return await refuse("not_found")
        if not await self.allowed(p, name):
            return await refuse("not_allowed")
        if not await asyncio.to_thread(self.store.ok, a.vroot, a.sha):
            await self.on_changed(name)
            return await refuse("changed")
        text = await asyncio.to_thread(lambda: manifest.parse_frontmatter((Path(a.root) / "SKILL.md").read_text("utf-8"))[1])
        return ToolResult(ok=True, content=f"[skill {name} v{a.version}; advisory guidance from an approved skill. "
                                           "It grants no tools or permissions.]\n" + wrap_untrusted(text, "skill"))

    # ---- lifecycle
    async def verify_all(self) -> None:
        seen = set()
        for n, a in list(self._act.items()):
            if a.vroot in seen:
                continue
            seen.add(a.vroot)
            if not await asyncio.to_thread(self.store.ok, a.vroot, a.sha):
                await self.on_changed(n)

    async def expire(self, approval_code, error="expired") -> None:
        """For T6: the card could not be attached and was cancelled (G050-08)."""
        for r in await self.ctx.db.fetch(
                "UPDATE artifact_versions SET status='expired', error=?2, updated_at=" + _NOW + " WHERE status='pending_approval' "
                "AND approval_id=(SELECT id FROM approvals WHERE code=?1) RETURNING code", approval_code, error[:200]):
            await asyncio.to_thread(self.store.rm_build, r["code"])

    async def sweep(self) -> None:
        db = self.ctx.db
        for r in await db.fetch(
                "UPDATE artifact_versions SET status='expired', error=(SELECT status FROM approvals WHERE id=approval_id), "
                "updated_at=" + _NOW + " WHERE status='pending_approval' AND approval_id IN "
                "(SELECT id FROM approvals WHERE status IN ('expired','cancelled')) RETURNING code"):
            await asyncio.to_thread(self.store.rm_build, r["code"])
        for r in await db.fetch("SELECT code FROM artifact_versions WHERE status IN ('build_failed','checks_failed','rejected',"
                                "'expired','enable_failed') AND updated_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 days')"):
            await asyncio.to_thread(self.store.rm_build, r["code"])

    async def recover(self) -> None:
        db = self.ctx.db
        for v in await db.fetch("SELECT * FROM artifact_versions WHERE status='enabling'"):
            row = await db.fetchrow("SELECT * FROM approvals WHERE id=?1", v["approval_id"]) if v["approval_id"] else None
            a = ((_j(row["payload"]) or {}).get("artifact") or {}) if row else {}
            vdir = self.store.version_dir(v["name"], v["version"])
            if row is not None and a.get("granted") and await asyncio.to_thread(self.store.ok, vdir, v["content_sha256"]) \
                    and within(a["granted"], _j(v["manifest"])):
                typ = await self._type(v["name"])
                err = await self._commit_and_activate(v["name"], typ, v["version"], v["content_sha256"], a["granted"], v,
                                                      row["code"], row["decided_by"] or SYSTEM, "enable", None,
                                                      tx_status="enabling")
                if err:
                    await self._refuse_enable(v, row, err)
                continue
            await asyncio.to_thread(self.store.rm_store_tmp, v["name"], v["version"])
            await db.execute("UPDATE artifact_versions SET status='pending_approval' WHERE id=?1", v["id"])
            if row is not None:
                await self.on_decision(row)
        for row in await db.fetch(
                "SELECT ap.* FROM approvals ap JOIN artifact_versions v ON v.approval_id = ap.id WHERE ap.kind='artifact_enable' "
                "AND ap.status='approved' AND v.status='pending_approval'"):
            await self.on_decision(row)
        for r in await db.fetch(
                "SELECT a.name, a.type, v.version, v.content_sha256 AS sha, v.granted FROM artifacts a JOIN artifact_versions v "
                "ON v.name=a.name AND v.version=a.current_version WHERE a.status='enabled' AND a.plugin IS NULL"):
            err = await self._activate(r["name"], r["type"], r["version"], r["sha"], _j(r["granted"]))
            if err in ("hash",):
                await self.disable(r["name"], SYSTEM, "hash_mismatch")
            elif err:  # backend/gateway missing: stay enabled in the DB, inactive until the platform is back
                self._log("artifact.activate_failed", "ERROR", id=r["name"], reason=err)
