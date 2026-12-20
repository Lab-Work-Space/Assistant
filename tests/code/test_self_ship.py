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
