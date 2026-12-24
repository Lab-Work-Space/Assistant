"""TASK-091: ops watcher (deploy/watch.py) with fake systemctl output, real files and a fake sender."""
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_s = importlib.util.spec_from_file_location("watch", DEPLOY / "watch.py")
W = importlib.util.module_from_spec(_s)
_s.loader.exec_module(W)
NOW, MONO = 1_800_000_000.0, 50_000.0
OK = {"ActiveState": "inactive", "Result": "success", "ExecMainExitTimestamp": "Wed", "NRestarts": "0"}
NEVER = {**OK, "ExecMainExitTimestamp": ""}
FAILED = {**OK, "ActiveState": "failed", "Result": "exit-code"}
UP = {"ActiveState": "active", "Result": "success", "NRestarts": "0", "ActiveEnterTimestampMonotonic": str(int((MONO - 3600) * 1e6))}
GOOD = {"bot": "", "backup": "", "offsite": "", "deploy": ""}


@pytest.fixture
def host(tmp_path):
    (tmp_path / "b").mkdir()
    for f, old in (("b/daily-1.db", 3600), ("heartbeat", 30)):
        (tmp_path / f).touch()
        os.utime(tmp_path / f, (NOW - old, NOW - old))
    units = {"employee": UP, "employee-backup": OK, "employee-backup-offsite": OK, "employee-autodeploy": OK}

    def run(status=None, **over):
        u = {**units, **{k.replace("_", "-"): v for k, v in over.items()}}
        return W.checks(u.get, NOW, MONO, str(tmp_path / "b"), str(tmp_path / "heartbeat"), status or {})[0]
    run.dir = tmp_path
    return run


def test_all_good(host):
    assert host() == GOOD


def test_bot_down_and_unknown(host):
    assert host(employee={**UP, "ActiveState": "failed"})["bot"] == "down"
    assert host(employee={**UP, "ActiveState": "inactive"})["bot"] == "down"
    assert host(employee=None)["bot"] is None


def test_bot_hung_only_after_grace(host):
    os.utime(host.dir / "heartbeat", (NOW - 700, NOW - 700))
    assert host()["bot"] == "hung"
    fresh = {**UP, "ActiveEnterTimestampMonotonic": str(int((MONO - 60) * 1e6))}
    assert host(employee=fresh)["bot"] == ""
    (host.dir / "heartbeat").unlink()
    assert host()["bot"] == "hung"


def test_backup_failed_stale_missing(host):
    assert host(employee_backup=FAILED)["backup"] == "failed"
    assert host(employee_backup=NEVER)["backup"] is None  # G2T091-03: a reboot after a failed run is not a recovery
    os.utime(host.dir / "b/daily-1.db", (NOW - 27 * 3600,) * 2)
    assert host()["backup"] == "stale"
    (host.dir / "b/daily-1.db").unlink()
    assert host()["backup"] == "stale"
    (host.dir / "b/daily-2.db").symlink_to("daily-2.db")  # unreadable entry: an alert, not a crash of every check
    assert host()["backup"] == "stale"


def test_oneshot_failed_never_running(host):
    assert host(employee_backup_offsite=FAILED)["offsite"] == "failed"
    assert host(employee_backup_offsite=NEVER)["offsite"] is None  # a reboot clears "failed": not a recovery
    assert host(employee_autodeploy={**OK, "ActiveState": "activating"})["deploy"] is None
    ts = "2027-01-15T07:55:00Z"  # 5 min before NOW
    assert host({"outcome": "failed", "reason": "manual_required", "ts": ts}, employee_autodeploy=FAILED)["deploy"] == "manual_required"
    assert host({"outcome": "failed", "reason": "@everyone x", "ts": ts}, employee_autodeploy=FAILED)["deploy"] == "failed"
    for old in ("2027-01-14T07:55:00Z", "bad"):  # G2T091-04: tree_owner/tree_dirty write no status; never show the previous reason
        assert host({"outcome": "failed", "reason": "manual_required", "ts": old}, employee_autodeploy=FAILED)["deploy"] == "failed"


def test_step_debounce_once_and_recovery():
    bad = {**GOOD, "bot": "down"}
    s, out = W.step({}, bad, 0, {})
    assert out == []
    s, out = W.step(s, bad, 0, {})
    assert len(out) == 1 and "🔴" in out[0] and "not running" in out[0]
    s, out = W.step(s, bad, 0, {})
    assert out == []
    s, out = W.step(s, {**GOOD, "bot": None}, 0, {})
    assert out == []
    s, out = W.step(s, GOOD, 0, {})
    assert len(out) == 1 and "🟢" in out[0]
    assert W.step(s, GOOD, 0, {})[1] == []


def test_step_short_deploy_stop_is_silent():
    s, a = W.step({}, {**GOOD, "bot": "down"}, 0, {})
    assert a == [] and W.step(s, GOOD, 0, {})[1] == []


def test_step_restart_loop_not_one_restart():
    s, _ = W.step({}, GOOD, 5, {})  # first run: no baseline
    assert W.step(s, GOOD, 6, {})[1] == []  # /restart
    out = []
    for n in (6, 7, 8, 9, 12, 20):  # G2T091-01: one crash per tick is a loop too; one post, not one per tick
        s, o = W.step(s, GOOD, n, {})
        out += o
    assert len(out) == 1 and "3 or more restarts" in out[0]
    s2, o = W.step(s, {**GOOD, "bot": None}, None, {})  # systemctl gave nothing: keep the counts
    assert o == [] and s2["hist"] == s["hist"] and s2["units"]["restarts"]["bad"]
    for _ in range(W.HIST + 1):  # an hour without a restart
        s, o = W.step(s, GOOD, 20, {})
        out += o
    assert len(out) == 2 and "🟢" in out[1]
    s, o = W.step(s, GOOD, 0, {})  # counter reset by a manual start
    assert o == [] and s["hist"] == [0]


def test_step_one_shot_build_failure_is_posted():
    """G2T091-02: the next deploy tick skips the bad commit and exits 0, so the unit is "failed" for one check only."""
    s, _ = W.step({}, GOOD, 0, {"outcome": "deployed", "reason": "healthy", "ts": "1"})
    st = {"outcome": "failed", "reason": "pip", "ts": "2"}
    s, out = W.step(s, {**GOOD, "deploy": "pip"}, 0, st)
    assert len(out) == 1 and "skipped" in out[0] and "(pip)" in out[0]
    assert W.step(s, GOOD, 0, st)[1] == []
    s, _ = W.step({}, GOOD, 0, {"outcome": "deployed", "reason": "healthy", "ts": "1"})
    st = {"outcome": "failed", "reason": "manual_required", "ts": "2"}  # keeps failing: the unit check posts it, once
    s, a = W.step(s, {**GOOD, "deploy": "manual_required"}, 0, st)
    s, b = W.step(s, {**GOOD, "deploy": "manual_required"}, 0, st)
    assert a == [] and len(b) == 1 and "manual deploy" in b[0]


def test_step_rollback_event_once_and_not_on_first_run():
    st = {"outcome": "rolled_back", "reason": "inactive", "ts": "2"}
    s, out = W.step({}, GOOD, 0, st)
    assert out == []
    s, out = W.step({**s, "status_ts": "1"}, GOOD, 0, st)
    assert len(out) == 1 and "(inactive)" in out[0]
    assert W.step(s, GOOD, 0, st)[1] == []
    assert W.step({"status_ts": "1"}, GOOD, 0, {**st, "outcome": "deployed"})[1] == []


def test_main_retries_when_send_fails(tmp_path, capsys):
    chk = lambda: ({**GOOD, "backup": "stale"}, 0, {})
    sent = []

    def boom(t):
        raise OSError("secret detail")
    assert W.main(str(tmp_path), chk, sent.append) == 0 and sent == []
    assert W.main(str(tmp_path), chk, boom) == 1
    assert "secret detail" not in capsys.readouterr().err
    assert W.main(str(tmp_path), chk, sent.append) == 0 and len(sent) == 1 and "26 h" in sent[0]
    assert W.main(str(tmp_path), chk, sent.append) == 0 and len(sent) == 1
    (tmp_path / "state.json").write_text("[broken")
    assert W.main(str(tmp_path), chk, sent.append) == 0


def test_post_request_shape_and_refusals(monkeypatch):
    seen = []

    class Op:
        def open(self, req, timeout):
            seen.append(req)
            import io
            return io.BytesIO()
    monkeypatch.setattr(W.urllib.request, "build_opener", lambda *h: Op() if h == (W._NoRedirect,) else None)
    W.post({"DISCORD_BOT_TOKEN_SYSTEM": "tok", "ADMIN_NOTIFY_CHANNEL_ID": "1" * 18}, "hi")
    assert seen[0].full_url == W.API.format("1" * 18) and seen[0].headers["Authorization"] == "Bot tok"
    assert json.loads(seen[0].data) == {"content": "hi", "allowed_mentions": {"parse": []}}
    for env in ({}, {"DISCORD_BOT_TOKEN_SYSTEM": "t", "ADMIN_NOTIFY_CHANNEL_ID": "1/../2"}):
        with pytest.raises(ValueError):
            W.post(env, "x")
    assert W._NoRedirect().redirect_request() is None


def test_ping_is_https_only_quiet_and_never_raises(monkeypatch, capsys):
    seen = []

    class Op:
        def open(self, req, timeout):
            seen.append(req.full_url)
            raise OSError("https://mon.example/SECRET")
    monkeypatch.setattr(W.urllib.request, "build_opener", lambda *h: Op() if h == (W._NoRedirect,) else None)
    for u in (None, "", "http://mon.example/SECRET", "file:///etc/passwd", "https://mon.example/SECRET"):
        W.ping(u)
    assert seen == ["https://mon.example/SECRET"]
    err = capsys.readouterr().err
    assert err.count("watch_ping_failed") == 3 and "SECRET" not in err and "passwd" not in err


def test_read_env_takes_only_the_listed_keys(tmp_path):
    (tmp_path / "e").write_text('# c\nANTHROPIC_API_KEY=zzz\nexport DISCORD_BOT_TOKEN_SYSTEM="a=b"\nADMIN_NOTIFY_CHANNEL_ID=123\nWATCH_PING_URL=https://m/x\n')
    assert W.read_env(tmp_path / "e") == {"DISCORD_BOT_TOKEN_SYSTEM": "a=b", "ADMIN_NOTIFY_CHANNEL_ID": "123", "WATCH_PING_URL": "https://m/x"}


def test_units_and_installer():
    svc, off = ((DEPLOY / f"employee-{n}.service").read_text() for n in ("watch", "backup-offsite"))
    assert "-I -S /opt/employee/app/deploy/watch.py" in svc and "User=employee" in svc and "/opt/employee/venv" not in svc
    assert re.findall(r"^BindReadOnlyPaths=(.*)$", svc, re.M) == ["-/var/lib/employee/backups"]
    assert re.findall(r"^BindReadOnlyPaths=(.*)$", off, re.M) == ["-/var/lib/employee/backups -/var/lib/employee/mcp/google/credentials"]
    assert all("TemporaryFileSystem=/var/lib/employee:ro" in u for u in (svc, off))
    sh = (DEPLOY / "install.sh").read_text()
    assert sh.count("employee-watch.service") == 2 and "employee-backup-offsite.timer employee-watch.timer; fi" in sh
    src = (DEPLOY / "watch.py").read_text()
    assert not re.search(r"^(from|import) core", src, re.M)
