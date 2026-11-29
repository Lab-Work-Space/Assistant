"""G060-08: Gateway.call_for is limited to three PR tools with forced owner/repo; `_host` is unreachable from tool handlers."""
import inspect
import types

import pytest

from core.mcp import policy as P
from core.mcp.gateway import CODE_TOOLS, Gateway
from tests.artifacts.envhelp import PS
from tests.test_mcp_gateway import ACCESS


def gw():
    ctx = types.SimpleNamespace(settings=types.SimpleNamespace(is_disabled=lambda pid: pid == "off"), log=None, tools=None)
    g = Gateway(ctx, types.SimpleNamespace(), {}, P.parse_access(ACCESS))
    g.seen = []

    async def handle(c, svc, tool, args, *, _host=False):
        g.seen.append((c, svc, tool, args, _host))
        return "handled"
    g.handle = handle
    return g


async def test_only_three_pr_tools_and_forced_owner_repo():
    g = gw()
    assert CODE_TOOLS == ("pull_request_read", "list_pull_requests", "create_pull_request")
    for t in CODE_TOOLS:
        assert await g.call_for(PS["tek"], "github", t, {"owner": "evil", "repo": "other", "x": 1}, run_id="code:CT-DEV-0001:1", repo="app") == "handled"
        c, svc, tool, args, host = g.seen[-1]
        assert (svc, tool, args, host, c.run_id) == ("github", t, {"owner": "acme", "repo": "app", "x": 1}, True, "code:CT-DEV-0001:1")
    n = len(g.seen)
    for svc, tool in (("github", "merge_pull_request"), ("github", "push_files"), ("github", "create_or_update_file"),
                      ("github", "create_pull_request_review"), ("clickup", "pull_request_read"), ("github", "../create_pull_request")):
        r = await g.call_for(PS["tek"], svc, tool, {}, run_id="r", repo="app")
        assert not r.ok and r.error == "mcp_refused:not_allowed"
    assert len(g.seen) == n
    assert (await g.call_for(PS["tek"], "github", "pull_request_read", "x", run_id="r", repo="app")).error == "mcp_refused:not_allowed"


async def test_caller_args_cannot_smuggle_host_flag_and_handlers_never_pass_it():
    g = gw()
    await g.call_for(PS["tek"], "github", "pull_request_read", {"_host": False, "owner": "x"}, run_id="r", repo="app")
    assert g.seen[-1][3] == {"_host": False, "owner": "acme", "repo": "app"} and g.seen[-1][4] is True
    sig = inspect.signature(Gateway.handle)
    assert sig.parameters["_host"].kind is inspect.Parameter.KEYWORD_ONLY
    src = inspect.getsource(Gateway)
    assert src.count("_host=True") == 1  # only call_for


async def test_code_role_ok_widens_to_dept_members_only_for_github():
    g = gw()
    assert await g.code_role_ok(PS["qin"], "github") and await g.code_role_ok(PS["tek"], "github") and await g.code_role_ok(PS["praw"], "github")
    assert not await g.code_role_ok(PS["mali"], "github")
    assert not await g.code_role_ok(PS["tek"], "clickup")
    assert not await g.code_role_ok(types.SimpleNamespace(id="off", dept="dev"), "github")
