import os
import stat
from types import SimpleNamespace as NS

import pytest

from core.artifacts.checks import _forms
from core.code import checks as c

REG = NS(st_mode=stat.S_IFREG | 0o644, st_nlink=1, st_size=10)
LNK = NS(st_mode=stat.S_IFLNK | 0o777, st_nlink=1, st_size=1)


def pre(paths, st=REG, link="a.txt"):
    c.prefilter(paths, lambda p: st, lambda p: link)


def tok(fn, *a):
    with pytest.raises(c.Refused) as e:
        fn(*a)
    return e.value.args[0]


def test_prefilter_ok_and_counts():
    pre(["a.txt"])
    assert tok(pre, []) == "no_changes"
    assert tok(pre, [f"f{i}" for i in range(301)]) == "too_many_files"


@pytest.mark.parametrize("path,token", [
    ("a/.GIT/config", "nested_git"), (".gitmodules", "gitlink"), ("x/.GitModules", "gitlink"),
    (".github/workflows/ci.yml", "ci_change_refused"), (".GitHub/Actions/x/a.yml", "ci_change_refused"),
    ("docs/CODEOWNERS", "ci_change_refused"), (".github/dependabot.yaml", "ci_change_refused"),
    ("sub/action.yml", "ci_change_refused"), ("a/Action.YAML", "ci_change_refused"),
    (".ai/summary.md", "ai_dir_committed")])
def test_path_rule(path, token):
    assert c.path_rule(path) == token
    assert tok(pre, [path]) == token
    assert tok(c.check_index, [("000000", "100644", "s", "A", path)], lambda s: b"", {"s": 1}) == token


def test_deleted_ci_file_refused():
    assert tok(c.prefilter, [".github/workflows/x.yml"], lambda p: None, None) == "ci_change_refused"
    assert tok(c.check_index, [("100644", "000000", "0" * 40, "D", "CODEOWNERS")], lambda s: b"", {}) == "ci_change_refused"


def test_prefilter_types():
    assert tok(pre, ["l"], LNK, "/etc/passwd") == "symlink_escape"
    assert tok(pre, ["d/l"], LNK, "../../x") == "symlink_escape"
    pre(["d/l"], LNK, "../x")
    assert tok(pre, ["f"], NS(st_mode=stat.S_IFIFO, st_nlink=1, st_size=0)) == "special_file"
    assert tok(pre, ["f"], NS(st_mode=stat.S_IFREG, st_nlink=2, st_size=0)) == "special_file"
    assert tok(pre, ["f"], NS(st_mode=stat.S_IFREG, st_nlink=1, st_size=(1 << 20) + 1)) == "too_large_file"


def test_parse_status():
    raw = b" M a.txt\0?? .ai/summary.md\0R  new\0old\0?? b c\0"
    assert c.parse_status(raw) == ["a.txt", "new", "b c"]


def test_walk_git(tmp_path):
    (tmp_path / "d" / "sub" / ".GIT").mkdir(parents=True)
    (tmp_path / "ok").mkdir()
    c.walk_git(str(tmp_path), ["ok", "missing"])
    assert tok(c.walk_git, str(tmp_path), ["d"]) == "nested_git"


E = lambda om, nm, sha, l, p: (om, nm, sha, l, p)  # noqa: E731


def test_parse_raw_and_batch():
    raw = b":000000 100644 0000000 abc A\0a.txt\0:100644 000000 def 0000000 D\0b\0"
    assert c.parse_raw(raw) == [("000000", "100644", "abc", "A", "a.txt"), ("100644", "000000", "0000000", "D", "b")]
    assert c.parse_batch_check(b"abc blob 12\nbad\n") == {"abc": 12}


def test_index_symlink_blob_and_swap():
    # lstat pass saw a regular file; the index holds a symlink to /etc/passwd
    ent = [E("000000", "120000", "s", "A", "link")]
    assert tok(c.check_index, ent, lambda s: b"/etc/passwd", {"s": 11}) == "symlink_escape"
    assert tok(c.check_index, ent, lambda s: b"../../x", {"s": 7}) == "symlink_escape"
    assert c.check_index(ent, lambda s: b"a.txt", {"s": 5}) == ["symlink_added"]


def test_index_modes_sizes():
    assert tok(c.check_index, [E("000000", "160000", "s", "A", "m")], lambda s: b"", {"s": 0}) == "gitlink"
    assert tok(c.check_index, [E("160000", "000000", "s", "D", "m")], lambda s: b"", {}) == "gitlink"
    assert tok(c.check_index, [E("000000", "100664", "s", "A", "m")], lambda s: b"", {"s": 1}) == "special_file"
    assert tok(c.check_index, [E("100644", "100644", "s", "U", "m")], lambda s: b"", {"s": 1}) == "special_file"
    assert tok(c.check_index, [E("0", "100644", "s", "A", "m")], lambda s: b"", {"s": (1 << 20) + 1}) == "too_large_file"
    many = [E("0", "100644", f"s{i}", "A", f"f{i}") for i in range(6)]
    assert tok(c.check_index, many, lambda s: b"", {f"s{i}": 900000 for i in range(6)}) == "too_large_diff"
    assert tok(c.check_index, [E("0", "100644", "s", "A", "m")], lambda s: b"", {}) == "too_large_file"  # unknown size


def test_flags():
    def f(path, blob=b"x", letter="A"):
        return c.check_index([E("0", "100644", "s", letter, path)], lambda s: blob, {"s": len(blob)})
    assert f("pkg/package.json") == ["deps_changed"]
    assert f("requirements-dev.txt") == ["deps_changed"]
    assert f("Cargo.lock") == ["deps_changed"]
    assert f("a/.npmrc") == ["dep_config_changed"]
    assert f("x.pth") == ["dep_config_changed"]
    assert f(".pre-commit-config.yaml") == ["dep_config_changed"]
    assert f(".devcontainer/devcontainer.json") == ["dep_config_changed"]
    assert f("renovate.json") == ["dep_config_changed"]
    assert f("AGENTS.md") == ["conventions_changed"]
    assert f(".github/copilot-instructions.md") == ["conventions_changed"]
    assert f("sub/.gitattributes") == ["gitattributes_changed"]
    assert f("img.png", b"\0\1") == ["binary_added"]
    assert f("img.png", b"\0\1", "M") == []
    assert f("src/a.py") == []


def test_secret_found():
    assert not c.secret_found(["hello"], [])
    assert c.secret_found(["k = ghp_" + "a" * 36], [])
    key = "sk-test-0123456789abcdef"
    for form in _forms(key):
        assert c.secret_found(["x"], [b"..." + form + b"..."], key)
    assert not c.secret_found(["x"], [b"zzz"], key)
    assert c.secret_found(["ok " + key], [], key)
    assert c.added_lines(b"+++ b/a\n+one\n two\n-gone\n+two") == ["++ b/a", "one", "two"]
    assert c.secret_found(c.added_lines(b"+++ b/a\n+++ ghp_" + b"a" * 36), [])  # an added line that starts with "++"


def test_read_nofollow(tmp_path):
    src = tmp_path / "src"
    (src / ".ai").mkdir(parents=True)
    (src / ".ai" / "summary.md").write_text("hello world")
    assert c.read_nofollow(str(src), "summary.md", 5) == "hello"
    assert c.read_nofollow(str(src), "none.txt", 5) is None
    (tmp_path / "secret").write_text("S")
    os.symlink(tmp_path / "secret", src / ".ai" / "test-output.txt")
    assert c.read_nofollow(str(src), "test-output.txt", 100) is None
    os.mkfifo(src / ".ai" / "fifo")
    assert c.read_nofollow(str(src), "fifo", 100) is None
    other = tmp_path / "o"
    (other / "real").mkdir(parents=True)
    (other / "real" / "summary.md").write_text("X")
    os.symlink(other / "real", tmp_path / "src2")  # src itself a symlink
    assert c.read_nofollow(str(tmp_path / "src2"), "summary.md", 9) is None
    d2 = tmp_path / "s3"
    d2.mkdir()
    os.symlink(other / "real", d2 / ".ai")  # .ai a symlink
    assert c.read_nofollow(str(d2), "summary.md", 9) is None


def test_conventions(tmp_path):
    assert c.read_conventions(str(tmp_path)) is None
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "copilot-instructions.md").write_text("cop")
    assert c.read_conventions(str(tmp_path)) == "cop"
    (tmp_path / "CLAUDE.md").write_text("cl")
    assert c.read_conventions(str(tmp_path)) == "cl"
    (tmp_path / "AGENTS.md").symlink_to("/etc/hosts")
    assert c.read_conventions(str(tmp_path)) == "cl"
    (tmp_path / "CLAUDE.md").write_text("x" * 20000)
    assert len(c.read_conventions(str(tmp_path))) == 16384


def test_summary():
    s = c.parse_summary("title: Fix it\ntest_command: pytest -q\ntest_result: passed\n\n- did\n")
    assert s == {"title": "Fix it", "test_command": "pytest -q", "test_result": "passed", "body": "- did"}
    assert c.parse_summary(None)["test_result"] == "unknown"
    assert c.parse_summary("garbage")["test_result"] == "unknown"
    assert c.parse_summary("title: " + "a" * 100 + "\ntest_command: x\ntest_result: failed\n\nb")["title"] == "a" * 72
    assert c.clean_title("a‮b​c") == "abc"
    assert c.output_tail("\n".join(map(str, range(100)))).splitlines()[0] == "60"
    assert len(c.output_tail("x" * 9000)) == 3000
