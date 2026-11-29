"""G061-10: the vendored pypdf is pinned (version, wheel digest, tree hash) and at least 6.21.2."""
import tomllib
from pathlib import Path

from core.artifacts.hashing import tree_sha256

V = Path(__file__).resolve().parents[2] / "tools" / "analysis" / "PDF" / "vendor"


def test_pypdf_tree_matches_pin():
    m = tomllib.loads((V / "VENDOR.toml").read_text())
    assert tree_sha256(V / "pypdf") == m["tree_sha256"]
    assert len(m["wheel_sha256"]) == 64 and m["license"] == "BSD-3-Clause"


def test_pypdf_version_floor_and_license_kept():
    m = tomllib.loads((V / "VENDOR.toml").read_text())
    assert tuple(int(x) for x in m["version"].split(".")) >= (6, 21, 2)
    assert f'__version__ = "{m["version"]}"' in (V / "pypdf" / "_version.py").read_text()
    assert "BSD" in (V / "LICENSE").read_text()[:2000] or "Redistribution" in (V / "LICENSE").read_text()
