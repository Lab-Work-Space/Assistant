"""System prompt assembly (spec 3.2 step 3). Never reads env values; refuses if anything in it would be masked."""
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.config import PROJECT_ROOT
from core.functions.logs.masking import mask_secrets
from core.growth import OVERLAY_HARD_MAX_CHARS
from core.interfaces import AgentRequest, Persona


class PromptError(Exception):
    """code: prompt_contains_secret | fragment_missing"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def channel_kind(req: AgentRequest) -> str:
    return "cli" if req.origin == "cli" else "dm" if req.guild_id is None else "thread" if req.thread_id else "channel"


CATALOG_HEAD = "## Tool catalog\nThese tools are not loaded. Call tool_use with their names first, then use them."


def catalog_line(spec) -> str:
    """`- <name>: <first sentence of the description, <=120 chars>`; text comes from code, never from users."""
    d = " ".join((spec.description or "").split())
    return f"- {spec.name}: " + re.split(r"(?<=[.!?])\s", d, maxsplit=1)[0][:120]


def build_system(persona: Persona, roster: list[Persona], config, req: AgentRequest, now: datetime | None = None,
                 overlay: str = "", catalog=(), voice_note: str = "") -> tuple[str, int]:
    """-> (text, stable_chars). text = stable + "\n" + tail; the stable prefix has no clock or channel so it can be cached (TASK-078)."""
    root = Path(config.prompts_dir)
    root = root if root.is_absolute() else PROJECT_ROOT / root
    pre = [(root / "_system" / "wrapper.md").read_text(encoding="utf-8"), persona.body]
    for f in persona.fragments:
        p = root / "_fragments" / f"{f}.md"
        if not p.is_file():
            raise PromptError("fragment_missing")
        pre.append(p.read_text(encoding="utf-8"))
    now = now or datetime.now(ZoneInfo(config.app_timezone))
    lines = [f"{p.id} | {p.name} | {p.dept} | {'specialist in ' + p.dept if p.member else p.role}"  # G1T098-04
             for p in roster]
    pre.append("## Runtime\nAgents (id | name | dept | role):\n" + "\n".join(lines))
    if req.system_extra:
        pre.append(req.system_extra)
    post = ([CATALOG_HEAD + "\n" + "\n".join(sorted(catalog_line(s) for s in catalog))] if catalog else []) \
        + ([voice_note] if voice_note else [])
    tail = f"Now: {now.strftime('%Y-%m-%d %a %H:%M')} {config.app_timezone}\nChannel: {channel_kind(req)}"

    def assemble(ov: str) -> tuple[str, int]:
        stable = "\n\n".join(pre + ([ov] if ov else []) + post) + "\n"
        return stable + tail, len(stable)

    text, n = assemble("")
    if mask_secrets(text) != text:
        raise PromptError("prompt_contains_secret")
    if overlay and len(overlay) <= OVERLAY_HARD_MAX_CHARS:   # G033-04: drop, never slice a wrapped block
        cand, cn = assemble(overlay)
        if mask_secrets(cand) == cand:
            return cand, cn
    return text, n
