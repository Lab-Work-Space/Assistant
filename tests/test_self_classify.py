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
