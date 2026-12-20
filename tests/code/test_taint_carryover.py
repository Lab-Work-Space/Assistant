"""TASK-088 G1T088-12 / spec 3.4: taint carry-over. T-TC1 and T-TC2 (T-TC3..5 belong to T88-40)."""
import pytest

from core.agent_tools.task import make_tools
from tests.artifacts.envhelp import PS, tctx
from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures used by s)
from tests.code.test_self_request import GOAL, ask, founder, s  # noqa: F401  (fixtures)


@pytest.mark.parametrize("trigger", ["task_assigned", "approval_decided", "brainstorm_turn", "voice_note"])
async def test_tc1_reminder_fire_cannot_start_self_task(s, trigger):
    # a tainted run may create one reminder; it fires with no human message, so a self task is refused
    assert (await ask(s, founder(trigger=trigger, actor=None))).error == "code_refused:not_founder"
    assert await s.db.fetchval("SELECT count(*) FROM code_tasks") == 0


async def test_tc2_tainted_run_cannot_create_task():
    calls = []

    class Svc:
        async def create(self, ctx, a):
            calls.append(a)
            return {"task": "T-1"}

    create = make_tools(Svc())[0].handler
    r = await create(tctx(PS["praw"], tainted=True), {"assignee_agent_id": "tek", "title": "t"})
    assert (r.ok, r.error) == (False, "tainted_run") and calls == []


def test_tc3_memory_knowledge_and_library_reads_taint_the_run():
    from core.agents.engine import untainted
    for n in ("knowledge_read", "knowledge_read_index", "knowledge_search"):  # memory and knowledge areas
        assert untainted(n, {}) is False, n
    for act in ("search", "list", "info", "categories", "templates", "template_fields"):  # file library free text
        assert untainted("file_library", {"action": act}) is False, act
    assert untainted("reminder", {"action": "list"}) is False  # stored user text
    assert untainted("file_library", {}) is False and untainted("file_library", None) is False  # fail closed


async def test_tc4_lesson_needs_human_decision_and_a_forged_card_does_not_activate(db):
    from tests.test_growth_lessons import T1, build, js, mk_task
    w = build(db, js(T1))
    (code,) = await w.svc.propose(await mk_task(db))
    assert (await w.svc.get(code))["status"] == "pending"
    assert await db.fetchval("SELECT count(*) FROM overlay_versions") == 0  # nothing active before a human decides
    forged = {"id": 999999, "status": "approved", "payload": {"lesson": (await w.svc.get(code))["id"]}, "decided_by": None}
    await w.svc.on_decision(forged)  # approval_id binding: a card that is not the lesson's own is ignored
    assert (await w.svc.get(code))["status"] == "pending" and await db.fetchval("SELECT count(*) FROM overlay_versions") == 0


def test_tc5_self_tool_text_is_bounded(tmp_path, monkeypatch):
    import json
    import shutil
    from pathlib import Path
    from core.selftools import discovery
    from tests.test_self_tools import FIXTURE, SC

    class Log:
        rows = []

        def write_log(self, *a, **k):
            self.rows.append(k)

    monkeypatch.setattr(discovery.sys, "platform", "linux")

    def mk(name, desc=None, props=0):
        d = tmp_path / "tools" / "self" / name
        shutil.copytree(FIXTURE / "echo", d)
        t = (d / "manifest.toml").read_text().replace('name = "echo"', f'name = "{name}"')
        if desc:
            t = t.replace('"Echo the given text back."', json.dumps(desc))
        if props:  # many short properties: every string stays under the 200-char schema string rule, only the total is over 2048
            p = ", ".join(f'"p{i:03d}" = {{"type" = "string", "description" = "{"y" * 30}"}}' for i in range(props))
            t = t.replace('"properties" = {"t"', f'"properties" = {{{p}, "t"')
        (d / "manifest.toml").write_text(t)
        return d

    mk("small")
    mk("longdesc", desc="d" * 900)
    big = mk("bigschema", props=40)
    log = Log()
    specs = {s.name: s for s in discovery.discover(tmp_path, log, lambda n, d, m: None)}
    assert set(specs) == {"self_small"}, Log.rows  # both oversize tools are skipped, not offered
    assert {r["name"]: r["reason"] for r in Log.rows} == {"bigschema": "schema_too_large", "longdesc": "manifest_invalid"}
    reasons = []
    SC._manifest((big / "manifest.toml").read_text(), "bigschema", reasons.append)
    assert "manifest_schema_size" in reasons  # the classifier sends it to a Founder
    reasons = []
    SC._manifest((tmp_path / "tools/self/longdesc/manifest.toml").read_text(), "longdesc", reasons.append)
    assert "manifest_desc" in reasons
