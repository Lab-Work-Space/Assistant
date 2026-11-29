import asyncio
from pathlib import Path
import os
import stat
import subprocess

import pytest

from core.code import git as G, workspace as W

TOKEN = "ghp_CANARYtoken0123456789abcdefABCDEF"
ROW = dict(code="CT-DEV-0001", owner="o", repo="r", branch="ai/ct-dev-0001-fix-bug", head_sha="a" * 40, default_branch="main")


def run(c):
    return asyncio.run(c)


@pytest.mark.parametrize("s,ok", [
    ("git version 2.54.0", False), ("git version 2.54.1", True), ("git version 2.49.9", False), ("git version 2.39.5 (Apple Git-154)", False),
    ("git version 2.50.1", False), ("git version 2.50.2", True), ("git version 2.51.2", False), ("git version 2.51.3", True),
    ("git version 2.57.0", True), ("git version 3.0.0", True), ("garbage", False), ("", False)])
def test_version_floor(s, ok):
    assert G.version_accepted(s) is ok


def test_env_is_exact_and_has_no_token():
    assert G.ENV["PATH"] == "/usr/bin:/bin" and G.ENV["HOME"] == "/var/empty" and G.ENV["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert len(G.ENV) == 11


@pytest.fixture
def ws(tmp_path):
    W.root(tmp_path / "data")
    return W.make("CT-DEV-0001")


def test_argv_flags_and_cred_order(ws):
    with G._cred(TOKEN) as c:
        a = G._argv("CT-DEV-0001", ["fetch", "x"], c)
        assert TOKEN not in " ".join(a)
    s = " ".join(a)
    assert a[1:3] == [f"--git-dir={ws.git}", f"--work-tree={ws.wt}"] and a[-2:] == ["fetch", "x"]
    for f in ("core.hooksPath=/dev/null", "core.fsmonitor=false", "core.untrackedCache=false", "protocol.allow=never", "protocol.https.allow=always",
              "http.followRedirects=false", "commit.gpgsign=false", "diff.external=", "core.protectHFS=true", "core.protectNTFS=true"):
        assert f in a
    reset, store = a.index("credential.helper="), [x for x in a if x.startswith("credential.helper=store")][0]
    assert reset < a.index(store)
    # ls-remote / clone: no git-dir
    assert not any(x.startswith("--git-dir") for x in G._argv(None, ["ls-remote"], tree=False))


def test_cred_file_perms_content_and_cleanup(tmp_path):
    seen = {}
    with G._cred(TOKEN) as c:
        path = c[-1].split("--file=")[1]
        seen["file"] = path
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
        assert os.path.basename(os.path.dirname(path)).startswith("emp-cred-")
        assert Path(path).read_text() == f"https://x-access-token:{TOKEN}@github.com\n"
    assert not os.path.exists(os.path.dirname(seen["file"]))


def test_cred_quotes_token_and_cleans_on_error():
    with pytest.raises(RuntimeError):
        with G._cred("a/b@c") as c:
            assert "a%2Fb%40c@github.com" in Path(c[-1].split("--file=")[1]).read_text()
            d = os.path.dirname(c[-1].split("--file=")[1])
            raise RuntimeError
    assert not os.path.exists(d)


def test_cred_path_regex_refuses_odd_tmpdir(tmp_path, monkeypatch):
    odd = tmp_path / "a b"
    odd.mkdir()
    monkeypatch.setattr(G.tempfile, "tempdir", str(odd))
    with pytest.raises(G.GitError) as e:
        with G._cred(TOKEN):
            pass
    assert e.value.token == "not_configured" and os.listdir(odd) == []


def test_recover_deletes_only_emp_cred_directly_under_tmp(tmp_path, monkeypatch):
    t = tmp_path / "t"
    (t / "emp-cred-x").mkdir(parents=True)
    (t / "emp-cred-x" / "cred").write_text("s")
    (t / "other").mkdir()
    (t / "emp-cred-y").symlink_to(t / "other")
    monkeypatch.setattr(G.tempfile, "tempdir", str(t))
    G.recover_cred_dirs()
    assert sorted(os.listdir(t)) == ["other"]


def test_push_argv_exact():
    assert G.push_argv(ROW) == ["push", "--porcelain", "--no-follow-tags", "https://github.com/o/r.git", f"{'a' * 40}:refs/heads/ai/ct-dev-0001-fix-bug"]


@pytest.mark.parametrize("ch", [
    dict(branch="main"), dict(branch="+ai/ct-dev-0001-x"), dict(branch="ai/ct-dev-0001-x --force"), dict(branch="ai/ct-dev-0001-x:main"),
    dict(branch="ai/ct-dev-0001-" + "a" * 70), dict(branch="ai/ct-dev-0001"), dict(branch="AI/ct-dev-0001-x"),
    dict(head_sha="+" + "a" * 39), dict(head_sha="HEAD"), dict(head_sha="a" * 39), dict(head_sha=None),
    dict(default_branch="AI/CT-DEV-0001-FIX-BUG"), dict(default_branch=None), dict(default_branch="")])
def test_push_refusals(ch):
    with pytest.raises(G.GitError) as e:
        G.push_argv({**ROW, **ch})
    assert e.value.token == "push_refused"


def test_push_refuses_before_spawning(ws, monkeypatch):
    monkeypatch.setattr(G, "_run", lambda *a, **k: pytest.fail("spawned"))
    with pytest.raises(G.GitError):
        run(G.push({**ROW, "branch": "main"}, TOKEN))


def test_url_validates_parts():
    assert G.url("Lab-Work-Space", "repo.x") == "https://github.com/Lab-Work-Space/repo.x.git"
    for o, r in (("o", "../x"), ("o/x", "r"), ("o", ""), ("o", "r;x")):
        with pytest.raises(G.GitError):
            G.url(o, r)


# ---------------------------------------------------------------- real git against a local bare repo (test-only seam)
def sh(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env={**G.ENV, "PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def remote(tmp_path, ws, monkeypatch):
    bare, seed = str(tmp_path / "remote.git"), str(tmp_path / "seed")
    sh("init", "--bare", "-b", "main", bare)
    sh("init", "-b", "main", seed)
    Path(seed + "/a.txt").write_text("one\n")
    sh("add", ".", cwd=seed)
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    sh("push", bare, "main", cwd=seed)
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + bare)
    return bare


def test_clone_commit_push_followup_cycle(remote, ws):
    assert run(G.ls_remote_head("o", "r", TOKEN)) == "main"
    assert run(G.ref_exists("o", "r", TOKEN, "main")) and not run(G.ref_exists("o", "r", TOKEN, ROW["branch"]))
    run(G.clone("CT-DEV-0001", "o", "r", "main", TOKEN))
    assert not os.path.lexists(ws.src + "/.git") and Path(ws.git + "/info/exclude").read_text() == G.EXCLUDE
    run(G.switch_new("CT-DEV-0001", ROW["branch"]))
    Path(ws.wt + "/a.txt").write_text("one\ntwo\n")
    os.makedirs(ws.wt + "/.ai")
    Path(ws.wt + "/.ai/summary.json").write_text("{}")
    Path(ws.wt + "/.github-x").write_text("n")
    os.makedirs(ws.wt + "/__pycache__")  # untracked build junk never enters the commit (live smoke)
    Path(ws.wt + "/__pycache__/a.cpython-314.pyc").write_bytes(b"\0")
    os.makedirs(ws.wt + "/.pytest_cache")
    Path(ws.wt + "/.pytest_cache/x").write_text("x")
    run(G.add_all_except_ai("CT-DEV-0001"))
    rows = run(G.diff_raw("CT-DEV-0001"))
    assert sorted((r[0], r[5]) for r in rows) == [("A", ".github-x"), ("M", "a.txt")]
    assert run(G.blob_sizes("CT-DEV-0001", [r[4] for r in rows]))
    assert sorted(run(G.diff_numstat("CT-DEV-0001"))) == [(1, 0, ".github-x"), (1, 0, "a.txt")]
    sha = run(G.commit("CT-DEV-0001", "Tek (AI)", "bot@users.noreply.github.com", "Fix\n\nCode-Task: CT-DEV-0001"))
    assert sha == run(G.rev_parse_head("CT-DEV-0001"))
    who = "Tek (AI) <bot@users.noreply.github.com>"
    assert sh("--git-dir=" + ws.git, "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip() == f"{who}|{who}"
    row = {**ROW, "head_sha": sha}
    run(G.push(row, TOKEN))
    assert sh("--git-dir=" + remote, "rev-parse", ROW["branch"]).strip() == sha
    run(G.push(row, TOKEN))  # same-sha push is a no-op
    # follow-up: worker output dropped, src recreated from the host git dir, remote tip fast-forwarded
    Path(ws.wt + "/junk").write_text("w")
    W.recreate_src("CT-DEV-0001")
    run(G.checkout_head("CT-DEV-0001"))
    assert os.path.exists(ws.wt + "/a.txt") and not os.path.exists(ws.wt + "/junk") and not os.path.lexists(ws.src)
    assert run(G.fetch_branch("CT-DEV-0001", "o", "r", ROW["branch"], TOKEN)) == sha
    assert run(G.is_ancestor("CT-DEV-0001", sha, "FETCH_HEAD"))
    run(G.ff_to("CT-DEV-0001", sha))
    assert run(G.fetch_branch("CT-DEV-0001", "o", "r", "ai/ct-dev-0001-gone", TOKEN)) is None
    W.rm("CT-DEV-0001")
    assert not os.path.exists(ws.ws) and not os.path.exists(ws.git)


def test_clone_failure_cleans_and_missing_base(remote, ws):
    with pytest.raises(G.GitError) as e:
        run(G.clone("CT-DEV-0001", "o", "r", "nope", TOKEN))
    assert e.value.token == "clone_failed" and not os.path.exists(ws.ws) and not os.path.exists(ws.git)


def test_clone_size_watchdog(remote, ws, monkeypatch):
    async def slow(argv, **k):
        assert k["watch"][1] == [ws.ws, ws.git]
        await asyncio.sleep(0.01)
        raise G.GitError("workspace_too_large")
    monkeypatch.setattr(G, "_run", slow)
    with pytest.raises(G.GitError) as e:
        run(G.clone("CT-DEV-0001", "o", "r", "main", TOKEN, max_bytes=1))
    assert e.value.token == "workspace_too_large" and not os.path.exists(ws.ws)


def test_timeout_kills_child_group(ws):
    with pytest.raises(G.GitError) as e:
        run(G._run(["/bin/sh", "-c", "sleep 30 & sleep 30"], timeout=0.3))
    assert e.value.token == "git_timeout"


def test_output_is_capped():
    rc, out, _ = run(G._run(["/bin/sh", "-c", "head -c 300000 /dev/zero"], timeout=10))
    assert rc == 0 and len(out) == G.CAP
