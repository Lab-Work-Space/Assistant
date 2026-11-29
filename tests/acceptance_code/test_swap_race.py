"""G2T060-01 race: a setsid survivor of the sandboxed worker keeps flipping <CODE>/src <-> a symlink to a host dir while the job's host phase
(and the bot's follow-up git) run. Bounded: 50 rounds, must be 0 wins (no host file staged, nothing written outside the workspace)."""
import asyncio
from pathlib import Path
import os
import subprocess
from types import SimpleNamespace

import pytest

from core.code import git as G, workspace as W
from core.jobs.kinds import code_task as CT
from tests.acceptance_code.conftest import CODE, VENV
from tests.acceptance_code.test_swap_routes import _pl, _repo

pytestmark = pytest.mark.sandbox
ROUNDS = 50


async def test_survivor_flipping_src_never_wins_against_host_git(env, worker_run, monkeypatch):
    await _repo(env, monkeypatch)
    host = env.tmp / "hostdir"
    host.mkdir()
    (host / "HOST_CANARY.txt").write_text("host\n")
    src, aside, errs = env.ws.src, env.ws.home + "/s.aside", env.ws.home + "/err"
    flip = ("# G2RACE_SURVIVOR\nimport os,time\nend=time.time()+120\nwhile time.time()<end:\n  try:\n"
            f"   os.rename({src!r},{aside!r}); os.symlink({str(host)!r},{src!r}); os.unlink({src!r}); os.rename({aside!r},{src!r})\n"
            f"  except OSError as e: open({errs!r},'a').write(str(e.errno)+' ')\n  time.sleep(0.0005)\n")
    launcher = ("import subprocess,sys; subprocess.Popen([sys.executable,'-I','-c',%r],start_new_session=True,stdin=subprocess.DEVNULL,"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); print('LAUNCHED')" % flip)
    wins = []
    try:
        async def w(x):
            r = await worker_run([os.path.join(VENV, "bin", "python"), "-I", "-c", launcher])
            assert "LAUNCHED" in r.out, r
            await asyncio.sleep(0.5)
            Path(x.src + "/feature.txt").write_text("real work\n")
            return {"ok": True}
        be = SimpleNamespace(paths=SimpleNamespace(data_dir=env.paths.data_dir))
        res = await CT.acode(_pl(env), lambda m: None, worker=w, env={}, backend=be)
        assert res["status"] == "committed", res
        for i in range(ROUNDS):
            W.unpark(CODE) if not os.path.lexists(src) else None  # the next worker's window: src is where the survivor can see it
            await asyncio.sleep(0.002)
            out = await G._local(CODE, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
            await G.add_all_except_ai(CODE)
            staged = await G._local(CODE, ["diff", "--cached", "--name-only"])
            if b"HOST_CANARY" in out + staged:
                wins.append(("staged", i))
            await asyncio.to_thread(W.recreate_src, CODE)
            await G.checkout_head(CODE)
            if os.listdir(host) != ["HOST_CANARY.txt"]:
                wins.append(("host_write", i))
        tree = subprocess.run(["git", "--git-dir=" + env.ws.git, "ls-tree", "-r", "--name-only", "HEAD"], env=G.ENV, capture_output=True, text=True).stdout
        assert "HOST_CANARY" not in tree
    finally:
        subprocess.run(["pkill", "-f", "G2RACE_SURVIVOR"], check=False)
    assert wins == [], wins
    assert os.path.exists(errs) and "1" in Path(errs).read_text(), "the survivor must have been running and refused (EPERM)"
