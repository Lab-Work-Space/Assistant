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
    ({"target": "self", "goal": G}, True),
    ({"target": "self"}, False),
    ({"target": "self", "goal": G, "repo": "app"}, False),
    ({"target": "self", "goal": G, "base": "main"}, False),
    ({"target": "self", "goal": G, "task": "CT-DEV-0001"}, False),
    ({"target": "self", "task": "CT-DEV-0001"}, False),
    ({"target": "repo", "goal": G}, False),
    ({"target": "SELF", "goal": G}, False),
    ({"target": ["self"], "goal": G}, False),
    ({"target": "self", "goal": "short"}, False),
    ({"target": "self", "gap_group": "pdf-to-csv"}, True),
    ({"target": "self", "gap_group": "pdf-to-csv", "goal": G}, False),
    ({"gap_group": "pdf-to-csv"}, False),
    ({"target": "self", "gap_group": "Pdf"}, False),
    ({"target": "self", "gap_group": "1abc"}, False),
    ({"target": "self", "gap_group": "ab"}, False),
    ({"target": "self", "gap_group": "a" * 41}, False),
    ({"target": "self", "gap_group": "pdf-to-csv", "task": "CT-DEV-0001"}, False),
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


def test_target_schema_and_description():
    assert t.CODE_TASK_SCHEMA["properties"]["target"]["enum"] == ["self"]
    assert 'Use target "self" (Praw only, on a Founder\'s request) to change this bot\'s own repository.' in t.DESCRIPTION
