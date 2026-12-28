"""BuiltinTools: offer, access, handler wrapper and the helpers every built-in tool uses (TASK-061, spec 3, 5.1, 5.8).

WAVE-4 TOOL CONTRACT (a tool is one file `tools/<cat>/tool.py`; the loader imports it by the explicit map in loader.py)
  SPEC = {"name", "description", "parameters", "class": "read"|"write", "timeout_s": <=130, "setting": "tools.<x>.enabled",
          optional "needs_human_trigger": True (cmd: required), optional "sandbox": False (skip the backend check: analysis_code),
          optional "slots": 1..4 (per-tool concurrency, acquired after the class slot, `busy` after 10 s)}
  async def run(args: dict, env) -> ToolResult
  `args` is already schema-validated by the registry. `env = SimpleNamespace(tctx, app, svc)`:
    env.tctx  ToolContext: .agent (Persona), .run_id, .attachments (AttachmentRef tuple), .urls (set of normalized human-chat
              URLs, add links you return), .tainted, .trigger, .human_actor
    env.app   AppContext (db, settings, budget, providers, config, mcp, log)
    env.svc   this object. Before `run` the wrapper already did: allowed -> tool_enabled -> backend -> approver (needs_human_trigger)
              -> concurrency slot (4 read, 2 write; `busy` after 10 s). After `run` it sets tctx.tainted unless engine.untainted(name). Return
              ToolResult(ok, content=wrap_untrusted(text, "<source>"), error=<token>); or `raise ToolErr("<token>")` anywhere.
              Never put exception text, URLs, file text or filenames in a token or log line (hash/len only, spec 5.8).
  Helpers (all raise ToolErr(token) on refusal):
    svc.pick_source(args, path_required=True) -> ("url", u) | ("attachment", "a3") | ("library", "F00042") | ("workspace", (code, rel_path))   [invalid_source]
    with svc.rundir(work=False) as rd:   # rd.root/.dl/.home/.tmp[/.work]; deleted evict-first in finally
    await svc.fetch(env.tctx, rd, source, max_bytes=, accept=) -> dict   # D8 provenance (url_not_in_chat), attachment lookup
        # (attachment_not_found, too_large), fetch child + public proxy; body in rd.dl/body; dict has final_url, content_type, bytes
    svc.read_body(rd, cap) -> bytes                 # fd-safe host read of rd.dl/body (fetch_failed when refused)
    await svc.workspace_tree(env.tctx, code) -> str # <CODE>.wt; workspace_not_allowed|workspace_not_found|workspace_busy
    svc.rel_path(p) -> str                          # bad_path rules of spec 3.3
    await svc.parse(rd, tool_dir, kind, inp, extra=None, read=(rd.dl,), timeout=30, cpu_s=25) -> dict
        # runs `<tool_dir>/child.py` as `python -I -S -B` in a no-network sandbox, stdin = one JSON line
        # {"kind", "input", "extra"}, stdout = last line JSON {"ok": true, ...} | {"ok": false, "error": "<token>"}
    await svc.audit(env.tctx, name, action, field=None, new=None)   # class write only; scope 'tool', plain execute, errors logged
    svc.allowed(persona, name) -> bool;  await svc.is_approver(tctx) -> bool
"""
import asyncio
import json
import logging
import os
import re
import stat
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

from core.agents.engine import untainted
from core.approvals.depts import code_of
from core.code import workspace
from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult, ToolSpec
from core.sandbox import get_backend
from core.tools_builtin import access, loader, net, run
from core.tools_builtin.access import AccessError

log = logging.getLogger(__name__)
SLOT_WAIT_S = 10
_TOKEN = re.compile(r"^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$")
_WS = re.compile(r"^CT-[A-Z]{2,4}-[0-9]{4,}$")
_ATT = re.compile(r"^a([1-9]|1[0-9]|20)$")


USE_DESCRIPTION = ("Load tools from the Tool catalog in your instructions so you can call them in this run. Pass up to 4 exact tool "
                   "names. Only listed tools can be loaded; load a tool only when the task needs it.")
USE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["names"], "properties": {"names": {
    "type": "array", "minItems": 1, "maxItems": 4, "uniqueItems": True,
    "items": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,63}$"}}}}


def printable(s: str) -> str:
    """Drop Cc except \\n \\t (so \\r goes), Cs, U+FFFE/FFFF, Cf except ZWSP/ZWNJ/ZWJ (bidi, BOM)."""
    drop = {ord(c): None for c in set(s)  # per distinct character, not per character: whole documents pass through here
            if (unicodedata.category(c) == "Cc" and c not in "\n\t") or unicodedata.category(c) == "Cs" or c in "\ufffe\uffff"
            or (unicodedata.category(c) == "Cf" and c not in "\u200b\u200c\u200d")}
    return s.translate(drop)


def clean_text(s: str) -> str:
    """`printable`, then mask_secrets."""
    return mask_secrets(printable(s))


# what to do next, for refusals the model gave up on (live 2026-12-27: a source was dropped because it was a PDF)
NEXT = {
    "unsupported_type:pdf": "This link is a PDF. Call analysis_pdf with the same url, if you have that tool.",
    "unsupported_type:docs": "This link is an Office file. Call analysis_docs with the same url, if you have that tool.",
    "unsupported_type:legacy_office": "This is an old Office format (.doc, .xls, .ppt) that cannot be read here. Look for the same document as a web page, PDF or .docx.",
    "url_not_in_chat": "Only addresses from this chat or from your own search results can be opened. Search for the page first, then open the address the search returned.",
}


class ToolErr(Exception):
    """Carries a fixed error token (spec 5.4); the wrapper turns it into ToolResult(ok=False, error=token)."""

    def __init__(self, token: str, detail: str = ""):
        super().__init__(token)
        self.token, self.detail = token, detail  # detail: fixed diagnostic words for logs only, never user or exception text


class BuiltinTools:
    def __init__(self, ctx, root=PROJECT_ROOT, access_path=None):
        self.ctx = ctx
        self.tools, failed = loader.load(Path(root))
        for n, why in failed.items():
            self._log("tools.load_failed", "ERROR", name=n, reason=why)
        try:
            self.access, self.catalog = access.parse(access_path or Path(root) / "tools" / "access.toml", set(loader.MODULES))
        except AccessError as e:
            self.access, self.catalog = None, frozenset()  # fail closed: nothing is offered, no catalog, Praw included
            self._log("tools.access_invalid", "ERROR", code=e.code)
        self._sem = {"read": asyncio.Semaphore(4), "write": asyncio.Semaphore(2)}
        self._slots = {n: asyncio.Semaphore(sp["slots"]) for n, (sp, _) in self.tools.items() if "slots" in sp}  # per-tool, after the class one
        self._specs = {n: ToolSpec(n, sp["description"], sp["parameters"], self._handler(n), float(sp["timeout_s"]),
                                   needs_human_trigger=bool(sp.get("needs_human_trigger")), override_only=True)
                       for n, (sp, _) in self.tools.items()}
        self.use_spec = ToolSpec("tool_use", USE_DESCRIPTION, USE_SCHEMA, self._use, 5.0, override_only=True)
        run.root(Path(ctx.config.database_path).parent)

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("tools", event, level, **f)

    # ---- offer and access
    def allowed(self, persona, name: str) -> bool:
        if self.access is None or name not in self._specs or (not getattr(persona, "member", False) and self.ctx.settings.is_disabled(persona.id)):
            return False
        if persona.id == "praw":
            return True
        d = self.access.get(name)  # a tool missing from the file is Praw-only
        return d is not None and ("*" in d or code_of(persona.dept) in d)

    async def initial(self, persona, text: str) -> list:
        out = []
        for n, spec in self._specs.items():
            try:
                if self.allowed(persona, n) and await self.ctx.settings.tool_enabled(self.tools[n][0]["setting"]):
                    out.append(spec)
            except Exception as e:
                self._log("tools.initial_failed", "ERROR", name=n, error=type(e).__name__)
        return out

    async def _use(self, ctx, args) -> ToolResult:
        """tool_use (TASK-078): moves catalog tools into the run's offer. Resolves names only from our own specs; never echoes
        a name that is not a built-in tool name (G1T078-02). Appended last so the cached tool prefix survives."""
        if ctx.offered is None:
            return ToolResult(ok=False, error="tool_refused:not_allowed")
        loaded, already, refused, reasons = [], [], [], set()
        for n in args["names"]:
            sp = self._specs.get(n)
            if sp is None or n not in self.catalog or n in getattr(ctx.agent, "deny", ()) or not self.allowed(ctx.agent, n):  # G1T087-01c
                why = "not_allowed"
            elif any(sp is o for o in ctx.offered):
                already.append(n)
                continue
            elif not await self.ctx.settings.tool_enabled(self.tools[n][0]["setting"]):
                why = "tool_disabled"
            else:
                ctx.offered.append(sp)
                loaded.append(n)
                continue
            reasons.add(why)
            refused.append((n, why) if sp is not None else (None, why))
        self._log("tools.catalog_load", agent=ctx.agent.id, run=ctx.run_id, loaded=loaded, refused=len(refused))
        if not loaded and not already:
            return ToolResult(ok=False, error="tool_refused:" + ("tool_disabled" if reasons == {"tool_disabled"} else "not_allowed"))
        out = []
        for label, items in (("loaded", loaded), ("already loaded", already)):
            if items:
                out.append(f"{label}: " + ", ".join(items))
        parts = [f"{n} ({w})" for n, w in refused if n]
        if (k := sum(1 for n, _ in refused if not n)):
            parts.append(f"{k} other (not_allowed)")
        if parts:
            out.append("refused: " + ", ".join(parts))
        return ToolResult(ok=True, content="; ".join(out))

    async def is_approver(self, tctx) -> bool:
        """G061-01: a human approver at call time, never offer time. Any failure is False."""
        try:
            return (tctx.trigger == "human_message" and tctx.human_actor is not None
                    and bool(await self.ctx.approver_policy.is_approver(tctx.human_actor)))
        except Exception:
            return False

    # ---- audit (class write only)
    async def audit(self, tctx, name, action, field=None, new=None) -> None:
        try:
            await self.ctx.db.execute(
                "INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) VALUES ('tool', ?1, ?2, ?3, NULL, ?4, ?5)",
                name[:64], action, field and field[:64], None if new is None else str(new)[:4000], f"agent:{tctx.agent.id}")
        except Exception as e:
            self._log("tools.audit_failed", "ERROR", name=name, error=type(e).__name__)

    # ---- handler wrapper (spec 3.2)
    def _handler(self, name: str):
        sp, mod = self.tools[name]
        write = sp["class"] == "write"

        async def refuse(tctx, tok):
            if write:
                await self.audit(tctx, name, "refuse", "token", tok)
            return ToolResult(ok=False, error=tok)

        async def handler(tctx, args):
            if not self.allowed(tctx.agent, name):
                return await refuse(tctx, "not_allowed")
            if not await self.ctx.settings.tool_enabled(sp["setting"]):
                return await refuse(tctx, "tool_disabled")
            if sp.get("sandbox", True) and get_backend() is None:
                return await refuse(tctx, "sandbox_unavailable")
            if sp.get("needs_human_trigger") and not await self.is_approver(tctx):
                return await refuse(tctx, "not_approver")
            sem = self._sem[sp["class"]]
            try:
                await asyncio.wait_for(sem.acquire(), SLOT_WAIT_S)
            except asyncio.TimeoutError:
                return await refuse(tctx, "busy")
            try:
                slot = self._slots.get(name)
                if slot is not None:
                    try:
                        await asyncio.wait_for(slot.acquire(), SLOT_WAIT_S)
                    except asyncio.TimeoutError:
                        return await refuse(tctx, "busy")
                try:
                    r = await mod.run(args, SimpleNamespace(tctx=tctx, app=self.ctx, svc=self))
                except ToolErr as e:
                    r = ToolResult(ok=False, error=e.token, content=NEXT.get(e.token, ""))
                finally:
                    if slot is not None:
                        slot.release()
            finally:
                sem.release()
            if not untainted(name, args):
                tctx.tainted = tctx.tool_tainted = True  # G061-06a: every result taints except the named set
            return r

        return handler

    # ---- helpers for tools
    def rundir(self, work: bool = False):
        return run.rundir(work)

    def pick_source(self, args: dict, path_required: bool = True):
        url, att, ws, path, lib = (args.get(k) for k in ("url", "attachment", "workspace", "path", "library"))
        if (url is not None) + (att is not None) + (ws is not None) + (lib is not None) != 1 or (ws is None and path is not None) \
                or (ws is not None and path is None and path_required):
            raise ToolErr("invalid_source")
        if url is not None:
            return "url", url
        if att is not None:
            return "attachment", att
        if lib is not None:
            return "library", lib
        return "workspace", (ws, path)

    def url_ok(self, tctx, url: str) -> str:
        """D8 / G061-04: normalized form must be in tctx.urls (human-authored text plus earlier fetches)."""
        try:
            norm = net.check_url(url)[0]
        except ValueError as e:
            raise ToolErr(str(e)) from None
        if norm not in tctx.urls:
            raise ToolErr("url_not_in_chat")
        return norm

    async def fetch(self, tctx, rd, source, *, max_bytes: int, accept: str = "*/*") -> dict:
        kind, v = source
        if kind == "url":
            r = await net.fetch(self.url_ok(tctx, v), rd.root, max_bytes=max_bytes, max_redirects=5, accept=accept, urls=tctx.urls)
        elif kind == "attachment":
            ref = next((a for a in tctx.attachments if a.id == v and _ATT.fullmatch(v)), None)
            if ref is None:
                raise ToolErr("attachment_not_found")
            if ref.size > max_bytes:
                raise ToolErr("too_large")
            r = await net.fetch(ref.url, rd.root, max_bytes=max_bytes, max_redirects=0, accept="*/*", allow_hosts=net.DISCORD_CDN)
        elif kind == "library":  # TASK-083: stream-copies the stored file into rd.dl/body; the library root never reaches a child
            lib = getattr(self.ctx, "library", None)
            if lib is None:
                raise ToolErr("not_allowed")
            return await lib.stage(tctx, v, rd, max_bytes)
        else:
            raise ToolErr("invalid_source")
        if not r.get("ok"):
            raise ToolErr(str(r.get("error") or "fetch_failed"))
        return r

    def read_body(self, rd, cap: int) -> bytes:
        b = run.read_dl(rd, "body", cap + 1)
        if b is None or len(b) > cap:
            raise ToolErr("fetch_failed")
        return b

    @staticmethod
    def rel_path(p: str) -> str:
        if (not isinstance(p, str) or not 0 < len(p) <= 512 or "\x00" in p or "\\" in p or p.startswith("/")
                or any(x in ("", "..") for x in p.split("/"))):
            raise ToolErr("bad_path")
        return p

    async def workspace_tree(self, tctx, code: str) -> str:
        if not isinstance(code, str) or not _WS.fullmatch(code):
            raise ToolErr("workspace_not_found")
        if not self.allowed(tctx.agent, "analysis_code"):
            raise ToolErr("workspace_not_allowed")
        row = await self.ctx.db.fetchrow("SELECT status FROM code_tasks WHERE code=?1", code)
        if row is None:
            raise ToolErr("workspace_not_found")
        if row["status"] not in ("open", "failed"):
            raise ToolErr("workspace_busy")
        wt = workspace.paths(code).wt
        try:
            ok = stat.S_ISDIR(os.lstat(wt).st_mode)
        except OSError:
            ok = False
        if not ok:
            raise ToolErr("workspace_not_found")
        return wt

    async def parse(self, rd, tool_dir, kind: str, inp: str, extra: dict | None = None, read=None, timeout: float = 30,
                    cpu_s: int = 25, fsize_mb: int | None = None, nofile: int | None = None, rss_mb: int | None = None) -> dict:
        from core.artifacts.toolhost import base_python
        from core.sandbox import runtime_reads
        be, t0, tool_dir = get_backend(), time.monotonic(), str(tool_dir)
        if be is None:
            raise ToolErr("sandbox_unavailable")
        py = base_python()
        env = {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            st = await run.child(be, rd, "tool.parse", py, ["-I", "-S", "-B", os.path.join(tool_dir, "child.py")], env,
                                 read=runtime_reads(py) + (tool_dir,) + tuple(read if read is not None else (rd.dl,)),
                                 timeout=timeout, cpu_s=cpu_s, cwd=rd.tmp, cap=1 << 20,
                                 **{k: v for k, v in (("fsize_mb", fsize_mb), ("nofile", nofile), ("rss_mb", rss_mb)) if v is not None},
                                 stdin=(json.dumps({"kind": kind, "input": inp, "extra": extra or {}}) + "\n").encode())
        except ToolErr:
            raise
        except Exception as e:
            self._log("tools.spawn_failed", "ERROR", name=os.path.basename(tool_dir), error=type(e).__name__)
            raise ToolErr("sandbox_unavailable") from None
        err, out = None, {}
        if st.timed_out:
            err = "parse_timeout"
        elif st.memory:
            err = "parse_failed:memory"
        else:
            try:
                out = json.loads(st.out.decode("utf-8", "replace").strip().splitlines()[-1])
                if not isinstance(out, dict) or not isinstance(out.get("ok"), bool):
                    raise ValueError
                if not out["ok"]:
                    e = out.get("error")
                    err = e if isinstance(e, str) and _TOKEN.fullmatch(e) else "parse_failed"
            except (ValueError, IndexError):
                err = "parse_failed"
        self._log("tools.parse", name=os.path.basename(tool_dir), kind=kind, ms=int((time.monotonic() - t0) * 1000), error=err,
                  chars=len(str(out.get("text", ""))) if not err else 0)
        if err:
            raise ToolErr(err)
        return out
