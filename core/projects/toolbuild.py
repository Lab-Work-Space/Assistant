"""A project round asks for a missing tool (TASK-096): the bot builds it through the self-grow path and the task goes on.
Owner decision 2026-12-25: no click, although a round reads web text (the general rule keeps such reports out of builds).
What limits it: one masked ASCII line is all that leaves the round, the path check of a self-grow row, a pull request that
merges by itself only when it is exactly one tool under tools/self/, the sandbox, and the shared caps (2 open, 3 a day).
The link task -> build is the group slug `prj-<thread id>-<task id>-<round>` (task ids are used again after a delete); a waiting task is `ready` with reason `tool` and next_at.
Nothing here logs project text."""
import re
from datetime import datetime, timedelta, timezone

from core.code import selfpr as SP
from core.growth import gaps as G
from core.projects.repo import NOW
from core.projects.service import ROUNDS_MAX

WAIT_S, ASKS_MAX, LIST_MAX = 6 * 3600, 2, 20
# G2T096-01: the line becomes public. No digits, no capitals inside, no long word: figures and normally written names stay out.
# shortcut: names in lower case, numbers written as words and text encoded in short words still pass; upgrade to a second model's check if one ever leaks.
NEED_RE = re.compile(r"[A-Za-z][a-z ,.()/%-]{9,159}")
LATE = "The tool you asked for is not ready. Go on without it: do the work by hand with sources, or ask the owner."
NO = {"invalid": "the need must be one plain English line of 10 to 160 lower-case letters: no digits, no names, no company data",
      "protected": "a tool cannot do that", "limit": f"this task already asked for {ASKS_MAX} tools"}


def name_of(gid: int) -> str:
    return f"prj{gid}"


class ToolBuild:
    def __init__(self, px):
        self.px, self.asked = px, set()

    async def ask(self, t: dict, step: dict) -> tuple[str | None, str | None]:
        """(next_at, None) when the build runs, else (None, why not). Safe to repeat for the same round."""
        ctx, tid = self.px.ctx, t["id"]
        raw = " ".join((step.get("need") or "").split())
        need = SP.mask_gap(raw, 200)
        if not NEED_RE.fullmatch(raw) or re.search(r"[A-Za-z]{21}", raw) or need != raw:  # masking changed it: it held an id, a secret or personal data
            return None, NO["invalid"]
        if G._is_protected({"need": need, "example": None}):
            return None, NO["protected"]
        code, praw = getattr(ctx, "code", None), ctx.personas.get("praw")
        if code is None or praw is None:
            return None, "no tool can be built here"
        at = (datetime.now(timezone.utc) + timedelta(seconds=WAIT_S)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        p = await self.px.repo.get(t["project_id"])
        key = f"prj-{p['thread_id']}-{tid}-"
        slug = f"{key}{t['rounds'] + 1}"
        hold = p["status"] != "active" or t["rounds"] + 1 >= ROUNDS_MAX or await self.px.cost.can_start(p, "round")  # G2T096-05
        async with ctx.db.transaction() as tx:
            old = await tx.fetchrow("SELECT status, code FROM gap_groups WHERE slug=?1", slug)
            if old:  # the bot stopped between the build and the end of the round
                if old["code"]:
                    await self._link(tx, old["code"], t)
                return (at, None) if old["status"] in ("building", "shipped", "live") else (None, "it could not be built")
            if hold:
                return None, "it cannot be built now"
            if await tx.fetchval("SELECT count(*) FROM gap_groups WHERE slug GLOB ?1", key + "*") >= ASKS_MAX:
                return None, NO["limit"]
            gid = await tx.fetchval("INSERT INTO gap_groups (slug, kind) VALUES (?1,'tool') RETURNING id", slug)
            n = await tx.fetchval("INSERT INTO gaps (group_id, kind, source, need, persona, channel_id, thread_id, run_trigger, tainted)"
                                  " VALUES (?1,'tool','agent',?2,?3,?4,?4,'project_task',1) RETURNING id", gid, need, t["maker"], p["thread_id"])
            grp = await tx.fetchrow("SELECT * FROM gap_groups WHERE id=?1", gid)
            row = await tx.fetchrow("SELECT * FROM gaps WHERE id=?1", n)
        name = name_of(gid)
        goal = G.render(gid, "tool", "self_grow", [row], 1, lambda g: False)[0] + f"\n\nName the tool {name}: put every file in tools/self/{name}/. This gap comes from an automatic run that read web pages."
        from core.code.service import GrowCtx, GrowStart  # late: that module imports the gap constants
        # row_taint False: the owner lifted "a Founder reads it first" for this one path; gaps.tainted above stays 1
        res = await code.start_grow(GrowCtx(praw, "self_grow", None, "discord", None, p["channel_id"], p["thread_id"], False),
                                    {"target": "self", "goal": goal},
                                    GrowStart("self_grow", gid, (n,), False, goal, (n,), grp["updated_at"], (n,)))
        if not res.ok:
            await ctx.db.execute(f"UPDATE gap_groups SET status='dismissed', note=?2, updated_at={NOW} WHERE id=?1 AND status='open'",
                                 gid, str(res.error)[:200])
            self.px.log("project.tool_refused", project=p["id"], task=tid, n=gid)
            return None, f"it cannot be built now ({res.error})"
        await self._link(ctx.db, res.data["code"], t)
        self.px.log("project.tool_asked", project=p["id"], task=tid, n=gid)
        return at, None

    @staticmethod
    async def _link(db, code: str, t: dict) -> None:
        """The build belongs to the project: its cost counts in the budget and a cancel finds it."""
        await db.execute(f"INSERT INTO project_runs (ref, project_id, task_id, kind, status, finished_at) VALUES (?1,?2,?3,'code','ok',{NOW})"
                         " ON CONFLICT (ref) DO NOTHING", code, t["project_id"], t["id"])

    async def poll(self) -> None:
        """Wake a waiting task when its tool is live or cannot come. After WAIT_S the task goes on by itself with LATE."""
        px, db = self.px, self.px.ctx.db
        for r in await px.repo.orphan_tools():  # G2T096-04: a build that was `shipping` at the cancel answers `busy`; asked once per state
            if (r["code"], r["status"]) not in self.asked:
                self.asked.add((r["code"], r["status"]))
                await px.codewatch.cancel([r["code"]])
        for t in await db.fetch("SELECT t.id, t.project_id, p.thread_id FROM project_tasks t JOIN projects p ON p.id=t.project_id"
                                " WHERE t.status='ready' AND t.reason='tool' AND t.next_at IS NOT NULL"):
            g = await db.fetchrow("SELECT g.id, g.status, a.need FROM gap_groups g JOIN gaps a ON a.group_id=g.id"
                                  " WHERE g.slug GLOB ?1 ORDER BY g.id DESC LIMIT 1", f"prj-{t['thread_id']}-{t['id']}-*")
            if g and g["status"] in ("building", "shipped"):
                continue
            ready = bool(g) and g["status"] == "live" and self._there(g["id"])
            words = f"The tool you asked for is ready: self_{name_of(g['id'])} ({g['need']}). Use it now." if ready else LATE
            if await db.fetchval(f"UPDATE project_tasks SET next_at=NULL, reason=NULL, feedback=?2, updated_at={NOW}"
                                 " WHERE id=?1 AND status='ready' AND reason='tool' RETURNING id", t["id"], words):
                px.log("project.tool_ready" if ready else "project.tool_missing", project=t["project_id"], task=t["id"])
                px.wake()

    def _there(self, gid: int) -> bool:
        st = getattr(self.px.ctx, "selftools", None)
        return bool(st) and any(s.name == f"self_{name_of(gid)}" for s in st.specs)

    async def known(self, thread_id: int) -> str:
        """The tools built for this project, for the text of a round: an untrusted tool carries no description of its own.
        A line of another project stays out (G2T096-08)."""
        rows = await self.px.ctx.db.fetch("SELECT g.id, a.need FROM gap_groups g JOIN gaps a ON a.group_id=g.id"
                                          " WHERE g.slug GLOB 'prj-*' AND g.status='live' AND a.thread_id=?1 ORDER BY g.id DESC LIMIT ?2", thread_id, LIST_MAX)
        return "\n".join(f"self_{name_of(r['id'])}: {r['need']}" for r in rows if self._there(r["id"]))
