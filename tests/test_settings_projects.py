"""TASK-094 T94-05: project settings, triggers, AppContext slot."""
import dataclasses
import typing

import pytest

from core.budget.loop import AGENT_TRIGGERS
from core.discord import commands as K
from core.interfaces import AppContext, Trigger
from core.settings.service import KEYS, SettingsError
from tests.discord.test_project_commands import ok, said, w  # noqa: F401  (w is a fixture)
from tests.test_settings import svc

EN, BU = "projects.enabled", "projects.default_budget_usd"


def test_keys_and_validation(db):
    s = svc(db)
    assert EN in KEYS and BU in KEYS
    assert s.validate(EN, "ON") == "on" and s.validate(BU, "1") == "1" and s.validate(BU, "1,000") == "1000"
    for k, v in ((EN, "maybe"), (BU, "0"), (BU, "1001"), (BU, "x")):
        with pytest.raises(SettingsError, match="invalid_value"):
            s.validate(k, v)


async def test_seeds_and_reset(db):
    s = svc(db)
    assert await s.get(EN) == "off" and await s.get(BU) == "20"
    await s.set(EN, "on", "cli:test")
    assert await s.reset(EN, "cli:test") == "off"


def test_triggers_and_slot():
    assert {"project_report", "project_task"} <= set(typing.get_args(Trigger))
    assert not {"project_report", "project_task"} & AGENT_TRIGGERS
    f = {x.name: x for x in dataclasses.fields(AppContext)}
    assert f["projects"].default is None


def test_qa_lenses_is_an_on_off_switch_that_only_a_founder_turns_on(db):
    from core.discord.commands import OWNER_ON
    s = svc(db)
    assert "qa.lenses" in KEYS and "qa.lenses" in OWNER_ON
    assert s.validate("qa.lenses", "ON") == "on"
    with pytest.raises(SettingsError, match="invalid_value"):
        s.validate("qa.lenses", "maybe")


async def test_qa_lenses_seeds_off(db):
    assert await svc(db).get("qa.lenses") == "off"


async def test_qa_lenses_on_is_refused_for_a_non_founder(w):
    st = w.app.ctx.settings

    async def nobody(actor):
        return False
    w.pol.is_founder = nobody
    i = ok(w)
    await K.setting_set(w.app, i, "qa.lenses", "on")
    assert said(i) == K.GROW_ON_DENIED.replace("growth.self_grow.enabled", "qa.lenses") and await st.get("qa.lenses") == "off"
