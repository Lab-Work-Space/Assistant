"""TASK-077 shared pieces: vision prompt override, audioconv.transcribe / read_pcm, the design-study fragment and the three personas."""
import re
from pathlib import Path
from types import SimpleNamespace as NS

from core.config import PROJECT_ROOT
from core.interfaces import ProviderError
from core.tools_builtin import audioconv, vision
from core.tools_builtin.service import ToolErr
from tests.video.test_video_tool import JPG, Ad, Budget

import pytest


def app(ad, paid=True):
    return NS(budget=Budget(), config=NS(default_cheap_model="google/gm", stt_model="google/gs", gemini_paid_tier_confirmed=paid), providers={"google": ad})


T = NS(agent=NS(id="p1"), run_id="r1", tainted=False)


async def test_describe_prompt_override_appends_the_question_unformatted():
    ad = Ad()
    await vision.describe(app(ad), T, JPG, "{x}{0}", prompt="CUSTOM ")
    await vision.describe(app(ad), T, JPG, "q")
    assert ad.vcalls[0]["prompt"] == "CUSTOM {x}{0}" and ad.vcalls[1]["prompt"] == vision.PROMPT + "q"


async def test_transcribe_bills_per_chunk_and_reports_failed_chunks():
    pcm = b"\0" * (audioconv.CHUNK_S * audioconv.BPS * 2 + audioconv.BPS)  # 2 full chunks + 1 s
    ad = Ad(stt=["one", ProviderError("rate_limited"), "three"])
    a = app(ad)
    text, codes = await audioconv.transcribe(a, T, pcm, "hint {a}", 30)
    assert codes == ["rate_limited"] and text.splitlines()[0] == "one" and "[minutes 5–10: transcription failed]" in text and text.endswith("three")
    assert [r[0][4] for r in a.budget.rec] == ["stt", "stt"]
    assert all("hint {a}" in c["prompt"] for c in ad.scalls)
    ad2 = Ad(stt=[""])
    assert (await audioconv.transcribe(app(ad2), T, b"\0" * audioconv.BPS, "", 30)) == ("[no speech]", [])


def test_stt_precheck_tokens():
    with pytest.raises(ToolErr) as e:
        audioconv.stt_precheck(app(Ad(), paid=False))
    assert e.value.token == "paid_tier_not_confirmed"
    a = app(Ad())
    a.config.stt_model = "nope/x"
    with pytest.raises(ToolErr) as e:
        audioconv.stt_precheck(a)
    assert e.value.token == "audio_unavailable"


def test_read_pcm_is_the_renamed_wav_reader():
    from tests.video.test_video_tool import wav
    assert audioconv.read_pcm(wav(1)) == b"\0" * 32000 and not hasattr(audioconv, "_pcm")


def test_fragment_is_the_spec_text_and_the_three_personas_load_it():
    spec = (PROJECT_ROOT / "docs/specs/2026-12-02-design-study-spec.md").read_text()
    verbatim = re.search(r"```markdown\n(## Design study.*?)\n```", spec, re.S).group(1)
    frag = (PROJECT_ROOT / "prompts/_fragments/design-study.md").read_text()
    assert frag.strip().startswith(verbatim.strip())  # TASK-078 OQ-7 appends one tool_use line
    assert frag.strip().count("\n") == verbatim.strip().count("\n") + 1 and "tool_use" in frag.strip().splitlines()[-1]
    for rel in ("design/Nicha", "marketing/Somo", "product/Pim"):
        head = (PROJECT_ROOT / f"prompts/{rel}.md").read_text().split("---")[1]
        assert re.search(r"^fragments: \[.*\bdesign-study\]$", head, re.M), rel
