"""TASK-060-22 (tester): run commands under the PRODUCTION code-worker SandboxSpec on the real macOS backend.

The spec is not rebuilt here: `code_task._real_worker` runs with `_sh` and `verify_pin` replaced, so the SandboxSpec, env and cwd it
builds are the ones a real worker gets. Only the command is swapped (probe script instead of worker_main.py). No API key is used.
"""
import dataclasses
import json
import os
import sys
import tempfile
from types import SimpleNamespace

import pytest

from core.code import workspace as W
from core.jobs.kinds import code_task as CT
from core.sandbox.macos import MacosBackend, SandboxPaths

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENV = os.path.join(PROJECT, ".venv")
CODE = "CT-DEV-0001"


def pytest_configure(config):
    config.addinivalue_line("markers", "sandbox: spawns real sandbox-exec children (darwin only)")
    config.addinivalue_line("markers", "live_net: needs real internet (opt in with -m live_net)")


def pytest_collection_modifyitems(config, items):
    for it in items:
        if "live_net" in it.keywords and "live_net" not in (config.getoption("-m") or ""):
            it.add_marker(pytest.mark.skip(reason="live_net: run with -m live_net"))
        if sys.platform != "darwin" and it.get_closest_marker("sandbox"):  # marker, not keyword: this hook sees every item, incl. the tests/sandbox folder
            it.add_marker(pytest.mark.skip(reason="needs macOS"))


@pytest.fixture
def env(tmp_path):
    rp = os.path.realpath
    d = {k: tmp_path / k for k in ("proj", "data", "knowledge", "logs")}
    for p in d.values():
        p.mkdir(mode=0o700)
    (d["proj"] / ".env.local").write_text("SENTINEL_ENV")
    (d["data"] / "emp.db").write_text("SENTINEL_DB")
    paths = SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(d["proj"]), data_dir=rp(d["data"]), db_path=rp(d["data"] / "emp.db"),
                         knowledge_dir=rp(d["knowledge"]), log_dir=rp(d["logs"]))
    be = MacosBackend(paths)
    assert be.available()
    root = W.root(paths.data_dir)
    p = W.make(CODE)
    return SimpleNamespace(be=be, paths=paths, root=root, ws=p, tmp=tmp_path)


@pytest.fixture
def worker_run(env, monkeypatch):
    """async callable (argv, **kw) -> SimpleNamespace(rc, out, err, spec, env) under the production spec."""
    real_sh = CT._sh
    monkeypatch.setattr(CT, "verify_pin", lambda venv, pf: "/nonexistent/cli")

    async def run(argv, *, timeout=120, extra_env=None, cwd=None, extra_read=()):
        got = {}

        async def fake_sh(be, spec, c, args, e, **kw):
            if extra_read:  # diagnostic only: proves a candidate fix, never used by the verdict tests
                spec = dataclasses.replace(spec, read=tuple(spec.read) + tuple(extra_read))
            got["spec"], got["env"] = spec, dict(e)
            st = await real_sh(be, spec, argv[0], argv[1:], {**e, **(extra_env or {})}, cwd=cwd or kw["cwd"], timeout=timeout)
            got["st"] = st
            return st
        monkeypatch.setattr(CT, "_sh", fake_sh)
        x = SimpleNamespace(venv=VENV, pin_file="unused", be=env.be, key="sk-ant-api03-CANARYKEYNOTREAL0123456789", model="claude-x",
                            usage_path=env.ws.usage, deadline=timeout + 300, ws=env.ws.ws, src=env.ws.src, review=None, goal="g", repo="r",
                            base="main", branch="ai/ct-dev-0001-x", followup=False, self_target=False, fix=None, conventions=None, ws_max_mb=500, max_turns=80, meter=None)
        await CT._real_worker(x)
        st = got["st"]
        return SimpleNamespace(rc=st.rc, out=st.out.decode("utf-8", "replace"), err=st.err.decode("utf-8", "replace"), timed_out=st.timed_out,
                               spec=got["spec"], env=got["env"])
    return run
