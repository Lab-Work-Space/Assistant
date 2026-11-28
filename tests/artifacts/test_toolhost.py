import json
import sys

import pytest

from core.mcp.host import HostError
from core.artifacts.toolhost import ToolHost
from tests.artifacts.envhelp import MAIN, PS, TOOL_TOML, approve, build_ready, make_env


@pytest.fixture
async def e(tmp_path, db):
    return await make_env(tmp_path, db)


async def deploy(e, main, toml=TOOL_TOML, environ=None):
    code = await build_ready(e, files={"main.py": main, "manifest.toml": toml})
    await approve(e, code)
    if environ is not None:
        e.th.environ = environ
    return e.th


async def test_ok_and_error_shapes(e):
    th = await deploy(e, MAIN)
    assert await th.call("demo", "demo", {"q": "a"}) == (True, "echo:a")
    th2 = await deploy_replace(e, 'import json\nprint(json.dumps({"ok": False, "error": "bad_thing"}))\n')
    assert await th2.call("demo", "demo", {}) == (False, "bad_thing")


async def deploy_replace(e, main):
    f = e.svc.store.version_dir("demo", 1) / "main.py"
    f.chmod(0o644)
    f.write_text(main)
    # re-bless: update the recorded hash as if the approved content were this
    from core.artifacts.hashing import tree_sha256
    t = e.th._tools["demo"]
    t.sha = tree_sha256(t.verify_root)
    return e.th


@pytest.mark.parametrize("main", ["print('not json')\n", "import sys\nsys.exit(1)\n", 'print(\'{"ok": 1}\')\n',
                                  'import sys\nsys.stdout.write("x" * 70000 + "\\n")\n',
                                  'import json\nprint(json.dumps({"ok": True, "content": 5}))\n'])
async def test_malformed_output_is_service_error(e, main):
    await deploy(e, MAIN)
    th = await deploy_replace(e, main)
    with pytest.raises(HostError) as x:
        await th.call("demo", "demo", {})
    assert x.value.code == "service_error"


async def test_timeout(e):
    await deploy(e, MAIN, TOOL_TOML.replace('class = "read"', 'class = "read"\ntimeout_s = 1'))
    th = await deploy_replace(e, "import time\ntime.sleep(10)\n")
    with pytest.raises(HostError) as x:
        await th.call("demo", "demo", {})
    assert x.value.code == "tool_timeout"


async def test_output_cap_and_masking(e):
    await deploy(e, MAIN)
    th = await deploy_replace(e, 'import json\nprint(json.dumps({"ok": True, "content": "k=ghp_" + "A" * 36 + " " + "y" * 60000}))\n')
    ok, text = await th.call("demo", "demo", {})
    assert ok and "ghp_AAAA" not in text and len(text) <= 32000


async def test_secrets_env_missing_and_reuse(e):
    toml = TOOL_TOML.replace('class = "read"', 'class = "read"\nsecrets = ["ART_DEMO_TOKEN"]')
    th = await deploy(e, 'import os, json\nprint(json.dumps({"ok": True, "content": ",".join(sorted(os.environ))}))\n', toml)
    assert th.state("demo") == "not_configured"
    with pytest.raises(HostError) as x:
        await th.call("demo", "demo", {})
    assert x.value.code == "service_unavailable"
    th.environ = {"ART_DEMO_TOKEN": "s3cretvalue-123", "MCP_GITHUB_TOKEN": "s3cretvalue-123"}
    assert th.state("demo") == "not_configured"      # secret_reuse
    th.environ = {"ART_DEMO_TOKEN": "s3cretvalue-123", "DISCORD_BOT_TOKEN": "x", "ANTHROPIC_API_KEY": "y"}
    ok, text = await th.call("demo", "demo", {})
    keys = set(text.split(","))
    assert "ART_DEMO_TOKEN" in keys and not any(k.startswith(("MCP_", "DISCORD_", "ANTHROPIC_")) for k in keys)


async def test_remove_and_unknown(e):
    th = await deploy(e, MAIN)
    th.remove("demo")
    with pytest.raises(HostError):
        await th.call("demo", "demo", {})
    assert th.state("demo") == "unknown"
