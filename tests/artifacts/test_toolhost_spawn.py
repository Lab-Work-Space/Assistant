"""spawn_once: the one-shot sandboxed spawn extracted from ToolHost.call (TASK-088 T88-20)."""
import json
import sys

import pytest

from core.artifacts.toolhost import spawn_once
from core.mcp.host import HostError
from core.sandbox import SandboxSpec
from tests.artifacts.envhelp import FakeBackend

SPEC = SandboxSpec(label="art.t", read=(), write=())


async def _run(code, timeout=10, backend=None, stdin='{"args": {}}'):
    return await spawn_once(backend or FakeBackend(), SPEC, sys.executable, ["-c", code], {"PATH": "/usr/bin:/bin"}, "/", stdin, timeout)


async def test_returns_first_stdout_line_and_feeds_stdin():
    line = await _run("import sys;print(sys.stdin.readline().strip()[::-1])", stdin="abc")
    assert line == b"cba\n"


async def test_timeout_is_tool_timeout():
    with pytest.raises(HostError, match="tool_timeout"):
        await _run("import time;time.sleep(30)", timeout=1)


async def test_wrap_failure_is_service_error_with_cause():
    class Bad(FakeBackend):
        async def wrap(self, *a):
            raise RuntimeError("x")
    with pytest.raises(HostError, match="service_error") as e:
        await _run("pass", backend=Bad())
    assert isinstance(e.value.__cause__, RuntimeError)


async def test_empty_output_returns_empty_bytes():
    assert await _run("pass") == b""
