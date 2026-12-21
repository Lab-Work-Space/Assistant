"""TASK-089 T89-24: CodeService CI helpers and SelfPR.pr_ci_runs / pr_ci_verdict (spec 3.8). Fake opener only."""
import json
import logging

import pytest

from core.code import selfpr as SP
from tests.code.test_self_watcher import CODE, PUSHED, mkrow, w  # noqa: F401  (fixtures)
from tests.code.test_self_request import s  # noqa: F401
from tests.code.test_code_service import e, remote  # noqa: F401

BR = "ai/ct-hq-0001-foo-bar"


def run(**o):
    r = {"head_sha": PUSHED, "path": ".github/workflows/ci.yml", "event": "pull_request", "head_branch": BR, "status": "completed",
         "conclusion": "success", "repository": {"full_name": "Lab-Work-Space/Assistant"}, "head_repository": {"full_name": "Labworkspace309/Assistant"}}
    r.update(o)
    return r


def v(*runs, sha=PUSHED):
    return SP.pr_ci_verdict({"workflow_runs": list(runs)}, sha, BR)


@pytest.mark.parametrize("o", [{"head_sha": "b" * 40}, {"path": ".github/workflows/x.yml"}, {"event": "push"}, {"head_branch": "other"},
                               {"repository": {"full_name": "x/y"}}, {"head_repository": {"full_name": "evil/Assistant"}}, {"head_repository": None}])
def test_foreign_runs_ignored(o):  # filtered out: nothing of ours remains, so pending (never ok or failed)
    assert v(run(**o)) == "pending" and v(run(**o, conclusion="failure")) == "pending"


def test_verdicts():
    assert v(run()) == "ok" and v(run(conclusion="failure"), run()) == "ok"
    assert v(run(conclusion="failure")) == "failed"
    assert v(run(status="in_progress", conclusion=None)) == "pending"
    assert v(run(conclusion="action_required")) == "pending"
    assert SP.pr_ci_verdict({"workflow_runs": 5}, PUSHED, BR) == "unknown" and SP.pr_ci_verdict(None, PUSHED, BR) == "unknown"


class Fake:
    def __init__(self, runs=(), status=200, author=SP.BOT, files=(), cmp="ahead", state="closed"):
        self.calls, self.runs, self.status, self.author, self.files, self.cmp, self.state = [], runs, status, author, files, cmp, state

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append((method, url))
        if self.status != 200:
            return self.status, {}, b"{}"
        if "/actions/workflows/" in url:
            return 200, {}, json.dumps({"workflow_runs": list(self.runs)}).encode()
        if "/files" in url:
            return 200, {}, json.dumps(list(self.files)).encode()
        if "/compare/" in url:
            return 200, {}, json.dumps({"status": self.cmp}).encode()
        return 200, {}, json.dumps({"user": {"login": self.author}, "state": self.state}).encode()


async def setup(w, fake, **o):  # noqa: F811
    w.svc.sp_opener = fake
    return await mkrow(w, **o)


async def test_grow_ci_query_and_verdict(w):
    f = Fake([run()])
    await setup(w, f)
    assert await w.svc.grow_ci(CODE) == "ok"
    (m, url), = f.calls
    assert "head_sha=%s&event=pull_request&per_page=20" % PUSHED in url and "/actions/workflows/ci.yml/runs" in url


async def test_grow_ci_unknown_cases(w, monkeypatch):
    f = Fake([run()], status=500)
    await setup(w, f)
    assert await w.svc.grow_ci(CODE) == "unknown"  # SelfPrError
    assert await w.svc.grow_ci("CT-HQ-0099") == "unknown"
    w.svc.environ["SELF_PR_TOKEN"] = ""
    assert await w.svc.grow_ci(CODE) == "unknown"
    w.svc.environ["SELF_PR_TOKEN"] = "github_pat_CCCCCCCCCCCC"
    monkeypatch.setattr("sys.platform", "darwin")
    assert await w.svc.grow_ci(CODE) == "unknown"


async def test_grow_ci_no_pr_number(w):
    await setup(w, Fake([run()]), pr_number=None, status="running")
    assert await w.svc.grow_ci(CODE) == "unknown"


async def test_close_grow_pr_once_with_audit(w):
    f = Fake()
    await setup(w, f)
    assert await w.svc.close_grow_pr(CODE) is True
    assert await w.svc.close_grow_pr(CODE) is False  # deduped by audit
    assert [c[0] for c in f.calls].count("PATCH") == 1
    (a,) = await w.db.fetch("SELECT * FROM audit_log WHERE action='cancel' AND field='grow_red'")
    assert (a["ref"], a["old_value"], a["new_value"], a["actor"]) == (CODE, None, PUSHED, "agent:praw")


async def test_close_grow_pr_foreign_author_refused(w):
    f = Fake(author="someone")
    await setup(w, f)
    assert await w.svc.close_grow_pr(CODE) is False
    assert not [c for c in f.calls if c[0] == "PATCH"] and not await w.db.fetch("SELECT * FROM audit_log WHERE field='grow_red'")


async def test_close_grow_pr_not_closed_state(w):
    await setup(w, Fake(state="open"))
    assert await w.svc.close_grow_pr(CODE) is False


async def test_merged_tools(w):
    fl = [{"filename": "tools/self/%s/%s" % (n, x), "status": "added"} for n in ("bb", "aa") for x in ("manifest.toml", "tool.py", "cases.json")]
    await setup(w, Fake(files=fl))
    assert await w.svc.merged_tools(CODE) == ["self_aa", "self_bb"]
    w.svc.sp_opener = Fake(status=500)
    assert await w.svc.merged_tools(CODE) == []


async def test_is_live(w):
    await setup(w, Fake(cmp="ahead"), merge_sha="d" * 40, merged_at="2026-12-20T11:00:00.000Z", status="closed")
    assert await w.svc.is_live(CODE) is True
    w.svc.sp_opener = Fake(cmp="behind")
    assert await w.svc.is_live(CODE) is False
    w.svc.sp_opener = Fake(status=500)
    assert await w.svc.is_live(CODE) is False


async def test_no_token_or_body_in_logs(w, caplog):
    caplog.set_level(logging.DEBUG)
    await setup(w, Fake([run()], status=500))
    await w.svc.grow_ci(CODE)
    await w.svc.close_grow_pr(CODE)
    assert "github_pat_" not in caplog.text and "workflow_runs" not in caplog.text
