"""TASK-088 T88-13: /code cancel on a self row closes the PR (token C), deletes the fork branch (token A). Fake GitHub only."""
import json

import pytest

from core.discord import code_commands as CC
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_self_request import A, C, s  # noqa: F401  (fixtures)
from tests.code.test_self_watcher import CODE, GH, MERGE, mkrow, tick, w  # noqa: F401  (fixtures)

BR = "FORK/git/refs/heads/ai/ct-hq-0001-foo-bar"


class CGH(GH):
    stay_open = False

    def _route(self, method, url, headers, data, timeout):
        if method == "PATCH" and url.endswith("/pulls/7") and data and "state" in json.loads(data):
            self.calls.append((method, url, headers["Authorization"], json.loads(data)))
            self.state = "open" if self.stay_open else "closed"
            return 200, {}, json.dumps(self.pr()).encode()
        return super()._route(method, url, headers, data, timeout)


async def cancel(w):
    w.gh = w.svc.sp_opener = CGH()
    return w.gh


async def test_cancel_deletes_branch(w):
    gh = await cancel(w)
    await mkrow(w)
    assert await w.svc.cancel(CODE, "cli:x") == "ok"
    (p,) = [c for c in gh.calls if c[0] == "PATCH"]
    assert p[2] == "Bearer " + C and p[3] == {"state": "closed"}
    (d,) = gh.posted("DELETE")
    assert d[1].endswith("/repos/Labworkspace309/Assistant/git/refs/heads/ai/ct-hq-0001-foo-bar") and d[2] == "Bearer " + A
    assert (await w.row(CODE))["status"] == "cancelled"


async def test_cancel_pr_still_open(w):
    gh = await cancel(w)
    gh.stay_open = True
    await mkrow(w)
    assert await w.svc.cancel(CODE, "cli:x") == "ok_pr_open"
    assert gh.posted("DELETE") == [] and (await w.row(CODE))["status"] == "cancelled"
    assert "still open" in CC._CANCEL["ok_pr_open"]


async def test_cancel_branch_already_gone(w):
    gh = await cancel(w)
    gh.status[("DELETE", BR)] = 404
    await mkrow(w)
    assert await w.svc.cancel(CODE, "cli:x") == "ok"


async def test_cancel_failure_token_stays_cancelled(w):
    gh = await cancel(w)
    gh.status[("DELETE", BR)] = 500
    await mkrow(w)
    r = await w.svc.cancel(CODE, "cli:x")
    assert r.startswith("self_") and r not in CC._CANCEL and (await w.row(CODE))["status"] == "cancelled"
    assert "(" + r + ")" in CC._cancel_text(r)


async def test_cancel_then_followup_is_closed(w):
    await cancel(w)
    await mkrow(w)
    await w.svc.cancel(CODE, "cli:x")
    assert await w.svc.cancel(CODE, "cli:x") == "closed"


async def test_cancel_row_without_pr_or_push_makes_no_calls(w):
    gh = await cancel(w)
    await mkrow(w, pr_number=None, pushed_sha=None, status="failed")
    assert await w.svc.cancel(CODE, "cli:x") == "ok" and gh.calls == []


async def test_cancelled_merged_pr_alerts_via_watcher(w):
    gh = await cancel(w)
    await mkrow(w)
    await w.svc.cancel(CODE, "cli:x")
    gh.merged, gh.merge_sha, gh.state = True, MERGE, "closed"
    await tick(w)
    assert (await w.row(CODE))["status"] == "cancelled"
    assert len(await w.db.fetch("SELECT 1 FROM audit_log WHERE action='escalate' AND field='merge'")) == 1
