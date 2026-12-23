"""Linux backend, pure parts (run on any OS): golden argv allowlist, path refusals, masks, wrap() parity, detection, dispatch (TASK-075)."""
import asyncio
import dataclasses
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

import core.sandbox as S
from core.jobs.kinds import JobError
from core.sandbox import ApiForwardCfg, SandboxSpec, SandboxUnavailable, backend_for, get_backend
from core.sandbox import launch, linux
from core.sandbox.linux import ALLOWED_OPTS, FWD, LinuxBackend, build_argv, pick_masks
from core.sandbox.macos import MacosBackend, SandboxPaths

ARITY = {"--unshare-user": 0, "--unshare-ipc": 0, "--unshare-pid": 0, "--unshare-net": 0, "--unshare-uts": 0, "--disable-userns": 0,
         "--die-with-parent": 0, "--cap-drop": 1, "--proc": 1, "--dev": 1, "--size": 1, "--tmpfs": 1, "--remount-ro": 1,
         "--ro-bind": 2, "--ro-bind-try": 2, "--symlink": 2, "--bind": 2}
REQUIRED = ["--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-net", "--unshare-uts", "--disable-userns", "--die-with-parent"]


def opts(argv):
    """[(flag, args)] for the bwrap part (before the first `--`), failing on anything outside the allowlist."""
    out, i = [], 1
    while argv[i] != "--":
        f = argv[i]
        assert f in ALLOWED_OPTS and f in ARITY, f
        out.append((f, argv[i + 1:i + 1 + ARITY[f]]))
        i += 1 + ARITY[f]
    return out, argv[i + 1:]


@pytest.fixture
def lb(paths, monkeypatch):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    return LinuxBackend(paths)


def spec(**kw):
    kw.setdefault("read", ())
    kw.setdefault("write", ())
    return SandboxSpec(label="t", **kw)


# ---------------------------------------------------------------- golden argv (G1T075-05, -08)

def test_golden_argv_is_an_allowlist_with_required_flags(tmp_path):
    r, w, m = str(tmp_path / "r"), str(tmp_path / "w"), str(tmp_path / "w" / "mk")
    argv = build_argv([r], [w], [("dir", m), ("file", str(tmp_path / "w" / "f"))], str(tmp_path / "sock"), [18888, 4000], 1, "/usr/bin/python3", ["-c", "1"])
    o, tail = opts(argv)
    flags = [f for f, _ in o]
    assert argv[0] == linux.BWRAP and all(x in flags for x in REQUIRED)
    assert ("--cap-drop", ["ALL"]) in o and "--new-session" not in argv and "--share-net" not in argv and "--hostname" not in argv
    assert o[-1] == ("--remount-ro", ["/"])  # last before `--`
    binds = [a[0] for f, a in o if f == "--bind"]
    assert binds == [w]
    for i, (f, a) in enumerate(o):  # every tmpfs sized, every dir mask read-only, /dev read-only after /dev/shm
        if f == "--tmpfs":
            assert o[i - 1][0] == "--size"
            assert a[0] == "/dev/shm" or o[i + 1] == ("--remount-ro", a)
    assert o.index(("--remount-ro", ["/dev"])) > o.index(("--tmpfs", ["/dev/shm"]))
    assert ("--ro-bind", ["/dev/null", str(tmp_path / "w" / "f")]) in o
    assert ("--ro-bind", [str(tmp_path / "sock"), "/run/sbx"]) in o and ("--ro-bind", [FWD, FWD]) in o
    assert ("--proc", ["/proc"]) in o and ("--ro-bind", ["/proc", "/proc"]) not in o
    assert tail[1:5] == ["-I", "-S", FWD, "nproc=128"] and tail[5:7] == ["18888=/run/sbx/18888.sock", "4000=/run/sbx/4000.sock"]
    assert tail[7:] == ["--", "/usr/bin/python3", "-c", "1"]


def test_reads_before_writes_and_chromium_shm(tmp_path):
    argv = build_argv(["/a/bbb", "/a"], ["/w"], [], "", [], 64, "/x", [])
    o, tail = opts(argv)
    assert [a[0] for f, a in o if f == "--ro-bind" and a[0] in ("/a", "/a/bbb")] == ["/a", "/a/bbb"]  # sorted by length
    assert o.index(("--ro-bind", ["/a/bbb", "/a/bbb"])) < o.index(("--bind", ["/w", "/w"]))
    assert ("--size", [str(64 * 1024 * 1024)]) in o
    assert not any(a == ["/run/sbx"] or "/run/sbx" in a for f, a in o) and ("--ro-bind", [FWD, FWD]) in o  # fwd is the entry even with no ports


def test_no_secret_in_argv_and_no_tmp_or_writable_root():
    argv = build_argv([], [], [], "", [], 1, "/x", [])
    assert "/tmp" not in argv and ("--ro-bind", ["/usr", "/usr"]) in opts(argv)[0]


# ---------------------------------------------------------------- paths (G1T075-04)

@pytest.fixture
def ident(monkeypatch):  # realpath("/etc") is /private/etc on macOS; the refusal lists are Linux paths
    monkeypatch.setattr(os.path, "realpath", lambda p: p)


@pytest.mark.parametrize("bad", ["/", "/etc", "/usr", "/var/lib", "/var/log", "/run", "/proc", "/sys", "/dev", "/etc/employee", "/etc/employee/employee.env",
                                 "/etc/searxng", "/proc/1/environ", "/sys/kernel", "/run/user/1", "/dev/shm", "/home", "/home/x", "/root", "/root/.ssh"])
def test_linux_check_paths_refuses(lb, ident, bad):
    for kind in ("read", "write"):
        with pytest.raises(ValueError, match="sandbox_path_forbidden"):
            lb._check_paths(kind, [bad])


def test_linux_check_paths_allows_runtime_dirs(lb, ident):
    assert lb._check_paths("read", ["/usr/lib/python3.13", "/etc/ssl", "/opt/employee/venv"]) == ["/usr/lib/python3.13", "/etc/ssl", "/opt/employee/venv"]


@pytest.mark.parametrize("name", [".env", ".env.local", ".envrc", ".env/x"])
def test_env_files_refused_for_read_and_write(lb, paths, name):
    for kind in ("read", "write"):
        with pytest.raises(ValueError, match="sandbox_path_forbidden"):
            lb._check_paths(kind, [os.path.join(paths.project_root, name)])


def test_symlinked_spec_path_is_bound_by_realpath(lb, paths, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    w = asyncio.run(lb.wrap(spec(read=(str(tmp_path / "link"),)), "/usr/bin/true", [], {}))
    o, _ = opts(w.args[w.args.index("--") + 1:])
    assert ("--ro-bind", [os.path.realpath(real)] * 2) in o and str(tmp_path / "link") not in w.args
    asyncio.run(w.close())


def test_symlink_to_env_file_is_refused(lb, paths, tmp_path):
    (tmp_path / "link").symlink_to(os.path.join(paths.project_root, ".env.local"))
    with pytest.raises(ValueError, match="sandbox_path_forbidden"):
        lb._check_paths("read", [str(tmp_path / "link")])


# ---------------------------------------------------------------- masks (G1T075-04)

def test_masks_only_existing_paths_under_bound_sources(tmp_path):
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "f").write_text("x")
    other = tmp_path / "other"
    other.mkdir()
    deny = [("literal", str(src / "f")), ("subpath", str(src / "d")), ("literal", str(src / "missing-journal")), ("subpath", str(other)),
            ("regex", "^" + str(src) + r"/\.env")]
    got = pick_masks(deny, [os.path.realpath(src)])
    assert sorted(got) == sorted([("file", os.path.realpath(src / "f")), ("dir", os.path.realpath(src / "d"))])
    assert not (src / "missing-journal").exists()  # never creates a host file


def test_mask_nested_under_a_dir_mask_is_dropped(tmp_path):
    (tmp_path / "d" / "e").mkdir(parents=True)
    got = pick_masks([("subpath", str(tmp_path / "d" / "e")), ("subpath", str(tmp_path / "d"))], [os.path.realpath(tmp_path)])
    assert got == [("dir", os.path.realpath(tmp_path / "d"))]


def test_wrap_masks_other_mcp_dirs_only(lb, paths):
    for n in ("a", "b"):
        os.makedirs(os.path.join(paths.data_dir, "mcp", n))
    s = SandboxSpec(label="mcp.a", read=(), write=(os.path.join(paths.data_dir, "mcp"),))
    w = asyncio.run(lb.wrap(s, "/usr/bin/true", [], {}))
    o, _ = opts(w.args[w.args.index("--") + 1:])
    b = os.path.join(paths.data_dir, "mcp", "b")
    assert ("--tmpfs", [b]) in o and o[o.index(("--tmpfs", [b])) + 1] == ("--remount-ro", [b]) and o[o.index(("--tmpfs", [b])) - 1] == ("--size", ["1024"])
    assert not any(a == [os.path.join(paths.data_dir, "mcp", "a")] for f, a in o if f == "--tmpfs")
    asyncio.run(w.close())


# ---------------------------------------------------------------- check_spec shared by both backends

BAD_SPECS = [dict(local_ports=(18888,)), dict(local_ports=(18888,), wildcard_ok=True, public_web=True), dict(local_ports=(18888, 18889, 18890), wildcard_ok=True),
             dict(local_ports=(80,), wildcard_ok=True), dict(hosts=("a.com",), public_web=True), dict(rules="nope"), dict(label="BAD LABEL")]


@pytest.mark.parametrize("kw", BAD_SPECS)
def test_check_spec_refuses_the_same_on_both_backends(paths, monkeypatch, kw):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    sp = dataclasses.replace(spec(), **kw)
    for b in (MacosBackend(paths), LinuxBackend(paths)):
        with pytest.raises(ValueError, match=r"sandbox_(spec|label)_invalid"):
            asyncio.run(b.wrap(sp, "/usr/bin/true", [], {}))


def test_unavailable_backend_refuses_wrap(paths, monkeypatch):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: False)
    with pytest.raises(SandboxUnavailable):
        asyncio.run(LinuxBackend(paths).wrap(spec(), "/usr/bin/true", [], {}))


# ---------------------------------------------------------------- wrap() parity with macOS

def _norm(env):
    return {k: re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:P", v) for k, v in env.items()}


async def _both(paths, sp, cmd, env):
    m = await MacosBackend(paths).wrap(sp, cmd, [], dict(env))
    l = await LinuxBackend(paths).wrap(sp, cmd, [], dict(env))
    return m, l


@pytest.mark.parametrize("cmd", ["/usr/bin/true", "/opt/x/node"])
async def test_wrap_env_equals_macos(paths, monkeypatch, cmd):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    sp = spec(hosts=("example.com",), api=ApiForwardCfg(key="sk-ant-REALKEY", model="m", usage_path="/x/u.json"), wildcard_ok=False)
    env = {"PATH": "/usr/bin", "HTTP_PROXY": "evil", "https_proxy": "evil", "FOO": "1"}
    m, l = await _both(paths, sp, cmd, env)
    try:
        assert _norm(m.env) == _norm(l.env) and l.cmd == m.cmd == sys.executable
        assert "evil" not in str(l.env) and "REALKEY" not in str(l.env) and "REALKEY" not in " ".join(l.args)
        assert l.args[:3] == m.args[:3] == ["-I", "-S", m.args[2]] and l.args[3:7] == m.args[3:7]
    finally:
        await m.close()
        await l.close()


async def test_proxy_token_never_in_argv_or_env_and_close_is_idempotent(lb, paths):
    tok = "TOKEN-123-SECRET"
    w = await lb.wrap(spec(public_web=True, proxy_token=tok), "/usr/bin/true", [], {"PATH": "/usr/bin"})
    assert tok not in " ".join(w.args) and tok not in str(w.env)
    d = next(a for a in w.args if os.path.basename(a).startswith("sbx"))
    assert os.path.isdir(d) and (os.stat(d).st_mode & 0o777) == 0o700
    await w.close()
    await w.close()
    assert not os.path.exists(d)


async def test_wrap_failure_leaves_no_listener_or_dir(lb, paths, monkeypatch, tmp_path):
    monkeypatch.setattr(linux, "build_argv", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    before = set(os.listdir(tempfile.gettempdir()))
    with pytest.raises(RuntimeError):
        await lb.wrap(spec(public_web=True), "/usr/bin/true", [], {})
    assert not [n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("sbx")]


# ---------------------------------------------------------------- detection (G1T075-06)

@pytest.mark.parametrize("reason", ["probe_read_allowed", "probe_net_allowed", "probe_userns_allowed", "probe_ns_shared", "probe_write", "probe_failed"])
def test_available_false_and_logged_for_each_probe_failure(paths, monkeypatch, caplog, reason):
    b = LinuxBackend(paths)
    monkeypatch.setattr(b, "_pre", lambda: None)
    monkeypatch.setattr(b, "_probe_run", lambda: reason)
    with caplog.at_level(logging.ERROR):
        assert b.available() is False
    assert f"sandbox.unavailable reason={reason}" in caplog.text


def test_available_true_only_on_ok(paths, monkeypatch):
    b = LinuxBackend(paths)
    monkeypatch.setattr(b, "_pre", lambda: None)
    monkeypatch.setattr(b, "_probe_run", lambda: "ok")
    assert b.available() is True and b._avail


def test_bwrap_missing_setuid_and_too_old(paths, monkeypatch, tmp_path, caplog):
    b = LinuxBackend(paths)
    monkeypatch.setattr(linux, "BWRAP", str(tmp_path / "nope"))
    with caplog.at_level(logging.ERROR):
        assert b.available() is False and "bwrap_missing" in caplog.text
    f = tmp_path / "bwrap"
    f.write_text("#!/bin/sh\necho 'bubblewrap 0.10.9'\n")
    f.chmod(0o755)
    monkeypatch.setattr(linux, "BWRAP", str(f))
    with caplog.at_level(logging.ERROR):
        assert b.available() is False and "bwrap_too_old" in caplog.text
    f.chmod(0o4755)
    with caplog.at_level(logging.ERROR):
        assert b.available() is False and "bwrap_setuid" in caplog.text


def test_get_backend_on_linux_without_bwrap_is_none(paths, monkeypatch):
    monkeypatch.setattr(S, "_resolved", False)
    monkeypatch.setattr(S, "_backend", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(linux, "BWRAP", "/nonexistent/bwrap")
    monkeypatch.setattr(SandboxPaths, "from_config", classmethod(lambda cls, cfg=None: paths))
    assert get_backend() is None


def test_backend_for_dispatch(paths, monkeypatch):
    d = dataclasses.asdict(paths)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    be = backend_for(d)
    assert isinstance(be, LinuxBackend) and be.paths == paths
    monkeypatch.setattr(LinuxBackend, "available", lambda self: False)
    assert backend_for(d) is None and backend_for({}) is None and backend_for(None) is None
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(MacosBackend, "available", lambda self: True)
    assert isinstance(backend_for(d), MacosBackend)


def test_artifact_build_backend_never_rebuilds_paths_from_env(monkeypatch, paths):
    from core.jobs.kinds import artifact_build as ab
    monkeypatch.setattr(sys, "platform", "linux")
    calls = []
    monkeypatch.setattr(S, "backend_for", lambda p: calls.append(p) or None)
    monkeypatch.setattr(S, "get_backend", lambda *a: pytest.fail("get_backend must not be used off darwin"))
    with pytest.raises(JobError, match="sandbox_unavailable"):
        ab._backend({"sandbox_paths": dataclasses.asdict(paths)})
    with pytest.raises(JobError):
        ab._backend({})
    assert calls[0] == dataclasses.asdict(paths)
    sentinel = object()
    monkeypatch.setattr(S, "backend_for", lambda p: sentinel)
    assert ab._backend({"sandbox_paths": {"x": 1}}) is sentinel


# ---------------------------------------------------------------- runtime_reads, launch.py

def test_runtime_reads_on_linux_fake_venv(tmp_path, monkeypatch):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("")
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\nversion = 3.13\n")
    monkeypatch.setattr(sys, "platform", "linux")
    import core.sandbox.macos as M
    monkeypatch.setattr(M, "_otool", lambda p: pytest.fail("no otool off darwin"))
    monkeypatch.setattr(M.glob, "glob", lambda *a, **k: pytest.fail("no lib-dynload walk off darwin"))
    assert M.runtime_reads(str(venv / "bin" / "python")) == (os.path.realpath(venv),)  # /usr is dropped (bound by the backend)
    assert M.runtime_reads("/usr/bin/true") == ()


def test_launch_prepare_linux(tmp_path, monkeypatch):
    oom = tmp_path / "oom"
    monkeypatch.setattr(launch, "OOM", str(oom))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    assert launch.BWRAP == linux.BWRAP
    assert launch.prepare([launch.BWRAP, "--unshare-user", "--", "x"]) == [launch.BWRAP, "--chdir", os.getcwd(), "--unshare-user", "--", "x"]
    assert oom.read_text() == "1000"
    assert launch.prepare(["/bin/echo", "a"]) == ["/bin/echo", "a"]


def test_launch_prepare_is_a_noop_off_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "OOM", str(tmp_path / "never"))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert launch.prepare(["/usr/bin/sandbox-exec", "-p", "x"]) == ["/usr/bin/sandbox-exec", "-p", "x"]
    assert not (tmp_path / "never").exists()


def test_source_below_another_mcp_dir_is_masked(lb, paths):
    """G1T075-04: macOS denies subpath mcp/b; a read path mcp/b/x must not reach it on Linux either."""
    x = os.path.join(paths.data_dir, "mcp", "b", "x")
    os.makedirs(x)
    w = asyncio.run(lb.wrap(SandboxSpec(label="mcp.a", read=(x,), write=()), "/usr/bin/true", [], {}))
    o, _ = opts(w.args[w.args.index("--") + 1:])
    i = o.index(("--tmpfs", [os.path.realpath(x)]))
    assert o[i - 1] == ("--size", ["1024"]) and o[i + 1] == ("--remount-ro", [os.path.realpath(x)]) and o.index(("--ro-bind", [os.path.realpath(x)] * 2)) < i
    asyncio.run(w.close())


async def test_duplicate_local_ports_are_one_relay(lb):
    w = await lb.wrap(SandboxSpec(label="mcp.a", read=(), write=(), wildcard_ok=True, local_ports=(18888, 18888)), "/usr/bin/true", [], {})
    assert w.args.count("18888=/run/sbx/18888.sock") == 1
    await w.close()


def test_unit_file_meets_g1t075_01_03_05():
    svc = (Path(__file__).resolve().parents[2] / "deploy" / "employee.service").read_text().splitlines()
    lines = [ln for ln in svc if not ln.startswith("#")]
    assert lines.index("SystemCallFilter=mount umount2 pivot_root capset") > lines.index("SystemCallFilter=~@privileged")
    text = "\n".join(lines)
    assert "@mount" not in text
    for call in ("fsopen", "fsconfig", "fsmount", "fspick", "open_tree", "move_mount", "mount_setattr"):
        assert call not in text
    for want in ("LimitNOFILE=4096", "TasksMax=256", "RestrictNamespaces=user mnt pid ipc uts net", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
                 "ProtectKernelModules=yes", "ProtectProc=invisible", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "MemorySwapMax=0", "PrivateDevices=yes", "PrivateTmp=yes"):
        assert want in lines
    assert not any(ln.split("=")[0] in ("ProtectKernelTunables", "ProtectKernelLogs", "ProcSubset", "PrivateUsers") for ln in lines)


@pytest.mark.parametrize("soft,cap", [(1024, 16), (4096, 64), (65536, 64), (100, 4)])
async def test_host_relay_cap_is_sized_against_the_bots_nofile(lb, monkeypatch, soft, cap):
    """G1T075-03: cap = clamp(soft // 64, 4, 64) so one wrap cannot spend more than ~4*cap of the bot's fds."""
    seen = []
    orig = linux._Relays
    monkeypatch.setattr(linux, "_Relays", lambda ports, c: (seen.append(c), orig(ports, c))[1])
    monkeypatch.setattr(linux.resource, "getrlimit", lambda r: (soft, soft))
    w = await lb.wrap(SandboxSpec(label="mcp.a", read=(), write=(), wildcard_ok=True, local_ports=(18888,)), "/usr/bin/true", [], {})
    await w.close()
    assert seen == [cap]


async def test_wrap_without_ports_still_enters_through_fwd_with_nproc(lb):
    """G1T075-02(b): fwd is the entry of every wrap, including one with zero ports."""
    w = await lb.wrap(spec(), "/usr/bin/true", [], {})
    tail = w.args[w.args.index("--", w.args.index("--") + 1) + 1:]
    assert tail[1:5] == ["-I", "-S", FWD, f"nproc={linux.NPROC}"] and tail[5] == "--"
    await w.close()
