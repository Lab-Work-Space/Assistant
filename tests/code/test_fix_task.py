"""TASK-099 T99-08 (spec 6, 7, 8.1): the cause run, the one code task of a fix and the host's checks of its result.
Real SQLite, git, checks and proof; fake model, worker, jobs and GitHub."""
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.budget.guard import Guard
from core.code import git as G, workspace as W
from core.code.service import FixStart, GrowCtx, GrowStart, ProjectStart
from core.growth import fixes as FX
from core.jobs.kinds import JobError, code_task as CT
from tests.artifacts.envhelp import PS, FakeBackend, per
from tests.code.test_code_service import FP, e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_fix_checks import GOOD_TEST, OLD
from tests.code.test_self_request import founder, s  # noqa: F401  (fixtures)

REAL_PLATFORM = sys.platform
SENTINEL = "PrivateCustomerName"  # a value of the log lines that is not in the public tree
FIXED = OLD.replace("a - b", "a + b")
CAUSE = "files: core/tasks/ports.py\ncause: ฟังก์ชัน add ลบแทนที่จะบวก"
CODE = "CT-DEV-0001"


class Clock:
    def __init__(self):
        self.t = datetime(2027, 1, 10, 3, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


class Engine:
    """The model: each run takes the next reply; "!token" is an engine error."""

    def __init__(self):
        self.script, self.reqs = [], []

    async def run(self, req):
        self.reqs.append(req)
        r = self.script.pop(0) if self.script else CAUSE
        bad = r.startswith("!")
        return types.SimpleNamespace(ok=not bad, error=r[1:] if bad else None, text="" if bad else r)


class Be(FakeBackend):
    """Unsandboxed, with the data dir the job reads; records the specs of the proof."""

    def __init__(self, data):
        super().__init__()
        self.paths = FP(str(data))


def writes(files):
    def worker(x):
        for rel, text in files.items():
            path = Path(x.src, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return {"ok": True}
    return worker


class Env:
    def __init__(self, s, remote, tmp_path, monkeypatch):
        self.s, self.db, self.svc, self.ctx, self.remote, self.mp = s, s.db, s.svc, s.ctx, remote, monkeypatch
        c = s.ctx.config
        c.approval_channel_id, c.discord_guild_id, c.prompts_dir, c.app_timezone = 2, 1, "prompts", "Asia/Bangkok"
        s.sinks.null = lambda: None
        self.engine = s.ctx.engine = Engine()
        s.ctx.budget = Guard(s.ctx)
        self.clock = self.svc.clock = Clock()
        self.svc.backend = s.backend = Be(tmp_path / "data")
        self.github = []

        def opener(*a, **k):
            self.github.append(a)
            raise AssertionError("GitHub was called")
        self.svc.sp_opener = opener
        self.fx = self.service()

    def service(self):
        fx = FX.FixService(self.ctx)
        fx.now = self.clock
        self.ctx.fixes = fx
        return fx

    async def set(self, key, value):
        await self.db.execute("INSERT OR REPLACE INTO settings (key, value, updated_by) VALUES (?1, ?2, 'cli:x')", key, value)

    async def fault(self, event="add.failed", lines=None):
        """A group that triage called a fault."""
        lines = lines or [f"2027-01-10T02:00:00Z ERROR tasks {event} error=KeyError code={SENTINEL}"]
        return await self.db.fetchval(
            "INSERT INTO fix_groups (system, event, token, level, status, verdict, settled_by, lines, first_at, last_at) "
            "VALUES ('tasks', ?1, '-', 'ERROR', 'fault', 'fault', 'triage', ?2, ?3, ?3) RETURNING id",
            event, json.dumps(lines), FX._iso(self.clock.t))

    async def step(self):
        await self.fx.tick()
        while self.fx._busy:
            await next(iter(self.fx._busy))
        await self.s.settle()

    async def start(self):
        """fault -> cause (the model) -> building (the code task, enqueued)."""
        await self.step()
        await self.step()

    async def job(self, worker):
        self.mp.setattr(sys, "platform", REAL_PLATFORM)  # the job and the proof run here; only the request wants Linux
        try:
            return await self.s.job(worker)
        finally:
            self.mp.setattr(sys, "platform", "linux")

    def payload(self):
        return self.s.jobs.q[-1][1]

    def worker(self, extra=None, product=FIXED, test=GOOD_TEST):
        """The fix and its test; `test` None writes no test."""
        files = {"core/tasks/ports.py": product, **({self.payload()["fix"]["test_path"]: test} if test else {}), **(extra or {})}
        return writes({k: v for k, v in files.items() if v is not None})

    async def group(self, gid=1):
        return await self.db.fetchrow("SELECT * FROM fix_groups WHERE id=?1", gid)

    async def row(self, code=CODE):
        return await self.s.row(code)

    async def tasks(self):
        return await self.db.fetch("SELECT * FROM fix_tasks ORDER BY code")

    async def posts(self, like="%"):
        return await self.db.fetch("SELECT * FROM fix_posts WHERE key LIKE ?1 ORDER BY rowid", like)

    async def jobs(self):
        return len(self.s.jobs.q)

    def untouched(self):
        """Nothing left the host."""
        assert self.github == [] and self.s.gw.calls == []
        assert sh("--git-dir=" + self.remote, "for-each-ref", "--format=%(refname:short)").split() == ["main", "master", "other"]


def seed_tree(remote, tmp_path):
    work = str(tmp_path / "seedfix")
    sh("clone", "-q", "-b", "master", remote, work)
    for rel, text in {"core/__init__.py": "", "core/tasks/__init__.py": "", "core/tasks/ports.py": OLD,
                      "core/tasks/a.py": "A = 1\n", "core/tasks/b.py": "B = 1\n", "core/tasks/c.py": "C = 1\n",
                      "core/tasks/d.py": "D = 1\n", "core/tasks/e.py": "E = 1\n"}.items():
        Path(work, rel).parent.mkdir(parents=True, exist_ok=True)
        Path(work, rel).write_text(text)
    sh("add", "-A", cwd=work)
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed", cwd=work)
    sh("push", "-q", "origin", "master", cwd=work)


@pytest.fixture
async def env(s, remote, tmp_path, monkeypatch):  # noqa: F811
    seed_tree(remote, tmp_path)
    monkeypatch.setitem(PS, "anan", per("anan", "sec"))  # the security reviewer
    env = Env(s, remote, tmp_path, monkeypatch)
    await env.set("fixes.enabled", "on")
    yield env
    while env.fx._busy:
        await next(iter(env.fx._busy))


# ---- the whole way to the stop before the reviews
async def test_cause_run_and_request(env):
    await env.fault()
    await env.step()
    req = env.engine.reqs[0]
    assert (req.agent_id, req.trigger, req.tools_override, req.context, req.human_actor) == ("tek", "log_fix", (), [], None)
    assert req.start_tainted is False and (req.max_output_tokens, req.timeout_s) == (1024, 300)
    assert "=== WORKER ===" not in req.system_extra and req.system_extra.startswith("You find the cause of one fault")
    g = await env.group()
    assert (g["status"], g["cause"], g["attempts"]) == ("cause", "ฟังก์ชัน add ลบแทนที่จะบวก", 0) and await env.jobs() == 0
    await env.step()
    g, t = await env.group(), (await env.tasks())[0]
    assert (g["status"], g["code"], g["attempts"]) == ("building", CODE, 1) and len(env.engine.reqs) == 1
    assert (t["group_id"], t["kind"], t["attempt"], t["seq"], t["day"], t["test_path"]) == (
        1, "fix", 1, 1, "2027-01-10", "tests/fixes/test_fg1_1.py")
    row = await env.row()
    assert (row["requested_by"], row["target"], row["tainted"], row["origin_channel_id"]) == ("tek", "self", 0, 2)
    assert row["goal"].startswith("Fix FG-1 attempt 1\n") and row["branch"] == "ai/ct-dev-0001-fix-fg-1-attempt"
    fix = env.payload()["fix"]
    assert fix["base_sha"] == t["base_sha"] == sh("--git-dir=" + env.remote, "rev-parse", "master").strip()
    assert (fix["group"], fix["attempt"], fix["seq"], fix["auto_open"], fix["values"]) == (1, 1, 1, False, ["KeyError", SENTINEL])
    assert "tests/fixes/test_fg1_1.py" in fix["note"] and sys.executable in fix["note"] and "{" + "python}" not in fix["note"]
    assert env.payload()["review"] is None and env.payload()["self_target"] is True and env.payload()["grow"] is False


async def test_values_are_those_the_worker_reads(env, monkeypatch):
    """G2T099-01: the stored lines roll while the clone runs; the value in the goal stays on the list."""
    await env.fault()
    real = G.clone

    async def rolling(*x, **kw):
        await env.db.execute("UPDATE fix_groups SET lines=?1", json.dumps(["2027-01-10T02:01:00Z ERROR tasks add.failed error=KeyError"]))
        return await real(*x, **kw)
    monkeypatch.setattr(G, "clone", rolling)
    await env.start()
    assert SENTINEL in (await env.row())["goal"] and set(env.payload()["fix"]["values"]) == {"KeyError", SENTINEL}
    res = await env.job(env.worker(product=FIXED + f"# {SENTINEL}\n"))
    assert res["error"] == "fix_private_text" and await env.s.audit("push") == []


async def test_retry_round_reads_the_error_and_runs_tek_again(env):
    await env.fault()
    await env.start()
    await env.job(env.worker(test=None))
    await env.step()
    assert "previous attempt failed: fix_test_missing" in env.engine.reqs[1].text and (await env.group())["status"] == "cause"


async def test_fix_runs_to_review_wait_and_ships_nothing(env):
    await env.fault()
    await env.start()
    res = await env.job(env.worker())
    assert (res["status"], res["error"]) == ("committed", None)
    row = await env.row()
    assert (row["status"], row["error"], row["head_sha"], row["pushed_sha"], row["pr_number"]) == (
        "failed", "review_wait", res["head_sha"], None, None)
    await env.step()
    g = await env.group()
    assert g["status"] == "review" and g["attempts"] == 1 and (await env.tasks())[0]["state"] == "open"
    log = sh("--git-dir=" + W.paths(CODE).git, "log", "-1", "--format=%an|%B")
    assert log.startswith("Tek (AI)|Fix FG-1\n\nCode-Task: CT-DEV-0001\nRequested-By: tek")
    assert [p["text"] for p in await env.posts("1:cause:%")] == ["เทคพบสาเหตุ: ฟังก์ชัน add ลบแทนที่จะบวก กำลังแก้ (ครั้งที่ 1 จาก 2)"]
    env.untouched()
    assert await env.s.audit("push") == []
    assert "fix.started" in repr(env.s.log.__dict__)  # the capture holds the fix events, so the absence below means something
    for text in (log, row["branch"], json.dumps([repr(x) for x in env.s.log.__dict__.values()])):
        assert SENTINEL not in text


async def test_a_fix_row_in_shipping_is_never_pushed(env):
    """A restart must not ship a fix either: `recover` sends every row in `shipping` to `_ship`."""
    await env.fault()
    await env.start()
    await env.job(env.worker())
    await env.db.execute("UPDATE code_tasks SET status='shipping', error=NULL")
    await env.db.execute("UPDATE fix_tasks SET review_head=base_sha, qa='accept', sec='accept'")
    await env.svc.recover()
    await env.s.settle()
    row = await env.row()
    assert (row["status"], row["error"], row["pushed_sha"]) == ("failed", "review_wait", None)
    env.untouched()


async def test_a_finished_job_waits_also_while_fixing_is_stopped(env):
    await env.fault()
    await env.start()
    await env.set("fixes.enabled", "off")
    await env.db.execute("UPDATE fix_state SET stopped=1, reason='founder'")
    await env.job(env.worker())
    await env.step()
    assert (await env.row())["error"] == "review_wait" and (await env.group())["status"] == "review"
    env.untouched()


# ---- the host's checks and the proof decide
def padded(n):
    """The fix (1 removed, 1 added) plus the test plus filler: `n` added and deleted lines together."""
    return FIXED + "".join(f"X{i} = {i}\n" for i in range(n - 2 - len(GOOD_TEST.splitlines())))


@pytest.mark.parametrize("files,want", [(5, None), (6, "fix_too_large")])
async def test_five_and_six_files(env, files, want):
    await env.fault()
    await env.start()
    res = await env.job(env.worker({f"core/tasks/{n}.py": "X = 2\n" for n in "abcde"[:files - 2]}))
    assert res["error"] == want and res["files"] == (0 if want else files)


@pytest.mark.parametrize("lines,want", [(200, None), (201, "fix_too_large")])
async def test_200_and_201_lines(env, lines, want):
    await env.fault()
    await env.start()
    res = await env.job(env.worker(product=padded(lines)))
    assert res["error"] == want


@pytest.mark.parametrize("kw,want", [
    ({"test": None}, "fix_test_missing"),
    ({"test": GOOD_TEST.replace("repo.add(1, 2), 3", "1, 1")}, "proof_passes_before"),
    ({"product": OLD.replace("a - b", "a * b")}, "proof_fails_after"),
    ({"product": FIXED + "NEW = 1\n", "test": "from core.tasks.ports import NEW\n" + GOOD_TEST}, "proof_broken"),  # broken on the old tree
    ({"extra": {"core/tasks/a.py": f"# {SENTINEL}\nA = 1\n"}}, "fix_private_text"),
    ({"extra": {"README.md": "x\n"}}, "fix_path_refused"),
    ({"extra": {"tests/test_other.py": "x = 1\n"}}, "fix_test_touched")])
async def test_refused_results_commit_nothing(env, kw, want):
    await env.fault()
    await env.start()
    res = await env.job(env.worker(**kw))
    assert (res["status"], res["error"], res["head_sha"]) == ("checks_failed", want, None)
    assert (await env.row())["error"] == want
    env.untouched()


@pytest.mark.parametrize("boom,error", [(G.GitError("git_failed"), "git_failed"), (OSError("sandbox"), "internal_error")])
async def test_a_proof_that_cannot_run_is_an_error_never_a_pass(env, boom, error):
    async def prove(*a, **k):
        raise boom
    env.mp.setattr(CT, "prove", prove)
    await env.fault()
    await env.start()
    res = await env.job(env.worker())
    assert (res["status"], res["error"], res["head_sha"]) == ("failed", error, None)


async def test_the_proof_runs_only_on_a_diff_the_checks_accept(env):
    async def prove(*a, **k):
        raise AssertionError("model code ran")
    env.mp.setattr(CT, "prove", prove)
    await env.fault()
    await env.start()
    assert (await env.job(env.worker(test=None)))["error"] == "fix_test_missing"


# ---- the code task's end (spec 6.4)
@pytest.mark.parametrize("error,reason", [("protected_path", "guarded"), ("fix_path_refused", "guarded"),
                                          ("secret_found", "secret_found")])
async def test_tokens_that_park_at_once(env, error, reason):
    await env.fault()
    await env.start()
    await env.db.execute("UPDATE code_tasks SET status='failed', error=?1", error)
    await env.step()
    g = await env.group()
    assert (g["status"], g["park_reason"], g["attempts"]) == ("parked", reason, 1) and (await env.tasks())[0]["state"] == "failed"
    assert [p["ping"] for p in await env.posts("1:parked:%")] == [1] and len(env.engine.reqs) == 1


@pytest.mark.parametrize("sql", ["UPDATE code_tasks SET status='cancelled'", "DELETE FROM code_tasks"])
async def test_cancel_during_review_parks(env, sql):
    await env.fault()
    await env.start()
    await env.job(env.worker())
    await env.step()
    await env.db.execute(sql)
    await env.step()
    g = await env.group()
    assert (g["status"], g["park_reason"]) == ("parked", "cancelled")


# ---- the cause run's reply (spec 6.1)
@pytest.mark.parametrize("files", ["core/code/service.py", "core/tasks/ports.py, tests/conftest.py", "README.md"])
async def test_guarded_cause_parks_without_a_task(env, files):
    env.engine.script = [f"files: {files}\ncause: ฟังก์ชันนี้คืนค่าผิดเสมอ"]
    await env.fault()
    await env.start()
    g = await env.group()
    assert (g["status"], g["park_reason"], g["attempts"], g["code"]) == ("parked", "guarded", 0, None) and await env.jobs() == 0
    (p,) = await env.posts("1:parked:%")
    assert p["ping"] == 1 and "คุ้มครอง" in p["text"] and files.split(",")[0].replace("_", "") in p["text"].replace("\\", "").replace("_", "")


async def test_no_cause(env):
    env.engine.script = ["files: none\ncause: ดูจากข้อมูลนี้ไม่ได้"]
    await env.fault()
    await env.start()
    assert (await env.group())["park_reason"] == "no_cause" and await env.jobs() == 0


@pytest.mark.parametrize("reply", ["files: core/nope.py\ncause: ฟังก์ชันนี้คืนค่าผิดเสมอ", "files: core/tasks/ports.py\ncause: สั้น",
                                   "files: core/tasks/ports.py", "cause: ฟังก์ชันนี้คืนค่าผิดเสมอ\nfiles: core/tasks/ports.py",
                                   "files: a.py, b.py, c.py, d.py, e.py\ncause: ฟังก์ชันนี้คืนค่าผิดเสมอ"])
async def test_bad_cause_reply_twice_parks(env, reply):
    env.engine.script = [reply, reply]
    await env.fault()
    await env.step()
    assert (await env.group())["status"] == "cause"
    await env.step()
    assert (await env.group())["park_reason"] == "cause_unclear" and len(env.engine.reqs) == 2


async def test_cause_errors_wait_and_park_after_three(env):
    env.engine.script = ["!restarting", "!auth", "!auth", "!auth"]
    await env.fault()
    await env.step()  # cut: no try used
    for wait in (0, 61, 301):
        env.clock.t += FX.timedelta(seconds=wait)
        await env.step()
    assert (await env.group())["park_reason"] == "cause_failed" and len(env.engine.reqs) == 4


# ---- who may start or follow up (spec 6.2, G1T099-06)
async def test_founder_followup_on_fix_row_refused(env):
    await env.fault()
    await env.start()
    await env.job(env.worker())
    args = {"task": CODE, "goal": "Address the review comments"}
    before = dict(await env.row())
    praw = founder()
    gctx = GrowCtx(PS["praw"], "human_message", praw.human_actor, "discord", None, 5, None)
    grow = GrowStart("grow_followup", 1, (), False, "")
    auto = GrowCtx(PS["praw"], "self_grow", None, "discord", None, 5, None)
    assert (await env.svc.request(praw, dict(args))).error == "code_refused:not_allowed"
    assert (await env.svc.start_grow(gctx, dict(args), grow)).error == "code_refused:not_allowed"
    assert (await env.svc.start_grow(auto, dict(args), grow)).error == "code_refused:not_allowed"
    assert (await env.svc.start_project(gctx, dict(args), ProjectStart(1, True))).error == "code_refused:not_allowed"
    tek = GrowCtx(PS["tek"], "log_fix", None, "discord", None, 2, None)
    assert (await env.svc.request(tek, dict(args))).error == "code_refused:not_allowed"
    assert (await env.svc.request(tek, {"target": "self", "goal": "Fix FG-1 attempt 2"})).error == "code_refused:not_allowed"
    assert dict(await env.row()) == before and await env.jobs() == 1
    assert await env.svc.cancel(CODE, "discord:1") == "ok"


async def test_start_fix_only_from_fixes(env):
    root = Path(__file__).resolve().parents[2]
    assert [p.relative_to(root).as_posix() for p in root.glob("core/**/*.py") if ".start_fix(" in p.read_text()] == ["core/growth/fixes.py"]
    auto = GrowCtx(PS["praw"], "log_fix", None, "discord", None, 2, None)
    assert (await env.svc.request(auto, {"target": "self", "goal": "Fix FG-1 attempt 1"})).error == "code_refused:not_allowed"


async def test_a_fix_that_cannot_start_never_stops_triage(env):
    async def boom(*a):
        raise RuntimeError("x")
    triaged = []

    async def triage():
        triaged.append(1)
    env.fx._fix, env.fx._triage = boom, triage
    await env.fx.tick()
    assert triaged == [1]


async def test_start_fix_refusals(env):
    gid = await env.fault()
    await env.db.execute("UPDATE fix_groups SET status='cause', cause='x'")
    args = {"target": "self", "goal": "Fix FG-1 attempt 1"}

    async def ask(who="tek", trigger="log_fix", actor=None, tainted=False, a=args, fix=FixStart(gid)):
        return (await env.svc.start_fix(GrowCtx(PS[who], trigger, actor, "discord", None, 2, None, tainted), dict(a), fix)).error
    assert await ask("praw") == "code_refused:not_allowed"
    assert await ask(trigger="human_message") == "code_refused:not_founder"
    assert await ask(actor=founder().human_actor) == "code_refused:not_founder"
    assert await ask(tainted=True) == "code_refused:tainted_run"
    assert await ask(a={"repo": "app", "goal": args["goal"]}) == "code_refused:not_allowed"
    assert await ask(a={"task": "CT-DEV-0009", "goal": args["goal"]}, fix=FixStart(gid, True)) == "code_refused:not_allowed"
    env.s.disabled.add("tek")
    assert await ask() == "code_refused:not_allowed"
    env.s.disabled.clear()
    for key, want in (("fixes.enabled", "fixes_off"), ("code.enabled", "code_disabled"), ("code.self_enabled", "self_disabled")):
        await env.set(key, "off")
        assert await ask() == f"code_refused:{want}"
        await env.set(key, "on")
    await env.db.execute("UPDATE fix_state SET stopped=1, reason='founder'")
    assert await ask() == "code_refused:fixes_off"
    await env.db.execute("UPDATE fix_state SET stopped=0, reason=NULL")
    assert await ask(fix=FixStart(99)) == "code_refused:fix_busy"  # group 1 holds the slot
    await env.db.execute("UPDATE fix_groups SET status='fault'")
    assert await ask() == "code_refused:fix_group_state"
    await env.db.execute("UPDATE fix_groups SET status='cause'")
    assert await env.db.fetchval("SELECT count(*) FROM code_tasks") == 0 == await env.db.fetchval("SELECT count(*) FROM fix_tasks")
    assert (await env.group())["attempts"] == 0
    assert await ask() is None


async def test_rework_keeps_attempts_test_path_and_base(env):
    await env.fault()
    await env.start()
    first = await env.job(env.worker())
    await env.step()
    base = (await env.tasks())[0]["base_sha"]
    await env.db.execute("UPDATE fix_tasks SET review_head=base_sha, qa='return', sec='accept'")
    tek = GrowCtx(PS["tek"], "log_fix", None, "discord", None, 2, None)
    r = await env.svc.start_fix(tek, {"task": CODE, "goal": "Fix FG-1 attempt 1\nfindings: add a comment"}, FixStart(1, True))
    assert r.ok, r.error
    await env.s.settle()
    (t,) = await env.tasks()
    g = await env.group()
    assert (g["status"], g["attempts"], t["seq"], t["base_sha"]) == ("building", 1, 1, base)
    assert (t["review_head"], t["qa"], t["sec"]) == (None, None, None) and env.payload()["followup"] is True
    second = await env.job(writes({"core/tasks/ports.py": FIXED + "# both sides\n"}))
    assert second["status"] == "committed" and second["head_sha"] != first["head_sha"]
    assert (await env.row())["error"] == "review_wait"
    env.untouched()


# ---- switches and missing people
@pytest.mark.parametrize("key", ["code.enabled", "code.self_enabled"])
async def test_code_off_is_triage_only_with_one_notice(env, key):
    await env.set(key, "off")
    await env.fault()
    await env.start()
    assert (await env.group())["status"] == "fault" and env.engine.reqs == [] and await env.jobs() == 0
    (p,) = await env.posts("code_off:%")
    assert p["ping"] == 0 and p["place"] == "hq"


async def test_disabled_tek_waits_with_one_ping(env):
    env.s.disabled.add("tek")
    await env.fault()
    await env.start()
    assert (await env.group())["status"] == "fault" and env.engine.reqs == []
    assert [p["ping"] for p in await env.posts("persona:%")] == [1]


# ---- the worker (spec 6.3)
async def test_worker_prompt_reads_and_no_network(env, monkeypatch):
    await env.fault()
    await env.start()
    seen = {}

    async def fake_sh(be, spec, cmd, args, env_, **kw):
        seen.update(spec=spec, req=json.loads(kw["stdin"]), env=env_)
        return types.SimpleNamespace(rc=0, out=b'{"type":"result","ok":true}\n', err=b"", timed_out=False, oversize=False, meter=None)
    monkeypatch.setattr(CT, "_sh", fake_sh)
    monkeypatch.setattr(CT, "verify_pin", lambda venv, pin_file=None: "/cli/claude")
    monkeypatch.setattr(CT, "_node", lambda: None)
    monkeypatch.setattr(CT, "runtime_reads", lambda p: (f"/rt{p}",))
    monkeypatch.setattr(CT, "py_reads", lambda p: (f"/py{p}",))
    pl = env.payload()
    r = await CT.acode(pl, lambda m: None, backend=env.svc.backend, env={"ARTIFACT_WORKER_ANTHROPIC_KEY": "k" * 20})
    assert r["error"] == "no_changes"
    spec, req = seen["spec"], seen["req"]
    assert spec.hosts == () and f"/rt{sys.executable}" in spec.read and f"/py{sys.executable}" in spec.read
    assert req["system"].endswith("\n" + pl["fix"]["note"]) and "Never write test_*.py" not in req["system"]
    assert not any("TOKEN" in k or "GITHUB" in k for k in seen["env"])


@pytest.mark.parametrize("change", [
    {"group": "1"}, {"attempt": True}, {"seq": 2}, {"test_path": "tests/fixes/test_fg1_2.py"}, {"test_path": "core/x.py"},
    {"base_sha": "HEAD"}, {"onto": None}, {"onto": "HEAD"}, {"note": "x" * 4001}, {"values": ["x" * 91]}, {"values": ["y"] * 101}, {"values": "abc"}, {"auto_open": 1}])
async def test_bad_fix_payload_is_refused(env, change):
    await env.fault()
    await env.start()
    pl = env.payload()
    with pytest.raises(JobError) as err:
        await CT.acode({**pl, "fix": {**pl["fix"], **change}}, lambda m: None, backend=env.svc.backend, worker=lambda x: {}, env={})
    assert err.value.code == "payload_invalid"
    with pytest.raises(JobError):
        CT._validate({**pl, "self_target": False})
