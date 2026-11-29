import asyncio
import re

import pytest

from core.code import tools as t

G = "implement the thing please"


@pytest.mark.parametrize("a,ok", [
    ({"repo": "app", "goal": G}, True),
    ({"repo": "app", "goal": G, "base": "release/1.2"}, True),
    ({"task": "CT-DEV-0001"}, True),
    ({"task": "CT-DEV-0001", "goal": G}, True),
    ({}, False), ({"repo": "app"}, False), ({"goal": G}, False),
    ({"task": "CT-DEV-0001", "repo": "app"}, False),
    ({"task": "CT-DEV-0001", "base": "main"}, False),
    ({"repo": "own/app", "goal": G}, False),
    ({"repo": "app\n", "goal": G}, False),
    ({"repo": "app", "goal": "short"}, False),
    ({"repo": "app", "goal": "x" * 4001}, False),
    ({"repo": "app", "goal": G, "base": "-x"}, False),
    ({"repo": "app", "goal": G, "base": "a..b"}, False),
    ({"repo": "app", "goal": G, "base": "a//b"}, False),
    ({"task": "ct-dev-1"}, False), ({"task": "CT-DEV-1"}, False),
    ({"repo": "app", "goal": G, "extra": "x"}, False),
    ({"repo": 5, "goal": G}, False),
])
def test_validate(a, ok):
    assert t.validate_args(a) is ok


def test_spec():
    class Svc:
        async def request(self, ctx, a):
            return ("got", a)

    (s,) = t.specs(Svc())
    assert s.name == "code_task" and s.override_only and s.timeout_s == 30
    assert s.parameters["additionalProperties"] is False
    assert asyncio.run(s.handler(None, {"x": 1})) == ("got", {"x": 1})
    assert re.fullmatch(s.parameters["properties"]["base"]["pattern"], "main")
