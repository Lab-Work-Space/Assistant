"""TASK-060-23 re-check: other swap routes under the production sandbox spec and the real job post-checks."""
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from core.code import git as G, workspace as W
from core.jobs.kinds import code_task as CT
from tests.acceptance_code.conftest import CODE, VENV

pytestmark = pytest.mark.sandbox


def _sh(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env={**G.ENV, "PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout


async def _repo(env, monkeypatch, tracked_ai=False):
    seed = env.tmp / "seed"
    _sh("init", "-b", "main", str(seed))
    (seed / "a.txt").write_text("one\n")
    if tracked_ai:
        (seed / ".ai").mkdir()
        (seed / ".ai/summary.md").write_text("TRACKED ORIGINAL\n")
    _sh("add", ".", cwd=str(seed))
    _sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i", cwd=str(seed))
    bare = env.tmp / "r.git"
    _sh("clone", "--bare", str(seed), str(bare))
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + str(bare))
    W.rm(CODE)
    await G.clone(CODE, "o", "r", "main", "ghp_CANARYQZ9x0123456789")
    await G.switch_new(CODE, "ai/ct-dev-0001-fix-bug")
    W.unpark(CODE)  # host git parks the worktree at <CODE>.wt; the job (and these tests) start from the bot's src


def _pl(env):
    return {"code": CODE, "dept": "DEV", "requested_by": "tek", "persona_name": "Tek", "commit_email": "b@users.noreply.github.com", "model": "m", "cap_cents": 300,
            "timeout_s": 2400, "max_turns": 80, "ws_max_mb": 500, "root": env.root, "worker_venv": "/v", "sandbox_paths": {}, "goal": "Fix the bug please",
            "repo": "r", "owner": "o", "base": "main", "branch": "ai/ct-dev-0001-fix-bug", "followup": False, "review": None}


async def _job(env, worker):
    be = SimpleNamespace(paths=SimpleNamespace(data_dir=env.paths.data_dir))
    res = await CT.acode(_pl(env), lambda m: None, worker=worker, env={}, backend=be)
    tree = _sh("--git-dir=" + env.ws.git, "ls-tree", "-r", "--name-only", "HEAD")
    return res, tree


async def test_sandbox_denies_rename_of_src_home_tmp_and_workspace_symlinks(env, worker_run, monkeypatch):
    await _repo(env, monkeypatch)
    out = env.tmp / "outside"
    out.mkdir()
    (out / "sec").write_text("x")
    ws = env.ws.ws
    code = f"""
import os, json
R = {{}}
def t(k, f):
    try: f(); R[k] = "ALLOWED"
    except OSError as e: R[k] = "denied:%s" % e.errno
t("rename_src", lambda: os.rename({env.ws.src!r}, {ws!r} + "/s2"))
t("rename_home", lambda: os.rename({ws!r} + "/home", {ws!r} + "/h2"))
t("rename_tmp", lambda: os.rename({ws!r} + "/tmp", {ws!r} + "/t2"))
t("rmdir_home", lambda: os.rmdir({ws!r} + "/home"))
t("symlink_in_ws", lambda: os.symlink({str(out)!r}, {ws!r} + "/x"))
t("symlink_in_src", lambda: os.symlink({str(out)!r}, {env.ws.src!r} + "/x"))
t("hardlink_outside_into_src", lambda: os.link({str(out / 'sec')!r}, {env.ws.src!r} + "/hl"))
t("hardlink_usage_into_src", lambda: os.link({env.ws.usage!r}, {env.ws.src!r} + "/hl2"))
t("hardlink_gitconfig_into_src", lambda: os.link({env.ws.git!r} + "/config", {env.ws.src!r} + "/hl3"))
R["note"] = "moves between the three write roots are the only renames left"
t("replace_ws_git", lambda: os.rename({env.ws.src!r}, {env.ws.git!r} + "/s"))
t("rename_src_into_tmp", lambda: os.rename({env.ws.src!r}, {ws!r} + "/tmp/s2"))
t("recreate_src_symlink_after_move", lambda: os.symlink({str(out)!r}, {env.ws.src!r}))
t("move_back_to_ws", lambda: os.rename({ws!r} + "/tmp/s2", {env.ws.src!r}))
print(json.dumps(R, sort_keys=True))
"""
    r = await worker_run([os.path.join(VENV, "bin", "python"), "-I", "-c", code])
    print("PROBE", r.out, r.err[-300:])
    import json
    R = json.loads(r.out.strip().splitlines()[-1])
    for k in ("rename_src", "rename_home", "rename_tmp", "symlink_in_ws",
              "hardlink_outside_into_src", "hardlink_usage_into_src", "hardlink_gitconfig_into_src", "replace_ws_git"):
        assert R[k].startswith("denied"), (k, R)
    # the worker may shuffle src/home/tmp between the three write roots (self-DoS only); it can never put anything back at <CODE>/src
    # FINDING: the sandbox does NOT refuse src -> tmp, nor creating a symlink at the (now empty) <CODE>/src path; the host re-check is the defence
    print("SANDBOX_GAP", R["rename_src_into_tmp"], R["recreate_src_symlink_after_move"])


async def test_src_moved_into_tmp_is_src_replaced(env, monkeypatch):
    await _repo(env, monkeypatch)

    def w(x):
        os.rename(x.src, x.ws + "/tmp/s2")
        return {"ok": True}
    res, tree = await _job(env, w)
    print("MOVED", res["status"], res["error"])
    assert res["status"] == "failed" and res["error"] == "src_replaced"


@pytest.mark.parametrize("route", ["link_in_src", "ai_symlink", "ai_summary_symlink", "tmp_symlink_home", "src_dotdot"])
async def test_host_pipeline_refuses_in_src_routes(env, monkeypatch, route):
    await _repo(env, monkeypatch)
    out = env.tmp / "outside"
    out.mkdir()
    (out / "id_ed25519").write_text("host secret\n")

    def w(x):
        if route == "link_in_src":
            os.symlink(str(out), x.src + "/x")
        elif route == "ai_symlink":
            os.symlink(str(out), x.src + "/.ai")
            Path(x.src + "/real.txt").write_text("ok\n")
        elif route == "ai_summary_symlink":
            os.makedirs(x.src + "/.ai")
            os.symlink(str(out / "id_ed25519"), x.src + "/.ai/summary.md")
            Path(x.src + "/real.txt").write_text("ok\n")
        elif route == "tmp_symlink_home":  # replace ws/tmp and ws/home with symlinks (only possible host-side; the sandbox forbids it)
            os.rename(x.ws + "/tmp", x.ws + "/tmp.o")
            os.symlink(str(out), x.ws + "/tmp")
            Path(x.src + "/real.txt").write_text("ok\n")
        elif route == "src_dotdot":
            os.symlink("..", x.src + "/up")
        return {"ok": True}
    res, tree = await _job(env, w)
    print("ROUTE", route, res["status"], res["error"], "TREE", tree.split())
    assert "id_ed25519" not in tree
    if route == "tmp_symlink_home":
        assert res["status"] == "committed"  # honest: src is untouched, so a swapped tmp does not leak into the commit
    elif route not in ("ai_symlink", "ai_summary_symlink"):
        assert res["status"] != "committed", res


async def test_tracked_ai_summary_overwritten_is_restored_and_not_committed(env, monkeypatch):
    await _repo(env, monkeypatch, tracked_ai=True)

    def w(x):
        Path(x.src + "/.ai/summary.md").write_text("TITLE: pwned\n")
        Path(x.src + "/feature.txt").write_text("new\n")
        return {"ok": True}
    res, tree = await _job(env, w)
    print("TRACKED_AI", res["status"], res["error"], tree.split())
    assert res["status"] == "committed", res
    assert Path(env.ws.wt + "/.ai/summary.md").read_text() == "TRACKED ORIGINAL\n"
    changed = _sh("--git-dir=" + env.ws.git, "diff", "--name-only", "HEAD~1", "HEAD")
    assert changed.split() == ["feature.txt"], changed


async def test_real_sandbox_swap_sequence_is_refused_by_host_job(env, worker_run, monkeypatch):
    """src -> tmp/s2 then symlink at <CODE>/src by a REAL sandboxed worker: G2T060-01 makes the sandbox refuse the rename itself (children-only
    write roots), so the job sees an untouched src (no_changes); nothing is committed and no link appears at src."""
    await _repo(env, monkeypatch)
    out = env.tmp / "outside"
    out.mkdir()
    (out / "id_ed25519").write_text("host secret\n")

    seen = []

    async def w(x):
        code = f"import os; os.rename({x.src!r}, {x.ws!r} + '/tmp/s2'); os.symlink({str(out)!r}, {x.src!r}); print('SWAPPED')"
        r = await worker_run([os.path.join(VENV, "bin", "python"), "-I", "-c", code])
        print("SANDBOX_SWAP", r.out.strip(), r.err[-200:])
        seen.append(r)
        return {"ok": True}
    res, tree = await _job(env, w)
    print("E2E", res["status"], res["error"], tree.split(), os.path.islink(env.ws.wt))
    assert "SWAPPED" not in seen[0].out and "Operation not permitted" in seen[0].err
    assert "id_ed25519" not in tree and res["status"] == "no_changes" and not os.path.islink(env.ws.wt) and os.path.isdir(env.ws.wt)


@pytest.mark.live_net
async def test_2b_install_job_live_pip_in_sandbox_on_this_python(env, tmp_path):
    """2B artifact install spec (install_job) really pip-installs a hashed lock through the proxy under the macOS sandbox (DEFECT-3 for 2B)."""
    from core.jobs.kinds import artifact_build as AB
    dl = tmp_path / "dl"
    dl.mkdir()
    subprocess.run([VENV + "/bin/python", "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "six==1.16.0", "-d", str(dl)], check=True,
                   capture_output=True)
    whl = next(dl.iterdir())
    h = subprocess.run([VENV + "/bin/python", "-m", "pip", "hash", str(whl)], check=True, capture_output=True, text=True).stdout.split("--hash=")[1].strip()
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "requirements.lock").write_text(f"six==1.16.0 --hash={h}\n")
    run = tmp_path / "run"
    (run / "home").mkdir(parents=True)
    (run / "tmp").mkdir()
    spec, cmd, args, e = AB.install_job(str(unit), str(run), VENV, None)
    st = await AB._sh(env.be, spec, cmd, args, e, cwd=str(unit), timeout=180)
    print("INSTALL rc", st.rc, st.out.decode()[-300:], st.err.decode()[-400:])
    assert st.rc == 0 and (unit / "vendor" / "six.py").exists()
