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
