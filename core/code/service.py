"""CodeService (TASK-060 spec 3.2-3.5, 3.9, 3.10, 5.6-5.8): code_task tool -> clone (bot, token) -> `code_task` job (no token) ->
push + PR (bot, tracked background task) -> human review. The AI never merges; every token-bearing git call runs here.
"""
import asyncio
import contextlib
import dataclasses
import json
import os
import re
import sys
from pathlib import Path

from core.approvals.depts import code_of
from core.approvals.service import is_owner
from core.artifacts.checks import _forms, reuse_set
from core.artifacts.service import SYSTEM, _j, usage_from
from core.code import checks as K, git as G, prompts, selfpr as SP, workspace as W
from core.code.tools import specs, validate_args
from core.functions.logs.masking import add_exact
from core.interfaces import ToolResult
from core.jobs import repo as jobs_repo
from core.jobs.kinds.artifact_build import PIN_FILE, verify_pin
from core.jobs.kinds import JobError
from core.mcp.gateway import PREFIX
from core.mcp.policy import ID_KINDS, repo_in_scope
from core.sandbox import get_backend

_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
DEFAULT_GOAL = "Address the latest pull request review comments."
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
REVIEW_CAP = 20 * 1024
_TOKEN = re.compile(r"[a-z_]{1,40}")
_ACTOR = re.compile(r"^(discord|cli|agent):")
RUN_TOKENS = {"clone_failed", "clone_timeout", "base_not_found", "branch_exists", "branch_diverged", "workspace_too_large", "commit_failed",
              "push_refused", "push_rejected", "push_failed", "pr_failed", "secret_found", "self_disabled", "fork_behind", "interrupted", "internal_error"}
S12 = ("{code}: the bot's fork is behind master and cannot sync by itself. Click \"Sync fork\" on github.com/Labworkspace309/Assistant, then ask again. "
       "/ fork ของบอทตามหลัง master และ sync เองไม่ได้ ให้กด \"Sync fork\" แล้วสั่งใหม่")
S17 = ("{code}: the self-change push was refused: a secret-like value was found in the change. If it is a real secret, rotate it now. "
       "/ งานแก้โค้ดตัวเองถูกปฏิเสธ พบค่าที่เหมือนความลับในการเปลี่ยนแปลง ถ้าเป็นความลับจริงให้เปลี่ยนค่าทันที")
S16 = ("Note: the goal and the code of this task become public on GitHub (Lab-Work-Space/Assistant). Do not put private data in the request. "
       "/ หมายเหตุ: goal และโค้ดของงานนี้จะเป็นสาธารณะบน GitHub ห้ามใส่ข้อมูลส่วนตัวในคำสั่ง")
LIVE = ("cloning", "running", "shipping")


class _Refused(Exception):
    pass


def branch_name(code: str, goal: str) -> str:
    """spec 3.6: ai/ct-<dept>-<NNNN>-<first 4 words>, total <= 80 chars."""
    _, dept, n = code.split("-")
    words = [w[:20] for w in re.findall(r"[a-z0-9]+", goal.lower())[:4]] or ["task"]
    pre = f"ai/ct-{dept.lower()}-{n}-"
    while len(pre) + len("-".join(words)) > 80 and len(words) > 1:
        words.pop()
    return (pre + "-".join(words))[:80].rstrip("-")


def _err(e, fallback: str) -> str:
    t = getattr(e, "token", "")
    return t if t in RUN_TOKENS else fallback


class CodeService:
    def __init__(self, ctx, *, backend="auto", pin_check=None, environ=None, git_ok=None):
        self.ctx = ctx
        self.backend = get_backend() if backend == "auto" else backend
        self.pin_check = pin_check
        self.environ = os.environ if environ is None else environ
        self.git_ok = git_ok  # set by ext after G.version_ok()
        self.sp_opener = None  # selfpr opener; None = real HTTPS (tests set a fake)
        self._tasks: set = set()
        self._run: dict[str, asyncio.Task] = {}  # code -> the `_start` task (cancel kills its git children)
        self._sem = asyncio.Semaphore(2)
        self._specs = specs(self)
        W.root(Path(ctx.config.database_path).parent)
        for n in ("SELF_FORK_TOKEN", "SELF_PR_TOKEN"):  # G1T088-10: runtime masking of both self tokens
            add_exact(self.environ.get(n) or "")

    # ---- helpers
    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("code", event, level=level, **f)

    async def _audit(self, ref, action, field=None, old=None, new=None, actor=SYSTEM, db=None):
        try:
            await (db or self.ctx.db).execute(
                "INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) VALUES ('code', ?1, ?2, ?3, ?4, ?5, ?6)",
                str(ref)[:64], action, field and str(field)[:64], None if old is None else str(old)[:4000],
                None if new is None else str(new)[:4000], actor)
        except Exception as e:
            self._log("code.audit_failed", "ERROR", error=type(e).__name__)

    def _spawn(self, coro, code=None):
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        if code:
            self._run[code] = t
            t.add_done_callback(lambda _t, c=code: self._run.get(c) is _t and self._run.pop(c, None))
        return t

    @property
    def _gw(self):
        return self.ctx.mcp

    def _tok(self, row) -> str:
        return self.environ.get("SELF_FORK_TOKEN" if row.get("target") == "self" else "MCP_GITHUB_TOKEN") or ""

    def _access(self):
        return getattr(self._gw, "access", None)

    def _is_requester(self, p) -> bool:
        if self.ctx.settings.is_disabled(p.id):
            return False
        if p.id == "praw":
            return True
        a = self._access()
        sa = a.services.get("github") if a else None
        return code_of(p.dept) == "DEV" and bool(sa and "DEV" in sa.depts)

    @staticmethod
    def _pin_bad(venv) -> bool:
        try:
            verify_pin(venv, PIN_FILE)
            return False
        except JobError:
            return True

    async def initial(self, persona, text: str) -> list:
        try:
            if self._is_requester(persona) and self.backend is not None and await self.ctx.settings.code_enabled():
                return list(self._specs)
        except Exception as e:
            self._log("code.initial_failed", "ERROR", error=type(e).__name__)
        return []

    # ---- tool (3.2, 3.3)
    async def request(self, ctx, args) -> ToolResult:
        p, st, c = ctx.agent, self.ctx.settings, self.ctx.config
        a = args if isinstance(args, dict) else {}

        async def refuse(tok):
            if tok in ("not_allowed", "scope_denied", "not_founder", "tainted_run", "self_limit_open", "self_limit_day"):
                await self._audit(a.get("task") or "-", "refuse", "request", None, tok, f"agent:{p.id}")
            self._log("code.refused", agent=p.id, status=tok)
            return ToolResult(ok=False, error=f"code_refused:{tok}")

        if not self._is_requester(p):
            return await refuse("not_allowed")
        follow = "task" in a
        prior = await self.ctx.db.fetchrow("SELECT target, dept FROM code_tasks WHERE code=?1", a["task"]) if follow and isinstance(a["task"], str) else None
        selfy = a.get("target") == "self" or bool(prior and prior["target"] == "self")
        if selfy and p.id != "praw":
            return await refuse("not_allowed")
        if not await st.code_enabled():
            return await refuse("code_disabled")
        if selfy and not await st.self_enabled("code.self_enabled"):
            return await refuse("self_disabled")
        if selfy and sys.platform == "darwin":  # G1T088-02: self target is Linux only
            return await refuse("not_configured")
        if self.backend is None:
            return await refuse("sandbox_unavailable")
        venv = c.artifact_worker_venv
        if not c.artifact_worker_model or not venv or not os.path.isfile(os.path.join(venv, "bin", "python")):
            return await refuse("worker_not_configured")
        if await asyncio.to_thread(self.pin_check or (lambda: self._pin_bad(venv))):
            return await refuse("worker_pin_mismatch")
        gw, access = self._gw, self._access()
        if selfy:  # spec 3.1 step 4: three distinct github_pat_ tokens; the gateway is not needed
            ta, tc, tb = (self.environ.get(k) or "" for k in ("SELF_FORK_TOKEN", "SELF_PR_TOKEN", "MCP_GITHUB_TOKEN"))
            bad = (any(len(t) < 12 or not t.startswith("github_pat_") for t in (ta, tc)) or not tb.startswith("github_pat_")
                   or len({ta, tc, tb}) < 3 or not getattr(c, "code_commit_email", "") or not self.git_ok)
        else:
            bad = (gw is None or gw.host.state("github") != "running" or not self._tok({}) or not getattr(c, "code_commit_email", "")
                   or not access or not access.github_default_owner or not self.git_ok)
        if bad:
            return await refuse("not_configured")
        if not validate_args(args):
            return await refuse("invalid_args")
        if selfy:
            if ctx.trigger != "human_message" or not await is_owner(c, self.ctx.approver_policy, ctx.human_actor):
                return await refuse("not_founder")
            if ctx.tainted:  # G1T088-01: no row, no publish
                return await refuse("tainted_run")
            owner = G.UPSTREAM[0]
        else:
            owner = access.github_default_owner
        if not follow:
            repo = a["repo"] if not selfy else G.UPSTREAM[1]
            if not selfy and (owner.casefold(), repo.casefold()) == tuple(x.casefold() for x in G.UPSTREAM):
                return await refuse("use_target_self")
            if not selfy:
                ok = ID_KINDS["gh_repo"](repo) if p.id == "praw" else repo_in_scope(
                    owner, repo, owner, (access.scopes.get("DEV") or {}).get("github_repos", ()))
                if not ok:
                    return await refuse("scope_denied")
        else:
            old = prior or await self.ctx.db.fetchrow("SELECT target, dept FROM code_tasks WHERE code=?1", a["task"])
            if old is None:
                return await refuse("task_not_found")
            if p.id != "praw" and old["dept"] != "DEV":
                return await refuse("not_allowed")
        goal = a.get("goal") or DEFAULT_GOAL
        dept = code_of(p.dept)
        try:
            async with self.ctx.db.transaction() as tx:
                if follow:
                    row = await tx.fetchrow(
                        "UPDATE code_tasks SET status='cloning', runs=runs+1, goal=?2, last_requested_by=?3, error=NULL, job_id=NULL, "
                        "origin=?4, human_user_id=?5, origin_channel_id=?6, origin_thread_id=?7, tainted=max(tainted, ?8), activity_at=" + _NOW + ", updated_at="
                        + _NOW + " WHERE code=?1 AND status IN ('open','failed','swept') RETURNING *",
                        a["task"], goal, p.id, ctx.origin, ctx.human_user_id, ctx.channel_id, ctx.thread_id, int(selfy and ctx.tainted))
                    if row is None:
                        cur = await tx.fetchval("SELECT status FROM code_tasks WHERE code=?1", a["task"])
                        raise _Refused("task_busy" if cur in LIVE else "task_closed")
                    code = a["task"]
                else:
                    if selfy:  # spec 3.7, inside the transaction
                        if await tx.fetchval("SELECT count(*) FROM code_tasks WHERE target='self' AND (status IN ('cloning','running','shipping','open')"
                                             " OR (status IN ('failed','swept') AND pr_number IS NOT NULL))") >= 3:
                            raise _Refused("self_limit_open")
                        if await tx.fetchval("SELECT count(*) FROM code_tasks WHERE target='self' AND created_at >= "
                                             "strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')") >= 10:
                            raise _Refused("self_limit_day")
                    n = await tx.fetchval("INSERT INTO code_counters (kind, dept, last) VALUES ('code', ?1, 1) "
                                          "ON CONFLICT (kind, dept) DO UPDATE SET last = last + 1 RETURNING last", dept)
                    code = f"CT-{dept}-{n:04d}"
                    # base 'HEAD' is the placeholder for "the repo's default branch" (resolved by `_start`)
                    await tx.execute(
                        "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin,"
                        " human_user_id, origin_channel_id, origin_thread_id, target, fork_owner, tainted)"
                        " VALUES (?1,?2,?3,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15)",
                        code, dept, p.id, owner, repo, "master" if selfy else a.get("base") or "HEAD", branch_name(code, goal), goal, ctx.origin,
                        ctx.human_user_id, ctx.channel_id, ctx.thread_id, "self" if selfy else "repo", G.FORK_OWNER if selfy else None,
                        int(selfy and ctx.tainted))
                    row = await tx.fetchrow("SELECT * FROM code_tasks WHERE code=?1", code)
                await tx.execute("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
                                 "VALUES ('code', ?1, 'request', ?4, NULL, ?2, ?3)", code, f"{row['owner']}/{row['repo']}", f"agent:{p.id}",
                                 "self" if selfy else "repo")
        except _Refused as e:
            return await refuse(str(e))
        self._spawn(self._start(code), code)
        self._log("code.requested", code=code, agent=p.id)
        return ToolResult(ok=True, content=f"Code task started: {code} on {row['repo']}, branch {row['branch']}. "
                          "I will post the pull request here." + ("\n" + S16 if selfy else ""), data={"code": code})

    # ---- bot: clone / recreate, then enqueue (3.3 step 4, 3.4)
    async def _row(self, code):
        return await self.ctx.db.fetchrow("SELECT * FROM code_tasks WHERE code=?1", code)

    async def _fail(self, code, token, note=True):
        token = token if _TOKEN.fullmatch(token or "") else "internal_error"
        row = await self.ctx.db.fetchrow(
            "UPDATE code_tasks SET status='failed', error=?2, updated_at=" + _NOW + " WHERE code=?1 AND status IN ('cloning','running','shipping')"
            " RETURNING *", code, token)
        if row is not None:
            quiet = token == "no_changes"  # the worker found nothing to change: an outcome, not an error
            self._log("code.no_changes" if quiet else "code.failed", "INFO" if quiet else "WARNING", code=code, status=token)
            if note:
                await self._post(row, f"{code}: finished, no changes needed (no pull request)" if quiet else f"{code}: failed: {token}")
        return row

    async def _start(self, code):
        try:
            row = await self._row(code)
            if row is None or row["status"] != "cloning":
                return
            async with self._sem:
                review = await self._prepare(row)
                if review is False:
                    return
            row = await self._row(code)
            if row is None or row["status"] != "cloning":
                return
            await self._enqueue(row, review)
        except asyncio.CancelledError:
            raise
        except G.GitError as e:
            await self._fail(code, _err(e, "clone_timeout" if e.token == "git_timeout" else "clone_failed"))
        except Exception as e:
            self._log("code.start_failed", "ERROR", code=code, error=type(e).__name__)
            await self._fail(code, "internal_error")

    async def _prepare(self, row):
        """Workspace ready on the task branch. Returns the review text (follow-up with a PR) or False when the task was closed."""
        code, owner, repo, branch, tok = row["code"], row["owner"], row["repo"], row["branch"], self._tok(row)
        dst = row.get("fork_owner") or owner  # branch calls go to the fork for self rows
        st, db = self.ctx.settings, self.ctx.db
        max_bytes = await st.code_int("code.workspace_max_mb") << 20
        have = os.path.isdir(W.paths(code).git)
        if not have:
            W.rm(code)  # a half-made workspace never survives
            dflt = row["default_branch"] or await G.ls_remote_head(owner, repo, tok)
            base = dflt if row["base"] == "HEAD" else row["base"]
            await db.execute("UPDATE code_tasks SET default_branch=?2, base=?3 WHERE code=?1", code, dflt, base)
            if not await G.ref_exists(owner, repo, tok, base):
                raise G.GitError("base_not_found")
            if row["pushed_sha"]:
                await G.clone(code, dst, repo, base, tok, branch=branch, max_bytes=max_bytes)
            else:
                if await G.ref_exists(dst, repo, tok, branch):
                    raise G.GitError("branch_exists")
                await G.clone(code, owner, repo, base, tok, max_bytes=max_bytes)
                await G.switch_new(code, branch)
        else:
            await asyncio.to_thread(W.recreate_src, code)  # G060-04: never reuse worker output
            await G.checkout_head(code)
        if row["pushed_sha"]:
            head = await G.rev_parse(code, "HEAD")
            tip = await G.fetch_branch(code, dst, repo, branch, tok)
            if tip is None:
                await db.execute("UPDATE code_tasks SET status='closed', error='task_closed', updated_at=" + _NOW + " WHERE code=?1", code)
                await asyncio.to_thread(W.rm, code)
                await self._post(row, f"{code}: the remote branch is gone; the task is closed.")
                return False
            if tip not in (head, row["pushed_sha"]):
                if not await G.is_ancestor(code, row["pushed_sha"], "FETCH_HEAD"):
                    raise G.GitError("branch_diverged")
                await G.ff_to(code, tip)
        return await self._review(row) if row["pr_number"] else None

    async def _review(self, row) -> str | None:
        """G060-07: only OWNER/MEMBER/COLLABORATOR comments, fail closed; newest first, <= 20 KiB."""
        persona = self.ctx.personas.get(row["last_requested_by"])
        items = []
        for method in ("get_review_comments", "get_comments"):
            r = await self._gw.call_for(persona, "github", "pull_request_read", {"pullNumber": row["pr_number"], "method": method},
                                        run_id=f"code:{row['code']}:{row['runs']}", repo=row["repo"])
            if not r.ok:
                continue
            try:
                d = json.loads(r.content.removeprefix(PREFIX.format("github")).strip())
            except ValueError:
                continue
            d = d.get("comments", d.get("reviews", [])) if isinstance(d, dict) else d
            items += [i for i in d if isinstance(i, dict)] if isinstance(d, list) else []
        ok = [i for i in items if i.get("author_association") in TRUSTED and isinstance(i.get("body"), str)]
        ok.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
        out, n = [], 0
        for i in ok:
            t = i["body"][:4000]
            if n + len(t) > REVIEW_CAP:
                break
            out.append(t)
            n += len(t)
        return "\n---\n".join(out) or None

    async def _enqueue(self, row, review):
        st, c, code = self.ctx.settings, self.ctx.config, row["code"]
        persona = self.ctx.personas.get(row["last_requested_by"])
        payload = {
            "code": code, "dept": row["dept"], "requested_by": row["last_requested_by"], "persona_name": persona.name if persona else "AI",
            "commit_email": c.code_commit_email, "model": c.artifact_worker_model,
            "timeout_s": await st.code_int("code.task_timeout_s"),
            "max_turns": await st.code_int("code.worker_max_turns"), "ws_max_mb": await st.code_int("code.workspace_max_mb"),
            "root": W._ROOT, "worker_venv": c.artifact_worker_venv,
            "sandbox_paths": dataclasses.asdict(self.backend.paths) if hasattr(self.backend, "paths") else {},
            "goal": row["goal"], "repo": row["repo"], "owner": row["owner"], "base": row["base"], "branch": row["branch"],
            "followup": row["runs"] > 1, "review": review, "self_target": row["target"] == "self"}
        jid = await self.ctx.jobs.enqueue("code_task", payload, f"agent:{row['last_requested_by']}", payload["timeout_s"])
        await self.ctx.db.execute("UPDATE code_tasks SET status='running', job_id=?2, updated_at=" + _NOW + " WHERE code=?1 AND status='cloning'",
                                  code, jid)

    # ---- job finished (3.3 step 6)
    async def on_job_done(self, job) -> None:
        pl, res = _j(job["payload"]) or {}, _j(job.get("result") if hasattr(job, "get") else job["result"]) or {}
        row = await self._row(pl.get("code", ""))
        if row is None:
            return
        code = row["code"]
        usage, cost = usage_from(res, W.paths(code).usage)
        try:
            await self.ctx.budget.record(pl.get("requested_by") or row["last_requested_by"], "anthropic", pl.get("model") or "", usage,
                                         "code_task", ref=code)
        except Exception as e:
            self._log("code.budget_record_failed", "ERROR", code=code, error=type(e).__name__)
        await self.ctx.db.execute("UPDATE code_tasks SET cost_micro_usd=cost_micro_usd+?2 WHERE code=?1", code, cost)
        if row["status"] not in ("cloning", "running"):
            return  # cancelled: usage only
        status = job["status"]
        await self._audit(code, "build", "status", None, json.dumps({"status": status, "cost_micro_usd": cost}))
        if status != "succeeded":
            await self._fail(code, f"job_{status}")
            return
        if res.get("status") != "committed":
            err = str(res.get("error") or "")
            await self._fail(code, err if _TOKEN.fullmatch(err) else "worker_failed")
            return
        sha = res.get("head_sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            await self._fail(code, "commit_failed")
            return
        keep = {"summary": {k: str(v)[:1200] for k, v in (res.get("summary") or {}).items()}, "test_tail": str(res.get("test_tail") or "")[-1200:],
                "flags": [str(f)[:40] for f in (res.get("flags") or [])][:10]}
        blob = json.dumps(keep, ensure_ascii=False)
        # audit_log is the only free-form store (no migration): what _ship needs after a restart in `shipping`
        await self._audit(code, "build", "ship", None, blob if len(blob) <= 4000 else json.dumps({**keep, "test_tail": ""}, ensure_ascii=False))
        row = await self.ctx.db.fetchrow(
            "UPDATE code_tasks SET status='shipping', head_sha=?2, error=NULL, updated_at=" + _NOW +
            " WHERE code=?1 AND status IN ('cloning','running') RETURNING *", code, sha)
        if row is not None:
            self._spawn(self._ship(code, res), code)

    # ---- ship (3.9): background, never inline in the runner
    def _hit(self, *texts) -> bool:
        blob = "\n".join(texts).encode()
        return any(f in blob for v in reuse_set(self.environ) for f in _forms(v))

    async def _scan(self, row, extra=()) -> bool:
        """True when a secret form (every reuse_set value, MCP_GITHUB_TOKEN included) is in the added lines not on any remote ref.
        Self rows also scan commit messages, branch and `extra` (PR title and body), and refuse PII in messages and branch (G1T088-08)."""
        base = ["log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--format=", row["head_sha"], "--not", "--remotes"]
        added = "\n".join(K.added_lines(await G._local(row["code"], base, cap=8 << 20)))
        if row["target"] != "self":
            return self._hit(added)
        msgs = (await G._local(row["code"], base[:6] + ["--format=%B"] + base[7:], cap=1 << 20)).decode(errors="replace")
        return self._hit(added, msgs, row["branch"], *extra) or any(SP.mask_pii(x) != x for x in (msgs, row["branch"]))

    def _self_text(self, row, res):
        """(title, body) for the public PR: scanned raw, PII masked, neutralised, marker last (spec 3.3 step 3-4)."""
        s, persona = res.get("summary") or {}, self.ctx.personas.get(row["last_requested_by"])
        title = s.get("title") or K.clean_title(row["goal"].split("\n")[0]) or "Code task"
        body = prompts.pr_body(row["code"], persona.name if persona else "AI", row["branch"], SP.BASE, row["goal"], s, res.get("test_tail", ""),
                               res.get("flags") or [], footer=prompts.SELF_FOOTER)
        if self._hit(title, body):
            raise G.GitError("secret_found")
        return (SP.mask_pii(title), SP.body_with_marker(SP.mask_pii(body), row["code"], row["runs"], row["tainted"], row["head_sha"]))

    async def _push(self, row):
        """Push; a self row's first push that fails syncs the fork once and retries once (spec 3.2)."""
        try:
            return await G.push(row, self._tok(row))
        except G.GitError as e:
            if row["target"] != "self" or row["pushed_sha"] or e.token not in ("push_rejected", "push_failed"):
                raise
        try:
            await SP.SelfPR(self.environ.get("SELF_FORK_TOKEN") or "", self.environ.get("SELF_PR_TOKEN") or "",
                            opener=self.sp_opener or SP.urllib_opener).merge_upstream()
            await G.push(row, self._tok(row))
        except (SP.SelfPrError, G.GitError):
            raise G.GitError("fork_behind") from None

    async def _ship(self, code, res):
        try:
            row = await self._row(code)
            if row is None or row["status"] != "shipping":
                return
            selfy, text = row["target"] == "self", ()
            if selfy and not await self.ctx.settings.self_enabled("code.self_enabled"):
                return await self._fail(code, "self_disabled")
            try:
                if selfy:
                    text = self._self_text(row, res or {})
                if await self._scan(row, text):
                    raise G.GitError("secret_found")
            except G.GitError as e:
                if e.token != "secret_found":
                    raise
                if selfy:
                    await self._post(row, S17.format(code=code))
                return await self._fail(code, "secret_found", note=not selfy)
            if row["pushed_sha"] != row["head_sha"]:
                await self._push(row)
                await self.ctx.db.execute("UPDATE code_tasks SET pushed_sha=head_sha, tier=NULL WHERE code=?1", code)
                await self._audit(code, "push", "sha", None, row["head_sha"])
            pr, url = row["pr_number"], row["pr_url"]
            if not pr:
                pr, url = await self._pr(row, res or {}, text)
            elif selfy:  # follow-up: the push is done, so the classifier's `edited` run sees the new head
                await self._selfpr().update_body(pr, text[1])
            if not pr:
                return await self._fail(code, "pr_failed")
            row = await self.ctx.db.fetchrow(
                "UPDATE code_tasks SET status='open', pr_number=?2, pr_url=?3, error=NULL, activity_at=" + _NOW + ", updated_at=" + _NOW +
                " WHERE code=?1 AND status='shipping' RETURNING *", code, pr, url)
            if row is None:
                return
            self._log("code.pr_opened", "WARNING", code=code, status="open", by=row["last_requested_by"])
            r = res or {}
            await self._post(row, prompts.thread_text(code, pr, url, row["branch"], r.get("summary") or {}, r.get("test_tail", ""),
                                                      r.get("flags") or []))
        except asyncio.CancelledError:
            raise
        except SP.SelfPrError as e:
            await self._fail(code, e.code)  # token matches [a-z_]{1,40}; the failure note is the thread message
        except G.GitError as e:
            if e.token == "fork_behind":
                row = await self._row(code)
                msg = S12.format(code=code)
                await self._post(row, msg)
                await self._post(row, msg, getattr(self.ctx.config, "approval_channel_id", None))
            await self._fail(code, _err(e, "push_failed"), note=e.token != "fork_behind")
        except Exception as e:
            self._log("code.ship_failed", "ERROR", code=code, error=type(e).__name__)
            await self._fail(code, "internal_error")

    def _selfpr(self):
        return SP.SelfPR(self.environ.get("SELF_FORK_TOKEN") or "", self.environ.get("SELF_PR_TOKEN") or "", opener=self.sp_opener or SP.urllib_opener)

    async def _pr(self, row, res, text=()):
        if row["target"] == "self":  # spec 3.3 step 6: find before create (a restart may have lost the number); a foreign author raises
            sp = self._selfpr()
            found = await sp.find(row["branch"])
            if found is None:
                return await sp.create(text[0], row["branch"], text[1], row["pushed_sha"] or row["head_sha"])
            n, url = found.get("number"), found.get("html_url")
            if (found.get("head") or {}).get("sha") != (row["pushed_sha"] or row["head_sha"]) or not SP._URL_RE.fullmatch(str(url)):
                raise SP.SelfPrError("self_head_moved")
            await sp.update_body(n, text[1])
            return n, url
        code, owner, repo, branch = row["code"], row["owner"], row["repo"], row["branch"]
        persona = self.ctx.personas.get(row["last_requested_by"])
        rid, rx = f"code:{code}:{row['runs']}", re.compile(rf"https://github\.com/{re.escape(owner)}/{re.escape(repo)}/pull/(\d+)", re.I)

        async def call(tool, args):
            r = await self._gw.call_for(persona, "github", tool, args, run_id=rid, repo=repo)
            m = rx.search(r.content or "") if r.ok else None
            return (int(m.group(1)), m.group(0)) if m and len(m.group(0)) <= 300 else None
        found = await call("list_pull_requests", {"head": f"{owner}:{branch}", "state": "open"})
        if found:
            return found
        s = res.get("summary") or {}
        title = s.get("title") or K.clean_title(row["goal"].split("\n")[0]) or "Code task"
        body = prompts.pr_body(code, persona.name if persona else "AI", branch, row["base"], row["goal"], s, res.get("test_tail", ""),
                               res.get("flags") or [])
        return await call("create_pull_request", {"title": "[AI] " + prompts.clean(title, 72), "head": branch, "base": row["base"],
                                                  "body": body, "draft": False}) or (None, None)

    async def _post(self, row, text: str, cid=None) -> None:
        """Thread message (or channel `cid`, e.g. HQ) as the last requester (worker-written text is marked by prompts.thread_text)."""
        try:
            ctx = self.ctx
            persona, sinks = ctx.personas.get(row["last_requested_by"]), getattr(ctx, "sinks", None)
            cid = cid or row["origin_thread_id"] or row["origin_channel_id"]
            if persona is None or sinks is None:
                return
            chan = ctx.bot.get_channel(cid) if getattr(ctx, "bot", None) else cid
            if chan is None:
                return
            sink = sinks.for_channel(chan, persona)
            await sink.start()
            await sink.write(text[:1900])
            await sink.finish()
        except Exception as e:
            self._log("code.post_failed", "WARNING", code=row["code"], error=type(e).__name__)

    # ---- commands API (3.5, 3.11)
    async def list_rows(self, limit=20) -> list[dict]:
        return await self.ctx.db.fetch("SELECT code, status, owner, repo, branch, pr_number, cost_micro_usd FROM code_tasks "
                                       "ORDER BY created_at DESC, rowid DESC LIMIT ?1", int(limit))

    async def show_row(self, code) -> dict | None:
        return await self.ctx.db.fetchrow(
            "SELECT code, status, owner, repo, branch, pr_number, pr_url, cost_micro_usd, error, runs, created_at, updated_at, activity_at, "
            "target, tier, deploy, tainted "
            "FROM code_tasks WHERE code=?1", str(code))

    async def cancel(self, code, actor) -> str:
        """-> ok | busy | closed | not_found."""
        row = await self._row(str(code))
        if row is None:
            return "not_found"
        if row["status"] in ("closed", "cancelled"):
            return "closed"
        r = await self.ctx.db.fetchrow(
            "UPDATE code_tasks SET status='cancelled', updated_at=" + _NOW + " WHERE code=?1 AND status IN "
            "('cloning','running','open','failed','swept') RETURNING *", row["code"])
        if r is None:
            return "busy"
        if row["status"] == "cloning":  # git children die in _run's finally
            t = self._run.pop(row["code"], None)
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        if row["status"] == "running" and row["job_id"]:
            with contextlib.suppress(Exception):
                await self.ctx.jobs.cancel(row["job_id"])
        with contextlib.suppress(Exception):
            await asyncio.to_thread(W.rm, row["code"])
        await self._audit(row["code"], "cancel", None, None, None, actor if _ACTOR.match(str(actor)) else f"discord:{actor}")
        return "ok"

    # ---- daily sweep (3.10)
    async def sweep(self) -> None:
        db = self.ctx.db
        for r in await db.fetch("SELECT code FROM code_tasks WHERE status IN ('open','failed','swept') AND pr_number IS NOT NULL"):
            try:
                if await self._pr_closed(await self._row(r["code"])):
                    await self._retire(r["code"], "closed", ("open", "failed", "swept"))
            except Exception as e:
                self._log("code.sweep_failed", "WARNING", code=r["code"], error=type(e).__name__)
        for r in await db.fetch("SELECT code FROM code_tasks WHERE status IN ('open','failed') AND activity_at < "
                                "strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 days')"):
            await self._retire(r["code"], "swept", ("open", "failed"))

    async def _retire(self, code, status, frm):
        ok = await self.ctx.db.fetchval(f"UPDATE code_tasks SET status=?2, updated_at={_NOW} WHERE code=?1 AND status IN "
                                        f"({','.join('?' + str(i + 3) for i in range(len(frm)))}) RETURNING 1", code, status, *frm)
        if ok:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(W.rm, code)
            await self._audit(code, "delete", "workspace", None, status)

    async def _pr_closed(self, row) -> bool:
        persona = self.ctx.personas.get(row["last_requested_by"])
        if self._gw is None or persona is None:
            return False
        r = await self._gw.call_for(persona, "github", "pull_request_read", {"pullNumber": row["pr_number"], "method": "get"},
                                    run_id=f"code:{row['code']}:{row['runs']}", repo=row["repo"])
        if not r.ok:
            return False
        try:
            d = json.loads(r.content.removeprefix(PREFIX.format("github")).strip())
        except ValueError:
            return False
        return isinstance(d, dict) and (d.get("merged") is True or d.get("state") == "closed")

    # ---- restart (3.5)
    async def recover(self) -> None:
        db = self.ctx.db
        await asyncio.to_thread(G.recover_cred_dirs)
        for r in await db.fetch("SELECT * FROM code_tasks WHERE status IN ('cloning','running','shipping')"):
            code = r["code"]
            if r["status"] == "shipping":
                a = await db.fetchrow("SELECT new_value FROM audit_log WHERE scope='code' AND ref=?1 AND action='build' AND field='ship' "
                                      "ORDER BY id DESC LIMIT 1", code)
                self._spawn(self._ship(code, _j(a["new_value"]) if a else None), code)
            elif r["status"] == "cloning":
                await self._fail(code, "interrupted", note=False)
                if r["head_sha"] is None:
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(W.rm, code)
            else:
                job = await jobs_repo.get(db, r["job_id"]) if r["job_id"] else None
                if job is None:
                    await self._fail(code, "interrupted", note=False)
                elif job["status"] in jobs_repo.TERMINAL:
                    await self.on_job_done(job)
                elif job["status"] == "running":
                    await self._fail(code, "interrupted", note=False)
