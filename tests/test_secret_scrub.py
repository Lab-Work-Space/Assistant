"""G060-01 secret scrubbing: no secret in any exec-time environment (macOS procargs is readable by same-uid processes)."""
import json
import os
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from core.config import ConfigError, load_env_file
from core.interfaces import JobKind
from core.jobs.runner import PgJobRunner

ROOT = Path(__file__).resolve().parents[1]
CANARY = "CANARY-secret-0123456789abcdef"

# --- (b) every spawn names its env -----------------------------------------------------------------------------
# Gate 2 C-4: also StdioServerParameters, the os.exec*/spawn*/posix_spawn* family, os.system/popen and pty.spawn
_SPAWN = re.compile(r"(subprocess\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)|create_subprocess_exec|create_subprocess_shell"
                    r"|StdioServerParameters|os\.(exec\w*|spawn\w*|posix_spawn\w*|system|popen)|pty\.spawn)\(")
# (exact file, exact call text) -> justification (content anchor, not a line number); keyed by path so a copy elsewhere is not exempt
_ALLOW: dict[tuple[str, str], str] = {
    ("core/sandbox/launch.py", "os.execve(cmd[0], cmd, dict(os.environ))"): "core/sandbox/launch.py re-execs the env its spawner chose (env= is checked at that spawn)",
    ("core/sandbox/fwd.py", "os.execvp(cmd[0], cmd)"): "core/sandbox/fwd.py (TASK-075) execs the env launch.py/bwrap inherited from the spawner (env= is checked at that spawn)",
}


def _calls(src: str):
    """Yield (line, full call text) by paren matching."""
    for m in _SPAWN.finditer(src):
        i, depth = m.end(), 1
        while depth:
            depth += {"(": 1, ")": -1}.get(src[i], 0)
            i += 1
        yield src.count("\n", 0, m.start()) + 1, src[m.start():i]


def test_every_spawn_in_core_passes_env_explicitly():
    bad = []
    # spec 6.10: also the built-in tool folders (tools/smoke and tools/spikes are probes, not shipped tools)
    for p in (*(ROOT / "core").rglob("*.py"), *(ROOT / "tools" / "analysis").rglob("*.py"), *(ROOT / "tools" / "CMD").rglob("*.py")):
        if "tests" in p.parts or "vendor" in p.parts:
            continue
        for line, call in _calls(p.read_text()):
            if not re.search(r"\benv\s*=", call) and (p.relative_to(ROOT).as_posix(), call) not in _ALLOW:
                bad.append(f"{p.relative_to(ROOT)}:{line}")
    assert not bad, bad


def test_scan_catches_a_missing_env():
    assert [c for _, c in _calls("x = subprocess.run(['a'], timeout=1)")] and not re.search(r"\benv\s*=", "subprocess.run(['a'])")
    for s in ("StdioServerParameters(command=c, args=a)", "os.execv(p, a)", "os.execvpe(p, a, e)", "os.posix_spawn(p, a, e)",
              "os.spawnl(os.P_NOWAIT, p)", "os.system('x')", "os.popen('x')", "pty.spawn(a)"):
        assert [c for _, c in _calls(s)] == [s], s


# --- (a) in-process env file ------------------------------------------------------------------------------------
def test_load_env_file_sets_vars_and_never_echoes(tmp_path):
    f = tmp_path / "e"
    f.write_text(f"A_KEY={CANARY}\nEMPTY=\nexport B='x y'\n")
    env: dict = {}
    load_env_file(f, env)
    assert env == {"A_KEY": CANARY, "B": "x y"}
    f.write_text(f"DATABASE_PATH=/x\nA_KEY={CANARY}\n")
    with pytest.raises(ConfigError) as e:
        load_env_file(f, {})
    assert e.value.code == "env_file_sets:DATABASE_PATH" and CANARY not in str(e.value)
    f.write_text("EMP_CLI_DEV=\nLOG_DIR=\n")  # empty template lines are fine
    load_env_file(f, {})
    with pytest.raises(ConfigError, match="env_file_unreadable"):
        load_env_file(tmp_path / "nope", {})


def test_cli_load_drops_discord_and_flags_old_anthropic_name(tmp_path):
    f = tmp_path / "e"
    f.write_text("DISCORD_BOT_TOKEN=t\nDISCORD_BOT_TOKEN_PRAW=t\nDISCORD_APP_ID_PRAW=1\nANTHROPIC_API_KEY=k\n")
    env: dict = {}
    load_env_file(f, env, cli=True)
    assert env == {"ANTHROPIC_API_KEY": "k"}
    f.write_text("ANTHROPIC_API_TOKEN=k\n")
    with pytest.raises(ConfigError, match="rename:ANTHROPIC_API_TOKEN"):
        load_env_file(f, {}, cli=True)


def test_launchers_do_not_source_or_export_the_env_file():
    for s in ("dev-discord.sh", "dev-local.sh"):
        t = (ROOT / "scripts" / s).read_text()
        assert not re.search(r"^\s*(\.|source)\s+\S*(env|ENVF)", t, re.M) and "set -a" not in t, s
    assert "EnvironmentFile" not in (ROOT / "deploy" / "employee.service").read_text().replace("# G060-01", "")


# --- (c) runner: secrets on stdin ------------------------------------------------------------------------------
def _runner():
    return PgJobRunner(None, type("C", (), {"job_memory_limit_mb": 1})())


def test_runner_env_has_no_secret_and_secrets_go_to_stdin(monkeypatch):
    monkeypatch.setenv("ARTIFACT_WORKER_ANTHROPIC_KEY", CANARY)
    monkeypatch.setenv("OTHER_S", CANARY + "2")
    k = JobKind("x", 5, env_secrets=("OTHER_S",), env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"))
    r = _runner()
    assert not any(CANARY in v for v in r._env(k).values())
    assert r._secrets(k) == {"OTHER_S": CANARY + "2", "ARTIFACT_WORKER_ANTHROPIC_KEY": CANARY}


def test_worker_entry_reads_secrets_first_line_into_kinds_not_environ():
    req = json.dumps({"job_id": "j", "kind": "selftest_sleep", "payload": {}, "allowed_kinds": []})
    p = subprocess.run([sys.executable, "-c",
                        "import os,sys;from core.jobs import worker_entry as w, kinds;w.main();"
                        "sys.stderr.write(repr((kinds.SECRETS, any('CANARY' in v for v in os.environ.values()))))"],
                       input=json.dumps({"secrets": {"K": CANARY}}) + "\n" + req + "\n", capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}, cwd=ROOT, timeout=30)
    assert "kind_not_allowed" in p.stdout and f"({{'K': '{CANARY}'}}, False)" in p.stderr


# --- (d) macOS: the real worker profile cannot read a canary from procargs -------------------------------------
PROBE = textwrap.dedent('''
    import ctypes, sys
    libc = ctypes.CDLL(None, use_errno=True)
    for pid in map(int, sys.argv[1:]):
        mib = (ctypes.c_int * 3)(1, 49, pid)
        n = ctypes.c_size_t(0)
        if libc.sysctl(mib, 3, None, ctypes.byref(n), None, 0) != 0:
            print(pid, "denied"); continue
        buf = ctypes.create_string_buffer(n.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(n), None, 0) != 0:
            print(pid, "denied"); continue
        print(pid, "CANARY" if b"CANARY-secret" in buf.raw[:n.value] else "clean")
''')


def _wait_line(proc, want, t=20):
    end = time.time() + t
    while time.time() < end:
        ln = proc.stdout.readline()
        if want in ln:
            return
    raise AssertionError("child did not become ready")


@pytest.mark.skipif(sys.platform != "darwin", reason="KERN_PROCARGS2 / sandbox-exec are macOS only")
def test_procargs_canary_absent_under_worker_profile(tmp_path):
    from core.sandbox.macos import SANDBOX_EXEC, build_profile, runtime_reads
    envf = tmp_path / "env.local"
    envf.write_text(f"ARTIFACT_WORKER_ANTHROPIC_KEY={CANARY}\n")
    envf.chmod(0o600)
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    kids = []

    def spawn(cmd, env, **kw):
        p = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=tmp_path, **kw)
        kids.append(p)
        return p
    try:
        base = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}
        # (ii) the bot as the launcher starts it: file path only; the loaded secret lives in os.environ afterwards
        bot = spawn([sys.executable, "-c", "import os,sys;from core.config import load_env_file as l;l(os.environ['EMP_ENV_FILE']);"
                     "print('ready',bool(os.environ.get('ARTIFACT_WORKER_ANTHROPIC_KEY')),flush=True);sys.stdin.read()"],
                    {**base, "EMP_ENV_FILE": str(envf)})
        assert "ready True" in bot.stdout.readline()
        # (i) a job as the runner starts it: runner env + secrets on stdin
        k = JobKind("x", 5, env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY",))
        os.environ["ARTIFACT_WORKER_ANTHROPIC_KEY"] = CANARY
        try:
            r = _runner()
            jenv, sec = r._env(k), r._secrets(k)
        finally:
            del os.environ["ARTIFACT_WORKER_ANTHROPIC_KEY"]
        job = spawn([sys.executable, "-m", "core.jobs.worker_entry"], jenv)
        job.stdin.write(json.dumps({"secrets": sec}) + "\n")
        job.stdin.flush()
        time.sleep(1)  # blocks on the second stdin line
        # positive control: a victim that has the canary in its exec env must be readable, or the probe proves nothing
        ctl = spawn([sys.executable, "-c", "import sys;sys.stdin.read()"], {**base, "K": CANARY})
        prof = build_profile([("literal", str(probe)), *[("subpath", p) for p in runtime_reads(sys.executable)]], [], [], [])
        run = lambda *pids: subprocess.run([SANDBOX_EXEC, "-p", prof, sys.executable, str(probe), *map(str, pids)],
                                           capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin:/bin"})
        out = run(ctl.pid, bot.pid, job.pid)
        got = dict(ln.split() for ln in out.stdout.splitlines())
        assert got.get(str(ctl.pid)) == "CANARY", (out.stdout, out.stderr[-300:])  # probe works
        assert got.get(str(bot.pid)) == "clean" and got.get(str(job.pid)) == "clean", out.stdout
    finally:
        for p in kids:
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
