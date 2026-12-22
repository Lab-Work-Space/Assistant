"""TASK-088 G1T088-04 (option ii): CODEOWNERS leaves only the self-tool zone files unowned (spec 5.6b)."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
LINES = [
    "* @Pakawat-Tan @bhubadinn",
    "/tools/self/*/manifest.toml",
    "/tools/self/*/tool.py",
    "/tools/self/*/cases.json",
]


def _owners(rules, path):
    # GitHub semantics for these pattern shapes: "*" alone matches everything,
    # a leading "/" anchors at the root, "*" does not cross "/", last match wins.
    hit = None
    for pat, owners in rules:
        rx = ".*" if pat == "*" else re.escape(pat.lstrip("/")).replace(r"\*", "[^/]*")
        if re.fullmatch(rx, path):
            hit = owners
    return hit


def test_codeowners_exact():
    text = (ROOT / ".github" / "CODEOWNERS").read_text()
    assert text.splitlines() == LINES
    rules = [(ln.split()[0], ln.split()[1:]) for ln in LINES]
    for name in ("manifest.toml", "tool.py", "cases.json"):
        assert _owners(rules, f"tools/self/echo/{name}") == []
    for path in ("tools/self/README.md", "tools/self/x/conftest.py", "tools/self/x/y/tool.py",
                 "core/code/service.py", ".github/CODEOWNERS", "tests/test_self_workflows.py"):
        assert _owners(rules, path) == ["@Pakawat-Tan", "@bhubadinn"], path


# ---- T88-31: self-classify.yml (spec 5.6; G1R2-01, 02, 06) ----
import yaml  # noqa: E402

WF = ROOT / ".github" / "workflows" / "self-classify.yml"
SHA40 = re.compile(r"[0-9a-f]{40}")


def _wf():
    w = yaml.safe_load(WF.read_text())
    w["on"] = w.pop(True, w.get("on"))  # YAML 1.1 reads the key `on` as True
    return w


def test_classify_yaml_matches_5_6():
    w, text = _wf(), WF.read_text()
    assert list(w["on"]) == ["pull_request_target"] and w["on"]["pull_request_target"]["branches"] == ["master"]
    assert w["permissions"] == {}
    assert w["concurrency"]["cancel-in-progress"] is True
    d, a = w["jobs"]["decide"], w["jobs"]["act"]
    assert set(w["jobs"]) == {"decide", "act"}
    assert "environment" not in d and a["environment"] == "self-merge"
    assert d["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert a["permissions"] == {"contents": "read"}
    assert a["needs"] == "decide" and a["if"] == "${{ !cancelled() && needs.decide.result != 'skipped' }}"
    assert set(d["outputs"]) == {"verdict", "head", "reasons"}
    for job in (d, a):
        co = job["steps"][0]
        assert co["uses"].startswith("actions/checkout@") and "ref" not in co["with"]
        assert co["with"]["persist-credentials"] is False and co["with"]["sparse-checkout"] == ".github/scripts"
    app = [s for s in a["steps"] if "create-github-app-token" in s.get("uses", "")][0]
    assert not {"owner", "repositories", "skip-token-revoke"} & set(app["with"])
    assert "skip-token-revoke" not in text
    assert [s["run"] for s in d["steps"] if "run" in s] == ["python3 -I .github/scripts/self_classify.py decide"]
    assert [s["run"] for s in a["steps"] if "run" in s] == ["python3 -I .github/scripts/self_classify.py act"]
    env = [s for s in a["steps"] if s.get("name") == "act"][0]["env"]
    assert env["DECIDE_RESULT"] == "${{ needs.decide.result }}"
    assert all(env[k].startswith("${{ needs.decide.outputs.") for k in ("VERDICT", "HEAD", "REASONS"))
    assert d["if"] == ("github.event.pull_request.head.repo.full_name == 'Labworkspace309/Assistant' || "
                       "github.event.pull_request.user.login == 'Labworkspace309'")


def test_classify_no_pr_expression_in_run_and_checkout_of_head():
    w, text = _wf(), WF.read_text()
    for job in w["jobs"].values():
        for s in job["steps"]:
            assert "${{" not in s.get("run", "")
    assert "github.head_ref" not in text and "pull_request.head" not in text.replace(
        "github.event.pull_request.head.repo.full_name", "")
    assert "github.event.pull_request.title" not in text and "pull_request.body" not in text


def test_classify_actions_pinned_github_owned():
    uses = re.findall(r"uses:\s*(\S+)", WF.read_text())
    assert len(uses) == 3
    for u in uses:
        name, _, ref = u.partition("@")
        assert name.startswith("actions/") and SHA40.fullmatch(ref), u
