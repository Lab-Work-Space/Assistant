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
