"""SandboxSpec.rules / macos.EXTRA typed rule sets (G062-01)."""
import sys

import pytest

from core.sandbox import SandboxSpec, macos
from core.sandbox.macos import build_profile, check_extra, check_mach

DENY = [("subpath", "/Users/x/data")]
# the 13 P1 candidates: raw SBPL text can never be a typed value, in any field
P1 = [
    r'(allow mach-register (global-name-regex #"^org\.chromium\..*"))', '(allow file-read* (subpath "/Library/Fonts"))',
    r'(allow mach-lookup (global-name-regex #"^com\.apple\.dnssd"))', '(allow mach-lookup (global-name-prefix "com.apple."))',
    '(allow network-outbound (literal "/private/var/run/mDNSResponder"))', '(allow network-outbound (remote ip "*:*"))',
    '(allow file-read* (subpath "/Users"))', '(allow file-write* (subpath "/private/tmp"))', '(allow process-info* (target others))',
    r'(allow user-preference-read (preference-domain-regex #".*"))', '(allow iokit-get-properties (iokit-property "x"))',
    '(allow mach-register)', '(allow file-read* (subpath "/Users/x/data"))']


@pytest.mark.parametrize("rule", P1)
@pytest.mark.parametrize("field", ["mach", "register", "lookup_re", "reads", "shm"])
def test_p1_candidates_refused(rule, field):
    v = rule if field == "shm" else (rule,)
    with pytest.raises(ValueError):
        build_profile([], [], [], DENY, extra={field: v})


def test_unknown_key_and_types_refused():
    for bad in ({"allow": ("x",)}, {"mach": "com.apple.foo"}, {"mach": (1,)}, {"register": (r"^a\.*$",)}, {"register": ("a.b",)},
                {"register": (r"^com\.apple\.windowserver$",)}, {"mach": ("com.apple.dnssd.service",)}, {"shm": 5}):
        with pytest.raises(ValueError):
            check_extra(bad)


@pytest.mark.parametrize("n", ["com.apple.dnssd.service", "com.apple.mDNSResponder", "com.apple.audio.audiohald",
                               "com.apple.cmio.registerassistantservice", "com.apple.windowserver.active", "com.apple.lsd.mapdb"])
def test_mach_deny_additions(n):
    with pytest.raises(ValueError):
        check_mach([n])


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS paths (/Library, /opt/homebrew) only exist on darwin")
def test_typed_extra_renders_before_deny_and_never_after():
    x = {"mach": ("org.chromium.x",), "register": (r"^org\.chromium\.Chromium\.rendezvous$".replace(" ", ""),), "reads": ("/Library/Fonts",),
         "shm": "chromium"}
    out = build_profile([], [], [], DENY, extra=x)
    i = out.index("(deny file-read* file-write*")
    assert '(global-name "org.chromium.x")' in out[:i] and "mach-register" in out[:i] and "ipc-posix-shm*" in out[:i]
    assert '(subpath "/Library/Fonts")' in out[:i] and "(allow" not in out[i:]


def test_empty_placeholders_equal_base():
    assert build_profile([], [], [], DENY) == build_profile([], [], [], DENY, extra=macos.EXTRA["deno"])


RDV = r"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$"


def test_chromium_set_is_exactly_the_probed_grant():
    # Gate 1 addendum: P-BR1 minimal profile, nothing else
    assert macos.EXTRA["chromium"] == {"mach": (), "register": (RDV,), "lookup_re": (RDV,), "reads": (), "shm": ""}
    out = build_profile([], [], [], DENY, extra=macos.EXTRA["chromium"])
    i = out.index("(deny file-read* file-write*")
    assert f'(allow mach-lookup (global-name-regex #"{RDV}"))' in out[:i] and f'(allow mach-register (global-name-regex #"{RDV}"))' in out[:i]


@pytest.mark.parametrize("field", ["register", "lookup_re"])
@pytest.mark.parametrize("rx", [
    r"^[0-9]+$", r"^org\.\.[0-9]+$", r"^org\.[0-9]+$", r"^org\.[0-9]+\.x$", r"^org\.chromium\.[0-9]+[0-9]+$", r"^org\.chromium\.[0-9]*$",
    r"^org\.chromium\.[0-9]$", r"^org\.chromium[0-9]+$", r"^org\.chromium\..+$", r"^org\.chromium\.[0-9]+", r"org\.chromium\.[0-9]+$",
    r"^org$", r"^org\.chromium\.[a-z]+$", r"^com\.apple\.windowserver\.[0-9]+$", r"^com\.apple\.audio\.[0-9]+$",
    r"^com\.apple\.securityd\.[0-9]+$", r"^com\.apple\.xpc\.launchd\.[0-9]+$", r"^com\.apple\.windowserver\.active$"])
def test_regex_fields_refused(field, rx):
    with pytest.raises(ValueError):
        check_extra({field: (rx,)})


def test_lookup_re_must_be_a_sequence():
    with pytest.raises(ValueError):
        check_extra({"lookup_re": RDV})


async def test_unknown_rules_refused_and_known_ok(backend, paths):
    with pytest.raises(ValueError, match="sandbox_spec_invalid"):
        await backend.wrap(SandboxSpec(label="t", read=(), write=(), rules="nope"), "/usr/bin/true", [], {})
    w = await backend.wrap(SandboxSpec(label="t", read=(), write=(), rules="chromium"), "/usr/bin/true", [], {})
    await w.close()
