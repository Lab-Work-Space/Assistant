"""TASK-085 auto-deploy: AT-1..AT-19 (spec 7.1) plus Gate 1 amendments, with a fake runner, fake HTTP and a fake clock."""
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("autodeploy", ROOT / "deploy/autodeploy.py")
AD = importlib.util.module_from_spec(spec)
spec.loader.exec_module(AD)

A, B, C = "a" * 40, "b" * 40, "c" * 40  # HEAD, target, newer target
LOCK = "x==1 \\\n    --hash=sha256:" + "0" * 64 + "\n"
EMP = "systemd-run --uid=employee --gid=employee --pipe --wait --collect --quiet -- "
T0 = dt.datetime(2026, 12, 4, 10, 0, tzinfo=dt.timezone.utc)


def run_json(sha, **over):
    r = {"head_sha": sha, "path": ".github/workflows/ci.yml", "event": "push", "head_branch": "master",
         "repository": {"full_name": "Lab-Work-Space/Assistant"}, "status": "completed", "conclusion": "success"}
    r.update(over)
    return r


def body(*runs):
    return json.dumps({"workflow_runs": list(runs)}).encode()


class World:
    """Fake host: git state, systemd, sqlite, GitHub API, app.jsonl and a clock that only moves on sleep and stop."""

    def __init__(self, tmp):
        self.t, self.head, self.remote, self.fetched = T0, A, B, None
        self.calls, self.http_calls, self.diff, self.status = [], [], [], ""
        self.counts, self.lock, self.fail, self.refuse_n, self.noready = (0, 0, 0), LOCK, set(), 0, False
        self.ahead = self.diverged = False
        self.api = body(run_json(B))
        self.svc = {"ActiveState": "active", "NRestarts": "0", "MainPID": "100"}
        self.find_out, self.need_reset, self.reset = b"", False, False
        self.app, self.venv, self.state = tmp / "app", tmp / "venv", tmp / "state"
        (self.app / ".git").mkdir(parents=True)
        (self.app / ".git/config").write_text("")
        self.venv.mkdir()
        (self.venv / ".lock-sha256").write_text(hashlib.sha256(LOCK.encode()).hexdigest() + "\n")
        self.applog, self.logdir = tmp / "app.jsonl", tmp / "log"
        self.applog.write_text("")
        self.d = AD.Deployer(app=str(self.app), venv=str(self.venv), state_dir=str(self.state), logdir=str(self.logdir),
                             applog=str(self.applog), db="/x.db", installed=str(tmp / "nope"), git="git",
                             emp_uid=os.getuid(), root_uid=os.getuid(), run=self.run, http=self.get, sleep=self.sleep,
                             now=lambda: self.t)

    def sleep(self, s):
        self.t += dt.timedelta(seconds=s)

    def get(self, url, **_):
        self.http_calls.append(url)
        if isinstance(self.api, Exception):
            raise self.api
        return self.api

    def logline(self, event, system="discord", **fields):
        with open(self.applog, "a") as f:
            f.write(json.dumps({"ts": self.t.isoformat(), "system": system, "event": event, "fields": fields}) + "\n")

    def run(self, argv, timeout=0, err=False):
        cmd = " ".join(argv)
        self.calls.append(cmd)
        if any(k in cmd for k in self.fail):
            return 1, b""
        if argv[0] == "git":
            sub = argv[argv.index("-C") + 2:]
            return self.git(sub)
        if argv[0] == "systemd-run" and "sqlite3" in cmd:
            return (0, b"%d %d %d\n" % self.counts) if self.counts else (1, b"")
        if argv[:2] == ["systemctl", "show"]:
            return 0, "".join(f"{k}={v}\n" for k, v in self.svc.items()).encode()
        if argv[:2] == ["systemctl", "stop"]:
            self.t += dt.timedelta(seconds=1)
        if argv[:2] == ["systemctl", "reset-failed"]:
            self.reset = True
        if argv[:2] == ["systemctl", "start"]:
            if self.need_reset and not self.reset:
                return 1, b""
            self.reset = False
            if self.refuse_n:
                self.refuse_n -= 1
                self.logline("startup.refused", code="bad.code")
            elif not self.noready:
                self.logline("gate.allowlist_applied")
        if argv[0] == "install":
            os.makedirs(argv[-1])
        if argv[0] == "find":
            return 0, self.find_out
        return 0, b""

    def git(self, sub):
        k = sub[0] if sub[0] != "-c" else sub[sub.index("diff")]
        if k == "rev-parse":
            return 0, ((self.fetched or self.remote) if "autodeploy" in sub[1] else self.head).encode()
        if k == "ls-remote":
            return 0, f"{self.remote}\trefs/heads/master\n".encode()
        if k == "fetch":
            self.fetched = self.remote
            return 0, b""
        if k == "merge-base":
            x, y = sub[-2:]  # (T, HEAD): HEAD already contains T; (HEAD, T): T descends from HEAD
            ok = self.ahead if x == self.remote else not self.diverged
            return (0, b"") if ok else (1, b"")
        if k == "diff":
            return 0, "\0".join(self.diff).encode()
        if k == "status":
            return 0, self.status.encode()
        if k == "checkout":
            self.head = sub[-1]
        if k == "cat-file":
            return 0, str(len(self.lock.encode())).encode()
        if k == "show":
            return 0, self.lock.encode()
        return 0, b""

    def tick(self):
        return self.d.tick()

    def state_json(self):
        return json.loads((self.state / "state.json").read_text())

    def events(self):
        p = self.logdir / "deploy.jsonl"
        return [json.loads(x)["event"] for x in p.read_text().splitlines()] if p.exists() else []

    def idx(self, needle):
        return next(i for i, c in enumerate(self.calls) if needle in c)


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_at1_no_change_no_api_call_no_log(w):
    w.remote = A
    assert w.tick() == 0 and not w.http_calls and w.events() == []


def test_at2_ci_pending(w):
    for api in (body(), body(run_json(B, status="in_progress", conclusion=None))):
        w.api = api
        assert w.tick() == 0
    assert w.events() == ["ci_pending"] and not any("fetch" in c for c in w.calls)


def test_at3_ci_failed_not_marked_bad(w):
    w.api = body(run_json(B, conclusion="failure"))
    assert w.tick() == 0 and w.events() == ["ci_failed"] and w.state_json()["bad_shas"] == []


@pytest.mark.parametrize("over", [{"path": ".github/workflows/other.yml"}, {"event": "pull_request"}, {"head_branch": "dev"},
                                  {"head_sha": C}, {"repository": {"full_name": "evil/Assistant"}}, {"repository": None},
                                  {"conclusion": "failure"}, {"status": "queued"}])
def test_at4_green_run_with_wrong_field_is_not_deployable(over):
    assert AD.ci_verdict(body(run_json(B, **over)), B) != "ok"
    assert AD.ci_verdict(body(run_json(B)), B) == "ok"


def test_at5_not_descendant_and_head_ahead(w):
    w.diverged = True
    assert w.tick() == 1 and w.events() == ["not_descendant"]
    w2 = World(Path(str(w.app.parent) + "_2"))
    w2.ahead = True
    assert w2.tick() == 0 and w2.events() == ["head_ahead"] and not any("stop" in c for c in w2.calls)


@pytest.mark.parametrize("path", ["deploy/install.sh", ".github/workflows/ci.yml", "core/migration/versions/0015_x.py",
                                  "core/migration/versions/é.py", "scripts/mcp-install.sh", "scripts/node-install.sh",
                                  "constraints/tools.toml", "constraints/artifact-worker.lock", "mcp/github/server.toml",
                                  "mcp/searxng/PIN"])
def test_at6_held_paths(path):
    assert AD.held(path)


@pytest.mark.parametrize("path", ["mcp/github/policy.toml", "mcp/access.toml", "core/x.py", "constraints/requirements.lock",
                                  "docs/a.md", "scripts/other.sh", "tests/deploy/x.py"])
def test_at6_allowed_paths(path):
    assert not AD.held(path)


def test_at6_tick_holds_non_ascii_paths(w):
    w.diff = ["deploy/\u00e9.py"]
    assert w.tick() == 1 and w.events() == ["manual_required"]


def test_at6_tick_holds_and_diff_flags(w):
    w.diff = ["core/x.py", "core/migration/versions/0016_new.py"]  # a rename shows as delete + add under --no-renames
    assert w.tick() == 1 and w.events() == ["manual_required"]
    d = next(c for c in w.calls if " diff " in c)
    assert "--no-renames" in d and "-z" in d and "core.quotePath=false" in d and not any("systemctl stop" in c for c in w.calls)
    w.d.st["last_event"] = None
    w.diff = ["mcp/github/policy.toml", "core/x.py"]
    assert w.tick() == 0 and "succeeded" in w.events()


def test_at7_deferred_then_busy_long_once(w):
    w.counts = (1, 0, 0)
    assert w.tick() == 0
    w.t += dt.timedelta(minutes=61)
    assert w.tick() == 0 and w.tick() == 0
    assert w.events().count("busy_long") == 1 and w.events().count("deferred") <= 2
    assert not any("systemctl stop" in c for c in w.calls)


def test_active_meeting_defers_the_deploy(w):
    w.counts = (0, 0, 1)
    assert w.tick() == 0 and w.events() == ["deferred"] and not any("systemctl stop" in c for c in w.calls)
    w.counts = (0, 0, 0)
    assert w.tick() == 0 and "succeeded" in w.events()


def test_a_meeting_blocks_a_deploy_for_two_hours_at_most_but_a_job_always(w):
    w.counts = (0, 0, 1)
    assert w.tick() == 0
    w.t += dt.timedelta(minutes=119)
    assert w.tick() == 0 and not any("systemctl stop" in c for c in w.calls)
    w.counts = (1, 0, 1)
    w.t += dt.timedelta(minutes=5)
    assert w.tick() == 0 and not any("systemctl stop" in c for c in w.calls)
    w.counts = (0, 0, 1)
    assert w.tick() == 0 and "succeeded" in w.events() and w.d.st["busy_since"] is None


def test_an_old_wait_does_not_count_against_a_new_meeting(w):  # G2T093-08
    w.counts, start = (0, 0, 1), w.head
    assert w.tick() == 0 and w.d.st["busy_since"]
    w.head = B  # deployed by hand
    assert w.tick() == 0 and w.d.st["busy_since"] is None
    w.head = start
    w.t += dt.timedelta(days=3)
    assert w.tick() == 0 and not any("systemctl stop" in c for c in w.calls)


@pytest.mark.parametrize("kind,status,age,want", [
    ("brainstorm", "open", "-1 minutes", 1), ("brainstorm", "summarising", "-1 minutes", 1),
    ("brainstorm", "open", "-11 minutes", 0),  # stuck or paused: must not block deploys for ever
    ("brainstorm", "closed", "-1 minutes", 0), ("task", "open", "-1 minutes", 0)])
def test_meeting_query_on_the_real_schema(w, tmp_path, kind, status, age, want):
    import sqlite3
    db = sqlite3.connect(tmp_path / "e.db", isolation_level=None)
    for f in sorted((ROOT / "core/migration/versions").glob("*.sql")):
        db.executescript(f.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("PRAGMA ignore_check_constraints=ON")
    db.execute("INSERT INTO brainstorm_threads (kind, guild_id, parent_channel_id, topic, owner_agent, participants, token_budget, status,"
               " initiated_by_kind, initiated_by_id) VALUES (?,1,1,'t','praw','[\"praw\",\"tek\"]',1,?,'human','1')", (kind, status))
    db.execute("INSERT INTO usage_events (agent_id, day, provider, model, purpose, cost_micro_usd, created_at) VALUES"
               " ('praw', date('now'), 'anthropic', 'm', 'chat', 1, strftime('%Y-%m-%dT%H:%M:%fZ','now',?))", (age,))
    w.d.emp = lambda argv, **k: (0, (db.execute(argv[-1]).fetchone()[0] + "\n").encode())
    try:
        assert w.d.counts() == (0, 0, want)
    finally:
        db.close()


def test_at7_unreadable_db_fails_closed(w):
    w.counts = None
    assert w.tick() == 0 and w.events() == ["deferred"] and not any("systemctl stop" in c for c in w.calls)


def test_at7_busy_query_runs_as_employee(w):
    w.tick()
    assert any(c.startswith("systemd-run --uid=employee --gid=employee --pipe --wait --collect --quiet -- sqlite3 -init /dev/null -readonly") for c in w.calls)


def test_at8_happy_path_order_and_venv_untouched(w):
    assert w.tick() == 0
    order = ["ls-remote", "fetch", "merge-base", " diff ", "sqlite3", "systemctl stop", "checkout --detach " + B,
             "MIN_SQLITE", "knowledge", "systemctl start"]
    pos = [w.idx(n) for n in order]
    assert pos == sorted(pos)
    assert not any("bin/pip" in c or "install -d" in c for c in w.calls) and not (w.venv.parent / "venv.prev").exists()
    assert w.events() == ["started", "succeeded"] and w.state_json()["last_ok"] == B
    assert not (w.state / "inflight.json").exists()
    assert [json.loads(x)["event"] for x in (w.state / "history.jsonl").read_text().splitlines()] == ["started", "succeeded"]


def test_at9_lock_change_builds_before_stop_and_swaps(w):
    (w.venv / ".lock-sha256").write_text("old\n")
    (w.venv / "marker").write_text("old venv")
    assert w.tick() == 0
    pip = w.idx("bin/pip install")
    assert w.calls[pip].startswith(EMP)  # G1T085-01: pip as employee
    assert "--only-binary=:all:" in w.calls[pip] and "--require-hashes" in w.calls[pip]
    seq = [w.idx(n) for n in ("python3.13 -I -m venv", "bin/pip install", "rm -rf", "-links +1", "chown -R -h root:root", "chmod -R go-w", "-perm /6000",
                              "systemctl stop")]
    assert seq == sorted(seq)
    assert any("-links +1" in c for c in w.calls)  # G2T085-05
    assert (w.venv.parent / "venv.prev/marker").read_text() == "old venv"  # kept until the next success
    assert (w.venv / ".lock-sha256").read_text().strip() == hashlib.sha256(LOCK.encode()).hexdigest()
    assert not (w.venv.parent / "venv.new").exists()


@pytest.mark.parametrize("lock", ["--no-binary :all:\nevil==1 --hash=sha256:" + "0" * 64 + "\n", "-r /etc/employee/employee.env\n",
                                  "-e /tmp/x\n", "pkg @ https://x/y.whl\n", "--index-url https://evil\n", "x==1 --hash=sha256:zz\n"])
def test_at9_hostile_lock_is_refused_before_pip(w, lock):
    w.lock = lock
    (w.venv / ".lock-sha256").write_text("old\n")
    assert w.tick() == 1
    assert w.events() == ["venv_failed"] and B in w.state_json()["bad_shas"]
    assert not any("bin/pip" in c or "systemctl stop" in c for c in w.calls)


def test_at9_setuid_in_venv_is_refused_before_swap(w):
    (w.venv / ".lock-sha256").write_text("old\n")
    w.find_out = b"/opt/employee/venv.new/bin/x\n"
    assert w.tick() == 1 and w.events() == ["venv_failed"] and not any("systemctl stop" in c for c in w.calls)


def test_at9_pip_failure_leaves_service_untouched(w):
    (w.venv / ".lock-sha256").write_text("old\n")
    w.fail = {"bin/pip install"}
    assert w.tick() == 1 and w.events() == ["venv_failed"] and not any("systemctl" in c and "stop" in c for c in w.calls)


def test_g2t085_01_root_never_writes_through_a_link_planted_in_venv_new(w, tmp_path):
    """Wheel code runs as employee in VENV.new (import checks) and can plant .lock-sha256 -> a root file before the chown."""
    (w.venv / ".lock-sha256").write_text("old\n")
    victim = tmp_path / "victim"
    victim.write_text("keep")
    real = w.d.run

    def run(argv, **kw):
        if "is_dave_connection" in " ".join(argv):
            os.symlink(victim, w.venv.parent / "venv.new/.lock-sha256")
        return real(argv, **kw)

    w.d.run = run
    assert w.tick() == 1 and w.events() == ["venv_failed"] and victim.read_text() == "keep"
    assert not any("systemctl stop" in c for c in w.calls)
    assert all(" -I " in c for c in w.calls if "bin/python " in c or "python3.13 " in c)


def test_g2t085_marker_cannot_smuggle_a_short_option():
    h = "    --hash=sha256:" + "0" * 64
    assert not AD.lock_ok('x==1 ; python_version > "3" -r lib \\\n' + h + "\n")
    assert AD.lock_ok('x==1 ; python_version >= "3.11" and platform_machine != "x86-64" \\\n' + h + "\n")


def test_g2t085_ls_remote_matches_the_exact_ref_on_any_line(w):
    real = w.git
    w.git = lambda sub: (0, f"{C}\trefs/heads/a/refs/heads/master\n{B}\trefs/heads/master\n".encode()) if sub[0] == "ls-remote" else real(sub)
    assert w.tick() == 0 and w.head == B


def test_g2t085_recovery_checks_tree_owner_first(w):
    _inflight(w, B)
    os.chmod(w.app / ".git/config", 0o666)
    assert w.tick() == 1 and w.events() == ["tree_owner"] and not any("checkout" in c for c in w.calls)


def test_lock_ok_accepts_the_real_lock():
    assert AD.lock_ok((ROOT / "constraints/requirements.lock").read_text())


def test_at10_refused_rolls_back_skips_bad_sha_then_tries_newer(w):
    w.refuse_n = 1
    assert w.tick() == 1
    assert w.events() == ["started", "rolled_back"] and w.head == A and w.state_json()["bad_shas"] == [B]
    assert w.state_json()["consecutive_rollbacks"] == 1
    n = len(w.http_calls)
    assert w.tick() == 0 and len(w.http_calls) == n and w.events()[-1] == "bad_sha"
    w.remote, w.api = C, body(run_json(C))
    assert w.tick() == 0 and w.head == C and w.state_json()["consecutive_rollbacks"] == 0


def test_at10_reason_is_validated(w):
    w.logline("startup.refused", code="Bad Code!")
    assert w.d.scan(T0 - dt.timedelta(seconds=1)) == (False, "invalid")


def test_at11_two_rollbacks_pause(w):
    w.refuse_n = 1
    w.tick()
    w.remote, w.api, w.refuse_n = C, body(run_json(C)), 1
    assert w.tick() == 1 and (w.state / "PAUSE").exists() and w.events()[-1] == "paused"
    assert w.state_json()["bad_shas"] == [B, C]


def test_at12_rollback_unhealthy_is_critical_and_pauses(w):
    w.refuse_n = 2
    assert w.tick() == 1 and w.events()[-1] == "rollback_failed" and (w.state / "PAUSE").exists()
    assert w.state_json()["bad_shas"] == []
    assert json.loads((w.logdir / "deploy.jsonl").read_text().splitlines()[-1])["level"] == "CRITICAL"


def test_g2t085_03_reset_failed_before_every_start_including_rollback(w):
    w.need_reset, w.refuse_n = True, 1  # start-limit-hit: start fails until reset-failed ran
    assert w.tick() == 1 and w.events() == ["started", "rolled_back"] and w.head == A
    starts = [i for i, c in enumerate(w.calls) if c.startswith("systemctl start")]
    assert len(starts) == 2 and all(w.calls[i - 1].startswith("systemctl reset-failed") or "reset-failed" in w.calls[i - 2] for i in starts)


def test_g2t085_04_rollback_checkout_failure_does_not_start(w):
    w.refuse_n, w.fail = 1, {"checkout --detach " + A}
    assert w.tick() == 1 and w.events()[-1] == "rollback_failed" and (w.state / "PAUSE").exists()
    assert w.head == B and sum(c.startswith("systemctl start") for c in w.calls) == 1  # only the deploy start
    assert (w.state / "PAUSE").read_text().strip() == "rollback_failed"


def test_g2t085_04_rollback_dirty_tree_does_not_start(w):
    w.refuse_n = 1
    orig = w.git

    def git(sub):
        if sub[0] == "checkout" and sub[-1] == A:
            w.head, w.status = A, "?? x"
            return 0, b""
        return orig(sub)
    w.git = git
    assert w.tick() == 1 and w.events()[-1] == "rollback_failed" and sum(c.startswith("systemctl start") for c in w.calls) == 1


def test_g2t085_12_oversize_lock_is_not_read_in_full(w):
    (w.venv / ".lock-sha256").write_text("old\n")
    w.lock = "x" * (300 * 1024)
    assert w.tick() == 1 and w.events() == ["venv_failed"]
    assert any(c.startswith("git") and "cat-file -s" in c for c in w.calls) and not any(" show " in c for c in w.calls)


def test_at13_pause_present(w):
    w.state.mkdir()
    (w.state / "PAUSE").write_text("x")
    assert w.tick() == 0 and not w.calls and not w.http_calls


def _inflight(w, target, swapped=False):
    w.state.mkdir(exist_ok=True)
    (w.state / "inflight.json").write_text(json.dumps({"prev_sha": A, "target": target, "venv_swapped": swapped, "t0": T0.isoformat()}))


def test_at14_recovery_finalizes_when_healthy(w):
    w.head = B
    _inflight(w, B)
    w.t = T0 + dt.timedelta(seconds=5)
    w.logline("gate.allowlist_applied")
    assert w.tick() == 0 and w.events() == ["recovered", "succeeded"] and w.state_json()["last_ok"] == B
    assert not (w.state / "inflight.json").exists() and not any("systemctl stop" in c for c in w.calls)


def test_at14_recovery_rolls_back_when_not_target_or_unhealthy(w):
    w.head = B
    _inflight(w, B, swapped=True)
    (w.venv.parent / "venv.prev").mkdir()
    (w.venv.parent / "venv.prev/marker").write_text("prev venv")
    w.noready = True
    w.svc["ActiveState"] = "failed"
    assert w.tick() in (0, 1)
    assert w.head == A and (w.venv / "marker").read_text() == "prev venv" and not (w.state / "inflight.json").exists()


@pytest.mark.parametrize("err,status", [(urllib.error.HTTPError("u", 403, "", None, None), "403"),
                                        (urllib.error.HTTPError("u", 502, "", None, None), "502"),
                                        (TimeoutError(), "timeout"), (OverflowError("oversize"), "oversize"), (b"not json", "schema")])
def test_at15_api_failures_fail_closed(w, err, status):
    w.api = err
    assert w.tick() == 0 and w.events() == ["ci_unknown"]
    assert json.loads((w.logdir / "deploy.jsonl").read_text())["fields"]["status"] == status
    assert not any("fetch" in c for c in w.calls)


def test_at16_sha_moved(w):
    w.run_orig = w.run
    orig = w.git

    def git(sub):
        if sub[0] == "fetch":
            w.fetched = C
            return 0, b""
        return orig(sub)
    w.git = git
    assert w.tick() == 0 and w.events() == ["sha_moved"] and not any("systemctl stop" in c for c in w.calls)


def test_at17_tree_dirty(w):
    w.status = "?? stray.py\n"
    assert w.tick() == 1 and w.events() == ["tree_dirty"] and not any("ls-remote" in c for c in w.calls)


def test_g1t085_06_tree_owner_and_git_flags(w):
    w.d.root_uid = os.getuid() + 1
    assert w.tick() == 1 and w.events() == ["tree_owner"]
    w.d.root_uid = os.getuid()
    w.tick()
    gits = [c for c in w.calls if c.startswith("git ")]
    assert gits and all("core.hooksPath=/dev/null" in c and "core.fsmonitor=false" in c and "protocol.allow=never" in c for c in gits)
    assert not any("safe.directory" in c for c in w.calls)


def test_at18_lock_held(w):
    import fcntl
    w.state.mkdir()
    with open(w.state / "deploy.lock", "a") as f:  # G1T085-07: lock lives in the root-only state dir
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert w.tick() == 0 and not w.calls and w.events() == []


def test_at19_log_dedupe(w):
    w.api = body()
    w.tick(), w.tick()
    assert w.events() == ["ci_pending"]
    w.remote, w.api = C, body()
    w.tick()
    assert w.events() == ["ci_pending", "ci_pending"]


def test_fail_health_flag_rolls_back(w):
    w.d.fail_health = True
    assert w.tick() == 1 and w.head == A and w.events() == ["started", "rolled_back"]


def test_unhealthy_when_restarted_after_ready(w):
    orig = w.run

    def run(argv, **kw):
        if argv[:2] == ["systemctl", "show"] and w.t > T0 + dt.timedelta(seconds=40):
            w.svc["NRestarts"] = "1"  # crash loop after 60 s of settle time
        return orig(argv, **kw)
    w.d.run = run
    assert w.tick() == 1 and w.events() == ["started", "rolled_back"]


def test_g1t085_04_app_log_reads_are_hardened(w, tmp_path):
    w.logline("gate.allowlist_applied")
    assert w.d.scan(T0) == (True, None)
    w.d.emp_uid = os.getuid() + 1  # not owned by employee
    assert w.d.scan(T0) == (False, None)
    w.d.emp_uid = os.getuid()
    real = tmp_path / "real.jsonl"
    real.write_text(w.applog.read_text())
    w.applog.unlink()
    w.applog.symlink_to(real)  # symlink swap must not be followed
    assert w.d.scan(T0) == (False, None)
    w.applog.unlink()
    os.mkfifo(w.applog)  # FIFO must not hang the deployer
    assert w.d.scan(T0) == (False, None)


def test_at20_github_policy_blocks_writes_to_assistant_repo():
    """G1T085-03: no write, irreversible or delete tool may touch the auto-deployed repo."""
    from core.mcp.policy import classify, load_policy
    tools = load_policy(ROOT / "mcp/github/policy.toml").tools
    writes = [t for t in tools.values() if t.cls != "read" and t.scope and t.scope.get("arg", [0, 0])[1] == "repo"]
    assert len(writes) > 40
    for t in writes:
        assert classify(t, {"owner": "Lab-Work-Space", "repo": "ASSISTANT"})[0] == "blocked", t.name
    for repo in ("assistant", "Assistant.git", "assistant.git"):
        assert all(classify(t, {"owner": "Lab-Work-Space", "repo": repo})[0] == "blocked" for t in writes), repo
    for name, args in (("push_files", {"branch": "b", "message": "m", "files": [{"path": "a.md", "content": "x"}]}),
                       ("merge_pull_request", {"pullNumber": 1})):
        assert classify(tools[name], {"owner": "Lab-Work-Space", "repo": "other", **args})[0] == "irreversible"


def test_ci_workflow_is_pinned_and_least_privilege():
    y = (ROOT / ".github/workflows/ci.yml").read_text()
    uses = re.findall(r"uses:\s*(\S+)", y)
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses)
    assert "persist-credentials: false" in y and "contents: read" in y and "secrets." not in y and "ubuntu-24.04" in y


def test_units_keep_spec_directives():
    s = (ROOT / "deploy/employee-autodeploy.service").read_text().splitlines()
    for d in ("Type=oneshot", "ExecStart=/usr/bin/python3.13 -I -S /usr/local/sbin/employee-autodeploy", "ProtectSystem=full",
              "NoNewPrivileges=yes", "StateDirectoryMode=0700", "ConditionPathExists=!/var/lib/employee-deploy/PAUSE"):
        assert d in s
    assert "ProtectSystem=strict" not in s and not any(x.startswith("CapabilityBoundingSet") for x in s)
    t = (ROOT / "deploy/employee-autodeploy.timer").read_text().splitlines()
    assert {"OnBootSec=5min", "OnUnitInactiveSec=5min", "RandomizedDelaySec=30s", "WantedBy=timers.target"} <= set(t)
