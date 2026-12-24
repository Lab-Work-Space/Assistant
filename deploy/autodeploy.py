#!/usr/bin/python3.13 -IS
"""Employee auto-deploy (TASK-085; spec docs/specs/2026-12-04-autodeploy-spec.md, Gate 1 G1T085-01..08).

Stdlib only. Source copy: root installs it as /usr/local/sbin/employee-autodeploy and runs ONLY that copy (I1: root never runs
repo code). One tick = one pass of the timer. Reads no secret. Operator flags (root CLI only): --once, --fail-health.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.request

REPO_URL = "https://github.com/Lab-Work-Space/Assistant.git"
API = "https://api.github.com/repos/Lab-Work-Space/Assistant"
APP, VENV = "/opt/employee/app", "/opt/employee/venv"
STATE = "/var/lib/employee-deploy"
GIT = "/usr/local/bin/git"
SERVICE = "employee.service"
INSTALLED = "/usr/local/sbin/employee-autodeploy"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# OQ-1 status file (TASK-088 T88-34; consumed by core/code T88-12, which imports this contract). Fixed tokens only, no free text.
# Root-owned dir 0755 (not /var/lib/employee: that dir is employee-writable and root must not write into it); file 0644, atomic rename.
STATUS_PATH = "/var/lib/employee-deploy-status/deploy-status.json"
STATUS_RE = {"sha": r"^[0-9a-f]{40}$", "outcome": r"^(deployed|rolled_back|paused|failed)$", "reason": r"^[a-z_]{1,40}$",
             "ts": r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"}
STATUS_REASONS = frozenset(  # the only reason values ever written; anything else becomes "unknown"
    "healthy forced inactive no_ready restarted refused recovery checkout stop_window start_failed two_rollbacks rollback_failed "
    "manual_required not_descendant git_failed lock_read lock_bad mkdir venv perms pip rmpip import unknown".split())
# event -> (outcome, fixed reason or None = take the event's reason/step field)
STATUS_EVENTS = {"succeeded": ("deployed", "healthy"), "rolled_back": ("rolled_back", None), "paused": ("paused", None),
                 "rollback_failed": ("paused", "rollback_failed"), "venv_failed": ("failed", None),
                 "manual_required": ("failed", "manual_required"), "not_descendant": ("failed", "not_descendant"),
                 "git_failed": ("failed", "git_failed")}
CODE_RE = re.compile(r"^[a-z0-9_.]{1,64}$")
HASH_RE = re.compile(r"^--hash=sha256:[0-9a-f]{64}$")
# event -> (level, exit code). Extras beyond the spec table: tree_owner (G1T085-06), git_failed, bad_sha, busy_unknown.
EVENTS = {
    "ci_pending": "INFO", "ci_failed": "WARNING", "ci_unknown": "WARNING", "remote_failed": "WARNING", "sha_moved": "INFO",
    "head_ahead": "INFO", "deferred": "INFO", "busy_long": "WARNING", "not_descendant": "ERROR", "manual_required": "WARNING",
    "tree_dirty": "ERROR", "tree_owner": "ERROR", "git_failed": "ERROR", "venv_failed": "ERROR", "started": "INFO",
    "succeeded": "INFO", "rolled_back": "ERROR", "paused": "ERROR", "rollback_failed": "CRITICAL", "recovered": "WARNING",
    "deployer_stale": "WARNING", "bad_sha": "INFO",
}
GIT_FLAGS = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
             "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]  # G1T085-06 (no safe.directory)
HELD = (re.compile(r"^(deploy|\.github|core/migration/versions)/"), re.compile(r"^scripts/[^/]*install[^/]*\.sh$"),
        re.compile(r"^constraints/(tools|artifact-worker)\."))
MCP_ALLOWED = re.compile(r"^mcp/([^/]+/policy\.toml|access\.toml)$")
SQLITE_CHECK = ("import sys; sys.path.insert(0, '/opt/employee/app'); import sqlite3; from core.db.sqlite import MIN_SQLITE; "
                "assert sys.version_info[:2] == (3, 13) and sqlite3.sqlite_version_info >= MIN_SQLITE, (sys.version, sqlite3.sqlite_version)")
DISCORD_CHECK = "import discord, discord.player, discord.voice, nacl.secret, davey; assert hasattr(discord.voice.VoiceClient, 'is_dave_connection')"
OPUS_CHECK = "import discord.opus as o; o.load_opus('libopus.so.0'); assert o.is_loaded()"


def held(path: str) -> bool:
    if any(p.match(path) for p in HELD):
        return True
    return path.startswith("mcp/") and not MCP_ALLOWED.match(path)


REQ_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.!+_*-]+$")
MARKER_RE = re.compile(r"^[\w\s.<>=!~\"'()-]*\\?$")


def lock_ok(text: str) -> bool:
    """G1T085-01 secondary check (not the control): only `name==ver` plus --hash= tokens, an env marker and `\\` continuations;
    no option line, path, URL or `@`."""
    cont = False  # previous line ended with a backslash, so this one may be a bare --hash line
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        head, _, marker = ln.partition(";")
        toks = head.split()
        if not (cont and toks and toks[0].startswith("--hash=")):
            if not toks or not REQ_RE.match(toks[0]):
                return False
            toks = toks[1:]
        if not all(t == "\\" or HASH_RE.match(t) for t in toks) or (marker and (not MARKER_RE.match(marker) or re.search(r"(^|\s)-", marker))):
            return False
        cont = ln.endswith("\\")
    return True


def ci_verdict(body: bytes, sha: str) -> str:
    """ok | pending | failed | unknown, from the workflow-runs body (strict filter, spec 3.3 step 3)."""
    try:
        runs = json.loads(body)["workflow_runs"]
        if not isinstance(runs, list):
            return "unknown"
    except (ValueError, KeyError, TypeError):
        return "unknown"
    mine = []
    for r in runs:
        if not isinstance(r, dict):
            continue
        repo = r.get("repository")
        if (r.get("head_sha") == sha and r.get("path") == ".github/workflows/ci.yml" and r.get("event") == "push"
                and r.get("head_branch") == "master" and isinstance(repo, dict)
                and repo.get("full_name") == "Lab-Work-Space/Assistant"):
            mine.append(r)
    if any(r.get("status") == "completed" and r.get("conclusion") == "success" for r in mine):
        return "ok"
    if any(r.get("status") != "completed" for r in mine) or not mine:
        return "pending"
    return "failed"


def _real_run(argv, timeout=300, err=False):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if err else subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=timeout, env=env)
    except (subprocess.TimeoutExpired, OSError):
        return 124, b""
    return p.returncode, p.stdout


def _real_http(url, timeout=15, cap=1 << 20):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                               "User-Agent": "employee-autodeploy"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # TLS with the system CA store; HTTPError carries .code
        body = r.read(cap + 1)
    if len(body) > cap:
        raise OverflowError("oversize")
    return body


class Deployer:
    def __init__(self, **over):
        self.app, self.venv, self.state_dir, self.git = APP, VENV, STATE, GIT
        self.logdir, self.applog = "/var/log/employee-deploy", "/var/log/employee/app.jsonl"
        self.db, self.installed = "/var/lib/employee/employee.db", INSTALLED
        self.status_dir = os.path.dirname(STATUS_PATH)
        self.emp_uid = self.root_uid = None
        self.run, self.http, self.sleep = _real_run, _real_http, time.sleep
        self.now = lambda: dt.datetime.now(dt.timezone.utc)
        self.fail_health = False
        self.__dict__.update(over)
        if self.emp_uid is None:
            self.emp_uid = pwd.getpwnam("employee").pw_uid
        if self.root_uid is None:
            self.root_uid = 0
        self.st = {}

    # ---- plumbing -------------------------------------------------------------------------------------------------
    def p(self, name):
        return os.path.join(self.state_dir, name)

    def g(self, *args, **kw):
        return self.run([self.git, *GIT_FLAGS, "-C", self.app, *args], **kw)

    def txt(self, args, **kw):
        rc, out = self.g(*args, **kw)
        return rc, out.decode("ascii", "replace").strip()

    def emp(self, argv, **kw):
        # G2T085-05: a transient unit, so --wait/--collect kill every stray process of the step when it ends.
        # shortcut: a subprocess timeout kills only the systemd-run client; the unit keeps running until the step ends.
        return self.run(["systemd-run", "--uid=employee", "--gid=employee", "--pipe", "--wait", "--collect", "--quiet", "--", *argv], **kw)

    def load(self):
        try:
            with open(self.p("state.json")) as f:
                s = json.load(f)
        except (OSError, ValueError):
            s = {}
        self.st = s if isinstance(s, dict) else {}
        self.st.setdefault("bad_shas", [])
        self.st.setdefault("consecutive_rollbacks", 0)

    def save(self):
        tmp = self.p("state.json.tmp")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as f:
            json.dump(self.st, f)
        os.replace(tmp, self.p("state.json"))

    def emit(self, event, sha="", track=True, **fields):
        key = [event, sha]
        if track and self.st.get("last_event") == key:
            return
        if track:
            self.st["last_event"] = key
        line = json.dumps({"ts": self.now().isoformat(), "level": EVENTS[event], "system": "deploy", "event": event,
                           "fields": {"sha": sha, **fields}}, ensure_ascii=True)
        print(line, flush=True)  # journald
        if event in STATUS_EVENTS:
            outcome, reason = STATUS_EVENTS[event]
            self.write_status(outcome, sha, reason or fields.get("reason") or fields.get("step"))
        try:
            os.makedirs(self.logdir, mode=0o750, exist_ok=True)
            with open(os.path.join(self.logdir, "deploy.jsonl"), "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def write_status(self, outcome, sha, reason):
        """OQ-1: best effort, never changes deploy behaviour. Only whitelisted tokens reach the file."""
        reason = re.sub(r"\d+$", "", str(reason or "").split(":")[0])
        reason = reason if reason in STATUS_REASONS else "unknown"
        if not SHA_RE.match(sha or ""):
            return
        tmp = os.path.join(self.status_dir, os.path.basename(STATUS_PATH) + ".tmp")
        try:
            os.makedirs(self.status_dir, mode=0o755, exist_ok=True)
            os.chmod(self.status_dir, 0o755)
            if os.path.lexists(tmp):
                os.unlink(tmp)  # root-owned dir, so only root plants entries; this also drops a stale temp
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with open(fd, "w") as f:
                json.dump({"sha": sha, "outcome": outcome, "reason": reason, "ts": self.now().strftime("%Y-%m-%dT%H:%M:%SZ")}, f)
                os.fchmod(f.fileno(), 0o644)
            os.replace(tmp, os.path.join(self.status_dir, os.path.basename(STATUS_PATH)))
        except OSError:
            pass

    def history(self, event, **kw):
        with open(self.p("history.jsonl"), "a") as f:
            f.write(json.dumps({"ts": self.now().isoformat(), "event": event, **kw}, ensure_ascii=True) + "\n")

    def pause(self, reason):
        with open(self.p("PAUSE"), "w") as f:
            f.write(reason + "\n")

    def rmtree(self, path):
        assert path in (self.venv + ".new", self.venv + ".prev", self.venv), path  # global rule 20: constants only
        shutil.rmtree(path, ignore_errors=True)

    # ---- tick -------------------------------------------------------------------------------------------------------
    def tick(self) -> int:
        if os.path.exists(self.p("PAUSE")):
            return 0
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        lk = open(self.p("deploy.lock"), "a")  # G1T085-07: root-only dir, not /run/lock
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lk.close()
            return 0
        self.load()
        try:
            return self._tick()
        finally:
            self.save()
            lk.close()

    def head(self):
        rc, h = self.txt(["rev-parse", "HEAD"])
        return h if rc == 0 and SHA_RE.match(h) else None

    def tree_ok(self):
        return all(os.path.exists(x) and (s := os.lstat(x)).st_uid == self.root_uid and not s.st_mode & 0o022
                   for x in (self.app, self.app + "/.git", self.app + "/.git/config"))

    def clean(self):
        rc, out = self.txt(["status", "--porcelain", "--untracked-files=all"])
        return rc == 0 and out == ""

    def _tick(self) -> int:
        head = self.head()
        if head is None:
            self.emit("git_failed", "")
            return 1
        if not self.tree_ok():  # before recovery too: recovery runs git checkout as root (G1T085-06)
            self.emit("tree_owner", head)
            return 1
        if os.path.exists(self.p("inflight.json")):
            return self.recover(head)
        if not self.clean():
            self.emit("tree_dirty", head)
            return 1
        try:
            mine, inst = (hashlib.sha256(open(x, "rb").read()).hexdigest() for x in (self.app + "/deploy/autodeploy.py", self.installed))
            if mine != inst and self.st.get("stale_for") != head:
                self.st["stale_for"] = head
                self.emit("deployer_stale", head, track=False)
        except OSError:
            pass
        rc, out = self.txt(["ls-remote", REPO_URL, "refs/heads/master"])
        # exact ref on any line: ls-remote also lists refs/heads/<x>/refs/heads/master, which can sort first
        m = next((x for x in map(re.compile(r"^([0-9a-f]{40})\trefs/heads/master$").match, out.split("\n")) if x), None) if rc == 0 else None
        if not m:
            self.emit("remote_failed", head)
            return 0
        t = m.group(1)
        if t == head:
            self.st["busy_since"] = self.st["busy_long_logged"] = None  # also after a manual deploy (G2T093-08)
            return 0
        if t in self.st["bad_shas"]:
            self.emit("bad_sha", t)
            return 0
        verdict = self.ci(t)
        if verdict != "ok":
            return 0
        rc, _ = self.g("fetch", "--no-tags", REPO_URL, "+refs/heads/master:refs/remotes/autodeploy/master", timeout=600)
        _, got = self.txt(["rev-parse", "refs/remotes/autodeploy/master"])
        if rc != 0:
            self.emit("remote_failed", t)
            return 0
        if got != t:
            self.emit("sha_moved", t)
            return 0
        if self.g("merge-base", "--is-ancestor", t, head)[0] == 0:
            self.emit("head_ahead", t)
            return 0
        if self.g("merge-base", "--is-ancestor", head, t)[0] != 0:
            self.emit("not_descendant", t, head=head)
            return 1
        rc, out = self.txt(["-c", "core.quotePath=false", "diff", "--no-renames", "-z", "--name-only", head, t])
        if rc != 0:
            self.emit("git_failed", t)
            return 1
        hits = [x for x in out.split("\0") if x and held(x)]
        if hits:
            self.emit("manual_required", t, paths=[x[:200] for x in hits[:20]])
            return 1
        busy = self.busy(t)
        if busy:
            return 0
        return self.deploy(head, t)

    def ci(self, t):
        url = f"{API}/actions/workflows/ci.yml/runs?head_sha={t}&event=push&branch=master&per_page=20"
        why = "schema"
        try:
            v = ci_verdict(self.http(url), t)
        except OverflowError:
            v, why = "unknown", "oversize"
        except TimeoutError:
            v, why = "unknown", "timeout"
        except Exception as e:  # HTTPError (403, 5xx), URLError, socket errors: fail closed
            v, why = "unknown", str(getattr(e, "code", type(e).__name__))[:20]
        if v == "unknown":
            self.emit("ci_unknown", t, status=why)
        elif v == "pending":
            self.emit("ci_pending", t)
        elif v == "failed":
            self.emit("ci_failed", t)  # not marked bad: a re-run may pass
        return v

    # ---- busy check (G1T085-04: the DB is employee-writable, so employee opens it) --------------------------------------
    def counts(self):
        q = ("SELECT (SELECT count(*) FROM jobs WHERE status IN ('running','queued')) || ' ' || "
             "(SELECT count(*) FROM code_tasks WHERE status IN ('cloning','running','shipping')) || ' ' || "
             # a live meeting spends tokens every turn (180 s run cap); an open row with no spend is stuck or paused: not busy
             "(SELECT count(*) FROM brainstorm_threads WHERE kind='brainstorm' AND status IN ('open','summarising') AND EXISTS "
             "(SELECT 1 FROM usage_events WHERE created_at > strftime('%Y-%m-%dT%H:%M:%fZ','now','-10 minutes')))")
        rc, out = self.emp(["sqlite3", "-init", "/dev/null", "-readonly", self.db, q], timeout=30)
        m = re.fullmatch(r"(\d+) (\d+) (\d+)", out.decode("ascii", "replace").strip()) if rc == 0 else None
        return tuple(int(x) for x in m.groups()) if m else None

    def busy(self, t) -> bool:
        c = self.counts()
        if c is not None and c == (0, 0, 0):
            self.st["busy_since"] = self.st["busy_long_logged"] = None
            return False
        jobs, code, meetings = ("unknown",) * 3 if c is None else c  # fail closed
        self.emit("deferred", t, jobs=jobs, code=code, meetings=meetings)
        now = self.now()
        if c is not None and c[:2] == (0, 0) and self.st.get("busy_since") \
                and now - dt.datetime.fromisoformat(self.st["busy_since"]) >= dt.timedelta(hours=2):
            return False  # only a meeting is left: any chat spend keeps a stuck one "active", so it blocks for 2 h at most (G2T093-02)
        if not self.st.get("busy_since"):
            self.st["busy_since"], self.st["busy_long_logged"] = now.isoformat(), False
        elif not self.st.get("busy_long_logged") and now - dt.datetime.fromisoformat(self.st["busy_since"]) >= dt.timedelta(minutes=60):
            self.st["busy_long_logged"] = True
            self.emit("busy_long", t, track=False, jobs=jobs, code=code, meetings=meetings)
        return True

    # ---- venv (G1T085-01: pip and venv build as employee; root verifies, chowns, then swaps) ----------------------------
    def build_venv(self, t) -> bool:
        new, py = self.venv + ".new", self.venv + ".new/bin/python"
        if not self.lock_small(t):
            return self.venv_fail(t, "lock_read")
        rc, out = self.g("show", f"{t}:constraints/requirements.lock", timeout=60)
        if rc != 0 or len(out) > 256 * 1024:
            return self.venv_fail(t, "lock_read")
        try:
            lock = out.decode("ascii")
        except UnicodeDecodeError:
            return self.venv_fail(t, "lock_bad")
        if not lock_ok(lock):
            return self.venv_fail(t, "lock_bad")
        self.rmtree(new)
        env = ["env", "PYTHONDONTWRITEBYTECODE=1"]
        steps = [("mkdir", lambda: self.run(["install", "-d", "-o", "employee", "-g", "employee", "-m", "0755", new])),
                 ("venv", lambda: self.emp(["python3.13", "-I", "-m", "venv", new], err=True))]
        for name, fn in steps:
            if fn()[0] != 0:
                return self.venv_fail(t, name)
        if not self.put(new + "/requirements.lock", lock):  # root-owned copy inside VENV.new; employee cannot read STATE (0700)
            return self.venv_fail(t, "perms")
        pip = [new + "/bin/pip", "install", "--no-cache-dir", "--only-binary=:all:", "--require-hashes", "-r", new + "/requirements.lock"]
        rc, out = self.emp(pip, timeout=1500, err=True)
        if rc != 0:
            return self.venv_fail(t, "pip", tail=out.decode("ascii", "replace")[-200:])
        for name, argv in (("rmpip", ["sh", "-c", f"rm -rf '{new}'/bin/pip* '{new}'/lib/python3.13/site-packages/pip*"]),
                           ("import1", [*env, py, "-I", "-c", DISCORD_CHECK]), ("import2", [*env, py, "-I", "-c", OPUS_CHECK])):
            if self.emp(argv, err=True)[0] != 0:
                return self.venv_fail(t, name)
        rc, out = self.run(["find", new, "!", "-type", "d", "-links", "+1"])  # G2T085-05: no hard link planted by wheel code
        if rc != 0 or out.strip():
            return self.venv_fail(t, "perms")
        if self.run(["chown", "-R", "-h", "root:root", new])[0] or self.run(["chmod", "-R", "go-w", new])[0]:
            return self.venv_fail(t, "perms")
        rc, out = self.run(["find", new, "-perm", "/6000"])
        if rc != 0 or out.strip():
            return self.venv_fail(t, "perms")
        if not self.put(new + "/.lock-sha256", hashlib.sha256(lock.encode()).hexdigest() + "\n"):
            return self.venv_fail(t, "perms")
        return True

    @staticmethod
    def put(path, text) -> bool:
        """G2T085-01: VENV.new was employee-owned while wheel code ran in it; never follow or reuse an entry planted there."""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except OSError:
            return False
        with open(fd, "w") as f:
            f.write(text)
        return True

    def venv_fail(self, t, step, **kw):
        self.emit("venv_failed", t, step=step, **kw)
        self.st["bad_shas"] = [*self.st["bad_shas"], t][-50:]
        return False

    def lock_small(self, t) -> bool:
        rc, size = self.txt(["cat-file", "-s", f"{t}:constraints/requirements.lock"], timeout=60)  # G2T085-12: cap before reading
        return rc == 0 and size.isdigit() and int(size) <= 256 * 1024

    def lock_changed(self, t) -> bool:
        if not self.lock_small(t):
            return True  # build_venv refuses it as lock_read
        rc, out = self.g("show", f"{t}:constraints/requirements.lock", timeout=60)
        try:
            with open(self.venv + "/.lock-sha256") as f:
                have = f.read().strip()
        except OSError:
            have = ""
        return rc != 0 or hashlib.sha256(out).hexdigest() != have

    # ---- deploy ---------------------------------------------------------------------------------------------------------
    def deploy(self, prev, t) -> int:
        built = False
        if self.lock_changed(t):
            if not self.build_venv(t):
                return 1
            built = True
        if self.busy(t):  # re-check right before the stop window
            return 0
        self.st["busy_since"] = self.st["busy_long_logged"] = None  # the wait is over, whatever the outcome
        t0 = self.now()
        inflight = {"prev_sha": prev, "target": t, "venv_swapped": False, "t0": t0.isoformat()}
        self.write_inflight(inflight)
        self.run(["systemctl", "stop", SERVICE])
        ok = self.g("checkout", "--detach", t)[0] == 0 and self.head() == t and self.clean()
        if ok and built:
            self.rmtree(self.venv + ".prev")
            inflight["venv_swapped"] = True
            self.write_inflight(inflight)
            os.rename(self.venv, self.venv + ".prev")
            os.rename(self.venv + ".new", self.venv)
        if ok:
            ok = self.emp(["env", "PYTHONDONTWRITEBYTECODE=1", self.venv + "/bin/python", "-I", "-c", SQLITE_CHECK], err=True)[0] == 0 and self.seed()
        reason = "stop_window"
        if ok:
            base = self.show().get("NRestarts")
            t_start = self.now()
            ok = self.start()
            reason = "start_failed"
        if ok:
            self.emit("started", t, prev=prev, venv_rebuilt=built)
            self.history("started", sha=t, prev=prev)
            reason = self.health(t_start, base, forced=self.fail_health)
            ok = reason == "healthy"
        if not ok:
            return self.rollback(inflight, reason)
        self.emit("succeeded", t, prev=prev, duration_s=int((self.now() - t0).total_seconds()))
        self.history("succeeded", sha=t, prev=prev, duration_s=int((self.now() - t0).total_seconds()))
        self.st.update(last_ok=t, consecutive_rollbacks=0)
        os.unlink(self.p("inflight.json"))
        return 0

    def start(self):
        self.run(["systemctl", "reset-failed", SERVICE])  # G2T085-03: a crash-loop leaves start-limit-hit, which refuses the start
        return self.run(["systemctl", "start", SERVICE])[0] == 0

    def seed(self):
        return self.emp(["sh", "-c", "umask 077; mkdir -p /var/lib/employee/knowledge && "
                         "cp -r --update=none /opt/employee/app/knowledge/. /var/lib/employee/knowledge/"])[0] == 0

    def write_inflight(self, d):
        tmp = self.p("inflight.json.tmp")
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, self.p("inflight.json"))

    def rollback(self, inflight, reason, recovered=False) -> int:
        t, prev = inflight["target"], inflight["prev_sha"]
        self.run(["systemctl", "stop", SERVICE])
        co_ok = self.g("checkout", "--detach", prev)[0] == 0 and self.head() == prev and self.clean()  # G2T085-04
        if inflight["venv_swapped"] and os.path.isdir(self.venv + ".prev"):
            self.rmtree(self.venv)
            os.rename(self.venv + ".prev", self.venv)
        healthy = False
        if co_ok:
            base = self.show().get("NRestarts")
            t0 = self.now()
            healthy = self.start() and self.health(t0, base) == "healthy"
        else:
            reason = "checkout"
        if os.path.exists(self.p("inflight.json")):
            os.unlink(self.p("inflight.json"))
        if not healthy:
            self.emit("rollback_failed", t, prev=prev, reason=reason)
            self.history("rollback_failed", sha=t, prev=prev, reason=reason)
            self.pause("rollback_failed")
            return 1
        self.st["bad_shas"] = [*self.st["bad_shas"], t][-50:]
        self.st["consecutive_rollbacks"] += 1
        self.emit("rolled_back", t, prev=prev, reason=reason)
        self.history("rolled_back", sha=t, prev=prev, reason=reason)
        if self.st["consecutive_rollbacks"] >= 2:
            self.pause("two_rollbacks")
            self.emit("paused", t, reason="two_rollbacks")
        return 1

    def recover(self, head) -> int:
        try:
            with open(self.p("inflight.json")) as f:
                inf = json.load(f)
            t0 = dt.datetime.fromisoformat(inf["t0"])
            assert SHA_RE.match(inf["target"]) and SHA_RE.match(inf["prev_sha"]) and isinstance(inf["venv_swapped"], bool)
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            self.emit("git_failed", head)
            return 1
        self.emit("recovered", inf["target"], prev=inf["prev_sha"])
        if head == inf["target"] and self.health(t0, self.show().get("NRestarts")) == "healthy":
            self.st.update(last_ok=inf["target"], consecutive_rollbacks=0)
            self.emit("succeeded", inf["target"], prev=inf["prev_sha"], duration_s=-1)
            os.unlink(self.p("inflight.json"))
            return 0
        return self.rollback(inf, "recovery")

    # ---- health (spec 3.3 step 10; G1T085-04 safe reads of employee-writable files) ----------------------------------
    def show(self):
        rc, out = self.run(["systemctl", "show", SERVICE, "-p", "ActiveState,NRestarts,MainPID"])
        return dict(ln.split("=", 1) for ln in out.decode("ascii", "replace").splitlines() if "=" in ln) if rc == 0 else {}

    def scan(self, t0):
        """(ready, refused_code|None) from the last 4 MiB of app.jsonl. shortcut: reads app.jsonl only; if the inode changed since T0, also read app.jsonl.1."""
        ready, refused = False, None
        try:
            fd = os.open(self.applog, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return ready, refused
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != self.emp_uid or s.st_nlink != 1:
                return ready, refused
            os.lseek(fd, max(0, s.st_size - (4 << 20)), os.SEEK_SET)
            data = os.read(fd, 4 << 20)
        finally:
            os.close(fd)
        for ln in data.decode("utf-8", "replace").splitlines():
            try:
                r = json.loads(ln)
                ts = dt.datetime.fromisoformat(r["ts"])
                ts = ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
                if ts < t0:
                    continue
                if r.get("system") == "discord" and r.get("event") == "gate.allowlist_applied":
                    ready = True
                elif r.get("event") == "startup.refused":
                    c = (r.get("fields") or {}).get("code")
                    refused = c if isinstance(c, str) and CODE_RE.match(c) else "invalid"
            except (ValueError, KeyError, TypeError):
                continue
        return ready, refused

    def health(self, t0, base, forced=False) -> str:
        if forced:
            return "forced"
        end = self.now() + dt.timedelta(seconds=180)
        while True:
            ready, refused = self.scan(t0)
            if refused is not None:
                return f"refused:{refused}"
            if ready:
                break
            if self.show().get("ActiveState") in ("failed", "inactive"):
                return "inactive"
            if self.now() >= end:
                return "no_ready"
            self.sleep(5)
        pid = self.show().get("MainPID")
        self.sleep(60)
        s = self.show()
        if s.get("ActiveState") != "active":
            return "inactive"
        if s.get("NRestarts") != base or s.get("MainPID") != pid:
            return "restarted"
        return "healthy"


def main(argv) -> int:
    if any(a not in ("--once", "--fail-health") for a in argv):
        print("usage: employee-autodeploy [--once] [--fail-health]", file=sys.stderr)
        return 2
    return Deployer(fail_health="--fail-health" in argv).tick()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
