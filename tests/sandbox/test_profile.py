"""Profile generator and path policy (AT-S7, S12, G050-06, G050-01a/b launch, G050-05f pyrun). No sandbox needed except where marked."""
import os
import subprocess
import sys
import time

import pytest

from core.sandbox import SandboxSpec, SandboxUnavailable, get_backend
from core.sandbox import macos
from core.sandbox.linux import LinuxBackend
from core.sandbox.macos import build_profile, check_mach, runtime_reads



def spec(paths, **kw):
    kw.setdefault("read", ())
    kw.setdefault("write", ())
    return SandboxSpec(label="t", **kw)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS paths (/Library, /opt/homebrew) only exist on darwin")
async def test_refuses_forbidden_paths(backend, paths, tmp_path):
    for bad in ("/", paths.home, paths.project_root, paths.data_dir, paths.db_path, "/opt/homebrew", "/opt", "/usr/local",
                "/Library", "/Applications", paths.home + "/.ssh", "/Users"):
        for kind in ("read", "write"):
            with pytest.raises(ValueError):
                await backend.wrap(spec(paths, **{kind: (bad,)}), "/usr/bin/true", [], {})


async def test_tool_trees_never_writable(backend, paths):  # G062-05(5); reads stay allowed
    for d in (".tools", ".tools/bin", ".venv-tools", ".venv-tools/lib"):
        os.makedirs(os.path.join(paths.project_root, d), exist_ok=True)
        with pytest.raises(ValueError):
            await backend.wrap(spec(paths, write=(os.path.join(paths.project_root, d),)), "/usr/bin/true", [], {})
    w = await backend.wrap(spec(paths, read=(os.path.join(paths.project_root, ".tools/bin"),)), "/usr/bin/true", [], {})
    await w.close()


async def test_refuses_tree_descendants(backend, paths):
    for bad in (paths.home + "/Library/Keychains", paths.home + "/.ssh/x", paths.home + "/.config/a", paths.home + "/.aws",
                paths.knowledge_dir + "/notes", paths.log_dir + "/x", paths.data_dir + "/backups/b1", paths.data_dir + "/backups"):
        with pytest.raises(ValueError):
            await backend.wrap(spec(paths, read=(bad,)), "/usr/bin/true", [], {})


async def test_refuses_quotes_newlines_and_bad_label(backend, paths, tmp_path):
    for name in ('a"b', "a\\b", "a\nb", "a\x01b"):
        d = os.path.join(paths.data_dir, name)
        with pytest.raises(ValueError):
            await backend.wrap(spec(paths, write=(d,)), "/usr/bin/true", [], {})
    with pytest.raises(ValueError):
        await backend.wrap(SandboxSpec(label="Bad Label", read=(), write=()), "/usr/bin/true", [], {})
    with pytest.raises(ValueError):
        await backend.wrap(spec(paths, read=("relative/path",)), "/usr/bin/true", [], {})


async def test_narrow_cellar_dirs_still_allowed(backend, paths, tmp_path):
    w = await backend.wrap(spec(paths, read=tuple(runtime_reads(sys.executable))), "/usr/bin/true", [], {})
    assert "-p" in w.args
    await w.close()


async def test_no_network_line_without_hosts_and_env_proxy_stripped(backend, paths):
    w = await backend.wrap(spec(paths), "/usr/bin/true", [], {"HTTPS_PROXY": "http://evil", "no_proxy": "x", "A": "1"})
    prof = w.args[w.args.index("-p") + 1]
    assert "(allow network" not in prof and "remote ip" not in prof
    assert w.env == {"A": "1"}
    w2 = await backend.wrap(spec(paths, hosts=("pypi.org",)), "/usr/bin/true", [], {"HTTPS_PROXY": "http://evil"})
    prof2 = w2.args[w2.args.index("-p") + 1]
    port = w2.env["HTTPS_PROXY"].rsplit(":", 1)[1]
    assert prof2.count("network-outbound") == 1 and f'localhost:{port}' in prof2
    assert w2.env["NO_PROXY"] == "127.0.0.1" and "evil" not in str(w2.env)
    await w2.close()
    await w.close()


async def test_node_gets_env_proxy(backend, paths):
    w = await backend.wrap(spec(paths, hosts=("registry.npmjs.org",)), "/opt/homebrew/bin/node", [], {})
    assert w.env["NODE_USE_ENV_PROXY"] == "1"
    await w.close()


async def test_deny_block_contents(backend, paths):
    os.makedirs(paths.data_dir + "/mcp/other")
    os.makedirs(paths.data_dir + "/mcp/t")
    w = await backend.wrap(spec(paths), "/usr/bin/true", [], {})
    prof = w.args[w.args.index("-p") + 1]
    deny = prof[prof.index("(deny file-read* file-write*"):]
    for needle in (paths.db_path + "-wal", paths.db_path + "-journal", paths.data_dir + "/backups", paths.knowledge_dir,
                   paths.log_dir, paths.home + "/.ssh", paths.home + "/Library", paths.data_dir + "/mcp/other", r"/\.env"):
        assert needle in deny, needle
    assert paths.data_dir + "/mcp/t" not in deny  # own service dir stays reachable
    assert deny.rstrip().endswith(")") and prof.rstrip().endswith(")")
    await w.close()


def test_generator_rejects_forbidden_mach():
    """AT-S12"""
    for n in ("com.apple.SecurityServer", "com.apple.securityd.xpc", "com.apple.pasteboard.1", "com.apple.lsd.mapdb",
              "com.apple.coreservices.launchservicesd", "com.apple.tccd.system", "com.apple.FSEvents", "com.apple.xpc.launchd.domain"):
        with pytest.raises(ValueError):
            build_profile([], [], [], [], mach=macos.MACH_ALLOW + (n,))
    check_mach(macos.MACH_ALLOW)


def test_generator_never_emits_unfiltered_or_forbidden_ops():
    p = build_profile([("subpath", "/x")], [], [], [])
    assert "(allow file-read* file-write*" not in p  # empty write set: no rule at all
    assert "appleevent" not in p and "iokit" not in p and "(allow default)" not in p
    with pytest.raises(ValueError):
        build_profile([("subpath", "/x\")(allow default)(allow file-read* (subpath \"/")], [], [], [])
    with pytest.raises(ValueError):
        build_profile([("literal", 'a"b')], [], [], [])


def test_linux_backend_fails_closed_without_bwrap(monkeypatch, paths):
    from core.sandbox import linux
    monkeypatch.setattr(linux, "BWRAP", "/nonexistent/bwrap")
    assert LinuxBackend(paths).available() is False
    import core.sandbox as S
    monkeypatch.setattr(S, "_resolved", False)
    monkeypatch.setattr(S, "_backend", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(macos.SandboxPaths, "from_config", classmethod(lambda cls, cfg=None: paths))
    assert get_backend() is None


@pytest.mark.sandbox
def test_runtime_reads_narrow_dylibs():
    """G050-06a: ssl dylib dirs from otool, never all of /opt/homebrew."""
    r = runtime_reads(sys.executable)
    assert r and all(p not in ("/opt/homebrew", "/usr/local", "/opt", "/") for p in r)
    if os.path.realpath(sys.base_prefix).startswith("/opt/homebrew"):
        assert any("/Cellar/openssl@" in p for p in r), r
    assert runtime_reads("/usr/bin/true") == ()


@pytest.mark.sandbox
def test_runtime_reads_fails_closed_without_otool(monkeypatch):
    monkeypatch.setattr(macos.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no otool")))
    with pytest.raises(RuntimeError):
        runtime_reads(sys.executable)


def test_pyrun_vendor_pth_never_runs(tmp_path):
    """AT-C5: vendor/*.pth is not processed (no site.addsitedir); vendor imports still work."""
    root = tmp_path / "art"
    (root / "vendor").mkdir(parents=True)
    (root / "vendor" / "x.pth").write_text(f"import os;open({str(tmp_path / 'pwned')!r}, 'w').write('1')\n")
    (root / "vendor" / "vmod.py").write_text("V = 7\n")
    (root / "main.py").write_text("import vmod, sys;print(vmod.V, sys.argv[1:])\n")
    pyrun = os.path.join(os.path.dirname(macos.__file__), "pyrun.py")
    r = subprocess.run([sys.executable, "-I", "-S", "-B", pyrun, str(root), "main.py", "a"], capture_output=True, text=True)
    assert r.stdout.strip() == "7 ['a']", r.stderr
    assert not (tmp_path / "pwned").exists()
    (root / "tests").mkdir()
    (root / "tests" / "test_a.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertTrue(True)\n")
    r = subprocess.run([sys.executable, "-I", "-S", "-B", pyrun, str(root), "-m", "unittest", "discover", "-s", "tests"],
                       capture_output=True, text=True, cwd=root)
    assert r.returncode == 0, r.stderr


def test_node_in_shared_prefix_reads_only_binary_and_modules(monkeypatch, tmp_path):
    """Live build 2026-11-25: pkg-installed node lives in /usr/local; reading the whole prefix is forbidden (G050-06)."""
    import core.sandbox.macos as M
    monkeypatch.setattr(M.shutil, "which", lambda c: "/usr/local/bin/node")
    monkeypatch.setattr(M.os.path, "realpath", lambda p: p)
    monkeypatch.setattr(M, "_otool", lambda b: [])
    monkeypatch.setattr(M.os.path, "isdir", lambda p: p == "/usr/local/lib/node_modules")
    monkeypatch.setattr(M.os.path, "isfile", lambda p: False)
    assert M.runtime_reads("node") == ("/usr/local/bin/node", "/usr/local/lib/node_modules")


def test_write_roots_are_children_only_and_escaped():
    p = build_profile([], ["/d/a.b+c(d)"], [], [])
    assert r'(regex #"^/d/a\.b\+c\(d\)/")' in p and '(literal "/d/a.b+c(d)")' in p and 'subpath "/d/' not in p
