"""T88-08 / G1T088-03: self_target worker sandbox has no registry hosts and gets SELF_NOTE; repo target unchanged."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core.code import prompts
from core.jobs.kinds import SECRETS, code_task as CT
from test_code_job import KEY, FP, payload, ws  # noqa: F401  (ws is a fixture)


def run_real(ws, tmp_path, monkeypatch, **kw):
    seen = {}

    async def fake_sh(be, spec, cmd, args, env, **k):
        seen.update(spec=spec, stdin=k["stdin"])
        return SimpleNamespace(rc=0, out=b'{"type":"result","ok":true}\n', err=b"", timed_out=False, oversize=False, meter=None)
    monkeypatch.setattr(CT, "_sh", fake_sh)
    monkeypatch.setattr(CT, "verify_pin", lambda venv, pin_file=None: "/cli/claude")
    monkeypatch.setattr(CT, "runtime_reads", lambda p: ("/rt",))
    monkeypatch.setattr(CT, "_node", lambda: None)
    monkeypatch.setitem(SECRETS, "ARTIFACT_WORKER_ANTHROPIC_KEY", KEY)
    be = SimpleNamespace(paths=FP(str(tmp_path / "data")))
    asyncio.run(CT.acode(payload(tmp_path, **kw), lambda m: None, backend=be))
    return seen["spec"], json.loads(seen["stdin"])


def test_self_spec_has_no_hosts(ws, tmp_path, monkeypatch):
    spec, req = run_real(ws, tmp_path, monkeypatch, self_target=True)
    assert spec.hosts == () and req["system"] == prompts.SYSTEM_PROMPT + "\n" + prompts.SELF_NOTE


def test_repo_spec_keeps_hosts(ws, tmp_path, monkeypatch):
    spec, req = run_real(ws, tmp_path, monkeypatch)
    assert set(spec.hosts) == {"pypi.org", "files.pythonhosted.org", "registry.npmjs.org"} and req["system"] == prompts.SYSTEM_PROMPT
