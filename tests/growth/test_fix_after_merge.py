"""TASK-099 T99-10 (spec 9.4, 10): a fix from its open pull request to live, the watch after the deploy, and the one revert of a bad fix.
Real SQLite, git and CodeService (watcher included); fake model, worker, jobs and GitHub."""
import json
import os
import re
from datetime import timedelta
from pathlib import Path

from core.code import selfpr as SP
from core.code.service import FixStart, fix_stopped
from core.functions.logs.logsystem import Frame
from core.growth import fixes as FX
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_fix_review import OK, TEK, Hub, proven, steps
from tests.code.test_fix_task import CODE, env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_intake import sig

RUN_SHA = "c" * 40  # what the host's checkout says it runs
REVERT = "ai/ct-dev-0002-revert-fg-1"
OURS = (Frame("core/tasks/ports.py", "add", 2),)  # a fault that points at our code


def git(env, *a):
    return sh("--git-dir=" + env.remote, *a).strip()


def tree(env, ref):
    """path -> "mode sha" of a ref of the remote."""
    return {p: m for m, p in (line.split("\t") for line in git(env, "ls-tree", "-r", ref).splitlines())}


def commit(env, changes, x=(), message="change"):
    """A commit on master of the remote: path -> text, None deletes; `x` paths get mode 100755. Returns its sha."""
    work = Path(env.remote).parent / f"w{len(list(Path(env.remote).parent.glob('w*')))}"
    sh("clone", "-q", "-b", "master", env.remote, str(work))
    for rel, text in changes.items():
        path = work / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.chmod(path, 0o755 if rel in x else 0o644)
    sh("add", "-A", cwd=str(work))
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message, cwd=str(work))
    sh("push", "-q", "origin", "master", cwd=str(work))
    return git(env, "rev-parse", "master")


class Gh(Hub):
    """Hub plus what the watcher and the fix runner read: merge state, files, CI and compare."""

    def __init__(self, env):
        super().__init__(env.remote)
        self.env, self.merged, self.closed, self.ci, self.contains = env, {}, set(), None, set()

    def _pr(self, branch, n, state="open"):
        p = super()._pr(branch, n, "closed" if n in self.closed or n in self.merged else state)
        p.update(merged=n in self.merged, merge_commit_sha=self.merged.get(n), body="", changed_files=1)
        return p

    def __call__(self, method, url, headers, data, timeout):
        route = url.split("/repos/")[-1]
        if re.search(r"/(pulls/\d+/files|issues/\d+/comments|pulls/\d+/reviews)", route):
            files = [{"filename": "core/tasks/ports.py", "status": "modified"}] if "/files" in route else []
            return 200, {}, json.dumps(files).encode()
        if m := re.search(r"/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", route):
            return 200, {}, json.dumps({"status": "identical" if (m[1], m[2]) in self.contains else "behind"}).encode()
        if m := re.search(r"runs\?head_sha=([0-9a-f]{40})&event=(\w+)", route):
            sha, event = m.groups()
            branch = next((b for b in self.prs if git(self.env, "rev-parse", b) == sha), "master")
            run = {"head_sha": sha, "path": ".github/workflows/ci.yml", "event": event, "head_branch": branch, "status": "completed",
                   "conclusion": self.ci, "repository": {"full_name": "Lab-Work-Space/Assistant"},
                   "head_repository": {"full_name": "Labworkspace309/Assistant" if event == "pull_request" else "Lab-Work-Space/Assistant"}}
            return 200, {}, json.dumps({"workflow_runs": [run] if self.ci else []}).encode()
        return super().__call__(method, url, headers, data, timeout)

    def opened(self):
        return [c[2] for c in self.of("POST") if c[1].endswith("/pulls")]


def gh(env):
    """The fake GitHub, and a checkout whose HEAD the watcher can read."""
    root = Path(env.remote).parent / "root" / ".git"
    root.mkdir(parents=True, exist_ok=True)
    (root / "HEAD").write_text(RUN_SHA + "\n")
    env.svc.root, env.svc.status_path = root.parent, str(root.parent / "status.json")
    env.svc.status_owner = os.getuid()
    env.svc.sp_opener = h = Gh(env)
    env.fx.started = env.clock.t
    return h


async def watch(env):
    """One tick of the code watcher with its 10 minute checks due."""
    env.svc._check_at = env.svc._run_sha = None
    await env.svc.watch()
    await env.s.settle()


async def pr_open(env, h=None):
    h = h or gh(env)
    await proven(env, OK, OK)
    await steps(env, 4)
    assert (await env.group())["status"] == "pr"
    return h


async def merge(env, h, n=7):
    """A Founder squash-merges PR `n`."""
    branch = next(b for b, m in h.prs.items() if m == n)
    work = Path(env.remote).parent / f"m{n}"
    sh("clone", "-q", "-b", "master", env.remote, str(work))
    sh("merge", "--squash", "-q", "origin/" + branch, cwd=str(work))
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "merge", cwd=str(work))
    sh("push", "-q", "origin", "master", cwd=str(work))
    h.merged[n] = git(env, "rev-parse", "master")
    await watch(env)
    await env.step()
    return h.merged[n]


async def deployed(env, h, msha):
    h.contains.add((msha, RUN_SHA))
    await watch(env)
    await env.step()


async def went_live(env):
    h = await pr_open(env)
    msha = await merge(env, h)
    await deployed(env, h, msha)
    assert (await env.group())["status"] == "live"
    return h, msha


async def bad_fix(env, changes, x=(), event="add.failed", status="live", at=None, deploy="deployed"):
    """A fix that is already merged (the real commit `changes`) and live, without the way there."""
    msha = commit(env, changes, x, message="Fix")
    n = 1 + await env.db.fetchval("SELECT count(*) FROM fix_groups")
    code = f"CT-QA-{n:04d}"
    await env.db.execute(
        "INSERT INTO code_tasks (code, dept, requested_by, last_requested_by, owner, repo, base, branch, goal, origin, origin_channel_id,"
        " target, fork_owner, status, pr_number, merge_sha, merged_at, deploy) VALUES (?1,'QA','tek','tek','Lab-Work-Space','Assistant','master',?2,"
        "'Fix it please','discord',2,'self','Labworkspace309','closed',3,?3,?5,?4)", code, f"ai/ct-qa-{n:04d}-fix", msha, deploy,
        FX._iso(env.clock.t))
    gid = await env.db.fetchval(
        "INSERT INTO fix_groups (system, event, token, level, status, verdict, settled_by, code, cause, attempts, lines, first_at, last_at) "
        "VALUES ('tasks', ?1, '-', 'ERROR', ?2, 'fault', 'triage', ?3, 'x', 1, '[]', ?4, ?4) RETURNING id",
        event, status, code, FX._iso(env.clock.t))
    await env.db.execute("INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, state, test_path, deployed_at) "
                         "VALUES (?1,?2,'fix',1,1,'2027-01-10','done',?3,?4)", code, gid, f"tests/fixes/test_fg{gid}_1.py",
                         FX._iso(at or env.clock.t) if status == "live" else None)
    return gid, code, msha


async def feed(env, event="add.failed", at=None, **kw):
    env.fx.on_signal(sig(event=event, at=FX._iso(at or env.clock.t + timedelta(seconds=60)), **kw))
    await env.step()


async def bad(env, times=3):
    """Ticks until the revert is through: the row, the push, the posts."""
    await steps(env, times)


async def state(env):
    return await env.db.fetchrow("SELECT * FROM fix_state WHERE id=1")


async def reverts(env):
    return await env.db.fetch("SELECT t.*, c.status, c.error FROM fix_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.kind='revert' "
                              "ORDER BY t.group_id, t.seq")


async def pings(env):
    return [p["key"] for p in await env.db.fetch("SELECT key FROM fix_posts WHERE ping=1 ORDER BY rowid")]


# ---- from the pull request to live (spec 9.4, 10.1)
async def test_live_only_when_the_merge_commit_runs(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    calls = len(fix.engine.reqs)
    g = await fix.group()
    assert (g["status"], (await fix.row())["deploy"]) == ("merged", "waiting")
    assert [(p["ping"], p["text"]) for p in await fix.posts("1:merged:%")] == [(0, "PR #7 merge แล้ว รอระบบอัปเดต")]
    assert await fix.db.fetchval(FX.SLOT_HELD, 99, "9999")
    await watch(fix)  # the running checkout does not hold the commit yet
    await steps(fix, 2)
    assert (await fix.group())["status"] == "merged" and await fix.posts("1:live%") == []
    await deployed(fix, h, msha)
    g, (t,) = await fix.group(), await fix.tasks()
    assert (g["status"], t["state"], t["deployed_at"]) == ("live", "done", FX._iso(fix.fx.started))
    said = f"FG-1 แก้เสร็จและใช้งานจริงแล้ว: {g['cause']} (PR #7)"
    assert [(p["key"], p["place"], p["ping"], p["text"]) for p in await fix.posts("1:live%")] == [
        ("1:live:1", "thread", 0, said), ("1:live.hq:1", "hq", 0, said)]
    fix.fx = fix.service()
    await steps(fix, 2)
    assert len(await fix.posts("1:live%")) == 2 and len(await fix.posts("1:merged:%")) == 1 and len(fix.engine.reqs) == calls
    assert await fix.db.fetchval(FX.SLOT_HELD, 99, FX._iso(fix.clock.t - timedelta(minutes=30)))  # held 30 minutes after the deploy
    assert not await fix.db.fetchval(FX.SLOT_HELD, 99, (await fix.tasks())[0]["deployed_at"])


async def test_hand_deploy_frees_the_slot_and_is_asked_once_an_hour(fix):
    h = await pr_open(fix)
    (fix.svc.root / ".git" / "HEAD").write_text("ref: refs/heads/master\n")  # this host does not auto-deploy
    msha = await merge(fix, h)
    assert (await fix.row())["deploy"] == "manual_required" and (await fix.group())["status"] == "merged"
    assert [(p["ping"], p["text"]) for p in await fix.posts("1:manual:%")] == [(0, "PR #7 merge แล้ว แต่ต้องให้คนติดตั้งบนเซิร์ฟเวอร์เอง")]
    assert await fix.posts("1:merged:%") == [] and not await fix.db.fetchval(FX.SLOT_HELD, 99, "9999")
    await fix.step()  # asked: not there yet
    h.contains.add((msha, RUN_SHA))  # installed by hand
    (fix.svc.root / ".git" / "HEAD").write_text(RUN_SHA + "\n")
    fix.svc._run_sha = None
    fix.clock.t += timedelta(minutes=59)
    await fix.step()
    assert (await fix.group())["status"] == "merged"
    fix.clock.t += timedelta(minutes=2)
    await fix.step()
    assert (await fix.group())["status"] == "live"


async def test_closed_without_merge_parks(fix):
    h = await pr_open(fix)
    h.closed.add(7)
    await watch(fix)
    await steps(fix, 2)
    g, (t,) = await fix.group(), await fix.tasks()
    assert (g["status"], g["park_reason"], t["state"]) == ("parked", "pr_closed", "failed")
    assert await pings(fix) == ["1:parked:3"] and not await fix_stopped(fix.db)


async def test_red_ci_reworks_once_then_closes_the_pr(fix):
    h = await pr_open(fix)
    h.ci = "failure"
    fix.clock.t += timedelta(minutes=3)
    await fix.step()
    g, (t,) = await fix.group(), await fix.tasks()
    assert (g["status"], g["attempts"], t["ci_back"], t["qa"], t["qa_back"]) == ("building", 1, 1, None, 0)
    goal = (await fix.row())["goal"]
    assert "Find the cause and fix it. Do not weaken, skip or delete tests." in goal and goal.startswith("Fix FG-1 attempt 1\n")
    fix.engine.script = [OK, OK]
    h.ci = None
    await fix.job(fix.worker(product="def add(a, b):\n    return b + a\n"))
    await steps(fix, 4)
    assert (await fix.group())["status"] == "pr" and len(h.opened()) == 1
    h.ci = "failure"
    fix.clock.t += timedelta(minutes=3)
    await fix.step()
    g, (t,) = await fix.group(), await fix.tasks()
    assert (g["status"], g["attempts"], t["state"]) == ("cause", 1, "failed")
    row = await fix.row()
    assert (row["status"], row["error"]) == ("cancelled", "ci_failed") and ("PATCH", "Lab-Work-Space/Assistant/pulls/7",
                                                                           {"state": "closed"}) in h.calls


async def test_red_ci_on_the_second_attempt_parks(fix):
    h = await pr_open(fix)
    await fix.db.execute("UPDATE fix_groups SET attempts=2")
    await fix.db.execute("UPDATE fix_tasks SET ci_back=1")
    h.ci = "failure"
    fix.clock.t += timedelta(minutes=3)
    await steps(fix, 2)
    g = await fix.group()
    assert (g["status"], g["park_reason"]) == ("parked", "attempts_used") and (await fix.row())["status"] == "cancelled"


async def test_red_ci_waits_while_stopped(fix):
    h = await pr_open(fix)
    await fix.fx.stop("founder", None, "discord:1")
    h.ci = "failure"
    fix.clock.t += timedelta(minutes=3)
    await steps(fix, 2)
    assert (await fix.group())["status"] == "pr" and await fix.jobs() == 1


# ---- stop and revert (spec 10.3, 10.4)
async def assert_reverted(env, h, msha, gid=1):
    """The revert PR: the parent's blobs and modes for the merge's paths, every other path as on master."""
    (t,) = [r for r in await reverts(env) if r["group_id"] == gid]
    row = await env.row(t["code"])
    assert (t["state"], t["reverts"], t["test_path"], row["status"]) == ("done", msha, None, "open"), dict(row)
    changed = git(env, "diff", "--name-only", "--no-renames", msha + "^1", msha).splitlines()
    before, master, head = tree(env, msha + "^1"), tree(env, "master"), tree(env, row["branch"])
    assert {p: head.get(p) for p in changed} == {p: before.get(p) for p in changed}
    assert {p: v for p, v in head.items() if p not in changed} == {p: v for p, v in master.items() if p not in changed}
    assert git(env, "rev-parse", row["branch"] + "^") == git(env, "rev-parse", "master")
    pr = next(p for p in h.opened() if p["head"].endswith(row["branch"]))
    assert pr["title"] == f"[AI] Revert Fix FG-{gid}" and SP.MARKER_RE.fullmatch(pr["body"].split("\n")[-1])
    assert "Two separate reviews" not in pr["body"] and "fails on the code before" not in pr["body"]
    return row


async def test_e2e_recurrence_stops_and_reverts(fix):
    h, msha = await went_live(fix)
    calls = len(fix.engine.reqs)
    await feed(fix)
    await bad(fix)
    g, st = await fix.group(), await state(fix)
    assert (g["status"], g["park_reason"], st["stopped"], st["reason"], st["group_id"]) == ("parked", "recurred", 1, "recurred", 1)
    row = await assert_reverted(fix, h, msha)
    assert git(fix, "log", "-1", "--format=%an|%s", row["branch"]) == "Tek (AI)|Revert Fix FG-1"
    n, url = row["pr_number"], row["pr_url"]
    assert [(p["place"], p["ping"], p["text"]) for p in await fix.posts("1:stopped:%")] == [
        ("hq", 1, "หยุดการแก้อัตโนมัติแล้ว เหตุผล: ข้อผิดพลาดเดิมกลับมาภายใน 7 วัน (FG-1) เปิดใหม่ได้ด้วย /fix resume")]
    assert [p["text"] for p in await fix.posts("1:revert%")] == [f"เปิด PR #{n} เพื่อย้อนการแก้ของ FG-1 แล้ว: {url}",
                                                                f"PR #{n} ที่ย้อนการแก้ รอ Founder merge"]
    fix.fx = fix.service()
    await feed(fix)
    await bad(fix)
    assert len(h.opened()) == 2 and len(await reverts(fix)) == 1 and await pings(fix) == ["1:stopped:1"]
    assert len(fix.engine.reqs) == calls


async def test_e2e_new_error_after_deploy_stops_and_reverts(fix):
    h, msha = await went_live(fix)
    await feed(fix, "other.failed", frames=OURS)
    await bad(fix)
    g = await fix.group()
    assert (g["status"], g["park_reason"], (await state(fix))["reason"]) == ("parked", "regressed", "new_error")
    await assert_reverted(fix, h, msha)
    assert await pings(fix) == ["1:stopped:1"]


async def test_start_up_error_logged_before_the_fix_is_marked_live(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    await feed(fix, "boot.failed", frames=OURS)  # this process runs the fix already; GitHub has not been asked yet
    assert not await fix_stopped(fix.db)
    await deployed(fix, h, msha)
    await bad(fix)
    assert (await fix.group())["park_reason"] == "regressed" and len(await reverts(fix)) == 1


async def test_ci_failed_on_master_stops_and_reverts(fix):
    h = await pr_open(fix)
    await merge(fix, h)
    h.ci = "failure"
    await watch(fix)
    await bad(fix)
    g = await fix.group()
    assert (g["status"], g["park_reason"], (await state(fix))["reason"]) == ("parked", "ci_failed", "ci_failed")
    await assert_reverted(fix, h, h.merged[7])


async def test_not_live_stops_without_a_revert(fix):
    h = await pr_open(fix)
    await merge(fix, h)
    fix.clock.t += timedelta(hours=2, minutes=1)
    await watch(fix)
    await bad(fix)
    g = await fix.group()
    assert (g["status"], g["park_reason"], (await state(fix))["reason"]) == ("parked", "not_live", "not_live")
    assert await reverts(fix) == [] and await pings(fix) == ["1:stopped:1"]


def status_file(env, sha, outcome="rolled_back"):
    path = Path(env.svc.status_path)
    path.write_text(json.dumps({"sha": sha, "outcome": outcome, "reason": "health", "ts": "2027-01-10T03:00:00Z"}))
    os.chmod(path, 0o644)


async def test_rolled_back_deploy_stops_and_reverts(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    status_file(fix, "d" * 40)  # a rollback that does not hold the fix
    await steps(fix, 2)
    assert (await fix.group())["status"] == "merged"
    status_file(fix, msha)
    h.contains.add((msha, msha))
    await bad(fix)
    g = await fix.group()
    assert (g["status"], g["park_reason"], (await state(fix))["reason"]) == ("parked", "rolled_back", "rolled_back")
    await assert_reverted(fix, h, msha)


async def test_watch_and_network_errors_never_stop(fix):
    gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    at = fix.clock.t + timedelta(seconds=60)
    for event, kw in (("code.failed", {}), ("code.self_watch_failed", {}), ("fix.tick_failed", {}), ("fix.post_failed", {}),
                      ("send.failed", {"error": "ConnectionError"}), ("code.self_pr", {"system": "core.code.selfpr"}),
                      ("lib.log", {"system": "discord.gateway"}), ("slow.path", {"level": "WARNING"})):
        await feed(fix, event, at=at, **kw)
    assert not await fix_stopped(fix.db) and (await fix.group())["status"] == "live"


async def test_second_live_fix_recurs_while_stopped(fix):
    h = gh(fix)
    one = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    two = await bad_fix(fix, {"core/tasks/b.py": "B = 2\n"}, event="sub.failed")
    await feed(fix)
    await bad(fix)
    await feed(fix, "sub.failed")
    await bad(fix)
    st = await state(fix)
    assert (st["stopped"], st["reason"], st["group_id"]) == (1, "recurred", one[0])  # the first reason stays
    assert await pings(fix) == ["1:stopped:1", "2:stopped:1"] and len(h.opened()) == 2
    await assert_reverted(fix, h, one[2], 1)
    await assert_reverted(fix, h, two[2], 2)


async def test_founder_stop_still_reverts(fix):
    h = gh(fix)
    _, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    assert await fix.fx.stop("founder", None, "discord:1") is True
    assert await fix.fx.stop("founder", None, "discord:2") is False
    await feed(fix)
    await bad(fix)
    st = await state(fix)
    assert (st["reason"], st["actor"]) == ("founder", "discord:1") and await pings(fix) == ["1:stopped:1"]
    await assert_reverted(fix, h, msha)


async def test_missing_state_row_is_stopped(fix):
    await fix.db.execute("DELETE FROM fix_state")
    assert await fix_stopped(fix.db) and await fix.fx.can_run("tek") == "stopped"
    assert await fix.svc.ship_fix(CODE) == "fixes_off"
    assert await fix.fx.resume("discord:1") is True
    assert not await fix_stopped(fix.db) and await fix.fx.resume("discord:1") is False
    await fix.db.execute("DELETE FROM fix_state")
    assert await fix.fx.stop("founder", None, "discord:1") is True and (await state(fix))["stopped"] == 1
    assert await fix.fx.resume("discord:2") is True and dict(await state(fix))["reason"] is None


# ---- the revert commit
async def test_revert_restores_blobs_and_modes_and_touches_nothing_else(fix):
    h = gh(fix)
    _, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n", "core/tasks/b.py": None, "core/tasks/c.py": "C = 1\n",
                                     "core/tasks/new.py": "N = 1\n"}, x=("core/tasks/c.py",))
    commit(fix, {"core/tasks/d.py": "D = 2\n"})  # master moved on
    await feed(fix)
    await bad(fix)
    row = await assert_reverted(fix, h, msha)
    head = tree(fix, row["branch"])
    assert "core/tasks/new.py" not in head and head["core/tasks/c.py"].startswith("100644") and "core/tasks/b.py" in head
    assert git(fix, "show", row["branch"] + ":core/tasks/d.py") == "D = 2"


async def test_revert_conflict_opens_no_pr_and_pings_once(fix):
    h = gh(fix)
    _, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 3\n"})
    await feed(fix)
    await bad(fix, 5)
    fix.fx = fix.service()
    await bad(fix)
    assert h.opened() == [] and [(r["state"], r["status"], r["error"]) for r in await reverts(fix)] == [
        ("failed", "failed", "revert_conflict")] * 2
    assert await pings(fix) == ["1:stopped:1", "1:revert_hand:1"]
    assert (await fix.posts("1:revert_hand:%"))[0]["text"] == f"ย้อนการแก้ของ FG-1 เองไม่ได้ (revert_conflict) โปรดย้อน commit {msha[:7]} ด้วยมือ"


async def test_already_reverted_opens_no_pr(fix):
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 1\n"})
    await feed(fix)
    await bad(fix, 5)
    assert h.opened() == [] and await pings(fix) == ["1:stopped:1"]
    assert [(r["state"], r["status"], r["error"]) for r in await reverts(fix)] == [("done", "closed", "already_reverted")]


async def test_restart_in_the_middle_of_a_revert(fix):
    """The process dies while cloning: that uses no try, and there is still one PR."""
    h = gh(fix)
    gid, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    inner = fix.svc._revert_commit

    async def dies(*a):
        raise KeyboardInterrupt
    fix.svc._revert_commit = dies
    await fix.fx._bad_fix(gid, "recurred")
    try:
        await fix.fx._reverts()
    except KeyboardInterrupt:
        pass
    assert [(r["state"], r["status"]) for r in await reverts(fix)] == [("open", "cloning")]
    fix.svc._revert_commit = inner
    await fix.svc.recover()
    fix.fx = fix.service()
    await bad(fix)
    assert [(r["state"], r["error"]) for r in await reverts(fix)] == [("failed", "interrupted"), ("done", None)]
    assert len(h.opened()) == 1 and await pings(fix) == ["1:stopped:1"]


async def test_restart_between_park_and_revert(fix):
    h = gh(fix)
    gid, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await fix.fx._bad_fix(gid, "new_error")
    fix.fx = fix.service()
    await bad(fix)
    await assert_reverted(fix, h, msha)
    assert await pings(fix) == ["1:stopped:1"]


async def test_revert_ships_while_fixes_are_off(fix):
    h = gh(fix)
    _, _, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await fix.set("fixes.enabled", "off")
    await feed(fix)
    await bad(fix)
    await assert_reverted(fix, h, msha)


async def test_revert_that_is_refused_ends_in_one_ping(fix):
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await fix.set("code.self_enabled", "off")
    await feed(fix)
    await bad(fix, 5)
    assert h.opened() == [] and await reverts(fix) == [] and await pings(fix) == ["1:stopped:1", "1:revert_hand:1"]
    assert "(self_disabled)" in (await fix.posts("1:revert_hand:%"))[0]["text"]


async def test_a_revert_row_takes_no_follow_up_and_ships_only_the_inverse(fix):
    gh(fix)
    gid, code, msha = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    seen = []

    async def held(c, res):
        seen.append(c)
    real, fix.svc._ship = fix.svc._ship, held
    await fix.fx._bad_fix(gid, "recurred")
    await fix.fx._reverts()
    await fix.s.settle()
    (t,) = await reverts(fix)
    assert seen == [t["code"]] and t["status"] == "shipping"
    assert await fix.fx.resume("discord:1")
    r = await fix.svc.start_fix(TEK, {"task": t["code"], "goal": "Fix FG-1 attempt 1"}, FixStart(gid, follow=True))
    assert not r.ok and await fix.svc.ship_fix(t["code"]) == "fix_group_state"
    row = dict(await fix.row(t["code"]))
    assert await fix.svc._fix_refusal(row, dict(t)) is None
    assert await fix.svc._fix_refusal({**row, "head_sha": t["base_sha"]}, dict(t)) == "revert_conflict"  # nothing undone
    fix.svc._ship = real


async def test_deploy_status_reads_only_a_valid_file(tmp_path):
    path = tmp_path / "s.json"
    good = {"sha": "a" * 40, "outcome": "rolled_back", "reason": "health", "ts": "2027-01-10T03:00:00Z"}
    for body, want in ((good, good), ({**good, "outcome": "ok"}, None), ({**good, "x": "1"}, None), ([], None)):
        path.write_text(json.dumps(body))
        os.chmod(path, 0o644)
        assert SP.deploy_status(str(path), os.getuid()) == want
    assert SP.deploy_status(str(tmp_path / "none"), os.getuid()) is None


# ---- /fix retry and /fix dismiss ask before they move a parked group (spec 10.4 finds a missing revert by park_reason)
async def pending(env, gid=1):
    """The same answer from the db handle, inside a transaction and in a new process."""
    a = await FX.revert_pending(env.db, gid)
    async with env.db.transaction() as tx:
        assert await FX.revert_pending(tx, gid) == a
    env.fx = env.service()
    assert await FX.revert_pending(env.db, gid) == a
    return a


async def held_back(env, gid):
    """The bad fix is parked, its revert row is made, and the push does not happen yet."""
    async def held(code, res):
        pass
    env.svc._ship = held
    await env.fx._bad_fix(gid, "recurred")


async def test_revert_pending_until_the_pr_is_open(fix):
    h = gh(fix)
    gid, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    assert not await pending(fix)  # live: nothing owed
    real = fix.svc._ship
    await held_back(fix, gid)
    assert await pending(fix)  # no revert row yet
    await fix.fx._reverts()
    await fix.s.settle()
    (t,) = await reverts(fix)
    assert t["status"] == "shipping" and await pending(fix)  # being shipped
    fix.svc._ship = real
    await fix.svc.recover()
    await fix.s.settle()
    assert len(h.opened()) == 1 and not await pending(fix)  # open, before the runner has posted it
    await bad(fix)
    for status in ("open", "closed", "cancelled"):  # open, merged or closed by a person
        await fix.db.execute("UPDATE code_tasks SET status=?2 WHERE code=?1", t["code"], status)
        assert not await pending(fix)


async def test_revert_pending_after_a_failed_try_until_the_hand_ping(fix):
    gh(fix)
    gid, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 3\n"})
    await fix.fx._bad_fix(gid, "recurred")
    await fix.fx._reverts()
    assert [r["state"] for r in await reverts(fix)] == ["failed"] and await pending(fix)  # it is tried again
    await fix.fx._reverts()
    assert [r["state"] for r in await reverts(fix)] == ["failed"] * 2 and await pending(fix)  # the ping is still owed
    await fix.fx._reverts()
    assert "1:revert_hand:1" in await pings(fix) and not await pending(fix)


async def test_revert_pending_ends_when_already_reverted_or_refused(fix):
    gh(fix)
    one, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 1\n"})
    await fix.fx._bad_fix(one, "rolled_back")
    await fix.fx._reverts()
    assert not await pending(fix, one)
    two, _, _ = await bad_fix(fix, {"core/tasks/b.py": "B = 2\n"}, event="sub.failed")
    await fix.set("code.self_enabled", "off")
    await fix.fx._bad_fix(two, "ci_failed")
    assert await pending(fix, two)
    await steps(fix, 3)
    assert not await pending(fix, two)


async def test_revert_pending_is_false_without_a_revert_to_make(fix):
    gh(fix)
    gid, code, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    for reason in ("not_live", "pr_closed", "rejected"):
        await fix.db.execute("UPDATE fix_groups SET status='parked', park_reason=?2 WHERE id=?1", gid, reason)
        assert not await pending(fix)
    await fix.db.execute("UPDATE fix_groups SET park_reason='regressed' WHERE id=?1", gid)
    assert await pending(fix)
    await fix.db.execute("UPDATE code_tasks SET merge_sha=NULL, merged_at=NULL, deploy=NULL WHERE code=?1", code)
    assert not await pending(fix) and not await FX.revert_pending(fix.db, 99)


async def test_stop_and_resume_write_no_audit_row_and_the_automatic_stop_writes_one(fix):
    gh(fix)
    one, _, _ = await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    two, _, _ = await bad_fix(fix, {"core/tasks/b.py": "B = 2\n"}, event="sub.failed")

    async def rows():
        return [(r["ref"], r["old_value"], r["new_value"], r["actor"]) for r in
                await fix.db.fetch("SELECT * FROM audit_log WHERE field='fix.stopped' ORDER BY id")]
    await fix.fx.stop("founder", None, "discord:1")
    await fix.fx.resume("discord:1")
    assert await rows() == []
    await fix.fx._bad_fix(one, "recurred")
    await fix.fx._bad_fix(two, "recurred")  # already stopped: no second change
    assert await rows() == [("fix", "0", "1", "cli:system")]
