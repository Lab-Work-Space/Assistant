import json
import os
import time

import pytest

from core.artifacts import checks as C

SKILL = "---\nname: demo\ndescription: does a thing\n---\nBody text.\n"
TOOL = ('name = "demo"\ndescription = "d"\nlanguage = "python"\nclass = "read"\nhosts = ["api.example.com"]\n'
        'secrets = ["ART_DEMO_TOKEN"]\n[input_schema]\ntype = "object"\nadditionalProperties = false\n')
MCP = 'name = "demo"\ndescription = "d"\nlanguage = "python"\nentry = "server.py"\n'
POLICY = '[tools.ping]\nclass = "read"\n'
H = "--hash=sha256:" + "a" * 64
LOCK = f"requests==2.31.0 {H}\n"
PKG = {"name": "demo", "version": "1.0.0", "dependencies": {"left-pad": "1.3.0"}}
PKGLOCK = {"lockfileVersion": 3, "packages": {
    "": {"name": "demo"},
    "node_modules/left-pad": {"version": "1.3.0", "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz",
                              "integrity": "sha512-abc"}}}
NO_NAMES = frozenset({"DATABASE_PATH"})  # keep unit tests independent of the real config


def put(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return root


def run(root, type_="tool", name="demo", **kw):
    kw.setdefault("core_names", NO_NAMES)
    kw.setdefault("reserved", frozenset())
    return C.check_tree(root, type_, name, **kw)


def good(kind, root):
    if kind == "skill":
        return put(root, {"SKILL.md": SKILL})
    if kind == "tool":
        return put(root, {"manifest.toml": TOOL, "main.py": "print('hi')\n", "requirements.lock": LOCK,
                          "tests/test_a.py": "import unittest\n"})
    if kind == "mcp":
        return put(root, {"server.toml": MCP, "policy.toml": POLICY, "server.py": "import json\n", "requirements.lock": LOCK})
    put(root / "parts/one", {"SKILL.md": SKILL.replace("demo", "one")})
    put(root / "parts/two", {"manifest.toml": TOOL.replace("demo", "two").replace("DEMO", "TWO"), "main.py": "x = 1\n"})
    return put(root, {"plugin.toml": 'name = "demo"\ndescription = "d"\n[[parts]]\ntype = "skill"\nname = "one"\n'
                      'path = "parts/one"\n[[parts]]\ntype = "tool"\nname = "two"\npath = "parts/two"\n'})


@pytest.mark.parametrize("kind", ["skill", "tool", "mcp", "plugin"])
def test_good_tree_passes(tmp_path, kind):
    assert run(good(kind, tmp_path), kind) == []


def test_good_node_mcp(tmp_path):
    put(tmp_path, {"server.toml": MCP.replace("python", "node").replace("server.py", "server.js"), "policy.toml": POLICY,
                   "server.js": "console.log(1)\n", "package.json": json.dumps(PKG), "package-lock.json": json.dumps(PKGLOCK)})
    assert run(tmp_path, "mcp") == []


def test_real_config_names_do_not_break_good_tree(tmp_path):
    assert C.check_tree(good("tool", tmp_path), "tool", "demo", reserved=frozenset()) == []


def first(root, type_="tool", **kw):
    r = run(root, type_, **kw)
    assert r, "tree should be refused"
    return r[0]


# ---- C1 ----
def test_c1_layout_invalid(tmp_path):
    t = good("tool", tmp_path)
    os.remove(t / "manifest.toml")
    assert first(t) == "layout_invalid"


def test_c1_layout_extra_in_skill(tmp_path):
    assert first(put(good("skill", tmp_path), {"x.py": ""}), "skill") == "layout_invalid"


def test_c1_layout_foreign_manifest(tmp_path):
    assert first(put(good("tool", tmp_path), {"server.toml": MCP})) == "layout_invalid"


def test_c1_layout_tool_needs_main(tmp_path):
    t = good("tool", tmp_path)
    os.remove(t / "main.py")
    assert first(t) == "layout_invalid"


@pytest.mark.parametrize("rel", [".git/config", ".env", ".env.local", "a/.npmrc", ".yarnrc.yml", ".pnpmfile.cjs", "pip.conf",
                                 "sub/pip.ini", ".pypirc", "sitecustomize.py", "x/usercustomize.py", "vendor/x.pth", ".NPMRC"])
def test_c1_forbidden_file(tmp_path, rel):
    assert first(put(good("tool", tmp_path), {rel: "x"})) == "forbidden_file"


def test_c1_special_file(tmp_path):
    t = good("tool", tmp_path)
    os.mkfifo(t / "f")
    assert first(t) == "special_file"


@pytest.mark.parametrize("target", ["/etc/hosts", "../outside"])
def test_c1_symlink_escape(tmp_path, target):
    t = good("tool", tmp_path / "c")
    os.symlink(target, t / "l")
    assert first(t) == "symlink_escape"


def test_c1_inside_symlink_ok(tmp_path):
    t = good("tool", tmp_path)
    os.symlink("main.py", t / "alias.py")
    assert run(t) == []


# ---- C2/C3/C4/C5/C6/C11/C15/C17 through the driver ----
def test_c2(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL + "zzz = 1\n")  # key lands in input_schema: still valid JSON schema keyword? no
    (t / "manifest.toml").write_text("zzz = 1\n" + TOOL)
    assert first(t) == "manifest_invalid:zzz"


def test_c3_name_invalid(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace('"demo"', '"Demo-1"', 1).replace("ART_DEMO", "ART_DEMO-1"))
    assert "name_invalid" in run(t, name="Demo-1")


def test_c3_mismatch(tmp_path):
    assert first(good("tool", tmp_path), name="other") == "name_mismatch"


@pytest.mark.parametrize("n", sorted(C.RESERVED))
def test_c3_reserved(tmp_path, n):
    t = good("skill", tmp_path)
    (t / "SKILL.md").write_text(SKILL.replace("demo", n))
    r = run(t, "skill", name=n)
    assert r[0] in ("name_reserved", "name_invalid")  # 'use' and 'art' etc. are valid shapes; 2-char minimum applies
    if len(n) >= 2:
        assert r[0] == "name_reserved"


def test_c3_mcp_dir_reserved(tmp_path):
    assert first(good("tool", tmp_path), reserved={"demo"}) == "name_reserved"


def test_c3_taken(tmp_path):
    assert first(good("tool", tmp_path), taken={"demo"}) == "name_taken"


@pytest.mark.parametrize("cls", ["settings", "payment", "blocked", "bogus"])
def test_c4(tmp_path, cls):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace('"read"', f'"{cls}"'))
    assert first(t) == "class_forbidden"


def test_c4_mcp_policy(tmp_path):
    t = good("mcp", tmp_path)
    (t / "policy.toml").write_text('[tools.ping]\nclass = "payment"\n')
    assert first(t, "mcp") == "class_forbidden"


@pytest.mark.parametrize("h,tok", [("*.example.com", "host_invalid"), ("1.2.3.4", "host_invalid"), ("a.com:80", "host_invalid"),
                                   ("https://a.com", "host_invalid"), ("localhost", "host_invalid"), ("A.com", "host_invalid"),
                                   ("x.internal", "host_invalid"), ("a_b.com", "host_invalid")])
def test_c5(tmp_path, h, tok):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace("api.example.com", h))
    assert first(t) == tok


def test_c5_too_many(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace('["api.example.com"]', str([f"h{i}.example.com" for i in range(11)])))
    assert first(t) == "too_many_hosts"


@pytest.mark.parametrize("s", ["MCP_GITHUB_TOKEN", "ANTHROPIC_API_KEY", "DISCORD_BOT_TOKEN", "ART_OTHER_X", "ART_DEMO_", "art_demo_x"])
def test_c6_secret_name(tmp_path, s):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace("ART_DEMO_TOKEN", s))
    assert first(t) == "secret_name_invalid"


@pytest.mark.parametrize("ref", ["MCP_GITHUB_TOKEN", "DISCORD_BOT_TOKEN_PRAW", "ANTHROPIC_API_KEY", "ARTIFACT_WORKER_ANTHROPIC_KEY",
                                 "GOOGLE_API_TOKEN", "GOOGLE_STT_API_KEY", "DATABASE_PATH", "KNOWLEDGE_DIR", "LOG_DIR"])
@pytest.mark.parametrize("where", ["main.py", "tests/t.py", "notes.md"])
def test_c6_core_ref(tmp_path, ref, where):
    t = put(good("tool", tmp_path), {where: f"x = '{ref}'\n"})
    assert "core_secret_ref" in run(t, core_names=frozenset())


def test_c6_core_ref_in_skill_and_manifest(tmp_path):
    t = good("skill", tmp_path)
    (t / "SKILL.md").write_text(SKILL + "read MCP_GITHUB_TOKEN\n")
    assert "core_secret_ref" in run(t, "skill")


def test_c6_derived_names(tmp_path):
    names = C.core_secret_names()
    assert {"ANTHROPIC_API_KEY", "LOG_LEVEL", "MCP_GITHUB_TOKEN"} <= names  # `from` of mcp/github/server.toml
    t = put(good("tool", tmp_path), {"main.py": "x = 'LOG_LEVEL'\n"})
    assert "core_secret_ref" in C.check_tree(t, "tool", "demo", reserved=frozenset())


def test_c6_embedded_in_art_name_ok(tmp_path):
    assert run(put(good("tool", tmp_path), {"main.py": "k = 'ART_DEMO_MCP_X'\n"})) == []


def test_c11(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace("additionalProperties = false", "additionalProperties = true"))
    assert first(t) == "schema_invalid"


def test_c15_skill(tmp_path):
    t = good("skill", tmp_path)
    (t / "SKILL.md").write_text(SKILL + "bad ‮ text\n")
    assert first(t, "skill") == "skill_unreviewable"


def test_c15_utf8(tmp_path):
    t = good("skill", tmp_path)
    (t / "SKILL.md").write_bytes(SKILL.encode() + b"\xff\xfe")
    assert first(t, "skill") == "manifest_invalid:SKILL.md"


def test_c17(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL.replace("python", "node"))
    assert first(t) == "language_invalid"
    m = good("mcp", tmp_path / "m")
    (m / "server.toml").write_text(MCP.replace("python", "go"))
    assert first(m, "mcp") == "language_invalid"


# ---- C7 ----
@pytest.mark.parametrize("lock,tok", [
    ("requests>=2.0\n", "deps_unpinned"),
    ("requests==2.31.0\n", "deps_unpinned"),
    (f"requests==2.31.0 --hash=md5:{'a' * 32}\n", "deps_unpinned"),
    (f"requests==2.31.0 --hash=sha256:abc\n", "deps_unpinned"),
    (f"requests {H}\n", "deps_unpinned"),
    (f"-e git+https://x/y.git#egg=y\n", "deps_source_forbidden"),
    (f"requests @ https://evil.com/r.whl {H}\n", "deps_source_forbidden"),
    (f"--index-url https://evil.com/simple\n{LOCK}", "deps_source_forbidden"),
    (f"--extra-index-url https://evil.com/simple\n{LOCK}", "deps_source_forbidden"),
    (f"--trusted-host evil.com\n{LOCK}", "deps_source_forbidden"),
    (f"-f /tmp/wheels\n{LOCK}", "deps_source_forbidden"),
    (f"file:///tmp/x.whl {H}\n", "deps_source_forbidden"),
])
def test_c7_python(tmp_path, lock, tok):
    assert first(put(good("tool", tmp_path), {"requirements.lock": lock})) == tok


def test_c7_python_continuation_ok(tmp_path):
    t = put(good("tool", tmp_path), {"requirements.lock": f"# c\nrequests==2.31.0 \\\n    {H} \\\n    {H}\n"})
    assert run(t) == []


def test_c7_mcp_requires_lock(tmp_path):
    t = good("mcp", tmp_path)
    os.remove(t / "requirements.lock")
    assert first(t, "mcp") == "deps_unpinned"


def test_c7_mcp_empty_lock_ok(tmp_path):  # stdlib-only python server: an empty lock is allowed (worker prompt says so)
    t = put(good("mcp", tmp_path), {"requirements.lock": ""})
    assert "deps_unpinned" not in run(t, "mcp")


def node_mcp(root, pkg=PKG, lock=PKGLOCK):
    return put(root, {"server.toml": MCP.replace("python", "node").replace("server.py", "server.js"), "policy.toml": POLICY,
                      "server.js": "1\n", "package.json": json.dumps(pkg), "package-lock.json": json.dumps(lock)})


def lock_with(**entry):
    e = dict(PKGLOCK["packages"]["node_modules/left-pad"], **entry)
    return {"lockfileVersion": 3, "packages": {"": {}, "node_modules/left-pad": {k: v for k, v in e.items() if v is not None}}}


@pytest.mark.parametrize("pkg,tok", [
    ({"dependencies": {"a": "^1.0.0"}}, "deps_unpinned"),
    ({"dependencies": {"a": "latest"}}, "deps_unpinned"),
    ({"dependencies": {"a": "file:../x"}}, "deps_source_forbidden"),
    ({"dependencies": {"a": "link:../x"}}, "deps_source_forbidden"),
    ({"devDependencies": {"a": "git+https://x/y.git"}}, "deps_source_forbidden"),
    ({"dependencies": {"a": "github:u/r"}}, "deps_source_forbidden"),
])
def test_c7_node_package_json(tmp_path, pkg, tok):
    assert first(node_mcp(tmp_path, pkg), "mcp") == tok


@pytest.mark.parametrize("lock,tok", [
    (lock_with(link=True), "deps_source_forbidden"),  # G050-05 AT-C2
    (lock_with(resolved="file:../x"), "deps_source_forbidden"),
    (lock_with(resolved="git+ssh://git@github.com/x/y.git"), "deps_source_forbidden"),
    (lock_with(resolved="https://evil.com/x.tgz"), "deps_source_forbidden"),
    (lock_with(resolved="https://registry.npmjs.org.evil.com/x.tgz"), "deps_source_forbidden"),
    (lock_with(version="file:../x"), "deps_source_forbidden"),
    (lock_with(resolved=None), "deps_unpinned"),
    (lock_with(integrity=None), "deps_unpinned"),
    (lock_with(integrity="sha1-abc"), "deps_unpinned"),
    ({"lockfileVersion": 1, "packages": {}}, "deps_unpinned"),
    ({"lockfileVersion": 3, "packages": {"../x": {"link": True}}}, "deps_source_forbidden"),
    ({"lockfileVersion": 3, "packages": {"": {}, "libs/x": {"resolved": "https://registry.npmjs.org/x", "integrity": "sha512-a"}}},
     "deps_source_forbidden"),
])
def test_c7_node_lock(tmp_path, lock, tok):
    assert first(node_mcp(tmp_path, lock=lock), "mcp") == tok


def test_c7_node_legacy_dependencies_tree(tmp_path):
    lock = dict(PKGLOCK, lockfileVersion=2, dependencies={"a": {"version": "1.0.0", "resolved": "file:../a", "integrity": "sha512-x"}})
    assert first(node_mcp(tmp_path, lock=lock), "mcp") == "deps_source_forbidden"


# ---- C8 ----
def test_c8_file(tmp_path):
    assert first(put(good("tool", tmp_path), {"big.txt": "a" * (256 * 1024 + 1)})) == "too_large:file"


def test_c8_files(tmp_path):
    t = good("tool", tmp_path)
    for i in range(200):
        (t / f"f{i}").write_text("x")
    assert first(t) == "too_large:files"


def test_c8_total(tmp_path):
    t = good("tool", tmp_path)
    for i in range(5):
        (t / f"b{i}").write_bytes(b"a" * (250 * 1024))
    assert first(t) == "too_large:total"


def test_c8_manifest(tmp_path):
    t = good("tool", tmp_path)
    (t / "manifest.toml").write_text(TOOL + "# " + "a" * (16 * 1024))
    assert first(t) == "too_large:manifest"


def test_c8_skill_md(tmp_path):
    t = good("skill", tmp_path)
    (t / "SKILL.md").write_text(SKILL + "a" * (16 * 1024))
    assert first(t, "skill") == "too_large:manifest"


def test_c8_runs_before_parsing(tmp_path):
    t = put(good("tool", tmp_path), {"big.py": "(" * 300000})
    t0 = time.time()
    assert first(t) == "too_large:file"
    assert time.time() - t0 < 5


def test_c8_plugin_parts(tmp_path):
    t = good("plugin", tmp_path)
    extra = "".join(f'[[parts]]\ntype = "skill"\nname = "p{i}"\npath = "parts/p{i}"\n' for i in range(9))
    (t / "plugin.toml").write_text((t / "plugin.toml").read_text() + extra)
    assert first(t, "plugin") == "too_large:parts"


def test_c8_installed(tmp_path):
    (tmp_path / "a").write_text("x")
    assert C.check_install_size(tmp_path) is None
    for i in range(20001):
        (tmp_path / f"f{i}").write_bytes(b"")
    assert C.check_install_size(tmp_path) == "too_large:deps"


# ---- C9 ----
@pytest.mark.parametrize("secret", [
    "sk-ant-api03-abcdefghijklmnop",
    "AIza" + "a" * 35,
    "ghp_" + "a" * 36,
    "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
    "Bearer abcdef123456",
])
def test_c9_patterns(tmp_path, secret):
    assert "secret_found" in run(put(good("tool", tmp_path), {"notes.txt": f"x\n{secret}\n"}))


KEY = "k3y-VALUE-0123456789"


@pytest.mark.parametrize("form", ["raw", "b64", "hex", "rev", "b64url"])
def test_c9_exact_key_forms(tmp_path, form):
    import base64
    f = {"raw": KEY, "b64": base64.b64encode(KEY.encode()).decode(), "hex": KEY.encode().hex(),
         "rev": KEY[::-1], "b64url": base64.urlsafe_b64encode(KEY.encode()).decode()}[form]
    t = put(good("tool", tmp_path), {"data.bin": b"\x00\x01" + f.encode()})  # binary file: exact scan still applies
    assert "secret_found" in run(t, main_key=KEY)
    assert "worker_key_found" in run(t, worker_key=KEY)
    assert run(t) == []


# ---- C10 ----
@pytest.mark.parametrize("src,name", [
    ("import subprocess\n", "subprocess"),
    ("from subprocess import run\n", "subprocess"),
    ("import os\nos.system('x')\n", "os.system"),
    ("import os as o\no.popen('x')\n", "os.popen"),
    ("from os import execv\nexecv('a', [])\n", "os.execv"),
    ("import os\nos.fork()\n", "os.fork"),
    ("import os\nos.spawnl(0, 'a')\n", "os.spawnl"),
    ("import os\nos.posix_spawn('a', [], {})\n", "os.posix_spawn"),
    ("import pty\n", "pty"),
    ("import ctypes\n", "ctypes"),
    ("import cffi\n", "cffi"),
    ("import multiprocessing.pool\n", "multiprocessing"),
    ("eval('1')\n", "eval"),
    ("exec('1')\n", "exec"),
    ("compile('1','x','eval')\n", "compile"),
    ("__import__('os')\n", "__import__"),
    ("f = eval\n", "eval"),
    ("import builtins\nbuiltins.exec('1')\n", "exec"),
    ("import importlib\nimportlib.import_module(n)\n", "importlib.import_module"),
    ("from importlib import import_module\nimport_module('o' + 's')\n", "importlib.import_module"),
])
def test_c10_python(tmp_path, src, name):
    assert run(put(good("tool", tmp_path), {"helper.py": src}))[0] == f"forbidden_call:{name}"


def test_c10_python_ok(tmp_path):
    src = "import re, importlib, os\nre.compile('x')\nimportlib.import_module('json')\nos.path.join('a')\nos.getcwd()\n"
    assert run(put(good("tool", tmp_path), {"helper.py": src})) == []


def test_c10_vendor_not_scanned(tmp_path):
    assert run(put(good("tool", tmp_path), {"vendor/x.py": "import subprocess\n"})) == []


@pytest.mark.parametrize("src,name", [
    ("const c = require('child_process')\n", "child_process"),
    ("import cp from 'node:child_process'\n", "child_process"),
    ("require(\"worker_threads\")\n", "worker_threads"),
    ("const vm = require('vm')\n", "vm"),
    ("eval('1')\n", "eval"),
    ("new Function('return 1')\n", "new Function"),
    ("process.binding('fs')\n", "binding"),
    ("process.dlopen(m, 'x')\n", "dlopen"),
])
def test_c10_node(tmp_path, src, name):
    t = node_mcp(tmp_path)
    (t / "server.js").write_text(src)
    assert first(t, "mcp") == f"forbidden_call:{name}"


def test_c10_node_ok(tmp_path):
    t = node_mcp(tmp_path)
    (t / "server.js").write_text("const fs = require('fs'); // evaluate the value\nretrieval(1)\n")
    assert run(t, "mcp") == []


# ---- G050-11 hostile input fails closed and fast ----
def test_g11_alias_bomb(tmp_path):
    bomb = "---\nname: demo\ndescription: x\nallow: &a [praw]\ntriggers: [*a]\n---\nbody\n"
    t = time.time()
    assert first(put(tmp_path, {"SKILL.md": bomb}), "skill") == "manifest_invalid:frontmatter"
    assert time.time() - t < 5


def test_g11_long_line_and_deep_nesting(tmp_path):
    t0 = time.time()
    a = put(good("tool", tmp_path / "a"), {"main.py": "x = '" + "a" * 200_000 + "'\n"})
    assert run(a) == []  # under the cap and valid Python: must simply finish fast
    b = put(good("tool", tmp_path / "b"), {"main.py": "x = " + "[" * 5000 + "]" * 5000 + "\n"})
    assert first(b) == "forbidden_call:unparseable"
    assert time.time() - t0 < 5


# ---- C16 plugin ----
def test_c16_part_failure(tmp_path):
    t = good("plugin", tmp_path)
    (t / "parts/two/manifest.toml").write_text((t / "parts/two/manifest.toml").read_text().replace('"read"', '"payment"'))
    assert run(t, "plugin") == ["part_failed:two:class_forbidden"]


def test_c16_part_secret_and_forbidden_file(tmp_path):
    t = put(good("plugin", tmp_path), {"parts/one/.npmrc": "x", "parts/two/main.py": "import subprocess\n"})
    r = run(t, "plugin")
    assert r[0] == "forbidden_file"  # root-level C1 sees the nested file first


def test_c16_part_core_ref(tmp_path):
    t = put(good("plugin", tmp_path), {"parts/two/main.py": "x = 'MCP_GITHUB_TOKEN'\n"})
    assert run(t, "plugin") == ["part_failed:two:core_secret_ref"]


def test_c16_part_name_taken_and_plugin_name(tmp_path):
    t = good("plugin", tmp_path)
    assert run(t, "plugin", taken={"two"}) == ["part_failed:two:name_taken"]
    (t / "plugin.toml").write_text((t / "plugin.toml").read_text().replace('name = "demo"', 'name = "two"', 1))
    assert "part_failed:two:name_taken" in run(t, "plugin", name="two")


def test_c16_unlisted_part_dir(tmp_path):
    t = put(good("plugin", tmp_path), {"parts/sneaky/SKILL.md": SKILL})
    assert "layout_invalid" in run(t, "plugin")


def test_c16_plugin_root_extra(tmp_path):
    assert first(put(good("plugin", tmp_path), {"main.py": ""}), "plugin") == "layout_invalid"


def test_c16_plugin_secret_in_root(tmp_path):
    t = good("plugin", tmp_path)
    (t / "plugin.toml").write_text((t / "plugin.toml").read_text() + "# MCP_GITHUB_TOKEN\n")
    assert run(t, "plugin") == ["core_secret_ref"]
