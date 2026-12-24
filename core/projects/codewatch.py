"""Code tasks of projects (spec 8.2 to 8.4, 9.9): start them, follow their pull requests, decide goal cards.
A task is done only when a human merged the pull request; the bot never merges. Nothing here logs project text
or repository names: ids, states and tokens only."""
import asyncio
import hashlib
import re
from datetime import datetime, timedelta, timezone

from core.code.service import GrowCtx, ProjectStart
from core.functions.logs.masking import mask_secrets
from core.projects.plan import _repo_key, hidden, squeeze
from core.projects.render import esc_card
from core.projects.repo import Inc
from core.tools_builtin.service import clean_text

GITHUB_EVERY_S = 600
WAIT = ("task_busy", "project_task_state")  # the only refusals that wait; any other is stuck `code_refused`
CI_MAX = 2
GOAL_MAX = 4000
CI_GOAL = "The checks of pull request #{} fail. Find the cause and fix it. Do not weaken, skip or delete tests."


class _Stop(Exception):
    def __init__(self, token):
        self.token = token


def _clean(s: str) -> str:
    return squeeze(clean_text(hidden(s)))


def base_goal(t: dict) -> str:
    s = f"{t['title']}\n\n{t['what']}\n\nDone when: {t['done_when']}"
    if t["owner_words"]:
        s += f"\n\nNote from the founder: {t['owner_words']}"
    return _clean(s)  # never cut: a founder's limit at the end must not get lost (G2T094-07)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


class CodeWatch:
    def __init__(self, px):
        self.px, self.seen, self.lock = px, {}, asyncio.Lock()
        self.clock = lambda: datetime.now(timezone.utc)  # aware UTC; tests replace it

    # ---- follow-up (8.4) ------------------------------------------------------------------------------------
    async def poll(self) -> None:
        px = self.px
        for t in await px.ctx.db.fetch(
                "SELECT t.* FROM project_tasks t JOIN projects p ON p.id=t.project_id AND p.version=t.version"
                " WHERE t.kind='code' AND t.code IS NOT NULL AND t.status IN ('running','waiting_owner','stuck')"
                " AND p.status IN ('active','paused') ORDER BY t.id"):
            try:
                await self._watch(t)
            except Exception as e:
                px.log("project.tick_failed", "ERROR", project=t["project_id"], task=t["id"], error=type(e).__name__)

    async def _watch(self, t: dict) -> None:
        row = await self.px.ctx.db.fetchrow("SELECT status, error, pr_number, pr_url FROM code_tasks WHERE code=?1", t["code"])
        s, st = t["status"], row["status"] if row else None
        if s == "stuck":  # only watched for a merge
            if row and row["pr_number"]:
                await self._github(t, row)
        elif row is None:
            await self._stuck(t, "code_missing")
        elif st in ("cloning", "running", "shipping"):
            return
        elif st == "failed":
            if row["error"] in ("interrupted", "job_cancelled"):
                n = t["fails"] + 1
                if n >= 3:
                    await self._stuck(t, "code_failed", feedback=row["error"])
                else:
                    at = _iso(self.clock().replace(microsecond=0) + timedelta(seconds=min(60 * 2 ** (n - 1), 900)))
                    await self._move(t, "ready", "code_retry", ("running", "waiting_owner"), fails=Inc(1), next_at=at)
            elif row["error"] == "no_changes":
                await self._stuck(t, "code_no_changes")
            else:
                await self._stuck(t, "code_failed", feedback=(row["error"] or "")[:60])
        elif st == "cancelled":
            await self._stuck(t, "code_cancelled")
        elif st in ("open", "swept", "closed") and row["pr_number"]:
            if s == "running":  # first seen
                said = f"T{t['num']}: pull request ready for review: {row['pr_url']} / T{t['num']}: pull request พร้อมให้รีวิว: {row['pr_url']}"
                if await self._move(t, "waiting_owner", "pr_open", ("running",), text=said if st == "open" else None, fails=0):
                    self.seen[t["id"]] = self.clock()
            else:
                await self._github(t, row)

    async def _github(self, t: dict, row: dict) -> None:
        now = self.clock()
        if (now - self.seen.get(t["id"], datetime.min.replace(tzinfo=timezone.utc))).total_seconds() < GITHUB_EVERY_S:
            return
        self.seen[t["id"]] = now
        px, waiting = self.px, t["status"] == "waiting_owner"
        g = await px.ctx.code.pr_state(t["code"], checks=waiting)
        if g is None:
            return
        if g["merged"]:
            async with px.ctx.db.transaction() as tx:
                d = await px.repo.move(tx, t["id"], ("waiting_owner", "stuck"), "done", result_title=t["title"], result_link=row["pr_url"])
                if d:
                    await px.repo.promote(tx, t["project_id"], t["version"])
            if d:
                await self._changed(t, "merged", f"T{t['num']} done: {esc_card(t['title'], 180)} {row['pr_url']}"
                                    f" / T{t['num']} เสร็จแล้ว: {esc_card(t['title'], 180)} {row['pr_url']}")
        elif g["closed"]:
            if waiting:
                await self._stuck(t, "pr_closed")
        elif waiting and g["red"]:
            if t["ci_followups"] >= CI_MAX:
                await self._stuck(t, "ci_red")
                return
            p = await px.repo.get(t["project_id"])
            if p["status"] == "active" and not await px.cost.can_start(p, "code"):
                await self._launch(t, p, {"task": t["code"], "goal": CI_GOAL.format(row["pr_number"])}, True)

    # ---- start (8.3) ----------------------------------------------------------------------------------------
    async def start(self, tid: int) -> str | None:
        """None: started, or the goal card is up. Otherwise the token the caller shows or retries on (a gate token,
        `task_busy`, `project_task_state`; any other refusal has made the task stuck)."""
        px = self.px
        async with self.lock:
            t = await px.repo.task(tid)
            p = await px.repo.get(t["project_id"]) if t else None
            if not t or t["kind"] != "code" or t["status"] != "ready" or not p or p["status"] != "active":
                return "project_task_state"
            if why := await px.cost.can_start(p, "code"):
                return why
            key = _repo_key(t["repo"])
            if any(_repo_key(r["repo"]) == key for r in await px.ctx.db.fetch(
                    "SELECT t.repo FROM project_tasks t JOIN projects p ON p.id=t.project_id WHERE p.status NOT IN ('finished','cancelled')"
                    " AND t.kind='code' AND t.code IS NOT NULL AND t.status IN ('running','waiting_owner') AND t.id<>?1", tid)):
                return "task_busy"
            if not t["goal"] and len(base_goal(t)) > GOAL_MAX:
                await self._stuck(t, "goal_too_long")
                return "goal_too_long"
            goal = t["goal"] or (None if t["use_results"] else base_goal(t))
            if goal is None:
                return await self._goal_card(t)
            prior = await px.ctx.db.fetchval("SELECT status FROM code_tasks WHERE code=?1", t["code"]) if t["code"] else None
            args = {"task": t["code"], "goal": goal} if prior in ("open", "failed", "swept") else {"repo": t["repo"], "goal": goal}
            return await self._launch(t, p, args, False)

    async def _goal_card(self, t: dict) -> str | None:
        """8.2 use_results: the goal with the results of the needs goes to a Founder first."""
        px, head = self.px, base_goal(t)
        needs = await px.ctx.db.fetch(
            "SELECT num, title, result_text, result_title FROM project_tasks WHERE project_id=?1 AND version=?2 AND status='done'"
            " AND num IN (SELECT value FROM json_each(?3)) ORDER BY num", t["project_id"], t["version"], t["deps"])
        share = max(0, (GOAL_MAX - len(head) - 2) // len(needs)) if needs else 0
        parts = [_clean(f"T{n['num']} {n['title']}:\n{n['result_text'] or n['result_title'] or ''}")[:share] for n in needs]
        text = _clean("\n\n".join([head, *parts]))[:GOAL_MAX]
        async with px.ctx.db.transaction() as tx:
            if await px.repo.move(tx, t["id"], ("ready",), "waiting_owner"):
                await px.repo.add_card(tx, t["project_id"], "goal", tid=t["id"], version=t["version"],
                                       payload={"goal": text, "sha256": hashlib.sha256(text.encode()).hexdigest()})
        await self._changed(t, "goal_card")
        return None

    async def _launch(self, t: dict, p: dict, args: dict, follow: bool) -> str | None:
        px = self.px
        try:
            thread = await px.surface.task_thread(p, t)
        except Exception:
            thread = p["thread_id"]
        r = await px.ctx.code.start_project(
            GrowCtx(px.ctx.personas.get("praw"), "project_task", None, "discord", None, p["channel_id"], thread, False), args,
            ProjectStart(t["id"], follow))
        if r.ok:
            self.seen[t["id"]] = self.clock()
            await self._changed(t, "started")
            return None
        tok = re.sub(r"[^a-z_]", "", (r.error or "").removeprefix("code_refused:").lower())[:40] or "unknown"
        if tok not in WAIT:
            await self._stuck(t, "code_refused", feedback=tok)
        return tok

    async def goal_decide(self, cid: str, by: str, approve: bool, reason: str = "") -> str:
        """`ok`, `old_card` (not open, replaced, or the text no longer matches its hash) or `bad_state`."""
        px = self.px
        c = await px.repo.card(cid)
        pl = c["payload"] if c else {}
        text = pl.get("goal")
        if not c or c["kind"] != "goal" or c["status"] != "open" or (
                approve and (not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != pl.get("sha256"))):
            return "old_card"
        try:
            async with px.ctx.db.transaction() as tx:
                row = await tx.fetchrow(
                    "UPDATE project_cards SET status='done', outcome=?2, decided_by=?3, decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                    " WHERE id=?1 AND kind='goal' AND status='open' RETURNING *", cid, "approved" if approve else "rejected", by)
                if not row:
                    return "old_card"
                t = await tx.fetchrow("SELECT * FROM project_tasks WHERE id=?1", row["task_id"])
                if approve:
                    moved = await px.repo.move(tx, t["id"], ("waiting_owner",), "ready", goal=text)
                else:
                    moved = await px.repo.move(tx, t["id"], ("waiting_owner",), "stuck", reason="goal_rejected",
                                               feedback=_clean(reason or "").strip()[:1000] or None)
                    if moved:
                        await px.repo.add_card(tx, t["project_id"], "stuck", tid=t["id"])
                if not moved:
                    raise _Stop("bad_state")
        except _Stop as s:
            return s.token
        await self._changed(t, "goal_approved" if approve else "goal_rejected")
        return "ok"

    async def cancel(self, codes: list[str]) -> list[str]:
        """After `ProjectRepo.cancel`: stop the code jobs it listed. Answers of `CodeService.cancel`; a failure is `error`."""
        out = []
        for c in codes:
            try:
                out.append(await self.px.ctx.code.cancel(c, "agent:praw"))
            except Exception as e:
                self.px.log("project.code", "WARNING", state="cancel_failed", error=type(e).__name__)
                out.append("error")
        return out

    # ---- moves ----------------------------------------------------------------------------------------------
    async def _stuck(self, t: dict, reason: str, **cols) -> bool:
        return await self._move(t, "stuck", reason, ("ready", "running", "waiting_owner"), card=True, reason=reason, **cols)

    async def _move(self, t, to, event, frm, text=None, card=False, **cols) -> bool:
        px = self.px
        async with px.ctx.db.transaction() as tx:
            row = await px.repo.move(tx, t["id"], frm, to, **cols)
            if row and card:  # the owner decides what happens to a stuck task
                await px.repo.add_card(tx, t["project_id"], "stuck", tid=t["id"])
        if row:
            await self._changed(t, event, text)
        return bool(row)

    async def _changed(self, t: dict, state: str, text: str | None = None) -> None:
        px = self.px
        px.log("project.code", project=t["project_id"], task=t["id"], state=state)
        px.wake()
        try:
            p = await px.repo.get(t["project_id"])
            if text:
                await px.surface.say(await px.surface.task_thread(p, t), mask_secrets(text))
            await px.cost.notices(t["project_id"])
            await px.surface.status(t["project_id"])
        except Exception as e:
            px.log("project.post_failed", "WARNING", project=t["project_id"], error=type(e).__name__)
