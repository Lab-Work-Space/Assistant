"""TASK-089 T89-16: source scans for the trust list (spec test #53 scan). Lives here, not in tests/growth, to keep the lanes apart."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP = {".venv", ".git", "node_modules", "__pycache__", ".pytest_cache"}


def files(suffixes):
    return [p for p in ROOT.rglob("*") if p.is_file() and p.suffix in suffixes and not SKIP & set(p.relative_to(ROOT).parts)]


def hits(text, suffixes=(".py", ".sql")):
    return sorted(str(p.relative_to(ROOT)) for p in files(suffixes) if text in p.read_text(errors="ignore") and "tests" not in p.relative_to(ROOT).parts)


def test_trust_scan():
    found = set(hits("self_tool_trust"))
    assert "core/code/service.py" in found
    assert found <= {"core/code/service.py", "core/selftools/offer.py", "core/migration/versions/0017_self_grow.sql",
                      "core/growth/gaps.py"}  # gaps.py only reads (RT-A-05); the INSERT pin below still holds
    assert hits("INSERT INTO self_tool_trust", (".py",)) == ["core/code/service.py"]
