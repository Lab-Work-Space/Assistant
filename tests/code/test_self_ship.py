"""T88-08 (path part) / G1T088-11: `.github/` is refused for self rows; founder-tier files are not."""
import pytest

from core.code import checks as K


@pytest.mark.parametrize("path", [".github/scripts/x.py", ".github/ISSUE_TEMPLATE/a.md", ".GitHub/workflows/ci.yml", ".github/CODEOWNERS"])
def test_github_path_refused(path):
    assert K.path_rule(path, self_row=True) == "ci_change_refused"
    with pytest.raises(K.Refused) as e:
        K.check_index([("000000", "100644", "s", "A", path)], lambda s: b"", {"s": 1}, self_row=True)
    assert e.value.args[0] == "ci_change_refused"


@pytest.mark.parametrize("path", ["pyproject.toml", "conftest.py", "tools/self/x/tool.py"])
def test_founder_tier_not_refused(path):
    assert K.path_rule(path, self_row=True) is None


def test_repo_rows_unaffected():
    assert K.path_rule(".github/scripts/x.py") is None
    assert K.path_rule(".github/workflows/ci.yml") == "ci_change_refused"


# ---- T88-10: PR find, create, patch, status (spec 3.3 steps 6-8) -- fake GitHub, no network
import json  # noqa: E402
import re  # noqa: E402

from core.code import selfpr as SP  # noqa: E402
from tests.code.test_code_service import e, remote, sh, writer  # noqa: E402,F401  (fixtures)
from tests.code.test_self_request import ask, s  # noqa: E402,F401  (fixtures)

CODE = "CT-HQ-0001"


class GH:
    """Fake api.github.com for the PR routes. `author` is the login of any PR it returns; `fail` maps method to status."""

    def __init__(self, remote, author=SP.BOT, existing=False, fail=None):
        self.remote, self.author, self.fail, self.calls, self.pr = remote, author, fail or {}, [], None
        self.existing = existing

    def _pr(self, branch):
        sha = sh("--git-dir=" + self.remote, "rev-parse", branch).strip()
        return {"number": 7, "html_url": "https://github.com/Lab-Work-Space/Assistant/pull/7", "user": {"login": self.author},
                "head": {"sha": sha, "repo": {"full_name": "Labworkspace309/Assistant"}}}

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append((method, url.split("/repos/")[-1], json.loads(data) if data else None))
        if method in self.fail:
            return self.fail[method], {}, b"{}"
        if method == "GET" and url.endswith("/pulls/7"):
            return 200, {}, json.dumps({"user": {"login": self.author}}).encode()
        if method == "GET":
            m = re.search(r"head=[^:]+:([^&]+)", url)
            got = [self._pr(m.group(1))] if (self.pr or self.existing) else []
            return 200, {}, json.dumps(got).encode()
        if method == "POST":
            self.pr = self._pr(json.loads(data)["head"].split(":")[1])
            return 201, {}, json.dumps(self.pr).encode()
        if method == "PATCH":
            return 200, {}, json.dumps({"user": {"login": self.author}}).encode()
        return 404, {}, b"{}"

    def of(self, method):
        return [c for c in self.calls if c[0] == method]


async def ship(s, remote, gh):
    s.svc.sp_opener = gh
    await ask(s)
    await s.job(writer("notes/a.txt", "hi\n", "Add a note"))
    return await s.row(CODE)


async def test_create_opens_pr(s, remote):
    gh = GH(remote)
    row = await ship(s, remote, gh)
    assert (row["status"], row["pr_number"], row["pr_url"], row["error"]) == ("open", 7, "https://github.com/Lab-Work-Space/Assistant/pull/7", None)
    post = gh.of("POST")
    assert len(post) == 1 and post[0][2]["title"].startswith("[AI] ") and post[0][2]["body"].rstrip().endswith("-->")


async def test_recover_finds_existing_no_duplicate(s, remote):  # host restart after the PR was created
    gh = GH(remote, existing=True)
    row = await ship(s, remote, gh)
    assert (row["status"], row["pr_number"]) == ("open", 7) and not gh.of("POST")


async def test_foreign_pr_fails_nothing_patched(s, remote):
    gh = GH(remote, author="mallory", existing=True)
    row = await ship(s, remote, gh)
    assert (row["status"], row["error"]) == ("failed", "self_pr_foreign") and not gh.of("PATCH") and not gh.of("POST")
    assert any("self_pr_foreign" in m[2] for m in s.sinks.msgs)


async def test_followup_patches_body_after_push(s, remote):
    gh = GH(remote)
    await ship(s, remote, gh)
    assert (await ask(s, args={"task": CODE, "goal": "Address the review comments"})).ok
    await s.job(writer("notes/b.txt", "more\n", "Add more"))
    row = await s.row(CODE)
    assert (row["status"], row["pr_number"]) == ("open", 7) and len(gh.of("POST")) == 1
    patch = gh.of("PATCH")
    assert len(patch) == 1 and "/pulls/7" in patch[0][1] and row["head_sha"] in patch[0][2]["body"]


@pytest.mark.parametrize("status,token", [(401, "self_pr_auth"), (403, "self_pr_forbidden"), (404, "self_pr_not_found"), (422, "self_pr_invalid"),
                                          (500, "self_pr_unavailable")])
async def test_pr_error_tokens_in_row(s, remote, status, token):
    row = await ship(s, remote, GH(remote, fail={"GET": status}))
    assert (row["status"], row["error"]) == ("failed", token) and re.fullmatch(r"[a-z_]{1,40}", row["error"])
