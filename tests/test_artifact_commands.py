"""TASK-050 T6: /artifact commands against a fake ArtifactService (spec 5.5): gate first, no service call on refusal."""
import types

import pytest

from core.discord import artifact_commands as AC, commands as K
from tests.test_discord_commands import APPROVER, STRANGER, inter, said, w  # noqa: F401
from tests.test_growth_commands import ok

SHA = "cd" * 32


class Svc:
    def __init__(self):
        self.calls = []

    async def list_(self):
        self.calls.append("list")
        return [{"name": "calc", "type": "tool", "version": 2, "status": "enabled", "content_sha256": SHA}]

    async def show(self, name):
        self.calls.append(("show", name))
        return {"name": name, "type": "mcp", "version": 1, "status": "enabled", "content_sha256": SHA, "hosts": ["api.example.com"],
                "secrets": ["ART_CALC_KEY"], "source": "SECRET SOURCE"} if name == "calc" else None

    async def enable(self, name, version, ref):
        self.calls.append(("enable", name, version, ref))
        return "hash_mismatch" if version == 9 else "ok"

    async def disable(self, name, ref):
        self.calls.append(("disable", name, ref))

    async def archive(self, name, ref):
        self.calls.append(("archive", name, ref))

    async def narrow(self, code, part, change, ref):
        self.calls.append(("narrow", code, part, change, ref))
        return "stale" if change.get("remove_host") == "old.example.com" else "ok"


CMDS = [lambda a, i: AC.artifact_list(a, i), lambda a, i: AC.artifact_show(a, i, "calc"), lambda a, i: AC.artifact_enable(a, i, "calc"),
        lambda a, i: AC.artifact_disable(a, i, "calc"), lambda a, i: AC.artifact_delete(a, i, "calc"),
        lambda a, i: AC.artifact_narrow(a, i, "APR-HQ-0001", remove_host="api.example.com")]


@pytest.mark.parametrize("n", range(len(CMDS)))
async def test_wrong_channel_and_non_approver_refused_without_service_call(w, n):
    s = w.app.ctx.artifacts = Svc()
    i = inter(w, APPROVER)  # not the settings channel
    await CMDS[n](w.app, i)
    assert said(i) == K._SETTING_ERR["wrong_channel"]
    i = ok(w)
    i.user.id = STRANGER
    await CMDS[n](w.app, i)
    assert said(i) == K._SETTING_ERR["not_approver"] and s.calls == []


async def test_unavailable_when_no_service(w):
    w.app.ctx.artifacts = None
    i = ok(w)
    await AC.artifact_list(w.app, i)
    assert said(i) == AC._UNAVAILABLE


async def test_list_show_output_is_names_hashes_hosts_secret_names_only(w):
    w.app.ctx.artifacts = Svc()
    i = ok(w)
    await AC.artifact_list(w.app, i)
    assert said(i) == f"calc tool v2 enabled {SHA[:16]}" and i.response.said[0][1] is True
    i = ok(w)
    await AC.artifact_show(w.app, i, "calc")
    assert "api.example.com" in said(i) and "ART_CALC_KEY" in said(i) and SHA[:17] not in said(i) and "SECRET SOURCE" not in said(i)
    i = ok(w)
    await AC.artifact_show(w.app, i, "nope")
    assert said(i) == AC._NOT_FOUND


async def test_enable_disable_delete_pass_actor_and_validate_name(w):
    s = w.app.ctx.artifacts = Svc()
    for f, args in ((AC.artifact_enable, ("calc", 2)), (AC.artifact_disable, ("calc",)), (AC.artifact_delete, ("calc",))):
        await f(w.app, ok(w), *args)
    assert s.calls == [("enable", "calc", 2, f"discord:{APPROVER}"), ("disable", "calc", f"discord:{APPROVER}"),
                       ("archive", "calc", f"discord:{APPROVER}")]
    i = ok(w)
    await AC.artifact_enable(w.app, i, "calc", 9)
    assert said(i) == AC._ENABLE["hash_mismatch"]
    for bad in ("../x", "A", "", "x" * 40):
        i = ok(w)
        await AC.artifact_disable(w.app, i, bad)
        assert said(i) == AC._BAD
    assert len(s.calls) == 4


@pytest.mark.parametrize("kw", [dict(), dict(tool="t"), dict(tool="t", cls="admin"), dict(remove_host="a.example.com", allow="praw"),
                                dict(remove_host="localhost"), dict(allow=""), dict(allow="praw,evil"), dict(remove_secret="lower"),
                                dict(allow="praw", cls="read")])
async def test_narrow_requires_exactly_one_valid_change(w, kw):
    s = w.app.ctx.artifacts = Svc()
    i = ok(w)
    await AC.artifact_narrow(w.app, i, "APR-HQ-0001", **kw)
    assert said(i) == AC._BAD and s.calls == []
    i = ok(w)
    await AC.artifact_narrow(w.app, i, "bad code", remove_host="a.example.com")
    assert said(i) == AC._BAD and s.calls == []


async def test_narrow_passes_change_and_maps_stale(w):
    s = w.app.ctx.artifacts = Svc()
    i = ok(w)
    await AC.artifact_narrow(w.app, i, "APR-HQ-0001", tool="t", cls="read", part="p1")
    assert s.calls[-1] == ("narrow", "APR-HQ-0001", "p1", {"tool": "t", "class": "read"}, f"discord:{APPROVER}") and said(i) == AC._NARROW["ok"]
    i = ok(w)
    await AC.artifact_narrow(w.app, i, "APR-HQ-0001", remove_host="old.example.com")
    assert said(i) == AC._NARROW["stale"]
    i = ok(w)
    await AC.artifact_narrow(w.app, i, "APR-HQ-0001", allow="praw, head:MKT")
    assert s.calls[-1][3] == {"allow": ["praw", "head:MKT"]}
