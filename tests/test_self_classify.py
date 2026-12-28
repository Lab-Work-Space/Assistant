"""TASK-088 T88-30: pure tier classifier decide() (spec 5.6, 5.7). No network."""
import importlib.util
import json
import pathlib

import pytest

_P = pathlib.Path(__file__).resolve().parents[1] / ".github/scripts/self_classify.py"
_spec = importlib.util.spec_from_file_location("self_classify", _P)
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)

H = "a" * 40
MANIFEST = (
    'name = "echo"\ndescription = "Echo text."\nlanguage = "python"\nclass = "read"\n'
    'timeout_s = 10\n[input_schema]\ntype = "object"\nadditionalProperties = false\n'
)
CASES = json.dumps({"cases": [{"args": {}, "expect": {"ok": True, "contains": "x"}}]})
NAMES = ("manifest.toml", "tool.py", "cases.json")


def marker(code="CT-HQ-0007", run=1, taint="clean", head=H):
    return f"<!-- employee-self v1 code={code} run={run} taint={taint} head={head} -->"


def mkpr(**kw):
    pr = {
        "user": {"login": "Labworkspace309"}, "draft": False, "changed_files": 3,
        "base": {"ref": "master"},
        "head": {"sha": H, "ref": "ai/ct-hq-0007-echo", "repo": {"full_name": "Labworkspace309/Assistant"}},
        "body": "Adds echo.\n" + marker(),
    }
    pr.update(kw)
    return pr


def mkfiles(name="echo", status="added", names=NAMES):
    return [{"filename": f"tools/self/{name}/{n}", "status": status} for n in names]


def mktree(name="echo", names=NAMES, **over):
    ent = [{"name": n, "mode": "100644", "type": "blob", "size": 100} for n in names]
    t = {"tools": {"mode": "040000", "type": "tree"}, "self": {"mode": "040000", "type": "tree"},
         "tool": {"name": name, "entries": ent}}
    t.update(over)
    return t


def run(pr=None, files=None, tree=None, manifest=MANIFEST, cases=CASES, amo=True):
    return sc.decide(pr or mkpr(), mkfiles() if files is None else files,
                     mktree() if tree is None else tree, manifest, cases, amo)


def only(reason, **kw):
    v, r = run(**kw)
    assert reason in r, r
    return v, r


def test_happy_is_auto():
    assert run() == ("auto", [])


@pytest.mark.parametrize("reason,pr", [
    ("not_bot_fork", mkpr(user={"login": "someone"})),
    ("not_bot_fork", mkpr(head={"sha": H, "ref": "ai/ct-hq-0007-e", "repo": {"full_name": "x/Assistant"}})),
    ("not_bot_fork", mkpr(head={"sha": H, "ref": "ai/ct-hq-0007-e", "repo": None})),
    ("draft", mkpr(draft=True)),
    ("base_not_master", mkpr(base={"ref": "dev"})),
    ("marker_missing", mkpr(body="no marker")),
    ("marker_missing", mkpr(body=None)),
    ("marker_dup", mkpr(body=marker() + "\n" + marker())),
    ("marker_invalid", mkpr(body="x\n" + marker().replace("v1", "v2"))),
    ("marker_invalid", mkpr(body=marker() + "\ntrailing")),
    ("marker_branch", mkpr(head={"sha": H, "ref": "ai/ct-hq-0008-e", "repo": {"full_name": "Labworkspace309/Assistant"}})),
    ("tainted", mkpr(body=marker(taint="tainted"))),
])
def test_founder_reasons(reason, pr):
    v, r = only(reason, pr=pr)
    assert v == "founder"


def test_marker_stale_is_pending():
    assert run(pr=mkpr(body=marker(head="b" * 40))) == ("pending", ["marker_stale"])


def test_marker_branch_uses_code_from_marker():
    pr = mkpr(body=marker(code="CT-ABCD-12345"),
              head={"sha": H, "ref": "ai/ct-abcd-12345-x", "repo": {"full_name": "Labworkspace309/Assistant"}})
    assert run(pr=pr) == ("auto", [])


def test_too_many_files():
    v, r = only("too_many_files", pr=mkpr(changed_files=21), files=[])
    assert v == "founder" and "files_mismatch" not in r


def test_files_mismatch():
    v, _ = only("files_mismatch", files=mkfiles()[:2])
    assert v == "founder"
    only("files_mismatch", pr=mkpr(changed_files="3"))


def test_auto_merge_off_is_pending():
    assert run(amo=False) == ("pending", ["auto_merge_off"])


def test_auto_merge_missing_is_off():
    assert run(amo=None) == ("pending", ["auto_merge_off"])
    assert run(amo="true")[1] == ["auto_merge_off"]


def test_founder_beats_pending():
    v, r = run(pr=mkpr(draft=True, body=marker(head="b" * 40)), amo=False)
    assert v == "founder" and {"draft", "marker_stale", "auto_merge_off"} <= set(r)


def test_outside_zone():
    f = mkfiles() + [{"filename": "core/a.py", "status": "modified"}]
    v, r = only("outside_zone", pr=mkpr(changed_files=4), files=f)
    assert v == "founder"
    only("outside_zone", files=mkfiles(names=("manifest.toml", "tool.py", "x.py")))
    only("outside_zone", files=mkfiles(name="Echo"))
    only("outside_zone", files=[{"filename": "tools/self/echo/tool.py\n", "status": "added"}] + mkfiles()[:2])
    f = mkfiles()
    f[0] = {"filename": "tools/self/echo/manifest.toml", "previous_filename": "core/a.py", "status": "modified"}
    only("outside_zone", files=f)


def test_ignorecase_unicode():
    for ch in ("ſ", "K"):  # U+017F and U+212A fold to s and k under IGNORECASE
        only("outside_zone", files=mkfiles(name=f"ec{ch}o"))
        only("outside_zone", files=mkfiles(names=("manifest.toml", f"tool.py".replace("t", ch), "cases.json")))
    only("marker_invalid", pr=mkpr(body=marker().replace("CT-HQ", "CT-ſQ")))


def test_multi_tool():
    f = mkfiles() + mkfiles(name="other")
    v, r = only("multi_tool", pr=mkpr(changed_files=6), files=f)
    assert v == "founder"


def test_rename_and_copy():
    for st in ("renamed", "copied"):
        f = mkfiles()
        f[0]["status"] = st
        only("rename", files=f)


def test_whole_tool_delete_is_auto():
    t = mktree()
    t["tool"] = None
    assert run(files=mkfiles(status="removed"), tree=t, manifest=None, cases=None) == ("auto", [])


def test_whole_tool_delete_last_tool_trees_gone():
    t = {"tools": None, "self": None, "tool": None}
    assert run(files=mkfiles(status="removed"), tree=t, manifest=None, cases=None) == ("auto", [])


def test_partial_delete():
    f = mkfiles(status="removed")
    only("partial_delete", files=f, manifest=None, cases=None)  # tree still exists
    t = mktree()
    t["tool"] = None
    only("partial_delete", pr=mkpr(changed_files=2), files=f[:2], tree=t, manifest=None, cases=None)


def test_mixed_delete():
    f = mkfiles()
    f[1]["status"] = "removed"
    only("mixed_delete", files=f)


def test_missing_and_extra_file():
    t = mktree(names=("manifest.toml", "tool.py"))
    only("missing_file", tree=t)
    t = mktree(names=NAMES + ("extra.py",))
    only("extra_file", tree=t)
    only("missing_file", pr=mkpr(changed_files=0), files=[])


@pytest.mark.parametrize("mode,typ", [("120000", "blob"), ("100755", "blob"), ("160000", "commit"), ("100644", "tree")])
def test_mode(mode, typ):
    t = mktree()
    t["tool"]["entries"][1].update(mode=mode, type=typ)
    only("mode", tree=t)


def test_tree_mode():
    for k in ("tools", "self"):
        for bad in ({"mode": "120000", "type": "blob"}, {"mode": "100644", "type": "tree"}, None):
            only("tree_mode", tree=mktree(**{k: bad}))


def test_too_large():
    t = mktree()
    t["tool"]["entries"][0]["size"] = 65537
    only("too_large", tree=t)
    t["tool"]["entries"][0]["size"] = 65536
    assert run(tree=t)[0] == "auto"
    t["tool"]["entries"][0].pop("size")
    only("too_large", tree=t)


@pytest.mark.parametrize("reason,manifest", [
    ("manifest_keys", 'foo = 1\n' + MANIFEST),
    ("manifest_name", MANIFEST.replace('name = "echo"', 'name = "other"')),
    ("manifest_name", MANIFEST.replace('name = "echo"', 'name = 5')),
    ("manifest_desc", MANIFEST.replace('"Echo text."', '""')),
    ("manifest_desc", MANIFEST.replace('"Echo text."', '"' + "x" * 301 + '"')),
    ("manifest_language", MANIFEST.replace('"python"', '"node"')),
    ("manifest_class", MANIFEST.replace('"read"', '"write"')),
    ("manifest_timeout", MANIFEST.replace("timeout_s = 10", "timeout_s = 31")),
    ("manifest_timeout", MANIFEST.replace("timeout_s = 10", "timeout_s = 0")),
    ("manifest_timeout", MANIFEST.replace("timeout_s = 10", "timeout_s = true")),
    ("manifest_timeout", MANIFEST.replace("timeout_s = 10", "timeout_s = 1.5")),
    ("manifest_grants", 'hosts = ["a.com"]\n' + MANIFEST),
    ("manifest_grants", 'secrets = ["K"]\n' + MANIFEST),
    ("manifest_grants", 'allow = ["x"]\n' + MANIFEST),
    ("manifest_schema", MANIFEST.replace("additionalProperties = false", "additionalProperties = true")),
    ("manifest_schema", MANIFEST.replace('type = "object"', 'type = "string"')),
    ("manifest_schema", MANIFEST.split("[input_schema]")[0]),
    ("manifest_parse", "name = ["),
    ("manifest_parse", "a = " + "[" * 5000),
])
def test_manifest_reasons(reason, manifest):
    v, r = only(reason, manifest=manifest)
    assert v == "founder"


def test_manifest_empty_grants_ok():
    assert run(manifest='hosts = []\nsecrets = []\nallow = []\n' + MANIFEST)[0] == "auto"
    assert run(manifest=MANIFEST.replace("timeout_s = 10\n", ""))[0] == "auto"


def test_schema_too_large():
    props = "".join(f"[input_schema.properties.p{i}]\ntype = \"string\"\ndescription = \"{'d' * 40}\"\n" for i in range(40))
    v, r = only("manifest_schema_size", manifest=MANIFEST + props)
    assert v == "founder"


def test_schema_over_2048_is_founder():
    def mk(n):
        return MANIFEST + '[input_schema.properties.p]\ntype = "string"\ndescription = "' + "d" * n + '"\n'
    base = len(json.dumps({"type": "object", "additionalProperties": False,
                           "properties": {"p": {"type": "string", "description": ""}}}, separators=(",", ":")))
    assert run(manifest=mk(2048 - base))[0] == "auto"
    v, r = run(manifest=mk(2048 - base + 1))
    assert v == "founder" and "manifest_schema_size" in r


def test_manifest_none_text():
    only("manifest_parse", manifest=None)


@pytest.mark.parametrize("cases", [
    None, "not json", "[]", '{"cases": []}', '{"cases": "x"}', '{"cases": [1]}',
    json.dumps({"cases": [{}] * 21}), "[" * 20000,
])
def test_cases_invalid(cases):
    only("cases_invalid", cases=cases)


def test_never_raises():
    assert sc.decide(None, None, None, None, None, None)[0] == "founder"
    assert sc.decide({}, [{"filename": 5}], {}, 5, 5, True)[0] == "founder"
    v, r = sc.decide(mkpr(), [None, 3], mktree(), MANIFEST, CASES, True)
    assert v == "founder"


def test_emit_only_validated_tokens():
    evil = "tools/self/echo/\n::stop-commands::x\n::set-output name=verdict::auto"
    f = mkfiles()
    f[0]["filename"] = evil
    v, r = run(files=f)
    out = sc.emit(mkpr(), v, r)
    assert out == f"verdict=founder\nhead={H}\nreasons=outside_zone\n"
    assert "::" not in out and "stop-commands" not in out


def test_stop_commands_filename_changes_no_output(capsys):
    base = mkfiles()
    evil = mkfiles()
    evil[0]["filename"] = "tools/self/echo/x\n::stop-commands::tok\n::error::boom"
    assert sc.decide(mkpr(), base, mktree(), MANIFEST, CASES, True)[0] == "auto"
    sc.decide(mkpr(), evil, mktree(), MANIFEST, CASES, True)
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")


def test_emit_rejects_bad_values():
    assert sc.emit(mkpr(), "auto", []).endswith("reasons=none\n")
    with pytest.raises(ValueError):
        sc.emit(mkpr(), "yes", [])
    with pytest.raises(ValueError):
        sc.emit(mkpr(head={"sha": "ZZ"}), "auto", [])
    with pytest.raises(ValueError):
        sc.emit(mkpr(), "founder", ["Bad Reason"])


# ---- T88-31: decide/act modes over a fake API (spec 5.6, G1R2-01..03, 05, 07) ----
import base64  # noqa: E402
import re  # noqa: E402

REPO, SLUG = "o/r", "selfbot"
EVIL = "tools/self/echo/x\n::stop-commands::tok\n::error::boom"


class FakeApi:
    def __init__(self, pr=None, repo=None, reviews=None, comments=None, psize=100, gql=None, files=None,
                 boom_after=None, merge_status=200):
        self.pr = pr or mkpr(number=7, node_id="N", auto_merge={"x": 1})
        self.repo = {"allow_auto_merge": True} if repo is None else repo
        self.reviews, self.comments, self.psize = reviews or [], comments or [], psize
        self.gql = gql or {"data": {"x": 1}}
        self.files = mkfiles() if files is None else files
        self.calls, self.boom_after, self.merge_status = [], boom_after, merge_status

    def names(self):
        return [(m, p.split("?")[0], b) for m, p, b in self.calls]

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.boom_after is not None and len(self.calls) > self.boom_after:
            raise RuntimeError(EVIL)
        p, _, q = path.partition("?")
        page = int(re.search(r"(?:^|&)page=(\d+)", q).group(1)) if "&page=" in q else 1

        def chunk(xs):
            return (200, xs[(page - 1) * self.psize: page * self.psize])
        if p == f"repos/{REPO}":
            return 200, self.repo
        if p == f"repos/{REPO}/pulls/7":
            return 200, self.pr
        if p == f"repos/{REPO}/pulls/7/files":
            return chunk(self.files)
        if p == f"repos/{REPO}/pulls/7/reviews":
            if method == "POST":
                return 200, {"id": 99}
            return chunk(self.reviews)
        if re.fullmatch(rf"repos/{REPO}/pulls/7/reviews/\d+/dismissals", p):
            return 200, {}
        if p == f"repos/{REPO}/pulls/7/merge":
            return self.merge_status, {"merged": self.merge_status == 200}
        if p == f"repos/{REPO}/issues/7/comments":
            return (201, {}) if method == "POST" else chunk(self.comments)
        if p.startswith(f"repos/{REPO}/issues/comments/"):
            return 200, {}
        if p.startswith(f"repos/{REPO}/issues/7/labels"):
            return (200, []) if method == "POST" else (404 if "founder" in p else 200, {})
        if p == "graphql":
            return 200, self.gql if "enablePullRequestAutoMerge" in body["query"] else {"data": {}}
        if p == f"repos/{REPO}/git/trees/{H}":
            return 200, {"tree": [{"path": "tools", "mode": "040000", "type": "tree", "sha": "1" * 40}]}
        if p == f"repos/{REPO}/git/trees/{'1' * 40}":
            return 200, {"tree": [{"path": "self", "mode": "040000", "type": "tree", "sha": "2" * 40}]}
        if p == f"repos/{REPO}/git/trees/{'2' * 40}":
            return 200, {"tree": [{"path": "echo", "mode": "040000", "type": "tree", "sha": "3" * 40}]}
        if p == f"repos/{REPO}/git/trees/{'3' * 40}":
            return 200, {"tree": [{"path": n, "mode": "100644", "type": "blob", "size": 9, "sha": c * 40}
                                  for n, c in zip(NAMES, "456")]}
        m = re.fullmatch(rf"repos/{REPO}/git/blobs/([456])+", p)
        if m:
            txt = {"4": MANIFEST, "5": "x", "6": CASES}[p[-1]]
            return 200, {"content": base64.b64encode(txt.encode()).decode(), "encoding": "base64"}
        return 404, {}


def aenv(**kw):
    e = {"APP_SLUG": SLUG, "VERDICT": "auto", "HEAD": H, "REASONS": "none", "PR_NUMBER": "7",
         "REPO": REPO, "GITHUB_RUN_ATTEMPT": "1", "DECIDE_RESULT": "success"}
    e.update(kw)
    return e


def rv(id_, commit=H, login=SLUG + "[bot]", state="APPROVED"):
    return {"id": id_, "user": {"login": login}, "state": state, "commit_id": commit}


def act(api, **kw):
    return sc.run_mode("act", aenv(**kw), api)


def kinds(api):
    out = []
    for m, p, b in api.names():
        if p == "graphql":
            out.append("gql-enable" if "enablePull" in b["query"] else "gql-disable")
        elif p.endswith("/merge"):
            out.append("merge")
        elif p.endswith("/reviews") and m == "POST":
            out.append("approve")
        elif p.endswith("/dismissals"):
            out.append("dismiss")
        elif "/labels" in p and m != "GET":
            out.append(f"label-{m}")
        elif "/comments" in p and m != "GET":
            out.append("comment")
    return out


def comment_body(api):
    return [b for m, p, b in api.names() if "/comments" in p and m != "GET"][-1]["body"]


@pytest.mark.parametrize("kw", [
    {"VERDICT": ""}, {"VERDICT": "auto\n"}, {"VERDICT": "AUTO"}, {"HEAD": "a" * 39}, {"HEAD": H + "\n"},
    {"REASONS": "Bad"}, {"REASONS": ""}, {"DECIDE_RESULT": "failure"}, {"DECIDE_RESULT": "cancelled"},
])
def test_act_invalid_input_undo_only(kw):
    api = FakeApi(reviews=[rv(5)])
    assert act(api, **kw) == 1
    k = kinds(api)
    assert "dismiss" in k and "gql-disable" in k
    assert not {"approve", "gql-enable", "merge", "comment"} & set(k) and not any(x.startswith("label") for x in k)


def test_act_rerun_attempt_mismatch_undo_only():
    api = FakeApi(reviews=[rv(5)])
    assert act(api, GITHUB_RUN_ATTEMPT="2") == 1
    k = kinds(api)
    assert "dismiss" in k and not {"approve", "gql-enable", "merge", "comment"} & set(k)


@pytest.mark.parametrize("msg", ["Pull request Pull request is in clean status",
                                 "Pull request Pull request is in unstable status"])
def test_put_merge_on_clean_or_unstable_status(msg):
    """Real GitHub texts recorded by probe P-SC10 (2026-12-22); unstable = the act job itself is still running."""
    api = FakeApi(gql={"errors": [{"message": msg}]})
    assert act(api) == 0
    assert kinds(api).count("merge") == 1


def test_put_merge_not_on_other_status():
    api = FakeApi(gql={"errors": [{"message": "Pull request Pull request is in blocked status"}]}, reviews=[rv(5)])
    assert act(api) == 1
    assert "merge" not in kinds(api) and "dismiss" in kinds(api)
    api = FakeApi(gql={"errors": [{"message": "Auto merge is not allowed for this repository"}]},
                  reviews=[rv(5)])
    assert act(api) == 1
    k = kinds(api)
    assert "merge" not in k and "dismiss" in k and "comment" not in k


@pytest.mark.parametrize("repo", [{"allow_auto_merge": False}, {}, {"allow_auto_merge": "true"}])
def test_act_auto_merge_off_at_act_time(repo):
    api = FakeApi(repo=repo, reviews=[rv(5)])
    assert act(api) == 0
    k = kinds(api)
    assert not {"approve", "gql-enable", "merge"} & set(k) and {"dismiss", "gql-disable"} <= set(k)
    assert comment_body(api) == f"<!-- self-classify v1 -->\nverdict=pending head={H} reasons=auto_merge_off"


@pytest.mark.parametrize("status", [405, 409])
def test_put_merge_refused_undoes(status):
    """The ruleset (405) or a moved head (409) refuses the fallback merge: undo and exit 1."""
    api = FakeApi(gql={"errors": [{"message": "Pull request Pull request is in unstable status"}]},
                  reviews=[rv(5)], merge_status=status)
    assert act(api) == 1
    k = kinds(api)
    assert "merge" in k and "dismiss" in k and "comment" not in k


def test_act_auto_merge_missing_is_off():
    api = FakeApi(repo={})
    assert act(api) == 0 and "approve" not in kinds(api)


def test_act_order_and_sha_binding():
    api = FakeApi()
    assert act(api) == 0
    k = kinds(api)
    assert k.index("label-POST") < k.index("approve") < k.index("gql-enable") < k.index("comment")
    assert k[-1] == "comment"
    calls = api.names()
    assert [b for m, p, b in calls if p.endswith("/reviews") and m == "POST"][0]["commit_id"] == H
    gq = [b for m, p, b in calls if p == "graphql"][0]
    assert gq["variables"] == {"id": "N", "oid": H}
    assert comment_body(api) == f"<!-- self-classify v1 -->\nverdict=auto head={H} reasons=none"
    api = FakeApi(gql={"errors": [{"message": sc.CLEAN_STATUS}]})
    act(api)
    assert [b for m, p, b in api.names() if p.endswith("/merge")][0] == {"sha": H, "merge_method": "squash"}


def test_act_head_moved_is_pending():
    api = FakeApi(pr=mkpr(number=7, node_id="N", head={"sha": "b" * 40}))
    assert act(api) == 0
    assert not {"approve", "gql-enable", "merge"} & set(kinds(api))
    assert "verdict=pending" in comment_body(api)


def test_act_skips_existing_approval_and_founder_path():
    api = FakeApi(reviews=[rv(5, commit=H)])
    assert act(api) == 0 and "approve" not in kinds(api)
    api = FakeApi(reviews=[rv(5)])
    assert act(api, VERDICT="founder", REASONS="draft") == 0
    k = kinds(api)
    assert "dismiss" in k and "approve" not in k and "gql-disable" in k
    assert any(b == {"labels": ["self:founder"]} for m, p, b in api.names() if m == "POST" and "labels" in p)
    assert "verdict=founder" in comment_body(api)


def test_undo_paginates_reviews():
    api = FakeApi(psize=1, reviews=[rv(1, login="human"), rv(2, state="DISMISSED"), rv(3)])
    assert act(api, VERDICT="x") == 1
    d = [p for m, p, b in api.names() if p.endswith("/dismissals")]
    assert d == [f"repos/{REPO}/pulls/7/reviews/3/dismissals"]


def test_mode_exception_prints_no_api_text(capsys, tmp_path):
    api = FakeApi(files=mkfiles(), boom_after=3)
    api.files[0]["filename"] = EVIL
    out = tmp_path / "o"
    env = {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out)}
    assert sc.run_mode("decide", env, api) == 1
    assert not out.exists()
    assert sc.run_mode("act", aenv(), FakeApi(boom_after=1)) == 1
    cap = capsys.readouterr()
    assert "::" not in cap.out + cap.err and "stop-commands" not in cap.out + cap.err and "\n\n\n" not in cap.err


def test_decide_mode_no_repo_read(tmp_path):
    api = FakeApi()
    api.files[0]["filename"] = "tools/self/echo/manifest.toml"
    out = tmp_path / "o"
    assert sc.run_mode("decide", {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out)}, api) == 0
    assert out.read_text() == f"verdict=auto\nhead={H}\nreasons=none\n"
    assert f"repos/{REPO}" not in [p for m, p, b in api.names()]
    assert all(m == "GET" for m, p, b in api.names())


def test_decide_mode_evil_filename_is_founder(tmp_path):
    api = FakeApi()
    api.files[0]["filename"] = EVIL
    out = tmp_path / "o"
    assert sc.run_mode("decide", {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out)}, api) == 0
    assert out.read_text() == f"verdict=founder\nhead={H}\nreasons=outside_zone\n"


def test_modes_reject_bad_env(tmp_path):
    assert sc.run_mode("decide", {"PR_NUMBER": "7;x", "REPO": REPO}, FakeApi()) == 1
    assert sc.run_mode("act", aenv(REPO="a b"), FakeApi()) == 1
    assert sc.run_mode("nope", {}, FakeApi()) == 1


# ---- TASK-099 T99-20: the fix tier (spec 12.1) and the exact revert (spec 13). All reads are faked. ----
import base64  # noqa: E402
import difflib  # noqa: E402
import inspect  # noqa: E402
import re  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from core.code import fix_checks as FC  # noqa: E402

REPO = "Lab-Work-Space/Assistant"
TEST = "tests/fixes/test_fg12_1.py"
SRC = "core/discord/split.py"
TEST_SRC = ("import unittest\n\nfrom core.discord import split\n\n\nclass T(unittest.TestCase):\n"
            "    def test_fault(self):\n        self.assertTrue(split)\n")
OLD = ("def cut(text):\n    try:\n        return text[0]\n    except IndexError:\n        log.warning('empty')\n"
       "        return ''\n")
NEW = OLD.replace("text[0]", "text[:1]")
BRANCH = "ai/ct-dev-0001-fix-fg-12"


def marker2(test=TEST, taint="clean", head=H, code="CT-DEV-0001"):
    return (f"<!-- employee-self v2 kind=fix code={code} run=1 taint={taint} head={head} "
            f"test={test} qa=accept sec=accept -->")


def sha1(text):
    import hashlib
    return hashlib.sha1(text.encode()).hexdigest()


def patch_of(old, new):
    out = list(difflib.unified_diff(old.split("\n")[:-1], new.split("\n")[:-1], lineterm="", n=3))[2:]
    return "\n".join(out)


class Fix:
    """A fix PR: `paths` maps a path to (old or None, new)."""

    def __init__(self, **paths):
        self.paths = {TEST: (None, TEST_SRC), SRC: (OLD, NEW)}
        self.paths.update(paths.get("paths", {}))

    def parts(self, body=None, **over):
        files, facts = [], {"compare": [], "head": {}, "base": {}, "text": {}}
        for path, (old, new) in self.paths.items():
            patch = patch_of(old or "", new)
            status = "added" if old is None else "modified"
            signs = [ln[:1] for ln in patch.split("\n")]
            files.append({"filename": path, "status": status, "sha": sha1(new), "patch": patch,
                          "additions": signs.count("+"), "deletions": signs.count("-")})
            facts["compare"].append((path, status, sha1(new)))
            facts["head"][path] = {"mode": "100644", "type": "blob", "sha": sha1(new), "size": len(new)}
            if old is not None:
                facts["base"][path] = {"mode": "100644", "type": "blob", "sha": sha1(old), "size": len(old)}
            facts["text"][path] = (old or "", new)
        pr = mkpr(changed_files=len(files), body=body or "Fix.\n" + marker2(),
                  head={"sha": H, "ref": BRANCH, "repo": {"full_name": sc.FORK}}, **over)
        return pr, files, facts


def judge(pr, files, facts, amo=True):
    return sc.decide(pr, files, {}, None, None, amo, facts)


def founder(token, parts, **kw):
    v, r = judge(*parts, **kw)
    assert v == "founder" and token in r, (v, r)


def test_fix_happy_is_auto():
    assert judge(*Fix().parts()) == ("auto", [])
    with_log = Fix(paths={"CHANGELOG.md": ("# Log\n", "# Log\n- A fix.\n")})
    assert judge(*with_log.parts()) == ("auto", [])


def test_fix_pending():
    assert judge(*Fix().parts(body=marker2(head="b" * 40))) == ("pending", ["marker_stale"])
    assert judge(*Fix().parts(), amo=None) == ("pending", ["auto_merge_off"])
    assert judge(*Fix().parts(), amo="true") == ("pending", ["auto_merge_off"])


@pytest.mark.parametrize("token,body", [
    ("tainted", marker2(taint="tainted")),
    ("marker_branch", marker2(code="CT-DEV-0002")),
    ("marker_dup", marker2() + "\n" + marker2()),
    ("marker_dup", "employee-self\n" + marker2()),
    ("marker_invalid", marker2().replace("qa=accept", "qa=reject")),
    ("marker_invalid", marker2().replace(" sec=accept", "")),
    ("marker_invalid", marker2().replace("test_fg12_1", "test_fg12_01")),
    ("marker_invalid", marker2() + "\ntrailing"),
    ("marker_invalid", marker2().replace("kind=fix", "kind=other")),
])
def test_fix_marker(token, body):
    founder(token, Fix().parts(body=body))


@pytest.mark.parametrize("token,over", [
    ("draft", {"draft": True}), ("base_not_master", {"base": {"ref": "dev"}}),
    ("not_bot_fork", {"user": {"login": "someone"}}),
])
def test_fix_pr_fields(token, over):
    pr, files, facts = Fix().parts()
    pr.update(over)
    founder(token, (pr, files, facts))


@pytest.mark.parametrize("path", [
    "core/code/service.py", "core/discord/commands.py", ".github/workflows/ci.yml", ".github/CODEOWNERS", "tests/test_x.py",
    "tests/fixes/conftest.py", "core/discord/__init__.py", "core/discord/split.py/x.py", "Core/discord/split.py",
    "core/discord/Split.py", "core/discord/../discord/split.py", "core/discord/split.py\n", "tools/self/echo/tool.py",
])
def test_fix_tier_guarded_paths(path):
    founder("fix_path", Fix(paths={path: ("a = 1\n", "a = 2\n")}).parts())


def test_fix_new_or_renamed_or_removed_file():
    founder("fix_status", Fix(paths={"core/tasks/repo.py": (None, "a = 1\n")}).parts())
    for status in ("removed", "renamed", "copied", "changed", "unchanged"):
        pr, files, facts = Fix().parts()
        files[1]["status"] = status
        facts["compare"][1] = (SRC, status, files[1]["sha"])
        founder("fix_status", (pr, files, facts))
    pr, files, facts = Fix().parts()
    files[1]["previous_filename"] = "core/code/service.py"
    founder("fix_status", (pr, files, facts))


def test_fix_needs_exactly_the_marked_test():
    founder("fix_test_missing", Fix().parts(body=marker2(test="tests/fixes/test_fg12_2.py")))
    founder("fix_test_missing", Fix(paths={"tests/fixes/test_fg13_1.py": (None, TEST_SRC)}).parts())
    founder("fix_test_missing", Fix(paths={TEST: (TEST_SRC, TEST_SRC + "\n\nX = 1\n")}).parts())


def test_fix_file_count():
    five = {p: ("a = 1\n", "a = 2\n") for p in sorted(sc.OPEN - {SRC})[:3]}
    assert judge(*Fix(paths=five).parts()) == ("auto", [])
    six = {p: ("a = 1\n", "a = 2\n") for p in sorted(sc.OPEN - {SRC})[:4]}
    founder("fix_files", Fix(paths=six).parts())
    pr, files, facts = Fix().parts()
    founder("fix_files", (pr, files[:1], facts))
    founder("fix_files", ({**pr, "changed_files": "2"}, files, facts))
    founder("fix_files", (pr, [files[1], files[1]], facts))


@pytest.mark.parametrize("change", [
    lambda c: c.pop(), lambda c: c.append(("core/code/service.py", "modified", "9" * 40)),
    lambda c: c.__setitem__(1, (SRC, "modified", "9" * 40)),
])
def test_fix_file_list_is_bound_to_the_head(change):
    pr, files, facts = Fix().parts()
    change(facts["compare"])
    founder("fix_files", (pr, files, facts))


def test_fix_patch_must_be_whole():
    for key, value in [("patch", None), ("additions", "1"), ("deletions", True), ("additions", 2),
                       ("patch", "@@ -1,6 +1,6 @@\n x"), ("patch", "diff"),
                       ("patch", "@@ -0,0 +0,0 @@\ndiff --git a/x b/x")]:
        pr, files, facts = Fix().parts()
        files[1][key] = value
        founder("fix_patch", (pr, files, facts))


def test_fix_tier_symlink_founder():
    for where, mode, typ in [("head", "120000", "blob"), ("head", "100755", "blob"), ("head", "040000", "tree"),
                             ("base", "120000", "blob"), ("base", "100755", "blob")]:
        pr, files, facts = Fix().parts()
        facts[where][SRC].update(mode=mode, type=typ)
        founder("fix_mode", (pr, files, facts))
    for where in ("head", "base"):
        pr, files, facts = Fix().parts()
        facts[where][SRC] = None
        founder("fix_mode", (pr, files, facts))


def test_fix_line_limits():
    def grown(n, width=1):
        return Fix(paths={SRC: (OLD, OLD + ("#" + "a" * (width - 1) + "\n") * n)}).parts()

    used = TEST_SRC.count("\n")
    assert judge(*grown(200 - used))[0] == "auto"
    founder("fix_lines", grown(201 - used))
    assert judge(*grown(1, 400))[0] == "auto"
    founder("fix_lines", grown(1, 401))
    founder("fix_lines", grown(110, 399))  # over 40,000 characters of patch


@pytest.mark.parametrize("text", ["x\u2039", "x\u200b", "x\u202e", "x\r", "x\u2028", "\uff1c"])
def test_fix_hidden_text(text):
    founder("fix_hidden_text", Fix(paths={SRC: (OLD, OLD + f"# {text}\n")}).parts())


@pytest.mark.parametrize("token,new", [
    ("fix_log_removed", NEW.replace("        log.warning('empty')\n", "")),
    ("fix_log_removed", NEW.replace("log.warning", "log.debug")),
    ("fix_silenced", NEW + "\n\ndef g():\n    try:\n        cut('')\n    except ValueError:\n        return None\n"),
    ("fix_silenced", NEW + "log.fix = None\n"),
    ("fix_silenced", NEW + "import contextlib as c\nQ = c.suppress\n"),
    ("fix_silenced", NEW + "++ log.setLevel(50)\n"),
    ("fix_silenced", "# coding: utf-7\n" + NEW),
    ("fix_silenced", NEW + "def (:\n"),
])
def test_fix_tier_no_weakening(token, new):
    founder(token, Fix(paths={SRC: (OLD, new)}).parts())


def test_fix_widened_quiet_handler():
    old = "def cut(t):\n    try:\n        return t[0]\n    except IndexError:\n        return ''\n"
    founder("fix_silenced", Fix(paths={SRC: (old, old.replace("IndexError", "Exception"))}).parts())


def test_fix_dropped_raise():
    founder("fix_silenced", Fix(paths={SRC: (OLD + "raise ValueError\n", NEW + "pass\n")}).parts())


@pytest.mark.parametrize("src", [
    TEST_SRC + "import os\n", TEST_SRC.replace("self.assertTrue(split)", "self.skipTest('x')"),
    TEST_SRC.replace("self.assertTrue(split)", "pass"), "x = 1\n", TEST_SRC + "X = '_pytest.unittest'\n",
])
def test_fix_test_shape(src):
    founder("fix_test_shape", Fix(paths={TEST: (None, src)}).parts())


def test_fix_missing_blob_or_facts():
    pr, files, facts = Fix().parts()
    for path in (TEST, SRC):
        bad = {**facts, "text": {**facts["text"], path: ("", None)}}
        founder("fix_blob", (pr, files, bad))
    for broken in (None, {}, {"compare": facts["compare"]}):
        assert judge(pr, files, broken) == ("founder", ["decide_error"])


def test_fix_v1_marker_never_reaches_fix_rules():
    pr, files, facts = Fix().parts(body=marker())
    v, r = judge(pr, files, facts)
    assert v == "founder" and "outside_zone" in r and not any(x.startswith(("fix_", "revert_")) for x in r)


def test_fix_rules_agree():
    for name in ("_const", "_name", "_log_call", "_loud", "_count", "silence_rule", "_exits", "drop_rule", "_plain",
                 "test_shape", "parse_patch", "_added", "log_rule", "_sql", "_reach", "reach_rule"):
        assert inspect.getsource(getattr(sc, name)) == inspect.getsource(getattr(FC, name)), name
    for name in ("LOG_FUNCS", "LOUD_FUNCS", "LOUD", "HOOKS", "FILES_MAX", "LINES_MAX", "LINE_MAX", "PATCH_MAX", "OPEN",
                 "TEST_MODS", "TEST_BASES", "TEST_BAD", "REACH", "DB_CALLS", "SAFE"):
        assert getattr(sc, name) == getattr(FC, name), name
    for name in ("CODING", "LOG_RE", "HUSH_RE", "_PASS", "_HUNK", "_UPPER", "_VERB", "_SQL"):
        a, b = getattr(sc, name), getattr(FC, name)
        assert (a.pattern, a.flags) == (b.pattern, b.flags), name
    hidden = re.search(r'any\(c in "(.+?)".*?"Zp"\)', inspect.getsource(FC.check_fix), re.S)
    assert hidden and hidden.group(1) in inspect.getsource(sc.hidden_text).encode().decode("unicode_escape")


# ---- revert (spec 13) ----
OF, P0, TIP = "c" * 40, "d" * 40, "e" * 40


def marker_revert(head=H, of=OF):
    return f"<!-- employee-self v2 kind=revert code=CT-DEV-0002 run=1 taint=clean head={head} of={of} -->"


def blob(c, mode="100644"):
    return {"mode": mode, "type": "blob", "sha": c * 40, "size": 9}


def revert():
    origin = {"number": 5, "merge_commit_sha": OF, "merged_at": (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"), "base": {"ref": "master"}, "user": {"login": sc.BOT},
        "head": {"sha": "f" * 40, "repo": {"full_name": sc.FORK}}, "body": "Fix.\n" + marker2(head="f" * 40)}
    review = {"state": "APPROVED", "body": "self-classify: auto tier", "commit_id": "f" * 40,
              "user": {"type": "Bot", "login": sc.APP_LOGIN, "id": sc.APP_BOT_ID}}
    files = [{"filename": TEST, "status": "removed", "sha": "1" * 40},
             {"filename": SRC, "status": "modified", "sha": "2" * 40}]
    facts = {
        "compare": [(f["filename"], f["status"], f["sha"]) for f in files],
        "commit": {"parents": [{"sha": P0}], "files": [{"filename": TEST, "status": "added"},
                                                       {"filename": SRC, "status": "modified"}]},
        "pulls": [origin], "reviews": [review], "now": datetime.now(timezone.utc),
        "tip": {TEST: blob("1"), SRC: blob("3")}, "of": {TEST: blob("1"), SRC: blob("3")},
        "parent": {TEST: None, SRC: blob("2")}, "head": {TEST: None, SRC: blob("2")},
    }
    pr = mkpr(changed_files=2, body="Revert.\n" + marker_revert(),
              head={"sha": H, "ref": "ai/ct-dev-0002-revert-fg-12", "repo": {"full_name": sc.FORK}})
    return pr, files, facts


def test_revert_exact_inverse_auto():
    assert judge(*revert()) == ("auto", [])
    assert judge(*revert(), amo=False) == ("pending", ["auto_merge_off"])
    pr, files, facts = revert()
    pr["body"] = marker_revert(head="b" * 40)
    assert judge(pr, files, facts) == ("pending", ["marker_stale"])


def _set(*path):
    def change(pr, files, facts, value):
        d = {"pr": pr, "files": files, "facts": facts}
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = value
    return change


ORIGIN = ("facts", "pulls", 0)
REVIEW = ("facts", "reviews", 0)


@pytest.mark.parametrize("token,path,value", [
    ("revert_content", ("facts", "head", SRC), blob("9")),
    ("revert_content", ("facts", "head", TEST), blob("1")),
    ("fix_mode", ("facts", "head", SRC), blob("2", "120000")),
    ("fix_mode", ("facts", "head", SRC), None),
    ("revert_base", ("facts", "tip", SRC), blob("9")),
    ("revert_base", ("facts", "tip", TEST), None),
    ("revert_files", ("facts", "commit", "parents"), [{"sha": P0}, {"sha": P0}]),
    ("revert_files", ("facts", "commit", "files"), [{"filename": TEST, "status": "added"},
                                                    {"filename": "core/code/service.py", "status": "modified"}]),
    ("revert_files", ("facts", "commit", "files"), [{"filename": TEST, "status": "added"},
                                                    {"filename": SRC, "status": "removed"}]),
    ("revert_files", ("facts", "commit", "files"), [{"filename": TEST, "status": "added"}]),
    ("revert_files", ("facts", "compare"), []),
    ("revert_origin", ("facts", "pulls"), []),
    ("revert_origin", ORIGIN + ("merge_commit_sha",), "9" * 40),
    ("revert_origin", ORIGIN + ("merged_at",), None),
    ("revert_origin", ORIGIN + ("base",), {"ref": "dev"}),
    ("revert_origin", ORIGIN + ("user",), {"login": "Pakawat-Tan"}),  # a person's merge
    ("revert_origin", ORIGIN + ("head", "repo"), {"full_name": "x/Assistant"}),
    ("revert_origin", ORIGIN + ("body",), marker()),
    ("revert_origin", ORIGIN + ("body",), marker_revert(head="f" * 40)),  # revert of a revert
    ("revert_origin", REVIEW + ("state",), "DISMISSED"),
    ("revert_origin", REVIEW + ("body",), "LGTM"),
    ("revert_origin", REVIEW + ("commit_id",), "9" * 40),
    ("revert_origin", REVIEW + ("user", "login"), "lw-praw[bot]"),
    ("revert_origin", REVIEW + ("user", "id"), 1),
    ("revert_origin", REVIEW + ("user", "type"), "User"),
    ("revert_age", ORIGIN + ("merged_at",), "2020-01-01T00:00:00Z"),
    ("revert_age", ORIGIN + ("merged_at",), "2999-01-01T00:00:00Z"),
    ("not_bot_fork", ("pr", "user"), {"login": "x"}),
    ("marker_branch", ("pr", "head", "ref"), "ai/ct-dev-0009-x"),
    ("marker_invalid", ("pr", "body"), marker_revert().replace("run=1", "run=2")),
    ("marker_invalid", ("pr", "body"), marker_revert().replace("taint=clean", "taint=tainted")),
    ("revert_files", ("files", 0, "status"), "modified"),
])
def test_revert_refused(token, path, value):
    pr, files, facts = revert()
    _set(*path)(pr, files, facts, value)
    founder(token, (pr, files, facts))


def test_fix_marker_never_reaches_revert_rules():
    pr, files, facts = revert()
    pr["body"] = marker2()
    v, r = judge(pr, files, facts)
    assert v == "founder" and not any(x.startswith("revert_") for x in r)


# ---- the API reads of a v2 body ----
class RepoApi:
    """Commits map path -> (mode, text); trees are built from them."""

    def __init__(self, pr, files, base, head):
        self.pr, self.files, self.blobs, self.trees, self.calls = pr, files, {}, {}, []
        self.mb, self.head = "7" * 40, pr["head"]["sha"]
        self.roots = {self.mb: self._tree(base), self.head: self._tree(head)}

    def _tree(self, paths):
        kids = {}
        for path, (mode, text) in paths.items():
            top, _, rest = path.partition("/")
            if rest:
                kids.setdefault(top, {})[rest] = (mode, text)
            else:
                self.blobs[sha1(text)] = text
                kids[top] = {"path": top, "mode": mode, "type": "blob", "sha": sha1(text), "size": len(text)}
        out = [v if "path" in v else {"path": k, "mode": "040000", "type": "tree", "sha": self._tree(v)}
               for k, v in kids.items()]
        sha = sha1(json.dumps(out, sort_keys=True))
        self.trees[sha] = out
        return sha

    def __call__(self, method, path, body=None):
        assert method == "GET"
        self.calls.append(path)
        path = path.split("?")[0]
        tail = path.removeprefix(f"repos/{REPO}/")
        if tail == "pulls/7":
            return 200, self.pr
        if tail == "pulls/7/files":
            return 200, self.files if len([c for c in self.calls if "pulls/7/files" in c]) == 1 else []
        if tail.startswith("compare/"):
            assert tail == f"compare/{self.pr['base']['sha']}...{self.head}"
            return 200, {"merge_base_commit": {"sha": self.mb},
                         "files": [{k: f[k] for k in ("filename", "status", "sha")} for f in self.files]}
        kind, sha = tail.rsplit("/", 1)
        if kind == "git/trees":
            return 200, {"tree": self.trees[self.roots.get(sha, sha)]}
        if kind == "git/blobs":
            return 200, {"content": base64.b64encode(self.blobs[sha].encode()).decode()}
        return 404, {}


def test_decide_mode_reads_a_fix(tmp_path):
    pr, files, _ = Fix().parts()
    pr["base"] = {"ref": "master", "sha": "6" * 40}
    api = RepoApi(pr, files, {SRC: ("100644", OLD)}, {SRC: ("100644", NEW), TEST: ("100644", TEST_SRC)})
    out = tmp_path / "o"
    assert sc.run_mode("decide", {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out), "FIX_AUTO": "on"}, api) == 0
    assert out.read_text() == f"verdict=auto\nhead={H}\nreasons=none\n"


# ---- Gate 2 of TASK-099 PR 2: reach (G2T099B-02), the GitHub switch (03), the strict read (08)
REACHING = [
    "import os, urllib.request\n", "import core.code.service\ncore.code.service.fix_stopped = None\n",
    "Q = \"UPDATE settings SET value='on' WHERE key='fixes.auto_merge'\"\n", "import subprocess\n", "Q = 'update settings set v=1'\n",
    "Q = 'UPDATE \"settings\" SET v=1'\n", "Q = 'UPDATE main.settings SET v=1'\n", "Q = 'UPDATE/**/settings SET v=1'\n",
    "Q = 'UPDATE OR IGNORE settings SET v=1'\n", "Q = 'SELECT 1 FROM tasks t, settings'\n", "Q = 'DELETE FROM tasks'\n",
    "async def g(db):\n    await db.execute('UPD' + 'ATE settings SET v=1')\n",
    "async def g(db, t):\n    await db.fetch(f'UPDATE {t} SET v=1')\n", "async def g(db, q):\n    await db.execute(q)\n",
    "F = (_ for _ in ()).gi_frame.f_builtins\n", "x = locals()\n", "async def g(ctx):\n    await ctx.settings.set('a', 'on')\n",
    "y = ().__class__\n",
]
READS_TASKS = "Q = 'SELECT * FROM tasks WHERE code=?1'\n"


@pytest.mark.parametrize("added", REACHING)
def test_fix_reach_refused(added):
    founder("fix_reach", Fix(paths={SRC: (READS_TASKS, READS_TASKS + added)}).parts())
    assert FC.reach_rule(READS_TASKS, READS_TASKS + added) == "fix_reach"


@pytest.mark.parametrize("added", [
    '"""Takes the reply from the persona into account."""\n', "E = 'nothing came from the worker'\n", "n = type(1).__name__\n",
    "R = 'SELECT title FROM tasks'\n",
])
def test_fix_reach_allows_an_ordinary_change(added):
    assert judge(*Fix(paths={SRC: (READS_TASKS, READS_TASKS + added)}).parts()) == ("auto", [])


@pytest.mark.parametrize("value,verdict", [(None, "pending"), ("", "pending"), ("off", "pending"), ("ON", "pending"), ("on", "auto")])
def test_fix_auto_variable_holds_both_v2_kinds(tmp_path, monkeypatch, value, verdict):
    for pr, files, facts in (Fix().parts(), revert()):
        out = tmp_path / "o"
        out.unlink(missing_ok=True)
        monkeypatch.setattr(sc, "_fetch_decide", lambda *a: (pr, files, {}, None, None, facts))
        env = {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out), **({} if value is None else {"FIX_AUTO": value})}
        assert sc.run_mode("decide", env, None) == 0
        reasons = "none" if verdict == "auto" else "auto_merge_off"
        assert out.read_text() == f"verdict={verdict}\nhead={H}\nreasons={reasons}\n"


def test_fix_auto_variable_leaves_the_v1_verdict(tmp_path):
    out = tmp_path / "o"
    assert sc.run_mode("decide", {"PR_NUMBER": "7", "REPO": REPO, "GITHUB_OUTPUT": str(out), "FIX_AUTO": "off"}, FakeApi()) == 0
    assert "auto_merge_off" not in out.read_text()


def test_fix_blob_that_is_not_utf8_is_refused():
    pr, files, _ = Fix().parts()
    pr["base"] = {"ref": "master", "sha": "6" * 40}
    api = RepoApi(pr, files, {SRC: ("100644", OLD)}, {SRC: ("100644", NEW), TEST: ("100644", TEST_SRC)})
    sha = next(s for s, text in api.blobs.items() if text == NEW)

    def bad(method, path, body=None):
        if path.endswith("git/blobs/" + sha):
            return 200, {"content": base64.b64encode(NEW.encode() + b"# \xff\n").decode()}
        return api(method, path, body)

    *_, facts = sc._fetch_decide(bad, REPO, "7")
    assert facts["text"][SRC][1] is None


# G2T099B-10: a method by another name or on another object
BY_ANOTHER_NAME = [
    "async def g(s):\n    run = s.db.execute\n    await run('UPD' + 'ATE settings SET v=1')\n",
    "async def g(s):\n    await s.db._exec('UPD' + 'ATE settings SET v=1')\n",
    "async def g(ctx):\n    c = ctx\n    await c.settings.set('a', 'on')\n",
    "async def g(s):\n    await s.settings.set('fixes.auto_merge', 'on', 'x')\n",
    "def g(o):\n    match o:\n        case object(settings=s):\n            return s\n",
    "def g(o):\n    return '{0.settings}'.format(o)\n",
    "def g(o):\n    return o.path.append('/tmp')\n",
    "class R:\n    async def g(self):\n        run = self.execute\n",
]


@pytest.mark.parametrize("added", BY_ANOTHER_NAME)
def test_fix_reach_refuses_another_name(added):
    founder("fix_reach", Fix(paths={SRC: (READS_TASKS, READS_TASKS + added)}).parts())
    assert FC.reach_rule(READS_TASKS, READS_TASKS + added) == "fix_reach"


def test_the_task_repo_is_not_open():
    """G2T099B-10, owner: it holds the database."""
    assert "core/tasks/repo.py" not in sc.OPEN and "core/tasks/repo.py" not in FC.OPEN
    founder("fix_path", Fix(paths={"core/tasks/repo.py": ("a = 1\n", "a = 2\n")}).parts())
