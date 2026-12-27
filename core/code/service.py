"""CodeService (TASK-060 spec 3.2-3.5, 3.9, 3.10, 5.6-5.8): code_task tool -> clone (bot, token) -> `code_task` job (no token) ->
push + PR (bot, tracked background task) -> human review. The AI never merges; every token-bearing git call runs here.
"""
import asyncio
import contextlib
import dataclasses
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.approvals.depts import code_of
from core.approvals.service import is_owner
from core.artifacts.checks import _forms
from core.artifacts.service import SYSTEM, _j, usage_from
from core.config import PROJECT_ROOT, SECRETS
from core.code import checks as K, fix_checks as FC, git as G, prompts, selfpr as SP, workspace as W
from core.code.tools import specs, validate_args
from core.functions.logs.masking import add_exact, mask_secrets
from core.growth.gaps import GROUP_ATTEMPTS_MAX, GROW_DAY_MAX, GROW_OPEN_MAX, GROW_SIGNAL_DAY_MAX
from core.interfaces import ToolResult
from core.jobs import repo as jobs_repo
from core.jobs.kinds.artifact_build import PIN_FILE, verify_pin
from core.jobs.kinds import JobError
from core.mcp.gateway import PREFIX
from core.mcp.policy import ID_KINDS, repo_in_scope
from core.sandbox import get_backend

_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
DEFAULT_GOAL = "Address the latest pull request review comments."
TRUSTED, REVIEW_CAP = SP.TRUSTED, SP.REVIEW_CAP
WATCH_S = 120
HQ_RETRY_MAX = 30  # failed HQ sends per notice (30 x WATCH_S = 1 h)
CHECK_S = 600  # deploy and reopen checks (spec 3.5)
DEPLOY_WAIT_S = 7200
_TOKEN_NAMES = {"fork": "SELF_FORK_TOKEN", "pr": "SELF_PR_TOKEN"}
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
SELF_OPEN_MAX, SELF_DAY_MAX = 3, 10
TRUST_PATH_RE = re.compile(r"tools/self/([a-z][a-z0-9]{1,15})/")  # spec 3.13 writer (i)
AUDITED = frozenset(("not_allowed scope_denied not_founder tainted_run self_limit_open self_limit_day not_configured grow_disabled grow_limit_open "
                     "grow_limit_day grow_signal_day group_busy group_parked group_closed group_unqualified gap_unknown gap_access goal_protected "
                     "grow_followup_used grow_attempts").split())  # spec 3.4.7
LIVE = ("cloning", "running", "shipping")
WATCHED = ("open", "failed", "swept")
S1 = "{code}: PR #{n} is low-risk (auto tier). It merges by itself after CI passes. / PR #{n} ความเสี่ยงต่ำ (auto) จะ merge เองเมื่อ CI ผ่าน"
S2 = "{code}: PR #{n} needs a Founder review on GitHub ({reasons}). / PR #{n} ต้องให้ Founder รีวิวบน GitHub ({reasons})"
S3_FOOT = "Approve on GitHub; the bot cannot approve. / อนุมัติบน GitHub เท่านั้น บอทอนุมัติเองไม่ได้"
S4 = "{code}: PR #{n} merged ({sha7}). Waiting for auto-deploy. / PR #{n} merge แล้ว รอ auto-deploy"
S5 = "{code}: PR #{n} merged ({sha7}). It touches held paths; a human must deploy it. / PR #{n} merge แล้ว แต่แตะไฟล์ที่ต้อง deploy เอง ต้องให้คน deploy"
S5B = "{code}: PR #{n} merged ({sha7}). This host does not auto-deploy; deploy it by hand. / PR #{n} merge แล้ว เครื่องนี้ไม่ auto-deploy ต้อง deploy เอง"
S9 = "{code}: PR #{n} was closed without merge; the task is closed. / PR #{n} ถูกปิดโดยไม่ merge งานปิดแล้ว"
S10 = "{code}: no tier verdict for PR #{n} after 30 minutes; check the self-classify workflow. / ผ่านไป 30 นาทียังไม่มีผลจัดระดับ PR #{n} ตรวจ workflow self-classify"
S11 = "{code}: auto-tier PR #{n} is not merged after 2 hours (CI or merge is blocked). / PR #{n} ระดับ auto ยังไม่ merge หลัง 2 ชั่วโมง (CI หรือการ merge ติดอยู่)"
S15 = "{code}: GitHub refused the self-change token ({token}); check SELF_PR_TOKEN. / GitHub ปฏิเสธ token ของงานแก้โค้ดตัวเอง ({token}) ตรวจ SELF_PR_TOKEN"
S19 = "{code}: PR #{n} merged without classifier verdict. / PR #{n} merge แล้วโดยไม่มีผลจัดระดับจากบอท"
S6 = "{code}: deployed and live ({sha7}). / deploy แล้ว ใช้งานได้ ({sha7})"
S7 = "{code}: CI failed on master for {sha7}; not deployed. / CI บน master ไม่ผ่านสำหรับ {sha7} ยังไม่ได้ deploy"
S8 = ("{code}: {sha7} is not live 2 hours after merge (deploy failed, rolled back or paused). Reason: {reason}. Check the deploy log. "
      "/ ผ่านไป 2 ชั่วโมงหลัง merge ยังไม่ขึ้นระบบ (deploy ล้มเหลว ถูก rollback หรือหยุดไว้) สาเหตุ: {reason} ตรวจ deploy log")
S14 = "Self-change token {name} expires in {d} days; renew it. / token {name} จะหมดอายุใน {d} วัน ให้ต่ออายุ"
S18 = ("{code}: PR #{n} shows merged, but the task was closed or cancelled. Check GitHub and the fork branch. "
       "/ PR #{n} แสดงว่า merge แล้ว แต่งานถูกปิดหรือยกเลิก ตรวจ GitHub และ fork branch")
S20 = "(manifest unreadable) / (อ่าน manifest ไม่ได้)"


class _Refused(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class GrowStart:
    origin: str                   # "self_grow" | "gap_build" | "grow_followup"
    group_id: int
    gap_ids: tuple                # goal gaps (ints); () for follow-ups
    row_taint: bool
    goal: str                     # host-built; "" for follow-ups
    members: tuple = ()           # sorted ids of all group gaps at plan (C-18)
    updated_at: str = ""          # group updated_at at plan (C-18)
    notify_ids: tuple = ()        # C-23
    skipped: tuple = ()           # C-15 offending gap ids
    tool_name: str | None = None  # gap_build tool groups only (C-09)


@dataclasses.dataclass(frozen=True)
class ProjectStart:
    task_id: int
    follow: bool   # True: CI follow-up of a waiting_owner task


@dataclasses.dataclass(frozen=True)
class FixStart:
    group_id: int
    follow: bool = False  # rework of the same code task


# G1T094-12: the only goal a CI follow-up may carry; it names no check and holds no text from CI
CI_GOAL_RE = re.compile(r"The checks of pull request #[0-9]{1,9} fail\. Find the cause and fix it\. Do not weaken, skip or delete tests\.")


@dataclasses.dataclass(frozen=True)
class GrowCtx:
    agent: Any
    trigger: str
    human_actor: Any
    origin: str
    human_user_id: int | None
    channel_id: int
    thread_id: int | None
    tainted: bool = False


def branch_name(code: str, goal: str) -> str:
    """spec 3.6: ai/ct-<dept>-<NNNN>-<first 4 words>, total <= 80 chars."""
    _, dept, n = code.split("-")
    words = [w[:20] for w in re.findall(r"[a-z0-9]+", goal.lower())[:4]] or ["task"]
    pre = f"ai/ct-{dept.lower()}-{n}-"
    while len(pre) + len("-".join(words)) > 80 and len(words) > 1:
        words.pop()
    return (pre + "-".join(words))[:80].rstrip("-")


def _secret_values(environ) -> set:
    """Substring-scan set: secret names only (config.SECRETS, MCP_*, DISCORD_BOT_TOKEN*), 8+ chars. reuse_set also holds plain
    config values (INTAKE_PERSONA=praw, VOICE_ENABLED=true) that match ordinary commit text and code (CT-HQ-0005)."""
    return {v for k, v in environ.items() if v and len(v) >= 8 and (k in SECRETS or k.startswith(("MCP_", "DISCORD_BOT_TOKEN")))}


def _err(e, fallback: str) -> str:
    t = getattr(e, "token", "")
    return t if t in RUN_TOKENS else fallback


async def fix_stopped(db) -> bool:
    """TASK-099 (spec 10.4): the only reader of the stop flag of the fix pipeline."""
    try:
        return await db.fetchval("SELECT stopped FROM fix_state WHERE id=1") != 0
    except Exception:
        return True  # a failed read, a missing row or any other value means stopped


class CodeService:
    def __init__(self, ctx, *, backend="auto", pin_check=None, environ=None, git_ok=None):
        self.ctx = ctx
        self.backend = get_backend() if backend == "auto" else backend
        self.pin_check = pin_check
        self.environ = os.environ if environ is None else environ
        self.git_ok = git_ok  # set by ext after G.version_ok()
        self.sp_opener = None  # selfpr opener; None = real HTTPS (tests set a fake)
        self._tasks: set = set()
        self.clock = None  # tests set a fake `() -> aware datetime`
        self.root = PROJECT_ROOT  # .git/HEAD and deploy/autodeploy.py for the watcher
        self._held, self._auth_n, self._watcher = None, 0, None
        self._hq_fail: dict[str, int] = {}  # notice key -> failed HQ sends (G2T088-07)
        self._ad, self._sp, self._sp_key, self._check_at, self._run_sha = None, None, None, None, None
        self.status_path, self.status_owner = SP.STATUS_PATH, 0  # tests point these at a tmp file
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
        return await self._request(ctx, args)

    async def start_grow(self, gctx: GrowCtx, args: dict, grow: GrowStart) -> ToolResult:
        """Host-only entry (never a ToolSpec handler, G1T089-02): a GrowCtx is read like a ToolCtx."""
        return await self._request(gctx, args, grow)

    async def start_project(self, gctx: GrowCtx, args: dict, project: ProjectStart) -> ToolResult:
        """Host-only entry for a project code task (never a ToolSpec handler, G1T094-08): a GrowCtx is read like a ToolCtx."""
        return await self._request(gctx, args, None, project)

    async def start_fix(self, gctx: GrowCtx, args: dict, fix: FixStart) -> ToolResult:
        """Host-only entry of the fix runner (TASK-099 spec 6.2), never a ToolSpec handler."""
        return await self._request(gctx, args, fix=fix)

    async def _is_fix(self, code) -> bool:
        """TASK-099 (G1T099-06): every fix rule depends on this row, never on the caller."""
        return bool(await self.ctx.db.fetchval("SELECT 1 FROM fix_tasks WHERE code=?1", code))

    def _self_unconfigured(self) -> bool:
        """Spec 3.1 step 4: three distinct github_pat_ tokens; the gateway is not needed."""
        c = self.ctx.config
        ta, tc, tb = (self.environ.get(k) or "" for k in ("SELF_FORK_TOKEN", "SELF_PR_TOKEN", "MCP_GITHUB_TOKEN"))
        return (any(len(t) < 12 or not t.startswith("github_pat_") for t in (ta, tc)) or not tb.startswith("github_pat_")
                or len({ta, tc, tb}) < 3 or not getattr(c, "code_commit_email", "") or not self.git_ok
                or not getattr(c, "self_app_slug", None) or type(getattr(c, "self_app_bot_id", None)) is not int or c.self_app_bot_id < 1)  # G1R2-09

    async def _request(self, ctx, args, grow: GrowStart | None = None, project: ProjectStart | None = None,
                       fix: FixStart | None = None) -> ToolResult:
        p, st, c = ctx.agent, self.ctx.settings, self.ctx.config
        a = args if isinstance(args, dict) else {}

        async def refuse(tok):
            if tok in AUDITED:
                await self._audit(a.get("task") or "-", "refuse", "request", None, tok, f"agent:{p.id}")
            self._log("code.refused", agent=p.id, status=tok)
            return ToolResult(ok=False, error=f"code_refused:{tok}")

        if not (self._is_requester(p) if fix is None else p.id == "tek" and not st.is_disabled(p.id)):
            return await refuse("not_allowed")
        follow = "task" in a
        prior = await self.ctx.db.fetchrow("SELECT target, dept FROM code_tasks WHERE code=?1", a["task"]) if follow and isinstance(a["task"], str) else None
        fix_row = follow and isinstance(a["task"], str) and await self._is_fix(a["task"])
        if fix is None:
            if fix_row or ctx.trigger == "log_fix":  # a fix row has no follow-up but the runner's
                return await refuse("not_allowed")
        elif set(a) != ({"task", "goal"} if fix.follow else {"target", "goal"}) or (fix.follow and not fix_row):
            return await refuse("not_allowed")
        selfy = a.get("target") == "self" or bool(prior and prior["target"] == "self")
        if (selfy and p.id != "praw") if fix is None else not selfy:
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
        if selfy:
            bad = self._self_unconfigured()
        else:
            bad = (gw is None or gw.host.state("github") != "running" or not self._tok({}) or not getattr(c, "code_commit_email", "")
                   or not access or not access.github_default_owner or not self.git_ok)
        if bad:
            return await refuse("not_configured")
        if not validate_args(args):
            return await refuse("invalid_args")
        if project is not None and (selfy or p.id != "praw" or set(a) not in ({"repo", "goal"}, {"task", "goal"}) or not isinstance(a["goal"], str)
                                    or (project.follow and ("task" not in a or not CI_GOAL_RE.fullmatch(a["goal"])))):
            return await refuse("not_allowed")  # spec 8.1 rule 1
        trust_names = []
        if selfy:
            if fix is not None:
                if ctx.trigger != "log_fix" or ctx.human_actor is not None:
                    return await refuse("not_founder")
                if ctx.tainted:
                    return await refuse("tainted_run")
                if not await st.self_enabled("fixes.enabled") or await fix_stopped(self.ctx.db):
                    return await refuse("fixes_off")
            elif grow is not None:  # host path only (start_grow)
                if grow.origin == "gap_build":
                    if ctx.trigger != "human_message" or not await is_owner(c, self.ctx.approver_policy, ctx.human_actor):
                        return await refuse("not_founder")
                elif ctx.trigger != "self_grow" or ctx.human_actor is not None:
                    return await refuse("not_founder")
                if grow.origin != "gap_build" and not await st.self_enabled("growth.self_grow.enabled"):
                    return await refuse("grow_disabled")
            elif "gap_group" in a:  # grow-run model path
                if ctx.trigger != "self_grow" or ctx.human_actor is not None:
                    return await refuse("not_founder")
                if ctx.tainted:
                    return await refuse("tainted_run")
                if not await st.self_enabled("growth.self_grow.enabled"):
                    return await refuse("grow_disabled")
                gaps = getattr(self.ctx, "gaps", None)
                if gaps is None:
                    return await refuse("not_configured")
                plan = await gaps.plan(a["gap_group"])  # GrowStart | refusal token
                if isinstance(plan, str):
                    return await refuse(plan)
                grow, a = plan, {"target": "self", "goal": plan.goal}
            else:  # TASK-088 human path
                if ctx.trigger != "human_message" or not await is_owner(c, self.ctx.approver_policy, ctx.human_actor):
                    return await refuse("not_founder")
                if ctx.tainted:  # G1T088-01: no row, no publish
                    return await refuse("tainted_run")
                trust_names = sorted(set(TRUST_PATH_RE.findall(a.get("goal") or "")))[:10]
            owner = G.UPSTREAM[0]
        else:
            if ctx.trigger in ("self_grow", "project_task", "project_report") and project is None:
                return await refuse("not_allowed")  # a grow or project run never starts repo tasks
            if project is not None and (ctx.trigger != "project_task" or ctx.human_actor is not None):
                return await refuse("not_allowed")
            if ctx.tainted:  # G2T089-03: owner rule, no writes after reading outside content (the push publishes the goal)
                return await refuse("tainted_run")
            owner = access.github_default_owner
        taint = int(selfy and (ctx.tainted or bool(grow and grow.row_taint)))
        if not follow:
            repo = a["repo"] if not selfy else G.UPSTREAM[1]
            if not selfy and (owner.casefold(), repo.casefold()) == tuple(x.casefold() for x in G.UPSTREAM):
                return await refuse("use_target_self")
            if project is not None and repo.casefold().removesuffix(".git") == G.UPSTREAM[1].casefold():  # G1T094-06: any owner, any spelling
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
        day = self._now().astimezone(ZoneInfo(getattr(c, "app_timezone", "Asia/Bangkok"))).date().isoformat()  # local day (spec 3.4.5)
        try:
            async with self.ctx.db.transaction() as tx:
                if follow:
                    if grow is not None and grow.origin == "grow_followup":  # spec 3.4.6: the one follow-up and the attempts guard
                        gid = await tx.fetchval("UPDATE gap_tasks SET followups = 1 WHERE code=?1 AND origin='self_grow' AND followups = 0 RETURNING group_id",
                                                a["task"])
                        if gid is None:
                            raise _Refused("grow_followup_used")
                        if await tx.fetchval("UPDATE gap_groups SET attempts = attempts + 1, updated_at=" + _NOW +
                                             " WHERE id=?1 AND status='building' AND attempts < ?2 RETURNING id", gid, GROUP_ATTEMPTS_MAX) is None:
                            raise _Refused("grow_attempts")
                        await self._tx_audit(tx, a["task"], "build", "grow_followup", f"GG-{gid}", f"agent:{p.id}")
                    if fix is not None:
                        await self._fix_rework(tx, fix, a["task"])
                    row = await tx.fetchrow(
                        "UPDATE code_tasks SET status='cloning', runs=runs+1, goal=?2, last_requested_by=?3, error=NULL, job_id=NULL, "
                        "origin=?4, human_user_id=?5, origin_channel_id=?6, origin_thread_id=?7, tainted=max(tainted, ?8), activity_at=" + _NOW + ", updated_at="
                        + _NOW + " WHERE code=?1 AND status IN ('open','failed','swept') RETURNING *",
                        a["task"], goal, p.id, ctx.origin, ctx.human_user_id, ctx.channel_id, ctx.thread_id, taint)
                    if row is None:
                        cur = await tx.fetchval("SELECT status FROM code_tasks WHERE code=?1", a["task"])
                        raise _Refused("task_busy" if cur in LIVE else "task_closed")
                    code = a["task"]
                    await self._trust(tx, code, trust_names, "founder_task", f"agent:{p.id}")  # A3: a Founder follow-up writes too
                else:
                    if selfy:  # spec 3.7, inside the transaction
                        if await tx.fetchval("SELECT count(*) FROM code_tasks WHERE target='self' AND (status IN ('cloning','running','shipping','open')"
                                             " OR (status IN ('failed','swept') AND pr_number IS NOT NULL) OR (status='failed' AND error='review_wait'))") >= SELF_OPEN_MAX:
                            raise _Refused("self_limit_open")
                        if await tx.fetchval("SELECT count(*) FROM code_tasks WHERE target='self' AND created_at >= "
                                             "strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')") >= SELF_DAY_MAX:
                            raise _Refused("self_limit_day")
                    if grow is not None:
                        await self._grow_caps(tx, grow, day)
                    if fix is not None:
                        await self._fix_caps(tx, fix, day)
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
                        taint)
                    row = await tx.fetchrow("SELECT * FROM code_tasks WHERE code=?1", code)
                    if grow is not None:
                        await self._grow_rows(tx, grow, code, day, ctx, p.id)
                    if fix is not None:
                        await self._fix_rows(tx, fix, code, day)
                    if grow is None:
                        await self._trust(tx, code, trust_names, "founder_task", f"agent:{p.id}")
                    elif grow.origin == "gap_build" and grow.tool_name:
                        await self._trust(tx, code, [grow.tool_name], "gap_build", f"agent:{p.id}")
                if project is not None:  # spec 8.1 rule 3: same transaction; an inactive project or a moved task starts nothing (G1T094-08)
                    pid = await tx.fetchval(
                        "UPDATE project_tasks SET status='running', code=?2, reason=NULL, ci_followups = ci_followups + ?3 WHERE id=?1 AND kind='code' "
                        "AND status=?4 AND (?5 IS NULL OR code = ?5) AND repo = ?6 AND (SELECT p.status FROM projects p WHERE p.id = project_tasks.project_id) = 'active' "
                        "RETURNING project_id", project.task_id, code, int(project.follow), "waiting_owner" if project.follow else "ready",
                        a["task"] if follow else None, row["repo"])  # the approved repository; Try again may replace a cancelled code task
                    if pid is None:
                        raise _Refused("project_task_state")
                    await tx.execute("INSERT INTO project_runs (ref, project_id, task_id, kind, status, finished_at) VALUES (?1, ?2, ?3, 'code', 'ok', "
                                     + _NOW + ") ON CONFLICT (ref) DO NOTHING", code, pid, project.task_id)
                await tx.execute("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
                                 "VALUES ('code', ?1, 'request', ?4, NULL, ?2, ?3)", code, f"{row['owner']}/{row['repo']}", f"agent:{p.id}",
                                 "self" if selfy else "repo")
        except _Refused as e:
            return await refuse(str(e))
        self._spawn(self._start(code), code)
        self._log("code.requested", code=code, agent=p.id)
        return ToolResult(ok=True, content=f"Code task started: {code} on {row['repo']}, branch {row['branch']}. "
                          "I will post the pull request here." + ("\n" + S16 if selfy else ""), data={"code": code})

    @staticmethod
    async def _grow_caps(tx, grow, day):
        """Spec 3.4.5, inside the request tx: open/day/signal caps (self_grow only) and the C-18 re-read of the group."""
        if grow.origin == "self_grow":
            if await tx.fetchval("SELECT count(*) FROM gap_tasks g JOIN code_tasks c ON c.code = g.code WHERE g.origin = 'self_grow' AND "
                                 "(c.status IN ('cloning','running','shipping','open') OR (c.status IN ('failed','swept') AND c.pr_number IS NOT NULL))"
                                 ) >= GROW_OPEN_MAX:
                raise _Refused("grow_limit_open")
            if await tx.fetchval("SELECT count(*) FROM gap_tasks WHERE origin = 'self_grow' AND day = ?1", day) >= GROW_DAY_MAX:
                raise _Refused("grow_limit_day")
            if await tx.fetchval("SELECT slug GLOB 'sig-*' FROM gap_groups WHERE id = ?1", grow.group_id) and await tx.fetchval(
                    "SELECT count(*) FROM gap_tasks t JOIN gap_groups p ON p.id = t.group_id WHERE t.origin = 'self_grow' AND t.day = ?1 "
                    "AND p.signal_key IS NOT NULL", day) >= GROW_SIGNAL_DAY_MAX:
                raise _Refused("grow_signal_day")
        if grow.origin in ("self_grow", "gap_build"):  # C-18
            ua = await tx.fetchval("SELECT updated_at FROM gap_groups WHERE id = ?1", grow.group_id)
            ids = tuple(r["id"] for r in await tx.fetch("SELECT id FROM gaps WHERE group_id = ?1 ORDER BY id", grow.group_id))
            if ua != grow.updated_at or ids != tuple(grow.members):
                raise _Refused("group_busy")

    async def _fix_caps(self, tx, fix, day):
        """TASK-099 (spec 6.2, 11.1), inside the request tx: the day cap and the slot."""
        from core.growth import fixes as FX  # lazy: the fix service imports this module lazily

        if await tx.fetchval("SELECT count(*) FROM fix_tasks WHERE kind='fix' AND day=?1", day) >= FX.FIX_DAY_MAX:
            raise _Refused("fix_limit_day")
        if await tx.fetchval(FX.SLOT_HELD, fix.group_id, FX._iso(self._now() - dt.timedelta(seconds=FX.WINDOW_S))):
            raise _Refused("fix_busy")

    async def _fix_rows(self, tx, fix, code, day):
        attempt = await tx.fetchval("UPDATE fix_groups SET status='building', attempts=attempts+1, code=?2, updated_at=" + _NOW +
                                    " WHERE id=?1 AND status='cause' AND attempts<2 RETURNING attempts", fix.group_id, code)
        if attempt is None:
            raise _Refused("fix_group_state")
        await tx.execute(
            "INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, test_path) "
            "SELECT ?1, ?2, 'fix', ?3, n, ?4, 'tests/fixes/test_fg' || ?2 || '_' || n || '.py' "
            "FROM (SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM fix_tasks WHERE group_id = ?2)", code, fix.group_id, attempt, day)

    async def _fix_rework(self, tx, fix, code):
        """Rework of the same code task: attempts, seq and test_path stay, both verdicts go."""
        # one statement: a send-back is counted only when its rework starts (spec 8.3); a group still in `pr` reworks for red CI
        if await tx.fetchval(
                "UPDATE fix_tasks SET qa_back=max(qa_back, qa IS 'return'), sec_back=max(sec_back, sec IS 'return'), review_head=NULL, "
                "qa=NULL, sec=NULL, ci_back=max(ci_back, (SELECT status='pr' FROM fix_groups WHERE id=?2)) "
                "WHERE code=?1 AND group_id=?2 AND kind='fix' RETURNING 1", code, fix.group_id) is None \
                or await tx.fetchval("UPDATE fix_groups SET status='building', next_at=NULL, updated_at=" + _NOW +
                                     " WHERE id=?1 AND code=?2 AND status IN ('building','review','pr') RETURNING id", fix.group_id, code) is None:
            raise _Refused("fix_group_state")

    async def _trust(self, tx, code, names, origin, actor):
        """Spec 3.13 / 3.4.5 (N2): the only writer of self_tool_trust. An existing untrusted folder is never lifted."""
        # RV-1 (A4): a folder may be in flight in a staff PR (open, or merged and not yet live), so it is never lifted then
        inflight = bool(names) and bool(await tx.fetchval(
            "SELECT 1 FROM gap_tasks WHERE code=?1 AND origin='self_grow' UNION ALL SELECT 1 FROM gap_groups "
            "WHERE status IN ('building','shipped') AND (code IS NULL OR code != ?1) LIMIT 1", code))
        for name in names:
            if await tx.fetchval("SELECT 1 FROM self_tool_trust WHERE name=?1", name):
                continue
            if inflight or os.path.isdir(os.path.join(self.root, "tools", "self", name)):
                await self._tx_audit(tx, code, "refuse", "self_tool_trust", name, actor)
            elif await tx.fetchval("INSERT INTO self_tool_trust (name, code, origin) VALUES (?1, ?2, ?3) ON CONFLICT (name) DO NOTHING RETURNING name",
                                   name, code, origin):
                await self._tx_audit(tx, code, "add", "self_tool_trust", name, actor)

    @staticmethod
    async def _tx_audit(tx, ref, action, field, new, actor):
        await tx.execute("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) VALUES ('code', ?1, ?2, ?3, NULL, ?4, ?5)",
                         ref, action, field, new, actor)

    async def _grow_rows(self, tx, grow, code, day, ctx, pid):
        """Spec 3.4.5 after the code_tasks INSERT: group -> building, gap_tasks row, build and skip audits (all in the request tx)."""
        allowed = "'open','failed'" + (",'parked'" if grow.origin == "gap_build" else "")  # constants, never user text
        if await tx.fetchval("UPDATE gap_groups SET status='building', attempts = attempts + 1, code=?2, note=NULL, updated_at=" + _NOW +
                             " WHERE id=?1 AND status IN (" + allowed + ") RETURNING id", grow.group_id, code) is None:
            raise _Refused("group_busy")
        await tx.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids, notify_ids) VALUES (?1,?2,?3,?4,?5,?6)", code, grow.group_id,
                         grow.origin, day, json.dumps(list(grow.gap_ids)), json.dumps(list(grow.notify_ids)))
        ids = ",".join(map(str, grow.gap_ids[:20])) + (f"+{len(grow.gap_ids) - 20}" if len(grow.gap_ids) > 20 else "")
        if grow.origin == "self_grow":
            await self._tx_audit(tx, code, "build", "self_grow", f"GG-{grow.group_id}:gaps={ids}", f"agent:{pid}")
        else:
            await self._tx_audit(tx, code, "build", "gap_build", f"GG-{grow.group_id}", f"discord:{ctx.human_actor.user_id}")
        for i in grow.skipped:  # C-15
            await self._tx_audit(tx, f"GAP-{i}", "set", "goal_protected", "skipped", f"agent:{pid}")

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
            self._log("code.no_changes" if quiet else "code.failed", "INFO" if quiet or token == "review_wait" else "WARNING",
                      code=code, status=token)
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
                if await self._is_fix(code):  # spec 6.2: the base the checks and the proof compare with
                    await db.execute("UPDATE fix_tasks SET base_sha=?2 WHERE code=?1", code, await G.rev_parse(code, "HEAD"))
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
        if await self._is_fix(code):
            return None  # spec 6.2: no GitHub comment reaches the worker of a fix
        return await self._review(row) if row["pr_number"] else None

    async def _review(self, row) -> str | None:
        """G060-07: only OWNER/MEMBER/COLLABORATOR comments, fail closed; newest first, <= 20 KiB."""
        if row["target"] == "self":  # token C through SelfPR (G2T088-03): no gateway, trusted filter and REVIEW_CAP inside
            try:
                return "\n---\n".join(i["body"] for i in await self._selfpr().comments(row["pr_number"])) or None
            except SP.SelfPrError as e:
                self._log("code.review_failed", "WARNING", code=row["code"], status=e.code)
                return None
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
        payload["grow"] = bool(await self.ctx.db.fetchval("SELECT 1 FROM gap_tasks WHERE code=?1 AND origin='self_grow'", code))  # also follow-ups
        if payload["grow"] or await self._is_gap_build(code):  # locked: trusted tool folders a staff-driven row may not rewrite (spec 3.13)
            payload["locked"] = await self._locked(code)
        t = await self.ctx.db.fetchrow("SELECT t.group_id, t.attempt, t.seq, t.test_path, t.base_sha, g.lines, c.goal FROM fix_tasks t "
                                       "JOIN code_tasks c ON c.code=t.code JOIN fix_groups g ON g.id=t.group_id WHERE t.code=?1", code)
        if t:
            # what GitHub already has: _prepare has just fetched the branch of a pushed row
            onto = await G.rev_parse(code, "FETCH_HEAD") if row["pushed_sha"] else t["base_sha"]
            payload["fix"] = {**self._fix_payload(t), "onto": onto, "auto_open": await st.self_enabled("fixes.auto_merge")}
        jid = await self.ctx.jobs.enqueue("code_task", payload, f"agent:{row['last_requested_by']}", payload["timeout_s"])
        await self.ctx.db.execute("UPDATE code_tasks SET status='running', job_id=?2, updated_at=" + _NOW + " WHERE code=?1 AND status='cloning'",
                                  code, jid)

    def _fix_payload(self, t) -> dict:
        from core.growth.fixes import log_values

        prompt = (PROJECT_ROOT / self.ctx.config.prompts_dir / "_system" / "fix-task.md").read_text(encoding="utf-8")
        note = prompt.split("=== WORKER ===\n", 1)[1].replace("{test_path}", t["test_path"]).replace("{python}", sys.executable)
        # the stored lines roll while the clone runs: the worker reads those of the goal (only its tail, the cause is model text)
        lines = json.loads(t["lines"]) + t["goal"].rsplit("log lines:\n", 1)[-1].split("\n")
        return {"group": t["group_id"], "attempt": t["attempt"], "seq": t["seq"], "test_path": t["test_path"], "base_sha": t["base_sha"],
                "note": note, "values": log_values(lines)}

    async def _grow_info(self, code):
        """(group_id, kind, gap_ids) of a grow row, or None (spec 3.4.10; PR text, C-12)."""
        r = await self.ctx.db.fetchrow("SELECT t.group_id, p.kind, t.gap_ids FROM gap_tasks t JOIN gap_groups p ON p.id = t.group_id WHERE t.code=?1", code)
        return r and (r["group_id"], r["kind"], tuple(json.loads(r["gap_ids"])))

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
        if await self._is_fix(code):  # spec 8.1 step 1: it waits for the reviews and never looks busy to the deployer
            if await self.ctx.db.fetchval("UPDATE code_tasks SET status='failed', error='review_wait', head_sha=?2, updated_at=" + _NOW +
                                          " WHERE code=?1 AND status IN ('cloning','running') RETURNING 1", code, sha):
                self._log("code.review_wait", code=code)
            return
        row = await self.ctx.db.fetchrow(
            "UPDATE code_tasks SET status='shipping', head_sha=?2, error=NULL, updated_at=" + _NOW +
            " WHERE code=?1 AND status IN ('cloning','running') RETURNING *", code, sha)
        if row is not None:
            self._spawn(self._ship(code, res), code)

    # ---- ship (3.9): background, never inline in the runner
    def _hit(self, *texts) -> bool:
        blob = "\n".join(texts).encode()
        return any(f in blob for v in _secret_values(self.environ) for f in _forms(v))

    async def _scan(self, row, extra=()) -> bool:
        """True when a secret form (every _secret_values value, MCP_GITHUB_TOKEN included) is in the added lines not on any remote ref.
        Self rows also scan commit messages, branch and `extra` (PR title and body), and refuse PII in messages and branch (G1T088-08)."""
        base = ["log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--format=", row["head_sha"], "--not", "--remotes"]
        added = "\n".join(K.added_lines(await G._local(row["code"], base, cap=8 << 20)))
        if row["target"] != "self":
            return self._hit(added)
        msgs = (await G._local(row["code"], ["log", "--no-color", "--format=%B"] + base[7:], cap=1 << 20)).decode(errors="replace")  # no -p: messages only
        return self._hit(added, msgs, row["branch"], *extra) or any(SP.mask_pii(x) != x for x in (msgs, row["branch"])) or SP.phone_in_branch(row["branch"])

    def _self_text(self, row, res, grow=None):
        """(title, body) for the public PR: scanned raw, PII masked, neutralised, marker last (spec 3.3 step 3-4).
        grow = _grow_info(): fixed title, gap ids instead of the goal, ids masked (C-12)."""
        s, persona = res.get("summary") or {}, self.ctx.personas.get(row["last_requested_by"])
        title, goal = s.get("title") or K.clean_title(row["goal"].split("\n")[0]) or "Code task", row["goal"]
        if grow is not None:
            gid, kind, ids = grow
            title = f"Self-grow GG-{gid}: {kind}"
            goal = title + "\nGaps: " + ", ".join(f"GAP-{i}" for i in ids[:20]) + (f" +{len(ids) - 20}" if len(ids) > 20 else "")
        body = prompts.pr_body(row["code"], persona.name if persona else "AI", row["branch"], SP.BASE, goal, s, res.get("test_tail", ""),
                               res.get("flags") or [], footer=prompts.SELF_FOOTER)
        if self._hit(title, body):
            raise G.GitError("secret_found")
        if grow is not None:
            body = SP.mask_ids(mask_secrets(body))
        return (SP.mask_pii(title), SP.body_with_marker(SP.mask_pii(body), row["code"], row["runs"], row["tainted"], row["head_sha"]))

    def _fix_text(self, row, fix, auto):
        """(title, body) of a fix PR (spec 9.1): `_self_text` would publish the goal, the worker's summary and the test tail.
        `auto` (`_v2_allowed`) gives the v2 marker, but never for a tainted row or one a Founder already has (`founder`)."""
        title, body = f"Fix FG-{fix['group_id']}", prompts.fix_body(row["code"], fix["group_id"], fix["attempt"])
        if fix["kind"] == "revert":  # ids only, and none of the claims of fix_body: a revert has no test and no reviews
            title, body = f"Revert {title}", (
                f"## Summary\nUndoes the fix of group FG-{fix['group_id']} (commit {fix['reverts'][:7]}), which went bad after it was merged."
                "\n\n## Checks by the host\n- Every file of that commit gets back its earlier content and mode; no other file changes."
                f"\n\n---\nRevert task {row['code']}, made by the host. Without the fix tier this pull request waits for a Founder.")
        if self._hit(title, body):
            raise G.GitError("secret_found")
        if not auto or row["tainted"] or fix["founder"]:
            return title, SP.body_with_marker(body, row["code"], row["runs"], row["tainted"], row["head_sha"])
        line = (SP.marker2_revert(row["code"], row["head_sha"], fix["reverts"]) if fix["kind"] == "revert" else
                SP.marker2_fix(row["code"], row["runs"], row["head_sha"], fix["test_path"]))
        return title, SP.body_with_line(body, line)

    # ---- TASK-099 (spec 9.3, 13): where a v2 marker may stand
    async def _v2_allowed(self, kind) -> bool:
        """A revert is held only by `fixes.auto_merge`: a stop and `fixes.enabled` off do not keep a bad fix in."""
        st = self.ctx.settings
        return await st.self_enabled("fixes.auto_merge") and (
            kind == "revert" or (await st.self_enabled("fixes.enabled") and not await fix_stopped(self.ctx.db)))

    async def _strip_marker(self, sp, code, n, body=None) -> bool:
        """The classifier's `edited` run then answers `founder`. The marker never comes back (`founder=1`, set before the PATCH).
        A failed call is tried again by the next watcher tick."""
        try:
            if body is None:
                pr = await sp.read(n)
                if pr.get("state") != "open" or pr.get("merged") is True:
                    return False
                body = pr.get("body")
            if not isinstance(body, str) or "employee-self v2" not in body:
                return False
            await self.ctx.db.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", code)
            await sp.update_body(n, "\n".join(ln for ln in body.split("\n") if "employee-self" not in ln.lower()))
        except SP.SelfPrError as e:
            self._log("code.self_watch_failed", "WARNING", code=code, status=e.code)
            return False
        self._log("code.self_marker_stripped", "NOTICE", code=code)
        return True

    async def strip_fix_markers(self, busy=False) -> int:
        """Every open fix PR whose marker may not stand now. `busy`: only the rows the watcher does not read (a rework or a ship
        in progress). shortcut: one GET per unmerged fix row, closed ones too; add a state filter once they reach ~100."""
        rows = await self.ctx.db.fetch(
            "SELECT t.code, t.kind, c.pr_number FROM fix_tasks t JOIN code_tasks c ON c.code=t.code "
            "WHERE c.pr_number IS NOT NULL AND c.merge_sha IS NULL AND (?1=0 OR c.status IN ('cloning','running','shipping'))", int(busy))
        done = 0
        for r in rows:
            if not await self._v2_allowed(r["kind"]):
                done += await self._strip_marker(self._selfpr(), r["code"], r["pr_number"])
        return done

    # ---- TASK-099 (spec 8.1): a fix is pushed only with both accepts for its exact head
    async def _fix_refusal(self, row, fix) -> str | None:
        """None, or the failure token that keeps this fix row on the host."""
        st = self.ctx.settings
        if fix["kind"] == "revert":  # spec 10.4: ships while off or stopped; only the exact inverse of the merge leaves the host
            if not await st.self_enabled("code.self_enabled"):
                return "self_disabled"
            code = row["code"]
            made = await G.range_raw(code, fix["base_sha"], row["head_sha"])
            bad = await G.range_raw(code, await G.rev_parse(code, fix["reverts"] + "^1"), fix["reverts"])
            same = {e[5]: e[1:5] for e in made} == {e[5]: (e[2], e[1], e[4], e[3]) for e in bad}
            return None if made and same else "revert_conflict"
        if (fix["kind"] != "fix"
                or (fix["qa"], fix["sec"], fix["review_head"]) != ("accept", "accept", row["head_sha"])
                or not await st.self_enabled("fixes.enabled") or not await st.self_enabled("code.self_enabled")
                or await fix_stopped(self.ctx.db)):
            return "review_wait"  # it waits again; no attempt is used
        entries = await G.range_raw(row["code"], fix["base_sha"], row["head_sha"])
        return FC.path_check(entries, fix["test_path"], await st.self_enabled("fixes.auto_merge"))

    async def ship_fix(self, code) -> str:
        """Host only, called by the fix runner when both reviews accept. -> ok | fixes_off | self_disabled | fix_group_state."""
        st = self.ctx.settings
        if not await st.self_enabled("fixes.enabled") or await fix_stopped(self.ctx.db):
            return "fixes_off"
        if not await st.self_enabled("code.self_enabled"):
            return "self_disabled"
        if not await self.ctx.db.fetchval(
                "UPDATE code_tasks SET status='shipping', error=NULL, updated_at=" + _NOW + " WHERE code=?1 AND status='failed' AND "
                "error='review_wait' AND head_sha=(SELECT review_head FROM fix_tasks WHERE code=?1 AND kind='fix' AND qa='accept' "
                "AND sec='accept') RETURNING 1", code):
            return "fix_group_state"
        self._spawn(self._ship(code, None), code)
        return "ok"

    # ---- TASK-099 (spec 10.4): the revert of a bad fix
    async def start_revert(self, group_id: int, merge_sha: str) -> str:
        """Host only. One revert per merge; no model, worker or job, and no slot or cap. -> ok | self_disabled | not_configured |
        already_reverted | revert_conflict | another failure token."""
        st, c = self.ctx.settings, self.ctx.config
        if not await st.code_enabled() or not await st.self_enabled("code.self_enabled"):
            return "self_disabled"
        if sys.platform == "darwin" or self._self_unconfigured():
            return "not_configured"
        day = self._now().astimezone(ZoneInfo(getattr(c, "app_timezone", "Asia/Bangkok"))).date().isoformat()
        async with self.ctx.db.transaction() as tx:
            if await tx.fetchval("SELECT 1 FROM fix_tasks WHERE kind='revert' AND reverts=?1 AND state != 'failed'", merge_sha):
                return "ok"
            bad = await tx.fetchrow("SELECT t.attempt, g.thread_id, (SELECT COALESCE(MAX(seq), 0) + 1 FROM fix_tasks WHERE group_id=g.id) AS seq "
                                    "FROM fix_groups g JOIN fix_tasks t ON t.code=g.code WHERE g.id=?1", group_id)
            if bad is None:
                return "fix_group_state"
            if bad["seq"] > 99:  # no number left: by hand
                return "attempts_used"
            n = await tx.fetchval("INSERT INTO code_counters (kind, dept, last) VALUES ('code', 'DEV', 1) "
                                  "ON CONFLICT (kind, dept) DO UPDATE SET last = last + 1 RETURNING last")
            code = f"CT-DEV-{n:04d}"
            await tx.execute(
                "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, default_branch, branch, goal, origin,"
                " origin_channel_id, origin_thread_id, target, fork_owner) VALUES (?1,'DEV','tek','tek',?2,?3,'master','master',?4,?5,'discord',"
                "?6,?7,'self',?8)", code, *G.UPSTREAM, branch_name(code, f"revert fg {group_id}"), f"Revert Fix FG-{group_id}",
                c.approval_channel_id, bad["thread_id"], G.FORK_OWNER)
            await tx.execute("INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, reverts) VALUES (?1,?2,'revert',?3,?4,?5,?6)",
                             code, group_id, bad["attempt"], bad["seq"], day, merge_sha)
            await self._tx_audit(tx, code, "request", "self", f"FG-{group_id}:revert", "agent:tek")
        try:
            await self._revert_commit(await self._row(code), group_id, merge_sha)
        except Exception as e:
            token = e.token if isinstance(e, G.GitError) else "internal_error"
            done = token == "already_reverted"
            await self.ctx.db.execute("UPDATE fix_tasks SET state=?2 WHERE code=?1", code, "done" if done else "failed")
            if done:
                await self.ctx.db.execute("UPDATE code_tasks SET status='closed', error=?2, updated_at=" + _NOW +
                                          " WHERE code=?1 AND status='cloning'", code, token)
            else:
                await self._fail(code, token, note=False)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(W.rm, code)
            return token
        return "ok"

    async def _revert_commit(self, row, group_id, merge_sha) -> None:
        """Upstream master, the parent's blobs and modes for every path of the merge, one commit, then `_ship`."""
        code, owner, repo, tok = row["code"], row["owner"], row["repo"], self._tok(row)
        W.rm(code)
        await G.clone(code, owner, repo, "master", tok, max_bytes=await self.ctx.settings.code_int("code.workspace_max_mb") << 20)
        await G.switch_new(code, row["branch"])
        base = await G.rev_parse(code, "HEAD")
        await G.fetch_commit(code, owner, repo, merge_sha, tok)
        changed = await G.range_raw(code, await G.rev_parse(code, merge_sha + "^1"), merge_sha)
        head, gone = await G.tree_entries(code, "HEAD"), ("000000", "0" * 40)
        if all(head.get(p, gone) == (om, was) for _, om, _, was, _, p in changed):
            raise G.GitError("already_reverted")
        if any(head.get(p, gone) != (nm, now) for _, _, nm, _, now, p in changed):
            raise G.GitError("revert_conflict")
        await G.set_index(code, [(om, was, p) for _, om, _, was, _, p in changed])
        sha = await G.commit(code, "Tek (AI)", self.ctx.config.code_commit_email,
                             f"Revert Fix FG-{group_id}\n\nCode-Task: {code}\n", self_row=True)
        await self.ctx.db.execute("UPDATE fix_tasks SET base_sha=?2 WHERE code=?1", code, base)
        if await self.ctx.db.fetchval("UPDATE code_tasks SET status='shipping', head_sha=?2, updated_at=" + _NOW +
                                      " WHERE code=?1 AND status='cloning' RETURNING 1", code, sha):
            self._spawn(self._ship(code, None), code)

    async def rolled_back(self, merge_sha) -> bool:
        """Spec 10.3: the deployer rolled back a commit that holds `merge_sha`. Unreadable means no."""
        # shortcut: one compare per tick while such a status file stands and a fix is merged; cache by (sha, sha) if the rate limit is met
        d = SP.deploy_status(self.status_path, self.status_owner)
        if not d or d["outcome"] != "rolled_back":
            return False
        try:
            return await self._selfpr().compare(merge_sha, d["sha"]) in ("ahead", "identical")
        except SP.SelfPrError:
            return False

    async def fix_paths(self, code) -> list[str]:
        """The names between base_sha and head_sha of a fix row, as `_ship` judges them; raises GitError without a workspace."""
        r = await self.ctx.db.fetchrow("SELECT t.base_sha, c.head_sha FROM fix_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.code=?1", code)
        return [e[5] for e in await G.range_raw(code, r and r["base_sha"], r and r["head_sha"])]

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

    async def _is_gap_build(self, code):
        return bool(await self.ctx.db.fetchval("SELECT 1 FROM gap_tasks WHERE code=?1 AND origin='gap_build'", code))

    async def _locked(self, code):
        """Trusted tool names a staff-driven row may not rewrite; a gap_build row's own just-trusted tool is the one it builds."""
        return [r["name"] for r in await self.ctx.db.fetch(
            "SELECT name FROM self_tool_trust WHERE NOT (code=?1 AND origin='gap_build') ORDER BY name", code)]

    async def _hits_trusted(self, row):
        """True when a grow or gap_build row's unpushed commits touch tools/self/<trusted name>/ (trust re-read now, not at enqueue)."""
        code = row["code"]
        grow = bool(await self.ctx.db.fetchval("SELECT 1 FROM gap_tasks WHERE code=?1 AND origin='self_grow'", code))
        if not grow and not await self._is_gap_build(code):
            return False
        names, own = await self._locked(code), await self._project_tool(code)
        if not names and not own:
            return False
        out = await G._local(code, ["log", "--name-only", "--no-renames", "-z", "--format=", row["head_sha"], "--not", "--remotes"], cap=8 << 20)
        paths = out.decode(errors="replace").split("\0")
        return any(K.path_rule(p, True, grow, names) or (own and not p.startswith(own)) for p in paths if p)

    async def _project_tool(self, code):
        """G2T096-02: the one folder a build asked for by a project round may touch, else None (a Founder's `/gap build` is not bound to it)."""
        gid = await self.ctx.db.fetchval("SELECT g.id FROM gap_tasks t JOIN gap_groups g ON g.id=t.group_id WHERE t.code=?1 AND t.origin='self_grow' AND g.slug GLOB 'prj-*'", code)
        return f"tools/self/prj{gid}/" if gid else None

    async def _ship(self, code, res):
        try:
            row = await self._row(code)
            if row is None or row["status"] != "shipping":
                return
            fix = await self.ctx.db.fetchrow("SELECT * FROM fix_tasks WHERE code=?1", code)
            if fix is not None and (token := await self._fix_refusal(row, fix)):  # spec 8.1 step 3: before anything is pushed
                return await self._fail(code, token, note=False)
            selfy, text = row["target"] == "self", ()
            if selfy and not await self.ctx.settings.self_enabled("code.self_enabled"):
                return await self._fail(code, "self_disabled")
            if selfy and await self.ctx.db.fetchval("SELECT 1 FROM gap_tasks WHERE code=?1 AND origin='self_grow'", code) \
                    and not await self.ctx.settings.self_enabled("growth.self_grow.enabled"):
                return await self._fail(code, "grow_disabled")  # N5: no push, no PR
            if selfy and await self._hits_trusted(row):  # RV-1: `locked` was snapshotted at enqueue; a tool trusted since may not be rewritten
                return await self._fail(code, "protected_path")
            try:
                if fix is not None:
                    text = self._fix_text(row, fix, await self._v2_allowed(fix["kind"]))
                    if "employee-self v2 " not in text[1]:  # a Founder merges this one, also after a later rework
                        await self.ctx.db.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", code)
                elif selfy:
                    text = self._self_text(row, res or {}, await self._grow_info(code))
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
            if fix is not None and "employee-self v2 " in text[1]:
                # G1T099-15: a stop cannot see a PR that is being opened. The number is stored first, so a later stop sees it.
                await self.ctx.db.execute("UPDATE code_tasks SET pr_number=?2, pr_url=?3 WHERE code=?1", code, pr, url)
                if not await self._v2_allowed(fix["kind"]):
                    await self._strip_marker(self._selfpr(), code, pr)
            row = await self.ctx.db.fetchrow(
                "UPDATE code_tasks SET status='open', pr_number=?2, pr_url=?3, error=NULL, activity_at=" + _NOW + ", updated_at=" + _NOW +
                " WHERE code=?1 AND status='shipping' RETURNING *", code, pr, url)
            if row is None:
                return
            self._log("code.pr_opened", "INFO", code=code, status="open", by=row["last_requested_by"])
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
        """One instance per token pair and opener, so the token-expiry data (`_exp`) survives between calls."""
        key = (self.environ.get("SELF_FORK_TOKEN") or "", self.environ.get("SELF_PR_TOKEN") or "", self.sp_opener or SP.urllib_opener)
        if self._sp is None or self._sp_key != key:
            self._sp, self._sp_key = SP.SelfPR(key[0], key[1], opener=key[2]), key
        return self._sp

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

    async def _post(self, row, text: str, cid=None, force=False) -> bool:
        """Thread message (or channel `cid`, e.g. HQ) as the last requester (worker-written text is marked by prompts.thread_text). True when sent.
        A fix row posts nothing here (TASK-099 spec 9.4, section 15 does); `force` is for the token notices."""
        try:
            if not force and await self._is_fix(row["code"]):
                return True
            ctx = self.ctx
            persona, sinks = ctx.personas.get(row["last_requested_by"]), getattr(ctx, "sinks", None)
            hq, cid = cid is not None, cid or row["origin_thread_id"] or row["origin_channel_id"]
            if persona is None or sinks is None:
                return True  # nowhere to send: not a transient failure, so no retry
            chan = ctx.bot.get_channel(cid) if getattr(ctx, "bot", None) else cid
            if chan is None:
                return not hq  # G2T088-07: a cold HQ cache is retried; a gone thread is not
            sink = sinks.for_channel(chan, persona, fallback=True)
            await sink.start()
            await sink.write(text[:1900])
            await sink.finish()
            return True
        except Exception as e:
            self._log("code.post_failed", "WARNING", code=row["code"], error=type(e).__name__)
            return False

    # ---- watcher (spec 3.5, 3.5a, 3.5c): self rows only; the AI never merges
    def _now(self):
        return self.clock() if self.clock else dt.datetime.now(dt.timezone.utc)

    def _age(self, row) -> float:
        try:
            return (self._now() - dt.datetime.strptime(row["activity_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return 0.0

    def _app(self):
        c = self.ctx.config
        return getattr(c, "self_app_slug", None), getattr(c, "self_app_bot_id", None)

    async def _hq(self, row, text, force=False) -> bool:
        cid = getattr(self.ctx.config, "approval_channel_id", None)
        return await self._post(row, text, cid, **({"force": True} if force else {})) if cid else True

    async def _hq_bounded(self, row, text, key) -> bool:
        """G2T088-07: True when the HQ send worked, or after HQ_RETRY_MAX failed ticks (ERROR logged) so a deleted HQ channel cannot hold a row open."""
        if await self._hq(row, text):
            self._hq_fail.pop(key, None)
            return True
        n = self._hq_fail[key] = self._hq_fail.get(key, 0) + 1  # shortcut: in memory, a restart resets the budget
        if n >= HQ_RETRY_MAX:
            self._log("code.hq_notice_dropped", "ERROR", code=row["code"], key=key[:40], tries=n)
            self._hq_fail.pop(key, None)
            return True
        return False

    async def _hq_embed(self, row, embed):
        try:
            if await self._is_fix(row["code"]):
                return
            persona, sinks, cid = self.ctx.personas.get(row["last_requested_by"]), getattr(self.ctx, "sinks", None), getattr(self.ctx.config, "approval_channel_id", None)
            chan = (self.ctx.bot.get_channel(cid) if getattr(self.ctx, "bot", None) else cid) if cid else None
            if persona is not None and sinks is not None and chan is not None:
                await sinks.for_channel(chan, persona, fallback=True).send_embed(embed)
        except Exception as e:
            self._log("code.post_failed", "WARNING", code=row["code"], error=type(e).__name__)

    async def _seen(self, code, action, field, new) -> bool:
        return bool(await self.ctx.db.fetchval("SELECT count(*) FROM audit_log WHERE scope='code' AND ref=?1 AND action=?2 AND field=?3 AND new_value=?4",
                                               code, action, field, new))

    def start_watch(self):
        """Every WATCH_S, first tick now (ext calls it once after `recover`)."""
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.ensure_future(self._watch_loop())

    async def _watch_loop(self):
        while True:
            try:
                await self.watch()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("code.self_watch_failed", "WARNING", error=type(e).__name__)
            await asyncio.sleep(WATCH_S)

    async def watch(self) -> None:
        """One tick. An error on one row is logged as WARNING and retried next tick."""
        if not all(self.environ.get(k) for k in ("SELF_FORK_TOKEN", "SELF_PR_TOKEN")):
            return
        await self.strip_fix_markers(busy=True)
        now = self._now()
        due = self._check_at is None or (now - self._check_at).total_seconds() >= CHECK_S
        # shortcut: reopen polling has no age bound (one GET per unmerged closed row per 10 min); add a window once rows reach ~100
        rows = await self.ctx.db.fetch(
            "SELECT * FROM code_tasks WHERE target='self' AND pr_number IS NOT NULL AND (status IN ('open','failed','swept') "
            "OR (?1 AND status='closed' AND deploy='waiting') OR (?1 AND status IN ('closed','cancelled') AND merge_sha IS NULL)) "
            "ORDER BY created_at, code", 1 if due else 0)
        if not rows:
            return
        if due:
            self._check_at = now
        on, sp = await self.ctx.settings.self_enabled("code.self_enabled"), self._selfpr()
        grow_off = (frozenset() if await self.ctx.settings.self_enabled("growth.self_grow.enabled") else
                    frozenset(r["code"] for r in await self.ctx.db.fetch("SELECT code FROM gap_tasks WHERE origin='self_grow'")))  # C-11
        for row in rows:
            try:
                await self._watch_row(sp, row, on, grow_off)
                self._auth_n = 0
            except asyncio.CancelledError:
                raise
            except SP.SelfPrError as e:
                await self._watch_err(row, e.code)
            except Exception as e:
                self._log("code.self_watch_failed", "WARNING", code=row["code"], error=type(e).__name__)
        await self._token_expiry(sp, rows[0], now)

    async def _token_expiry(self, sp, row, now):
        """S14 to HQ once per token per day (audit escalate/token, new_value = name:date)."""
        for which in sp.expiring(now):
            name, day = _TOKEN_NAMES[which], now.strftime("%Y-%m-%d")
            self._log("code.self_token_expiring", "WARNING", token=name, days=sp.days_left(which))
            if not await self._seen("self", "escalate", "token", f"{name}:{day}"):
                if await self._hq(row, S14.format(name=name, d=max(sp.days_left(which), 0)), force=True):  # G2T088-07: retried next tick when the send failed
                    await self._audit("self", "escalate", "token", None, f"{name}:{day}")

    async def _watch_err(self, row, token):
        self._log("code.self_watch_failed", "WARNING", code=row["code"], status=token)
        if token == "self_pr_foreign":  # G1T088-06: nothing else is done to a foreign PR
            await self.ctx.db.execute("UPDATE code_tasks SET error=?2 WHERE code=?1 AND error IS NOT ?2", row["code"], token)
        self._auth_n = self._auth_n + 1 if token == "self_pr_auth" else 0
        if self._auth_n == 2:  # two in a row: S15 once until a success or another error resets the count
            await self._hq(row, S15.format(code=row["code"], token=token), force=True)

    async def _watch_row(self, sp, row, on, grow_off=frozenset()):
        n, pr = row["pr_number"], await sp.read(row["pr_number"])
        body, merged = pr.get("body") if isinstance(pr.get("body"), str) else "", pr.get("merged") is True
        if (not on or row["status"] == "cancelled" or row["code"] in grow_off) and pr.get("state") == "open" and not merged and "employee-self" in body.lower():  # G1T088-05c, G2T088-09 (a cancelled row whose PR close failed): once, the marker is gone after
            await sp.update_body(n, "\n".join(ln for ln in body.split("\n") if "employee-self" not in ln.lower()))
            self._log("code.self_marker_stripped", "WARNING", code=row["code"])
            await self.ctx.db.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", row["code"])
        elif pr.get("state") == "open" and not merged and "employee-self v2" in body:  # TASK-099 spec 9.3
            # G2T099B-04: a v2 marker may stand only on a fix row that no Founder has
            t = await self.ctx.db.fetchrow("SELECT kind, founder FROM fix_tasks WHERE code=?1", row["code"])
            if t is None or t["founder"] or not await self._v2_allowed(t["kind"]):
                await self._strip_marker(sp, row["code"], n, body)
        elif (pr.get("state") == "open" and not merged and "employee-self" not in body.lower()
              and ((pr.get("auto_merge") or {}).get("enabled_by") or {}).get("login") == f"{self._app()[0]}[bot]"
              and await self._is_fix(row["code"])):
            # G2T099B-05: stripped a tick ago and still armed by the App, so the classifier did not run. A Founder's arm stays.
            await sp.close(n)
            self._log("code.self_armed_pr_closed", "WARNING", code=row["code"])
            return
        if row["status"] in ("closed", "cancelled"):  # deploy check or reopen check (read above already refused a foreign author)
            return await (self._deploy(sp, row) if row["deploy"] == "waiting" else self._reopen(row, pr, n))
        if merged:
            await self._merged(sp, row, pr)
        elif pr.get("state") == "closed":
            await self._closed(sp, row)
        elif pr.get("state") == "open":
            await self._open(sp, row)

    def _held_fn(self):
        if self._held is None:
            spec = importlib.util.spec_from_file_location("_autodeploy_held", PROJECT_ROOT / "deploy" / "autodeploy.py")
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self._held = m.held
        return self._held

    def _manual(self, files, pr):
        """None, or why a human must deploy: 'held' (held path, unknown file list, loader failure) or 'host' (no detached HEAD here)."""
        try:
            held = self._held_fn()
        except Exception as e:
            self._log("code.self_watch_failed", "WARNING", error=type(e).__name__)
            return "held"
        paths = [f[k] for f in files for k in ("filename", "previous_filename") if isinstance(f.get(k), str)]
        full = type(pr.get("changed_files")) is int and len(files) >= pr["changed_files"]  # one page only: a longer PR fails closed
        if not full or any(held(p) for p in paths):
            return "held"
        return "host" if SP.head_sha(self.root) is None else None

    @staticmethod
    def _tools(files):
        """Distinct tool names in the zone (taken from the path regex), minus whole-tool deletions."""
        names: dict[str, list] = {}
        for f in files:
            m = SP.ZONE_RE.fullmatch(f.get("filename") or "")
            if m:
                names.setdefault(m.group(1), []).append(f.get("status"))
        return [k for k, v in sorted(names.items()) if not (len(v) == 3 and all(s == "removed" for s in v))]

    async def _tool_lines(self, sp, names, sha):
        out = []
        for nm in names:
            try:
                d = prompts.clean(await sp.manifest_desc(nm, sha), 300)
            except SP.SelfPrError as e:
                self._log("code.self_watch_failed", "WARNING", status=e.code)
                d = S20
            out.append(f"self_{nm}: {d}")
        return out

    async def _fast_merge(self, sp, row, files, msha):
        """Spec 3.5a (G1R-03, G1R2-08): merged with no tier. Posts the HQ new-tool notice at-least-once; returns the tier to record."""
        names = self._tools(files)
        if not names:
            return None
        code, slug, bid = row["code"], *self._app()
        app = SP.approved_by(await sp.reviews(row["pr_number"]), slug, bid, row["pushed_sha"])
        if not await self._seen(code, "decide", "tier", "fastmerge:" + msha):
            head = (S1 if app else S19).format(code=code, n=row["pr_number"])
            if not await self._hq_bounded(row, head + "\n" + "\n".join(await self._tool_lines(sp, names, msha)), "fm:" + msha):
                raise SP.SelfPrError("self_pr_unavailable")  # the row stays open: the next tick retries (the PR is merged either way)
            await self._audit(code, "decide", "tier", None, "fastmerge:" + msha)
        return "auto" if app else None

    async def _merged(self, sp, row, pr):
        code, n, msha = row["code"], row["pr_number"], pr.get("merge_commit_sha")
        if not (isinstance(msha, str) and SP._SHA_RE.fullmatch(msha)):
            raise SP.SelfPrError("self_pr_unavailable")
        files = [f for f in await sp.files(n) if isinstance(f, dict)]
        manual = self._manual(files, pr)
        tier = await self._fast_merge(sp, row, files, msha) if row["tier"] is None else None
        now = self._now()
        at = now.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (now.microsecond // 1000)
        r = await self.ctx.db.fetchrow(
            "UPDATE code_tasks SET status='closed', error=NULL, merge_sha=?2, merged_at=?3, deploy=?4, tier=COALESCE(?5, tier), updated_at=" + _NOW +
            " WHERE code=?1 AND status IN ('open','failed','swept') RETURNING *", code, msha, at, "waiting" if manual is None else "manual_required", tier)
        if r is None:
            return
        await self._audit(code, "activate", "merge", None, msha)
        await self._post(r, {None: S4, "held": S5, "host": S5B}[manual].format(code=code, n=n, sha7=msha[:7]))
        with contextlib.suppress(Exception):
            await asyncio.to_thread(W.rm, code)

    async def _closed(self, sp, row):
        code = row["code"]
        try:
            await sp.delete_branch(row["branch"])  # before the status write: a failure is retried (G1T088-15)
        except SP.SelfPrError as e:
            if e.code != "self_pr_not_found":
                raise
        r = await self.ctx.db.fetchrow("UPDATE code_tasks SET status='closed', error='pr_closed', updated_at=" + _NOW +
                                       " WHERE code=?1 AND status IN ('open','failed','swept') RETURNING *", code)
        if r is not None:
            await self._post(r, S9.format(code=code, n=row["pr_number"]))
            with contextlib.suppress(Exception):
                await asyncio.to_thread(W.rm, code)

    async def _grow_row(self, code):
        row = await self.ctx.db.fetchrow("SELECT * FROM code_tasks WHERE code=?1 AND target='self'", code)
        ok = row and row["pr_number"] and not sys.platform == "darwin" and self.environ.get("SELF_PR_TOKEN") and self.environ.get("SELF_FORK_TOKEN")
        return row if ok else None

    async def grow_ci(self, code) -> str:
        """PR CI verdict of a self row: ok | pending | failed | unknown (spec 3.8)."""
        row = await self._grow_row(code)
        if row is None or not (row["pushed_sha"] and row["branch"]):
            return "unknown"
        try:
            sp = self._selfpr()
            return SP.pr_ci_verdict(await sp.pr_ci_runs(row["pushed_sha"]), row["pushed_sha"], row["branch"])
        except SP.SelfPrError as e:
            self._log("code.self_watch_failed", "WARNING", code=code, status=e.code)
            return "unknown"

    async def close_grow_pr(self, code) -> bool:
        """Close a red grow PR once per pushed sha (spec 3.8); True when it was closed now."""
        row = await self._grow_row(code)
        if row is None or not row["pushed_sha"] or await self._seen(code, "cancel", "grow_red", row["pushed_sha"]):
            return False
        try:
            if await self._selfpr().close(row["pr_number"]) != "closed":
                return False
        except SP.SelfPrError as e:  # includes self_pr_foreign: a foreign PR is never touched
            self._log("code.self_watch_failed", "WARNING", code=code, status=e.code)
            return False
        await self._audit(code, "cancel", "grow_red", None, row["pushed_sha"], "agent:praw")
        return True

    async def merged_tools(self, code) -> list[str]:
        """`self_<name>` entries of the merged PR; any error gives []."""
        row = await self._grow_row(code)
        if row is None:
            return []
        try:
            return ["self_" + n for n in self._tools([f for f in await self._selfpr().files(row["pr_number"]) if isinstance(f, dict)])]
        except SP.SelfPrError:
            return []

    async def is_live(self, code) -> bool:
        """True when the running checkout contains the merge commit."""
        row = await self._grow_row(code)
        try:
            run_sha = self._run_sha or SP.head_sha(self.root)
            return bool(row and row["merge_sha"] and run_sha and await self._selfpr().compare(row["merge_sha"], run_sha) in ("ahead", "identical"))
        except SP.SelfPrError:
            return False

    async def _reopen(self, row, pr, n):
        if pr.get("merged") is True and not await self._seen(row["code"], "escalate", "merge", row["pushed_sha"]):
            if await self._hq(row, S18.format(code=row["code"], n=n)):
                await self._audit(row["code"], "escalate", "merge", None, row["pushed_sha"])

    async def _deploy(self, sp, row):
        """Spec 3.5 deploy check: compare, then CI, then the 2 h limit. A failing API call counts as 'not yet'."""
        code, msha = row["code"], row["merge_sha"]
        if self._run_sha is None:
            self._run_sha = SP.head_sha(self.root)  # R: read once (the service restarts after a deploy)
        outcome = None
        try:
            if self._run_sha and await sp.compare(msha, self._run_sha) in ("ahead", "identical"):
                outcome = "deployed"
            elif self._ci_verdict(await sp.ci_runs(msha), msha) == "failed":
                outcome = "ci_failed"
        except SP.SelfPrError as e:
            self._log("code.self_watch_failed", "WARNING", code=code, status=e.code)
        if outcome is None:
            try:
                age = (self._now() - dt.datetime.strptime(row["merged_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                age = 0.0
            if age <= DEPLOY_WAIT_S:
                return
            outcome = "not_live"
        r = await self.ctx.db.fetchrow("UPDATE code_tasks SET deploy=?2, updated_at=" + _NOW + " WHERE code=?1 AND deploy='waiting' RETURNING *", code, outcome)
        if r is None:
            return
        await self._audit(code, "activate", "deploy", None, outcome)
        reason = SP.deploy_reason(msha, self.status_path, self.status_owner) if outcome == "not_live" else None
        text = {"deployed": S6, "ci_failed": S7, "not_live": S8}[outcome].format(code=code, sha7=msha[:7], reason=reason)
        await self._post(r, text)
        if outcome != "deployed":
            await self._hq(r, text)

    def _ci_verdict(self, body, sha):
        if self._ad is None:  # same loader as _held_fn: the deployer's own strict CI filter
            spec = importlib.util.spec_from_file_location("_autodeploy_held", PROJECT_ROOT / "deploy" / "autodeploy.py")
            self._ad = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self._ad)
        return self._ad.ci_verdict(json.dumps(body).encode(), sha)

    def _s3(self, row, reasons, files, web=False):
        from core.tasks.ports import default_embed
        lines, n = [], 0
        for f in files:
            p = SP.path_span(f.get("filename", ""))
            if len(lines) >= 15 or n + len(p) + 1 > 900:
                break
            lines.append(p)
            n += len(p) + 1
        if len(files) > len(lines):
            lines.append("+%d more" % (len(files) - len(lines)))
        e = default_embed("Self-change needs review / งานแก้โค้ดตัวเองรอรีวิว", "", [
            ("Task", row["code"]), ("PR", row["pr_url"] or ""), ("Reasons", reasons), ("Taint", "project round (read web text)" if web else "tainted" if row["tainted"] else "clean"),
            ("Changed paths", "\n".join(lines) or "-")])
        e.set_footer(text=S3_FOOT)
        return e

    async def _open(self, sp, row):
        code, n, sha, tier = row["code"], row["pr_number"], row["pushed_sha"], row["tier"]
        slug, bid = self._app()
        if tier is None:
            v = None
            for c in await sp.issue_comments(n):  # trusted by login + type + int id only (G1R2-09); the last valid one wins
                v = SP.verdict_of(c, slug, bid) or v
            if v and v[1] == sha and v[0] in ("auto", "founder"):
                verdict, reasons = v[0], v[2]
                if verdict == "auto" and not SP.approved_by(await sp.reviews(n), slug, bid, sha):  # G1T088-17e
                    verdict, reasons = "founder", "no_approval"
                files = [f for f in await sp.files(n) if isinstance(f, dict)]
                lines = await self._tool_lines(sp, self._tools(files), sha) if verdict == "auto" else []
                r = await self.ctx.db.fetchrow("UPDATE code_tasks SET tier=?2 WHERE code=?1 AND tier IS NULL AND pushed_sha=?3 AND status IN "
                                               "('open','failed','swept') RETURNING *", code, verdict, sha)
                if r is not None:
                    tier = verdict
                    await self._audit(code, "decide", "tier", None, f"{verdict}:{reasons}")
                    if verdict == "auto":
                        await self._post(r, S1.format(code=code, n=n))
                        if lines:
                            await self._hq(r, S1.format(code=code, n=n) + "\n" + "\n".join(lines))
                    else:
                        await self._post(r, S2.format(code=code, n=n, reasons=reasons))
                        await self._hq_embed(r, self._s3(r, reasons, files, bool(await self._project_tool(code))))
        if tier is None and self._age(row) > 1800 and not await self._seen(code, "escalate", "classifier", sha):
            if "s10:" + sha not in self._hq_fail:  # the thread message goes out once, not on every tick HQ keeps failing
                await self._post(row, S10.format(code=code, n=n))
            if await self._hq_bounded(row, S10.format(code=code, n=n), "s10:" + sha):
                await self._audit(code, "escalate", "classifier", None, sha)
        elif tier == "auto" and self._age(row) > 7200 and not await self._seen(code, "escalate", "stuck", sha):
            if await self._post(row, S11.format(code=code, n=n)):
                await self._audit(code, "escalate", "stuck", None, sha)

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
        if row["target"] == "self" and (row["pr_number"] or row["pushed_sha"]):
            return await self._cancel_self(row)
        return "ok"

    async def _cancel_self(self, row) -> str:
        """Spec 3.11 / G1T088-15: close the PR (token C), then delete the fork branch (token A; 404 = done). The row stays cancelled on any failure."""
        sp = self._selfpr()
        try:
            if row["pr_number"] and await sp.close(row["pr_number"]) != "closed":
                return "ok_pr_open"  # the branch stays: the Founder closes the PR by hand
            await sp.delete_branch(row["branch"])
        except SP.SelfPrError as e:
            if e.code != "self_pr_not_found":
                self._log("code.cancel_self_failed", "WARNING", code=row["code"], status=e.code)
                return e.code
        return "ok"

    # ---- daily sweep (3.10)
    async def sweep(self) -> None:
        db = self.ctx.db
        for r in await db.fetch("SELECT code FROM code_tasks WHERE target='repo' AND status IN ('open','failed','swept') AND pr_number IS NOT NULL"):
            try:
                if await self._pr_closed(await self._row(r["code"])):
                    await self._retire(r["code"], "closed", ("open", "failed", "swept"))
            except Exception as e:
                self._log("code.sweep_failed", "WARNING", code=r["code"], error=type(e).__name__)
        for r in await db.fetch("SELECT code FROM code_tasks WHERE target='repo' AND status IN ('open','failed') AND activity_at < "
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

    async def pr_state(self, code, checks: bool = True) -> dict | None:
        """Spec 8.4: {merged, closed, red} of a company PR, or None when it cannot be read (the caller waits). At most 2 calls;
        the checks call is skipped when the PR is already merged or closed, or `checks` is False."""
        row = await self._row(str(code))
        persona = self.ctx.personas.get(row["last_requested_by"]) if row else None
        if self._gw is None or persona is None or row["target"] != "repo" or not row["pr_number"]:
            return None

        async def read(method):
            r = await self._gw.call_for(persona, "github", "pull_request_read", {"pullNumber": row["pr_number"], "method": method},
                                        run_id=f"project:{code}:{int(time.time())}", repo=row["repo"])
            try:
                return json.loads(r.content.removeprefix(PREFIX.format("github")).strip()) if r.ok else None
            except ValueError:
                return None

        d = await read("get")
        if not isinstance(d, dict) or not isinstance(d.get("merged"), bool):
            return None
        out = {"merged": d["merged"], "closed": d["merged"] or d.get("state") == "closed", "red": False}
        if out["closed"] or not checks:
            return out
        d = await read("get_check_runs")
        runs = d.get("check_runs") if isinstance(d, dict) else None
        if not isinstance(runs, list) or not all(isinstance(i, dict) for i in runs):
            return None  # shape is assumed (live step L-11): unreadable means wait, never red
        out["red"] = bool(runs) and all(i.get("status") == "completed" for i in runs) and any(
            i.get("conclusion") in ("failure", "timed_out", "startup_failure") for i in runs)
        return out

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
