"""Stage-6 tester harness for TASK-061 round 1: real BuiltinTools + real macOS sandbox backend (no fake svc)."""
import os
import sys

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import net, service


def pytest_configure(config):
    config.addinivalue_line("markers", "live_net: needs real internet (opt in with -m live_net)")


def pytest_collection_modifyitems(config, items):
    if "live_net" not in (config.getoption("-m") or ""):
        for it in items:
            if "live_net" in it.keywords:
                it.add_marker(pytest.mark.skip(reason="live_net: run with -m live_net"))


@pytest.fixture
def sbx(tmp_path, monkeypatch):
    from core.sandbox.macos import MacosBackend, SandboxPaths
    if sys.platform == "darwin":
        backend_cls = MacosBackend
    elif sys.platform.startswith("linux") and os.access("/usr/bin/bwrap", os.X_OK) and os.path.isdir(os.path.join(str(PROJECT_ROOT), ".venv-tools")):
        # Linux tool tests need the tools runtime (.venv-tools, .tools): present on the VPS, absent in CI
        from core.sandbox.linux import LinuxBackend as backend_cls
    else:
        pytest.skip("needs the macOS sandbox, or Linux bwrap with the tools runtime")
    rp = os.path.realpath
    for d in ("knowledge", "logs", "data"):
        (tmp_path / d).mkdir(exist_ok=True)
    be = backend_cls(SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(str(PROJECT_ROOT)), data_dir=rp(tmp_path / "data"),
                                   db_path=rp(tmp_path / "data" / "x.db"), knowledge_dir=rp(tmp_path / "knowledge"),
                                   log_dir=rp(tmp_path / "logs")))
    if not be.available():
        pytest.skip("sandbox unavailable")
    monkeypatch.setattr(service, "get_backend", lambda: be)
    monkeypatch.setattr(net, "get_backend", lambda: be)
    return be
