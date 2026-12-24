"""T94-24: /project commands and the projects.enabled switch, with the fake Discord world and fake project services."""
import types

import pytest

from core.discord import commands as K, project_commands as PCm
from core.discord.project_cards import T, T7
from tests.test_discord_commands import APPROVER, HUMAN, inter, said, w  # noqa: F401
from tests.test_growth_commands import ok

FOUNDER, SECRET = APPROVER, "ZQXW-secret-topic"


async def _t(v):
    return v


class Repo:
    def __init__(self):
        self.p = {"id": 1, "status": "active", "topic": f"top [x](http://e) {SECRET}", "budget_micro": 5_000_000, "version": 1}
        self.calls, self.cancel_codes = [], ["CT-HQ-0001"]

    async def get(self, pid): return self.p if pid == 1 else None
    async def tasks(self, pid, v=None): return [{"num": 1, "status": "waiting_owner", "title": "t", "pr_url": "http://pr/1"}]

    async def pause(self, pid, by): self.calls.append(("pause", pid, by)); return "ok" if pid == 1 else "not_found"
    async def resume(self, pid, by): return "revise_open" if self.p["status"] == "paused" else "bad_state"

    async def cancel(self, pid, by):
        self.calls.append(("cancel", pid, by))
        return self.cancel_codes if pid == 1 else None


def setup(w, px=True, founder=True):
    ctx = w.app.ctx
    w.pol.is_founder = lambda a: _t(founder and a.user_id == str(FOUNDER))
    rep, stopped, cancelled, revised = Repo(), [], [], []

    async def revise(pid, by, words, micro): revised.append((pid, by, words, micro)); return "ok" if micro != -1 else "bad_usd"

    async def cw_cancel(codes): cancelled.append(codes); return ["ok"]

    async def spent(pid): return 1_000_000

    async def fetch(sql, *a):
        if "project_cards" in sql:
            return []
        return [{"id": 2, "topic": SECRET, "status": "active"}] if "NOT IN" in sql else [{"id": 1, "topic": "old", "status": "finished"}]
    ctx.projects = types.SimpleNamespace(
        repo=rep, report=types.SimpleNamespace(revise=revise), cost=types.SimpleNamespace(spent=spent), surface=None, event=None,
        runner=types.SimpleNamespace(stop_project=stopped.append), codewatch=types.SimpleNamespace(cancel=cw_cancel),
        wake=lambda: None, ctx=types.SimpleNamespace(db=types.SimpleNamespace(fetch=fetch))) if px else None
    return rep, stopped, cancelled, revised


def mk(w, uid=FOUNDER):
    i = inter(w, uid)
    i.order = []

    async def defer(ephemeral=False): i.order.append("defer")
    i.response.defer = defer
    return i


CMDS = [("project_list", lambda i: PCm.project_list(None, i)), ("project_show", lambda i: PCm.project_show(None, i, 1)),
        ("project_revise", lambda i: PCm.project_revise(None, i, 1, "x", None)), ("project_pause", lambda i: PCm.project_pause(None, i, 1)),
        ("project_resume", lambda i: PCm.project_resume(None, i, 1)), ("project_cancel", lambda i: PCm.project_cancel(None, i, 1))]


@pytest.mark.parametrize("name,call", CMDS)
async def test_non_founder_denied_logged_without_topic(w, name, call):
    rep, stopped, *_ = setup(w)
    i = mk(w, HUMAN)
    await getattr(PCm, name)(w.app, i, *([1] if name != "project_list" else []), *(["x"] if name == "project_revise" else []))
    assert said(i) == T["not_owner"] and i.order == ["defer"] and rep.calls == [] and stopped == []
    rows = [f for m, f in w.log.rows if m == "command.denied"]
    assert rows and rows[-1]["reason"] == "not_owner" and SECRET not in str(w.log.rows)


async def test_unavailable_when_ctx_projects_none(w):
    setup(w, px=False)
    i = mk(w)
    await PCm.project_list(w.app, i)
    assert said(i) == T["disabled"]


async def test_list_show_bounded_and_escaped(w):
    setup(w)
    i = mk(w)
    await PCm.project_list(w.app, i)
    assert "P-2 active" in said(i) and "P-1 finished old" in said(i) and "[x](" not in said(i) and i.response.said[-1][1] is True
    assert i.response.no_preview is True  # G2T094-11
    i = mk(w)
    await PCm.project_show(w.app, i, 1)
    assert "P-1" in said(i) and "\\[x\\]" in said(i) and len(said(i)) <= 2000 and "http://pr/1" in said(i)
    i = mk(w)
    await PCm.project_show(w.app, i, 9)
    assert said(i) == T["not_found"]


async def test_revise_pause_resume_tokens(w):
    rep, _, _, revised = setup(w)
    i = mk(w)
    await PCm.project_revise(w.app, i, 1, "more", "3.5")
    assert said(i) == T["ok"] and revised == [(1, f"discord:{FOUNDER}", "more", 3_500_000)]
    i = mk(w)
    await PCm.project_revise(w.app, i, 1, "more", "abc")
    assert said(i) == T["bad_usd"]
    i = mk(w)
    await PCm.project_pause(w.app, i, 9)
    assert said(i) == T["not_found"]
    i = mk(w)
    await PCm.project_resume(w.app, i, 1)  # active: bad_state with the status
    assert said(i) == K_T17(1, "active")
    rep.p["status"] = "paused"
    i = mk(w)
    await PCm.project_resume(w.app, i, 1)
    assert said(i) == T["revise_open"]


def K_T17(pid, st):
    return PCm.T17.format(id=pid, status=st)


async def test_cancel_stops_runs_and_code_and_lists_prs(w):
    rep, stopped, cancelled, _ = setup(w)
    i = mk(w)
    await PCm.project_cancel(w.app, i, 1)
    assert stopped == [1] and cancelled == [["CT-HQ-0001"]]
    assert said(i).startswith(T7.format(id=1)) and "http://pr/1" in said(i)
    i = mk(w)
    await PCm.project_cancel(w.app, i, 9)
    assert said(i) == T["not_found"]


async def test_enabled_on_founder_only_off_open(w):
    st = w.app.ctx.settings
    w.pol.is_founder = lambda a: _t(False)
    i = ok(w)
    await K.setting_set(w.app, i, "projects.enabled", "on")
    assert said(i) == K.GROW_ON_DENIED.replace("growth.self_grow.enabled", "projects.enabled") and await st.get("projects.enabled") == "off"
    i = ok(w)
    await K.setting_set(w.app, i, "projects.enabled", "off")
    assert said(i) == "projects.enabled: off -> off"
    w.pol.is_founder = lambda a: _t(True)
    i = ok(w)
    await K.setting_set(w.app, i, "projects.enabled", "on")
    assert await st.get("projects.enabled") == "on"


async def test_register_group(w):
    got = []
    w.app.intake.add_application_command = got.append
    PCm.register_project_commands(w.app)
    (g,) = got
    assert {c.name for c in g.subcommands} == {"list", "show", "revise", "pause", "resume", "cancel"}
