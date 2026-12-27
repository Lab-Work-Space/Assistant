"""Audit 2026-12-27: the transcript is saved also when the note agent crashes."""
import os

from core.voice.session import Segment
from tests.voice.vfakes import U1, started


async def test_a_crash_of_the_note_agent_keeps_the_transcript(w):
    s = await started(w)
    s.segments.append(Segment(U1, "Al", 1, "alpha"))

    async def run(q):
        raise AssertionError()
    w.ctx.engine = type("E", (), {"run": staticmethod(run)})()
    await w.mgr.stop("command")
    d = os.path.join(w.cfg.knowledge_dir, "meetings")
    (f,) = [x for x in os.listdir(d) if x != "_index.md"]
    with open(os.path.join(d, f), encoding="utf-8") as h:
        text = h.read()
    assert "alpha" in text and "Summary unavailable" in text
