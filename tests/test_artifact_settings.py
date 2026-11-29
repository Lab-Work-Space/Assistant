"""TASK-050 T0: artifact.* settings keys (spec 5.4) and JOB_MAX_CONCURRENCY default."""
import pytest

from core.settings.service import KEYS, SettingsError
from tests.test_settings import svc


@pytest.mark.parametrize("key,raw,out", [
    ("artifact.enabled", "OFF", "off"), ("artifact.builds_per_day", "0", "0"), ("artifact.builds_per_day", "50", "50"),
    ("artifact.build_cap_cents", "10", "10"), ("artifact.build_cap_cents", "5,000", "5000"),
    ("artifact.build_timeout_s", "600", "600"), ("artifact.build_timeout_s", "3600", "3600"),
    ("artifact.worker_max_turns", "5", "5"), ("artifact.worker_max_turns", "200", "200"),
])
def test_valid(db, key, raw, out):
    assert svc(db).validate(key, raw) == out


@pytest.mark.parametrize("key,raw", [
    ("artifact.enabled", "maybe"), ("artifact.builds_per_day", "51"), ("artifact.build_cap_cents", "9"),
    ("artifact.build_cap_cents", "5001"), ("artifact.build_timeout_s", "599"), ("artifact.build_timeout_s", "3601"),
    ("artifact.worker_max_turns", "4"), ("artifact.worker_max_turns", "201"),
])
def test_invalid(db, key, raw):
    with pytest.raises(SettingsError):
        svc(db).validate(key, raw)


async def test_seeds_and_kill_switch(db):
    s = svc(db)
    keys = ("artifact.enabled", "artifact.builds_per_day", "artifact.build_cap_cents", "artifact.build_timeout_s", "artifact.worker_max_turns")
    assert all(k in KEYS for k in keys)
    assert [await s.get(k) for k in keys] == ["on", "3", "200", "1800", "60"]
    assert await s.artifact_enabled() and await s.artifact_int("artifact.builds_per_day") == 3
    await s.set("artifact.enabled", "off", "cli:test")
    assert not await s.artifact_enabled()


def test_job_concurrency_default():
    from core.config import _SPEC
    assert _SPEC["JOB_MAX_CONCURRENCY"][1] == 2


def test_env_pick_exactly_one_key(monkeypatch):
    """G050-12 / AT-K2."""
    from core.interfaces import JobKind
    from core.jobs.runner import PgJobRunner
    from tests.test_jobs import cfg
    r = PgJobRunner(None, cfg())
    k = JobKind("x", 5, env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "core")
    monkeypatch.setenv("ARTIFACT_WORKER_ANTHROPIC_KEY", "")
    e = r._secrets(k)
    assert e.get("ANTHROPIC_API_KEY") == "core" and "ARTIFACT_WORKER_ANTHROPIC_KEY" not in e
    monkeypatch.setenv("ARTIFACT_WORKER_ANTHROPIC_KEY", "worker")
    e = r._secrets(k)
    assert e.get("ARTIFACT_WORKER_ANTHROPIC_KEY") == "worker" and "ANTHROPIC_API_KEY" not in e
    assert not [k for k in r._env(k) if "KEY" in k]  # G060-01: never in the child env
    with pytest.raises(ValueError, match="kind_invalid"):
        r.register_kind(JobKind("y", 5, env_pick=("DISCORD_BOT_TOKEN",)))
