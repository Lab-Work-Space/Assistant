"""TASK-088 T88-02: self-change settings seeds, config secrets, masking (G1T088-10 prefix rule is tested in T88-07)."""
import types

import pytest

from core import config as C
from core.artifacts import checks
from core.code.service import CodeService
from core.functions.logs import masking
from core.settings.service import KEYS, SettingsError, _TOOL_SEEDS
from tests.test_config import load
from tests.test_settings import svc

SELF = ("code.self_enabled", "tools.self.enabled")
FORK, PR = "github_pat_" + "F" * 20, "github_pat_" + "P" * 20


def test_keys_validate_and_not_tool_seeds(db):
    assert all(k in KEYS for k in SELF) and not set(SELF) & set(_TOOL_SEEDS) and len(_TOOL_SEEDS) == 21
    s = svc(db)
    for k in SELF:
        assert s.validate(k, "ON") == "on"
        with pytest.raises(SettingsError):
            s.validate(k, "maybe")


async def test_seed_off_set_and_reset(db):  # T-R1, T-R2, T-R8 settings part
    s = svc(db)
    for k in SELF:
        assert await s.get(k) == "off" and not await s.self_enabled(k)
        await s.set(k, "on", "cli:test")
        assert await s.self_enabled(k)
        assert await s.reset(k, "cli:test") == "off" and not await s.self_enabled(k)


def test_config_secrets_and_slug(tmp_path):
    assert {"SELF_FORK_TOKEN", "SELF_PR_TOKEN"} <= set(C.SECRETS)
    c = load(tmp_path, SELF_FORK_TOKEN=FORK, SELF_PR_TOKEN=PR, SELF_APP_SLUG="emp-self")
    assert c.self_app_slug == "emp-self" and FORK not in repr(c) and PR not in repr(c)
    assert masking.mask_secrets(f"a {FORK} b {PR}") == "a *** b ***"
    d = load(tmp_path)
    assert d.self_fork_token is None and d.self_app_slug is None
    for n in ("SELF_FORK_TOKEN", "SELF_PR_TOKEN"):
        assert pytest.raises(C.ConfigError, load, tmp_path, **{n: "short"}).value.code == f"secret_too_short:{n}"


def test_core_ref_and_reuse_set():
    assert checks.CORE_REF.search("os.environ['SELF_FORK_TOKEN']") and checks.CORE_REF.search("SELF_PR_TOKEN")
    assert {FORK, PR} <= checks.reuse_set({"SELF_FORK_TOKEN": FORK, "SELF_PR_TOKEN": PR})


def test_code_service_masks_self_tokens(tmp_path):
    masking.set_exact([])
    ctx = types.SimpleNamespace(config=types.SimpleNamespace(database_path=str(tmp_path / "x.db")))
    CodeService(ctx, backend=None, environ={"SELF_FORK_TOKEN": FORK, "SELF_PR_TOKEN": PR})
    assert masking.mask_secrets(f"log {FORK} and {PR}") == "log *** and ***"
