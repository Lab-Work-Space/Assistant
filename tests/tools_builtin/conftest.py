import os
import sys

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import service


@pytest.fixture
def sbx(tmp_path, monkeypatch):
    """A real macOS sandbox backend over tmp dirs (skips elsewhere)."""
    if sys.platform != "darwin":
        pytest.skip("macOS sandbox only")
    from core.sandbox.macos import MacosBackend, SandboxPaths
    rp = os.path.realpath
    for d in ("knowledge", "logs", "data"):
        (tmp_path / d).mkdir(exist_ok=True)
    be = MacosBackend(SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(str(PROJECT_ROOT)), data_dir=rp(tmp_path / "data"),
                                   db_path=rp(tmp_path / "data" / "x.db"), knowledge_dir=rp(tmp_path / "knowledge"),
                                   log_dir=rp(tmp_path / "logs")))
    if not be.available():
        pytest.skip("sandbox unavailable")
    monkeypatch.setattr(service, "get_backend", lambda: be)
    return be
