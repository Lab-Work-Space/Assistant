"""T88-04: self-row git routing (push_argv guards, _tok, TZ=UTC)."""
import asyncio
import types

import pytest

from core.code import git as G, service as S, workspace as W

SELF = dict(code="CT-DEV-0001", owner="Lab-Work-Space", repo="Assistant", branch="ai/ct-dev-0001-fix-bug", head_sha="a" * 40,
            default_branch="master", target="self", fork_owner="Labworkspace309")


def test_self_push_uses_fork_url():
    assert G.push_argv(SELF)[3] == "https://github.com/Labworkspace309/Assistant.git"


@pytest.mark.parametrize("ch", [dict(fork_owner="someone"), dict(fork_owner=None), dict(owner="o"), dict(repo="other"),
                                dict(owner="lab-work-space")])
def test_self_push_refusals(ch):
    with pytest.raises(G.GitError) as e:
        G.push_argv({**SELF, **ch})
    assert e.value.token == "push_refused"


def test_self_row_without_fork_owner_key_refused():
    with pytest.raises(G.GitError) as e:
        G.push_argv({k: v for k, v in SELF.items() if k != "fork_owner"})
    assert e.value.token == "push_refused"


@pytest.mark.parametrize("o,r", [("lab-work-space", "assistant"), ("Lab-Work-Space", "Assistant"), ("LAB-WORK-SPACE", "ASSISTANT")])
def test_repo_row_refuses_upstream(o, r):
    with pytest.raises(G.GitError) as e:
        G.push_argv({**SELF, "target": "repo", "owner": o, "repo": r})
    assert e.value.token == "push_refused"


def test_row_without_target_keys_works():
    row = {k: v for k, v in SELF.items() if k not in ("target", "fork_owner")} | dict(owner="o", repo="r")
    assert G.push_argv(row)[3] == "https://github.com/o/r.git"


def test_tok_routing():
    svc = S.CodeService.__new__(S.CodeService)
    svc.environ = {"SELF_FORK_TOKEN": "A", "MCP_GITHUB_TOKEN": "M"}
    assert svc._tok(SELF) == "A"
    assert svc._tok({"target": "repo"}) == "M" and svc._tok({}) == "M"


def test_self_commit_env_tz_utc(tmp_path, monkeypatch):
    W.root(tmp_path / "data")
    seen = []

    async def fake(argv, *, env=None, **k):
        seen.append(env)
        return 0, b"a" * 40 + b"\n", b""
    monkeypatch.setattr(G, "_run", fake)
    monkeypatch.setattr(G, "_tree", lambda c: "/")
    asyncio.run(G.commit("CT-DEV-0001", "n", "e@x.y", "m", self_row=True))
    asyncio.run(G.commit("CT-DEV-0001", "n", "e@x.y", "m"))
    assert seen[0]["TZ"] == "UTC" and "TZ" not in (seen[1] or {})
    assert "TZ" not in G.ENV


def test_cred_file_per_call(monkeypatch):
    made = []
    real = G._cred

    def spy(t):
        made.append(t)
        return real(t)
    monkeypatch.setattr(G, "_cred", spy)

    async def fake(*a, **k):
        return 0, b"", b""
    monkeypatch.setattr(G, "_run", fake)
    for t in ("A", "B"):
        asyncio.run(G._net(None, "o", "r", t, ["ls-remote"], "ls-remote", tree=False))
    assert made == ["A", "B"]
