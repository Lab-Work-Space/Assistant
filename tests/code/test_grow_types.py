"""TASK-089 T89-03: GrowStart / GrowCtx (spec 5.5)."""
import dataclasses

import pytest

from core.code.service import GrowCtx, GrowStart


def test_grow_start_frozen_defaults():
    g = GrowStart("self_grow", 1, (2,), False, "goal")
    assert (g.members, g.updated_at, g.notify_ids, g.skipped, g.tool_name) == ((), "", (), (), None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        g.goal = "x"
    assert [f.name for f in dataclasses.fields(GrowStart)][:5] == ["origin", "group_id", "gap_ids", "row_taint", "goal"]


def test_grow_ctx_frozen_defaults():
    c = GrowCtx(None, "self_grow", None, "self_grow", None, 5, None)
    assert c.tainted is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.tainted = True
