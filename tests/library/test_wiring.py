"""TASK-083 wiring: loader, access.toml, extension entry, notifier, prompt fragment and personas, sink channel_id, tool schema."""
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.agent_tools.registry import Registry
from core.discord import notifier as N
from core.discord.sinks import DiscordReplySink
from core.gate.reply_gate import _VoiceHold
from core.agents.engine import _CountingSink
from core.interfaces import ToolContext
from core.library.service import LibraryService
from core.tools_builtin import ext, loader
from tests.library.harness import Sink, build

ROOT = Path(__file__).resolve().parents[2]


def test_loader_manifest_and_spec_flags():
    tools, failed = loader.load(ROOT)
    assert failed == {} and loader.MODULES["file_library"] == "tools/file/library/tool.py"
    sp = tools["file_library"][0]
    assert (sp["name"], sp["class"], sp["timeout_s"], sp["setting"], sp["sandbox"]) == ("file_library", "read", 130, "tools.library.enabled", False)
    assert "needs_human_trigger" not in sp  # trigger checks are per action: search and send are not approver-only
    assert len(sp["description"]) <= 300
    props = sp["parameters"]["properties"]
    assert sp["parameters"]["required"] == ["action"] and sp["parameters"]["additionalProperties"] is False
    assert props["values"]["type"] == "array" and "propertyNames" not in str(sp["parameters"])  # Gemini receives the schema as-is
    assert set(props["action"]["enum"]) == {"save", "search", "list", "categories", "info", "send", "delete", "recent", "templates",
                                             "template_fields", "template_fill"}


def test_access_row():
    row = tomllib.loads((ROOT / "tools/access.toml").read_text())["tools"]["file_library"]
    assert row == {"depts": ["*"], "catalog": True}


async def test_schema_refuses_bad_arguments(tmp_path, db, monkeypatch):
    e = await build(tmp_path, db, monkeypatch)
    for bad in ({"action": "nope"}, {"action": "send", "id": "F1"}, {"action": "send", "id": "../x"}, {"action": "save", "attachment": "a21"},
                {"action": "save", "recent": "12.1"}, {"action": "recent", "history": 51}, {"action": "search", "query": ""},
                {"action": "search", "query": "x", "skip": 1001}, {"action": "list", "extra": 1}, {"action": "save", "tags": ["a"] * 9},
                {"action": "template_fill", "id": "F00001", "values": [{"field": "a b", "value": "x"}]},
                {"action": "template_fill", "id": "F00001", "values": [{"field": "a"}]}):
        r, _ = await e.call(bad)
        assert r.ok is False and r.error.startswith("invalid_arguments"), bad


async def test_extension_builds_the_library_and_fails_soft(tmp_path, db, monkeypatch):
    e = await build(tmp_path, db, monkeypatch)
    e.ctx.tools, e.ctx.approvals, e.ctx.library, e.ctx.tools_builtin = Registry(e.ctx.log), None, None, None
    ext.init(e.ctx)
    assert isinstance(e.ctx.library, LibraryService) and e.ctx.tools_builtin is not None and "file_library" in e.ctx.tools_builtin.tools
    e.ctx.tools, e.ctx.library, e.ctx.tools_builtin = Registry(e.ctx.log), None, None

    def boom(ctx):
        raise RuntimeError("x")
    monkeypatch.setattr("core.library.service.LibraryService", boom)
    ext.init(e.ctx)
    assert e.ctx.library is None and e.ctx.tools_builtin is not None  # a failing library never switches off the other built-ins


def test_notifier_wires_the_library_next_to_spend():
    calls = []
    lib = NS(app=None, start=lambda: calls.append("start"))
    app = NS(ctx=NS(library=lib, loopguard=None, spend=None), intake=NS(add_application_command=lambda c: None))
    N.register_budget(app)
    assert lib.app is app and calls == ["start"]
    app.ctx.library = None
    N.register_budget(app)  # no library: nothing breaks


async def test_sink_channel_id_is_read_only_and_forwarded():
    s = DiscordReplySink(lambda: None, NS(), None, channel_id=42)
    assert s.channel_id == 42 and DiscordReplySink(lambda: None, NS()).channel_id is None  # a DM sink has none
    with pytest.raises(AttributeError):
        s.channel_id = 1
    assert _VoiceHold(s, lambda t: False).channel_id == 42 and _CountingSink(s).channel_id == 42
    assert getattr(_CountingSink(Sink(7)), "channel_id") == 7


def test_tool_context_has_tool_tainted_default_false():
    t = ToolContext(None, "r", 1, 2, None, "human_message", 3, None, "discord")
    assert t.tool_tainted is False and t.tainted is False


def test_prompt_fragment_and_every_persona():
    frag = (ROOT / "prompts/_fragments/library.md").read_text()
    assert frag.startswith("## File library") and "tainted_run" in frag and "library=<id>" in frag and "`template_fill`" in frag
    files = [p for p in ROOT.glob("prompts/*/*.md") if not p.parent.name.startswith("_")]
    assert len(files) == 20
    for p in files:
        head = p.read_text().split("---")[1]
        m = re.search(r"^fragments: \[(.*)\]$", head, re.M).group(1).split(", ")
        assert m.count("library") == 1, p
        if "design-study" in m:
            assert m[-1] == "design-study" and m[-2] == "library", p
        else:
            assert m[-1] == "library", p


async def test_real_sink_factory_gives_the_channel_id_for_rooms_and_threads():
    """A human message builds its sink with DiscordSinkFactory.for_channel(ch, persona): channel_id must equal tctx.channel_id (= ch.id)."""
    from core.discord.sinks import DiscordSinkFactory
    ch, thread = NS(id=111), NS(id=222, parent_id=111)
    app = NS(intake=NS(get_channel=lambda i: None), gate=NS(channel_ok=lambda c: True), cfg=NS(), log=None)
    f = DiscordSinkFactory(app)
    for c in (ch, thread):
        assert f.for_channel(c, NS(id="praw")).channel_id == c.id
        assert _CountingSink(_VoiceHold(f.for_channel(c, NS(id="praw")), lambda t: False)).channel_id == c.id
