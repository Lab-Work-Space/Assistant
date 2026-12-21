"""TASK-089 T89-02: self-grow settings seeds (test #03)."""
import re

import pytest

from core.settings.service import KEYS, SettingsError, _TOOL_SEEDS
from tests.test_settings import svc

EN, HR = "growth.self_grow.enabled", "growth.self_grow.hour"


def test_keys_and_validation(db):
    s = svc(db)
    assert EN in KEYS and HR in KEYS and len(_TOOL_SEEDS) == 21 and EN not in _TOOL_SEEDS
    assert all(re.fullmatch(r"[a-z0-9_.]{3,64}", k) for k in (EN, HR))
    assert s.validate(EN, "ON") == "on" and s.validate(HR, "0") == "0" and s.validate(HR, "23") == "23"
    for k, v in ((EN, "maybe"), (HR, "24"), (HR, "-1"), (HR, "x")):
        with pytest.raises(SettingsError, match="invalid_value"):
            s.validate(k, v)


async def test_seeds_and_reset(db):
    s = svc(db)
    assert await s.get(EN) == "off" and await s.get(HR) == "3"
    await s.set(EN, "on", "cli:test")
    await s.set(HR, "5", "cli:test")
    assert await s.reset(EN, "cli:test") == "off" and await s.reset(HR, "cli:test") == "3"
