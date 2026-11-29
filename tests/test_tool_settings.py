"""TASK-061-04: tools.* kill switches (phase 3B spec 5.5) and the IT/DAT github read entries (OQ-7)."""
import tomllib
from pathlib import Path

import pytest

from core.settings.service import KEYS, SettingsError
from tests.test_settings import svc

TOOLS = ("link", "pdf", "docs", "image", "code", "cmd")


async def test_seeds_and_accessor(db):
    s = svc(db)
    keys = [f"tools.{t}.enabled" for t in TOOLS]
    assert all(k in KEYS for k in keys)
    assert [await s.get(k) for k in keys] == ["off"] * 6  # Gate 1: all six seeds are off  # seed() must not raise StopIteration (F13)
    assert not await s.tool_enabled("tools.cmd.enabled") and not await s.tool_enabled("tools.link.enabled")
    await s.set("tools.link.enabled", "on", "cli:test")
    assert await s.tool_enabled("tools.link.enabled")
    await s.set("tools.cmd.enabled", "on", "cli:test")
    assert await s.tool_enabled("tools.cmd.enabled")


def test_validate():
    s = svc(None)
    assert s.validate("tools.pdf.enabled", "OFF") == "off" and s.validate("tools.cmd.enabled", "on") == "on"
    for bad in ("maybe", "1", ""):
        with pytest.raises(SettingsError):
            s.validate("tools.pdf.enabled", bad)


def test_access_it_dat_read_only():
    a = tomllib.loads((Path(__file__).resolve().parents[1] / "mcp" / "access.toml").read_text())
    assert {"IT", "DAT"} <= set(a["services"]["github"]["depts"])
    for d in ("IT", "DAT"):
        assert a["scopes"][d]["github_repos"] == []
